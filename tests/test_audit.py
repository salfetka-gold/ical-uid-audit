import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from ical_uid_audit import InputError, audit, audit_overlaps, main, parse, render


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


class OverlapsTest(unittest.TestCase):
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
