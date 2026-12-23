import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from ical_uid_audit import InputError, audit, main, parse, render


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


if __name__ == "__main__":
    unittest.main()
