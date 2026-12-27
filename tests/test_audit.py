import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
import warnings
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from ical_uid_audit import (
    InputError,
    _all_day_event,
    audit,
    audit_overlaps,
    main,
    parse,
    render,
)


def event(uid="id", name="Private meeting", extra="", start=";VALUE=DATE:20261019"):
    return (
        f"BEGIN:VEVENT\nUID:{uid}\nDTSTAMP:20260801T000000Z\nDTSTART{start}\n"
        f"SUMMARY:{name}\n{extra}END:VEVENT\n"
    )


def file_bytes(*events):
    return (
        (
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Demo//EN\n"
            + "".join(events)
            + "END:VCALENDAR\n"
        )
        .replace("\n", "\r\n")
        .encode()
    )


def feed(*events):
    return parse(file_bytes(*events))


class AuditTest(unittest.TestCase):
    def test_overlapping_uid_in_three_inputs(self):
        first = feed(event("unrelated"), event())
        other = feed(event(name="Different"))
        self.assertEqual(
            audit("disjoint", [first, other, other])["issues"],
            [{"kind": "shared", "refs": [[1, 2], [2, 1], [3, 1]]}],
        )

    def test_independent(self):
        self.assertFalse(audit("disjoint", [feed(event()), feed(event("new"))])["issues"])

    def test_exception_belongs_to_series(self):
        base = event(extra="RRULE:FREQ=DAILY;COUNT=3\n")
        moved = event(extra="RECURRENCE-ID;VALUE=DATE:20261020\n", start=";VALUE=DATE:20261021")
        self.assertFalse(audit("disjoint", [feed(base, moved), feed(event("z"))])["issues"])
        issues = audit("disjoint", [feed(base, moved, moved), feed(event("z"))])["issues"]
        self.assertEqual(issues, [{"kind": "duplicate", "refs": [[1, 2], [1, 3]]}])

    def test_folding_and_unicode(self):
        a, b = feed(event("сло\n во", "Київ")), feed(event("слово", "Warszawa"))
        self.assertEqual(audit("disjoint", [a, b])["issues"][0]["kind"], "shared")

    def test_folding_inside_utf8_keeps_the_identity(self):
        for uid in ("café", "€", "😀"):
            encoded = uid[-1].encode()
            for split in range(1, len(encoded)):
                with self.subTest(uid=uid, split=split):
                    data = file_bytes(event(uid), event(uid)).replace(
                        encoded, encoded[:split] + b"\r\n " + encoded[split:], 1
                    )
                    self.assertEqual(
                        audit("unique", [parse(data)])["issues"],
                        [{"kind": "duplicate", "refs": [[1, 1], [1, 2]]}],
                    )

    def test_stamp_only(self):
        new = event().replace("20260801", "20260802")
        report = audit("stable", [feed(event()), feed(new)])
        self.assertEqual(report["compared"], 1)
        self.assertFalse(report["issues"])

    def test_rekey_in_reordered_feed(self):
        a, b = event(), event("b", "Lunch")
        report = audit("stable", [feed(a, b), feed(b, event("changed"))])
        self.assertEqual(report["issues"], [{"kind": "rekeyed", "refs": [[1, 1], [2, 2]]}])
        self.assertIn("matched pairs 2", render(report))
        self.assertNotIn("Lunch", render(report))

    def test_ambiguous_events_are_counted(self):
        a, b = event(), event("b")
        c = event("c", "Unrelated")
        report = audit("stable", [feed(a, b, c), feed(b, c)])
        self.assertEqual(report["ambiguous_groups"], 1)
        self.assertEqual(report["compared"], 1)
        self.assertFalse(report["issues"])

    def test_excludes_missing_summary(self):
        a = event("foo").replace("SUMMARY:Private meeting\n", "")
        report = audit("stable", [feed(a, event()), feed(event())])
        self.assertEqual(report["excluded_events"], 1)

    def test_time_zones_are_part_of_the_match(self):
        a = event(start=";TZID=Europe/Warsaw:20261019T120000")
        b = event(start=";TZID=Europe/Kyiv:20261019T120000")
        with self.assertRaisesRegex(InputError, "no unique"):
            audit("stable", [feed(a), feed(b)])

    def test_no_false_green(self):
        for inputs in ([feed(), feed(event())], [feed(event())], [feed(event())] * 3):
            with self.assertRaises(InputError):
                audit("stable", inputs)

    def test_missing_or_duplicate_uid(self):
        for value in ("", "a\nUID:b"):
            with self.assertRaises(InputError):
                feed(event(value))
        with self.assertRaises(InputError):
            feed(event().replace("UID:id\n", ""))

    def test_reject_corruption(self):
        for data in (b"oops", file_bytes(event(start=":tbd")), event().encode()):
            with self.assertRaises(InputError):
                parse(data)

    def test_rejects_octets_that_cannot_be_calendar_text(self):
        for octets in (b"\xff", b"\0"):
            data = file_bytes(event()).replace(b"UID:", b"UID:" + octets)
            for reader in (parse, audit_overlaps):
                with (
                    self.subTest(octets=octets, reader=reader),
                    self.assertRaisesRegex(InputError, "could not parse calendar"),
                ):
                    reader(data)

    def test_component_must_end_with_its_own_name(self):
        data = file_bytes(event(), event("other"))
        for reader in (parse, audit_overlaps):
            with self.subTest(reader=reader):
                # A different component type cannot close the first VEVENT.
                with self.assertRaises(InputError):
                    reader(data.replace(b"END:VEVENT", b"END:VTODO", 1))
                # Folding and case differences do not change the delimiter name.
                reader(data.replace(b"END:VEVENT", b"end:ve\r\n vent", 1))
                reader(data + b" \t\r\n")

    def test_component_check_tolerates_delimiter_whitespace(self):
        data = file_bytes(event())
        for reader in (parse, audit_overlaps):
            with self.subTest(reader=reader):
                self.assertEqual(
                    reader(data.replace(b"BEGIN:VEVENT", b"BEGIN :VEVENT")), reader(data)
                )
                self.assertEqual(
                    reader(data.replace(b"END:VEVENT", b"END ;X-EXAMPLE=1:VEVENT")), reader(data)
                )
                with self.assertRaises(InputError):
                    reader(data.replace(b"END:VEVENT", b"END ;X-EXAMPLE=1:VTODO"))

    def test_component_check_sees_two_lenient_delimiters(self):
        data = file_bytes(event())
        for begin, end in (
            (b"BEGIN :VEVENT", b"END :"),
            (b'b eGiN;X-EXAMPLE="x:y":VEVENT', b"E\tND ;X-EXAMPLE=1 :"),
        ):
            spaced = data.replace(b"BEGIN:VEVENT", begin)
            for reader in (parse, audit_overlaps):
                with self.subTest(begin=begin, end=end, reader=reader):
                    self.assertEqual(
                        reader(spaced.replace(b"END:VEVENT", end + b"VEVENT")), reader(data)
                    )
                    with self.assertRaisesRegex(InputError, "could not parse calendar"):
                        reader(spaced.replace(b"END:VEVENT", end + b"VTODO"))

    def test_component_check_preserves_existing_event_diagnostic(self):
        data = file_bytes(event("first"), event("second").replace("UID:second\n", ""))
        data = data.replace(b"END:VEVENT", b"END:VTODO", 1)
        for changes in (False, True):
            with self.subTest(changes=changes), self.assertRaisesRegex(
                InputError, "event 2 must have exactly one nonempty UID"
            ):
                parse(data, changes=changes)

    def test_cli_reports_parser_error_event_positions_and_counts(self):
        with tempfile.TemporaryDirectory() as d:
            clean = Path(d) / "clean.ics"
            clean.write_bytes(file_bytes(event()))
            bad = Path(d) / "private.ics"
            invalid_geo = event("secret", extra="GEO:nan;nan\nGEO:private;private\n")
            invalid_other = event("secret", extra="X-PRIVATE;VALUE=DATE:secret\nGEO:nan;nan\n")
            cases = (
                (
                    (event(), invalid_geo, invalid_other),
                    "event 2 has a GEO parser error (2 events with parser errors)",
                ),
                (
                    (invalid_other, invalid_geo),
                    "event 1 has a parser error (2 events with parser errors)",
                ),
                (
                    (event(extra=invalid_geo),),
                    "event 2 has a GEO parser error (1 event with parser errors)",
                ),
            )
            for events, diagnostic in cases:
                bad.write_bytes(file_bytes(*events))
                for mode, files, index in (
                    ("unique", [bad], 1),
                    ("stable", [clean, bad], 2),
                    ("disjoint", [clean, bad], 2),
                ):
                    with self.subTest(mode=mode, diagnostic=diagnostic):
                        out, errors = io.StringIO(), io.StringIO()
                        with (
                            contextlib.redirect_stdout(out),
                            contextlib.redirect_stderr(errors),
                        ):
                            self.assertEqual(main([mode, *map(str, files), "--json"]), 2)
                        self.assertEqual(out.getvalue(), "")
                        self.assertEqual(
                            errors.getvalue(), f"ical-uid-audit: input {index}: {diagnostic}\n"
                        )

    def test_reject_parser_errors_in_nested_non_event_component(self):
        alarm = "BEGIN:VALARM\nX-PRIVATE;VALUE=DATE:secret\nEND:VALARM\n"
        with self.assertRaisesRegex(
            InputError, "^expected one readable VCALENDAR without parser errors$"
        ):
            feed(event(extra=alarm))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            path.write_bytes(file_bytes(event("hidden")))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["disjoint", str(path), str(path), "--json"]), 1)
            self.assertNotIn("hidden", out.getvalue())
            self.assertNotIn("private", out.getvalue().lower())
            self.assertEqual(json.loads(out.getvalue())["events"], [1, 1])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["stable", str(path), str(path)]), 0)
            for bad_path in (str(path) + "-missing", str(path)):
                path.write_bytes(b"Invalid private content")
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    self.assertEqual(main(["stable", bad_path, str(path)]), 2)
                self.assertNotIn("private", errors.getvalue().lower())


class UniqueTest(unittest.TestCase):
    def test_cli_reports_a_closed_stdout_as_an_output_error(self):
        cli = Path(__file__).resolve().parents[1] / "ical_uid_audit.py"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "feed.ics"
            path.write_bytes(file_bytes(event()))
            for args in (["unique", "--json", str(path)], ["unique", str(path)], ["--help"]):
                with self.subTest(args=args):
                    reader, writer = os.pipe()
                    os.close(reader)
                    try:
                        result = subprocess.run(
                            [sys.executable, "-u", str(cli), *args],
                            stdout=writer,
                            stderr=subprocess.PIPE,
                            timeout=15,
                            check=False,
                        )
                    finally:
                        os.close(writer)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn(b"BrokenPipeError", result.stderr)
                    self.assertNotIn(b"Traceback", result.stderr)

    def test_snapshot_modes_never_emit_guessed_tzid_warning(self):
        tzid = "/private/clinic/Europe/Berlin"
        script = Path(__file__).resolve().parents[1] / "ical_uid_audit.py"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            path.write_bytes(file_bytes(event(start=f";TZID={tzid}:20990101T120000")))
            for mode, status, feeds in (
                ("unique", 0, [path]),
                ("disjoint", 1, [path, path]),
                ("stable", 0, [path, path]),
                ("overlaps", 2, [path]),
            ):
                with self.subTest(mode=mode):
                    result = subprocess.run(
                        [sys.executable, "-Walways", str(script), mode, "--json", *feeds],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual((result.returncode, result.stderr), (status, ""))
                    self.assertEqual(json.loads(result.stdout)["mode"], mode)
                    self.assertNotIn(tzid, result.stdout)

    def test_other_library_warnings_are_suppressed_but_input_errors_are_not(self):
        def bad_calendar(_data):
            warnings.warn("/private/reader.py: secret event", RuntimeWarning, stacklevel=2)
            raise ValueError("secret event")

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            path.write_bytes(file_bytes())
            for mode in ("unique", "overlaps"):
                with self.subTest(mode=mode):
                    out, err = io.StringIO(), io.StringIO()
                    with (
                        warnings.catch_warnings(record=True) as caught,
                        mock.patch(
                            "ical_uid_audit.Calendar.from_ical", side_effect=bad_calendar
                        ),
                        contextlib.redirect_stdout(out),
                        contextlib.redirect_stderr(err),
                    ):
                        warnings.simplefilter("always")
                        self.assertEqual(main([mode, str(path)]), 2)
                        warnings.warn("outside the parser", RuntimeWarning, stacklevel=1)
                    self.assertEqual([str(w.message) for w in caught], ["outside the parser"])
                    self.assertEqual(out.getvalue(), "")
                    self.assertEqual(
                        err.getvalue(), "ical-uid-audit: input 1: could not parse calendar\n"
                    )

    def test_cli_reports_only_repeated_identities(self):
        series = event("secret", extra="RRULE:FREQ=DAILY;COUNT=3\n")
        first_exception = event("secret", extra="RECURRENCE-ID;VALUE=DATE:20261020\n")
        second_exception = event("secret", extra="RECURRENCE-ID;VALUE=DATE:20261021\n")
        other = event("different")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            scenarios = (
                ((series,), []),
                ((series, first_exception, second_exception, other), []),
                (
                    (
                        series,
                        first_exception,
                        second_exception,
                        other,
                        event("secret", name="New details"),
                        first_exception,
                        first_exception,
                    ),
                    [
                        {"kind": "duplicate", "refs": [[1, 1], [1, 5]]},
                        {"kind": "duplicate", "refs": [[1, 2], [1, 6]]},
                        {"kind": "duplicate", "refs": [[1, 2], [1, 7]]},
                    ],
                ),
            )
            for events, issues in scenarios:
                path.write_bytes(file_bytes(*events))
                for flags in ([], ["--json"]):
                    out, errors = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
                        self.assertEqual(main(["unique", str(path), *flags]), bool(issues))
                    self.assertEqual(errors.getvalue(), "")
                    actual = out.getvalue()
                    for private in (
                        "secret",
                        "private",
                        "20261019",
                        "different",
                        "New details",
                    ):
                        self.assertNotIn(private, actual)
                    if flags:
                        self.assertEqual(
                            json.loads(actual),
                            {
                                "format_version": 1,
                                "mode": "unique",
                                "events": [len(events)],
                                "issues": issues,
                            },
                        )
                    else:
                        self.assertIn(f"unique | events per input [{len(events)}]", actual)
                        self.assertEqual(actual.count("duplicate  input"), len(issues))
                        if issues:
                            self.assertIn("duplicate  input 1 event 1, input 1 event 5", actual)

    def test_cli_invalid_input_and_flags(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            for data in (
                file_bytes(),
                file_bytes(event("")),
                file_bytes(event("secret", extra="UID:another\n")),
                file_bytes(event("secret", start=":invalid")),
                file_bytes(
                    event(
                        "secret",
                        extra=(
                            "RECURRENCE-ID;VALUE=DATE:20261020\nRECURRENCE-ID;VALUE=DATE:20261021\n"
                        ),
                    )
                ),
                b"Invalid private content",
            ):
                path.write_bytes(data)
                self.assert_cli_error(["unique", str(path), "--json"])
            path.write_bytes(file_bytes(event()))
            for args in (
                ["unique", str(path) + "-missing"],
                ["unique", str(path), str(path)],
                ["unique", str(path), "--uid-counts"],
            ):
                self.assert_cli_error(args)
            for args in (["unique"], ["unique", str(path), "--unknown"]):
                with (
                    contextlib.redirect_stderr(io.StringIO()),
                    self.assertRaises(SystemExit) as exc,
                ):
                    main(args)
                self.assertEqual(exc.exception.code, 2)

    def assert_cli_error(self, args):
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            self.assertEqual(main(args), 2)
        self.assertEqual(out.getvalue(), "")
        self.assertTrue(errors.getvalue())
        self.assertNotIn("private", errors.getvalue())

    def test_audit_requires_one_nonempty_feed(self):
        for inputs in ([], [feed()], [feed(event()), feed(event())]):
            with self.assertRaises(InputError):
                audit("unique", inputs)
        with self.assertRaisesRegex(InputError, "only.*stable"):
            audit("unique", [feed(event())], uid_counts=True)


class UidCountsTest(unittest.TestCase):
    def test_unique_uids_include_recurrences_and_unmatched_events(self):
        series = event("series", name="Recurring", extra="RRULE:FREQ=DAILY;COUNT=3\n")
        exception = event(
            "series", name="Recurring", extra="RECURRENCE-ID;VALUE=DATE:20261020\n"
        )
        old_end = event("edited", extra="DTEND;VALUE=DATE:20261020\n")
        new_end = event("edited", extra="DTEND;VALUE=DATE:20261021\n")
        excluded = event("excluded").replace("SUMMARY:Private meeting\n", "")
        first = feed(series, exception, exception, old_end, event("gone", "Removed"), excluded)
        second = feed(series, exception, new_end, event("new", "Added"), excluded)

        report = audit("stable", [first, second], uid_counts=True)
        self.assertEqual(
            report["uid_counts"],
            {"before": 4, "after": 4, "added": 1, "removed": 1, "retained": 3},
        )
        self.assertEqual(report["compared"], 1)
        self.assertEqual(report["ambiguous_groups"], 1)
        self.assertEqual(report["excluded_events"], 2)
        self.assertEqual(report["issues"], [{"kind": "duplicate", "refs": [[1, 2], [1, 3]]}])
        self.assertEqual(
            {key: value for key, value in report.items() if key != "uid_counts"},
            audit("stable", [first, second]),
        )

    def test_no_matches_and_empty_snapshots(self):
        scenarios = [
            ((), (event("secret"),), (0, 1, 1, 0, 0)),
            ((event("secret"),), (), (1, 0, 0, 1, 0)),
            ((), (), (0, 0, 0, 0, 0)),
            (
                (event("secret", extra="DTEND;VALUE=DATE:20261020\n"),),
                (event("secret", extra="DTEND;VALUE=DATE:20261021\n"),),
                (1, 1, 0, 0, 1),
            ),
        ]
        with tempfile.TemporaryDirectory() as d:
            first, second = Path(d) / "private-a.ics", Path(d) / "private-b.ics"
            for before, after, counts in scenarios:
                first.write_bytes(file_bytes(*before))
                second.write_bytes(file_bytes(*after))
                args = ["stable", str(first), str(second)]
                for flags in ([], ["--json"]):
                    with self.subTest(counts=counts, flags=flags):
                        out, errors = io.StringIO(), io.StringIO()
                        with (
                            contextlib.redirect_stdout(out),
                            contextlib.redirect_stderr(errors),
                        ):
                            self.assertEqual(main([*args, "--uid-counts", *flags]), 2)
                        self.assertEqual(errors.getvalue(), "")
                        actual = out.getvalue()
                        if flags:
                            report = json.loads(actual)
                            self.assertEqual(
                                report["uid_counts"],
                                dict(
                                    zip(
                                        ("before", "after", "added", "removed", "retained"),
                                        counts,
                                    )
                                ),
                            )
                            self.assertEqual(report["compared"], 0)
                            self.assertFalse(report["issues"])
                        else:
                            self.assertIn(
                                "unique UIDs | before {} | after {} | added {} | removed {}"
                                " | retained {}".format(*counts),
                                actual,
                            )
                            self.assertIn("matched pairs 0", actual)
                        for private in ("secret", "private", "20261019"):
                            self.assertNotIn(private, actual.lower())
                out, errors = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
                    self.assertEqual(main([*args, "--json"]), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertTrue(errors.getvalue())

    def test_cli_opt_in_preserves_findings_and_default_output(self):
        with tempfile.TemporaryDirectory() as d:
            before, after = Path(d) / "private-a.ics", Path(d) / "private-b.ics"
            before.write_bytes(file_bytes(event("secret-a")))
            for uid, status, counts in (
                (
                    "secret-a",
                    0,
                    {"before": 1, "after": 1, "added": 0, "removed": 0, "retained": 1},
                ),
                (
                    "secret-b",
                    1,
                    {"before": 1, "after": 1, "added": 1, "removed": 1, "retained": 0},
                ),
            ):
                after.write_bytes(file_bytes(event(uid)))
                args = ["stable", str(before), str(after), "--json"]
                outputs = []
                for flags in ([], ["--uid-counts"]):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(main([*args, *flags]), status)
                    self.assertNotIn("secret", out.getvalue())
                    self.assertNotIn("private", out.getvalue().lower())
                    outputs.append(json.loads(out.getvalue()))
                self.assertNotIn("uid_counts", outputs[0])
                self.assertEqual(outputs[1].pop("uid_counts"), counts)
                self.assertEqual(*outputs)

    def test_empty_snapshot_preserves_duplicate_finding(self):
        with tempfile.TemporaryDirectory() as d:
            before, after = Path(d) / "private-a.ics", Path(d) / "private-b.ics"
            before.write_bytes(file_bytes(event("secret"), event("secret")))
            after.write_bytes(file_bytes())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(
                    main(["stable", str(before), str(after), "--uid-counts", "--json"]), 1
                )
            report = json.loads(out.getvalue())
            self.assertEqual(report["compared"], 0)
            self.assertEqual(
                report["uid_counts"],
                {
                    "before": 1,
                    "after": 0,
                    "added": 0,
                    "removed": 1,
                    "retained": 0,
                },
            )
            self.assertEqual(
                report["issues"], [{"kind": "duplicate", "refs": [[1, 1], [1, 2]]}]
            )

    def test_wrong_mode_and_invalid_input(self):
        with self.assertRaisesRegex(InputError, "only.*stable"):
            audit("disjoint", [feed(event()), feed(event())], uid_counts=True)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            path.write_bytes(file_bytes(event()))
            for args in (
                ["disjoint", str(path), str(path)],
                ["overlaps", str(path)],
                ["stable", str(path)],
                ["stable", str(path), str(path), str(path)],
                ["stable", str(path), str(path) + "-missing"],
            ):
                out, errors = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
                    self.assertEqual(main([*args, "--uid-counts"]), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertTrue(errors.getvalue())
                self.assertNotIn("private", errors.getvalue().lower())
            path.write_bytes(file_bytes(event("")))
            out, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
                self.assertEqual(main(["stable", str(path), str(path), "--uid-counts"]), 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("UID", errors.getvalue())


class OverlapsTest(unittest.TestCase):
    def test_disjoint_intervals_with_one_title_do_not_scan_all_pairs(self):
        comparisons = 0

        class CountedDate(date):
            def __lt__(self, other):
                nonlocal comparisons
                comparisons += 1
                return super().__lt__(other)

            def __le__(self, other):
                nonlocal comparisons
                comparisons += 1
                return super().__le__(other)

        def count_dates(component, n):
            candidate = _all_day_event(component, n)
            start, end = candidate.start, candidate.end
            return replace(
                candidate,
                start=CountedDate(start.year, start.month, start.day),
                end=CountedDate(end.year, end.month, end.day),
            )

        start = date(2027, 1, 1)
        days = [start + timedelta(days=i) for i in range(100)]
        data = file_bytes(*(
            event(str(i), start=f";VALUE=DATE:{day:%Y%m%d}") for i, day in enumerate(days)
        ))
        with mock.patch("ical_uid_audit._all_day_event", side_effect=count_dates):
            self.assertEqual(audit_overlaps(data)["issues"], [])
        self.assertLess(comparisons, 10 * len(days))

    def test_overlaps_matches_quadratic_reference(self):
        rng = random.Random(5545)
        origin = date(2027, 1, 1)
        for _ in range(20):
            rows = [
                (rng.randrange(4), rng.randrange(3), rng.randrange(20), rng.randrange(1, 8))
                for _ in range(40)
            ]
            data = file_bytes(*(
                event(
                    str(uid), str(title), extra=f"DURATION:P{duration}D\n",
                    start=f";VALUE=DATE:{origin + timedelta(days=start):%Y%m%d}",
                )
                for uid, title, start, duration in rows
            ))
            expected = []
            for i, (uid, title, start, duration) in enumerate(rows, 1):
                for j in range(i + 1, len(rows) + 1):
                    u, t, s, d = rows[j - 1]
                    if uid != u and title == t and start < s + d and s < start + duration:
                        expected.append({"kind": "overlap", "refs": [[1, i], [1, j]]})
            self.assertEqual(audit_overlaps(data)["issues"], expected)

    def test_same_span_and_changed_end_with_different_uids(self):
        report = audit_overlaps(
            file_bytes(
                event("first", extra="DTEND;VALUE=DATE:20261020\n"),
                event("second", extra="DTEND;VALUE=DATE:20261020\n"),
                event(
                    "third", name="Other private meeting", extra="DTEND;VALUE=DATE:20261021\n"
                ),
                event(
                    "fourth", name="Other private meeting", extra="DTEND;VALUE=DATE:20261022\n"
                ),
            )
        )
        self.assertEqual(report["eligible_events"], 4)
        self.assertEqual(
            report["issues"],
            [
                {"kind": "overlap", "refs": [[1, 1], [1, 2]]},
                {"kind": "overlap", "refs": [[1, 3], [1, 4]]},
            ],
        )

    def test_half_open_intervals_and_exact_summary(self):
        report = audit_overlaps(
            file_bytes(
                event("a", extra="DTEND;VALUE=DATE:20261021\n"),
                event("a", extra="DTEND;VALUE=DATE:20261023\n"),
                event("b", start=";VALUE=DATE:20261021"),
                event("c", start=";VALUE=DATE:20261020", name="PRIVATE MEETING"),
                event("d", start=";VALUE=DATE:20261023"),
            )
        )
        self.assertEqual(report["issues"], [{"kind": "overlap", "refs": [[1, 2], [1, 3]]}])

    def test_default_one_day_duration_and_intersecting_start_dates(self):
        report = audit_overlaps(
            file_bytes(
                event("a", extra="DURATION:P2D\n"),
                event("b", start=";VALUE=DATE:20261020"),
                event("c", start=";VALUE=DATE:20261021", extra="DURATION:P1W\n"),
            )
        )
        self.assertEqual(report["eligible_events"], 3)
        self.assertEqual(report["issues"], [{"kind": "overlap", "refs": [[1, 1], [1, 2]]}])

    def test_skips_events_and_preserves_file_positions(self):
        report = audit_overlaps(
            file_bytes(
                event("a"),
                event("time", start=":20261019T120000Z"),
                event("series", extra="RRULE:FREQ=DAILY;COUNT=2\n"),
                event("cancelled", extra="STATUS:CANCELLED\n"),
                event("exception", extra="RECURRENCE-ID;VALUE=DATE:20261019\n"),
                event("date-list", extra="RDATE;VALUE=DATE:20261020\n"),
                event("bad", extra="DTEND;VALUE=DATE:20261019\n"),
                event("b"),
            )
        )
        self.assertEqual(report["eligible_events"], 2)
        self.assertEqual(
            report["excluded_events"],
            {"timed": 1, "recurring": 3, "cancelled": 1, "invalid": 1},
        )
        self.assertEqual(report["issues"], [{"kind": "overlap", "refs": [[1, 1], [1, 8]]}])

    def test_invalid_events_are_counted_without_hiding_valid_pairs(self):
        invalid = [
            event("bad", start=":not-a-date"),
            event("bad", extra="DTEND:20261020T000000Z\n"),
            event("bad", extra="DTEND;VALUE=DATE:20261018\n"),
            event("bad", extra="DTEND;VALUE=DATE:20261020\nDURATION:P1D\n"),
            event("bad", extra="DURATION:PT12H\n"),
            event("bad", extra="DURATION:P0D\n"),
            event("bad", extra="DURATION:-P1D\n"),
            event("bad", extra="DTEND;VALUE=DATE:20261020\nDTEND;VALUE=DATE:20261021\n"),
            event(""),
            event("bad", extra="UID:another\n"),
            event("bad", name=" "),
            event("bad", extra="SUMMARY:another\n"),
            event("bad").replace("DTSTART;VALUE=DATE:20261019\n", ""),
            event("bad", start=";VALUE=DATE:99991231"),
        ]
        report = audit_overlaps(file_bytes(*invalid, event("a"), event("b")))
        self.assertEqual(report["excluded_events"]["invalid"], len(invalid))
        self.assertEqual(report["eligible_events"], 2)
        self.assertEqual(
            report["issues"],
            [{"kind": "overlap", "refs": [[1, len(invalid) + 1], [1, len(invalid) + 2]]}],
        )

    def test_folded_summary_matches_unfolded_unicode(self):
        report = audit_overlaps(
            file_bytes(event("a", name="Перевірка\n дати"), event("b", name="Перевіркадати"))
        )
        self.assertEqual(len(report["issues"]), 1)

    def test_cli_privacy_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "private.ics"
            scenarios = [
                ((), 2),
                ((event("secret"),), 2),
                ((event("secret", start=":20261019T120000Z"),), 2),
                ((event("secret"), event("other", name="Different")), 0),
                ((event("secret"), event("other")), 1),
                ((event("secret"), event("other", name="Different"), event("")), 2),
            ]
            for events, code in scenarios:
                path.write_bytes(file_bytes(*events))
                for flags in ([], ["--json"]):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(main(["overlaps", str(path), *flags]), code)
                    for item in ("secret", "private", "Different", "20261019"):
                        self.assertNotIn(item, out.getvalue())
                    self.assertIn("eligible", out.getvalue())
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                self.assertEqual(main(["overlaps", str(path), str(path)]), 2)
                path.write_bytes(b"Invalid private calendar")
                self.assertEqual(main(["overlaps", str(path)]), 2)
            self.assertNotIn("private", errors.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
