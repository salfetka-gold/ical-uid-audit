import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_audit import event, file_bytes

from ical_uid_audit import (
    MISSING_MIN,
    MISSING_PERCENT,
    SHIFTED_MIN,
    SHIFTED_PERCENT,
    Event,
    InputError,
    _accept_entries,
    _group_findings,
    main,
)

REFS = [(int, int)]
ISSUE = {"kind": str, "refs": REFS}
GROUP = {**ISSUE, "inputs": [int], "count": int, "fingerprint": str, "accepted": bool}
COMMON = {"format_version": int, "mode": str, "events": [int], "issues": [ISSUE]}
UID_COUNTS = dict.fromkeys(("before", "after", "added", "removed", "retained"), int)
STABLE = {**COMMON, "compared": int, "ambiguous_groups": int, "excluded_events": int}
OVERLAPS = {
    **COMMON,
    "eligible_events": int,
    "excluded_events": dict.fromkeys(("timed", "recurring", "cancelled", "invalid"), int),
}
PAIR = {
    "inputs": (int, int),
    "compared": int,
    "rekeyed": int,
    "ambiguous_groups": int,
    "excluded_events": int,
    "uid_counts": UID_COUNTS,
}
CHANGES = dict.fromkeys(
    ("upcoming", "missing", "recurrences_not_judged", "shift_eligible", "value_type_changes"),
    int,
)
HISTORY = {**COMMON, "revisions": [str], "skipped_versions": int, "comparisons": [PAIR]}
GROUPED_HISTORY = {**HISTORY, "issues": [GROUP], "unmatched_accept_entries": int}
RELEASE_HISTORY = {
    **GROUPED_HISTORY,
    "comparisons": [{**PAIR, "changes": CHANGES}],
    "unresolved_start_timezones": [int],
    "iana_timezones_without_definition": [int],
}


class ContractTest(unittest.TestCase):
    def assert_shape(self, value, shape):
        if isinstance(shape, dict):
            self.assertIs(type(value), dict)
            self.assertEqual(value.keys(), shape.keys())
            for key in shape:
                with self.subTest(key=key):
                    self.assert_shape(value[key], shape[key])
        elif isinstance(shape, list):
            self.assertIs(type(value), list)
            for entry in value:
                self.assert_shape(entry, shape[0])
        elif isinstance(shape, tuple):
            self.assertIs(type(value), list)
            for entry, item in zip(value, shape, strict=True):
                self.assert_shape(entry, item)
        else:
            self.assertIs(type(value), shape)

    def check(self, mode, args, code, shape=None, kinds=(), *, reason=None, text=None):
        for flags in ([], ["--json"]):
            with self.subTest(mode=mode, args=args, flags=flags):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    status = main([mode, *flags, *map(str, args)])
                self.assertIs(type(status), int)
                self.assertEqual(status, code)
                if shape is None:
                    self.assertEqual(out.getvalue(), "")
                    self.assertTrue(err.getvalue().startswith("ical-uid-audit:"))
                else:
                    self.assertEqual(err.getvalue(), "")
                    self.assertTrue(out.getvalue())
                    if flags:
                        report = json.loads(out.getvalue())
                        self.assertEqual(report.pop("inconclusive_reason", None), reason)
                        self.assert_shape(report, shape)
                        self.assertEqual(report["format_version"], 1)
                        self.assertEqual(report["mode"], mode)
                        self.assertEqual([i["kind"] for i in report["issues"]], list(kinds))
                    elif text:
                        self.assertIn(text, out.getvalue())

    def test_snapshot_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b = event("a", "A"), event("b", "B")
            snapshots = {
                "base": (a, b),
                "moved": (event("renamed", "A"), b),
                "unrelated": (event("other", "Other"),),
                "overlap": (a, event("c", "A")),
                "duplicate": (a, event("a", "C")),
            }
            paths = {name: root / f"{name}.ics" for name in snapshots}
            for name, events in snapshots.items():
                paths[name].write_bytes(file_bytes(*events))
            base, moved, unrelated, overlap, duplicate = paths.values()
            invalid = root / "absent.ics"
            self.check("unique", [base], 0, COMMON)
            self.check("unique", [duplicate], 1, COMMON, ["duplicate"])
            self.check("unique", [invalid], 2)
            self.check("disjoint", [base, unrelated], 0, COMMON)
            self.check("disjoint", [base, moved], 1, COMMON, ["shared"])
            self.check("disjoint", [base, invalid], 2)
            self.check("stable", [base, base], 0, STABLE)
            self.check("stable", [base, moved], 1, STABLE, ["rekeyed"])
            self.check("stable", [base, unrelated], 2)
            self.check(
                "stable",
                ["--uid-counts", base, unrelated],
                2,
                {**STABLE, "uid_counts": UID_COUNTS},
                reason="no_comparable_events",
                text="inconclusive: no comparable events in the two inputs",
            )
            self.check("overlaps", [base], 0, OVERLAPS)
            self.check("overlaps", [overlap], 1, OVERLAPS, ["overlap"])
            self.check("overlaps", [unrelated], 2, OVERLAPS,
                       reason="too_few_eligible_events", text="fewer than two eligible")
            ineligible = root / "ineligible.ics"
            ineligible.write_bytes(file_bytes(a, b, event("no-summary", "")))
            self.check("overlaps", [ineligible], 2, OVERLAPS,
                       reason="invalid_events", text="they are invalid")
            self.check("overlaps", [invalid], 2)

    def test_history_report_profiles(self):
        a, b = event("a", "A"), event("b", "B")
        before = ("a" * 40, file_bytes(a, b), 0)
        newer = ("b" * 40, file_bytes(a, event("renamed", "B")), 1)
        clean = ("c" * 40, file_bytes(a, b, event("c", "C")), 1)
        unrelated = ("d" * 40, file_bytes(event("other", "Other")), 1)
        with patch("ical_uid_audit._versions", return_value=[clean, before]):
            self.check("history", ["feed.ics"], 0, HISTORY)
        with patch("ical_uid_audit._versions", return_value=[unrelated, before]):
            self.check("history", ["feed.ics"], 2, HISTORY,
                       reason="no_comparable_events", text="in the newest pair")
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("ical_uid_audit._versions", return_value=[clean]),
        ):
            feed = Path(directory) / "feed.ics"
            self.check("history", [feed], 2, HISTORY,
                       reason="no_earlier_version", text="no earlier version to compare")
            self.check("history", ["--allow-first", feed], 0, HISTORY)
        with patch("ical_uid_audit._versions", return_value=[newer, before]):
            self.check("history", ["feed.ics"], 1, HISTORY, ["rekeyed"])
            self.check("history", ["--changes", "feed.ics"], 1, RELEASE_HISTORY, ["rekeyed"])
            self.check("history", ["--changes", "--revisions=1", "feed.ics"], 2)
            with tempfile.TemporaryDirectory() as directory:
                accept = Path(directory) / "accept.txt"
                accept.write_text(" # comment\n\n", encoding="utf-8")
                self.check(
                    "history", ["--accept", accept, "feed.ics"], 1, GROUPED_HISTORY, ["rekeyed"]
                )

    def test_release_thresholds_and_cli_revision_default(self):
        self.assertEqual((MISSING_MIN, MISSING_PERCENT), (5, 25))
        self.assertEqual((SHIFTED_MIN, SHIFTED_PERCENT), (3, 25))
        data = file_bytes(event("a"))
        versions = [(f"{n:040x}", data, 0) for n in range(11, 0, -1)]
        with patch("ical_uid_audit._versions", return_value=versions):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["history", "--json", "feed.ics"]), 0)
        self.assertEqual(json.loads(out.getvalue())["revisions"], [v[0] for v in versions[:10]])

    def test_replacement_does_not_apply_to_overlaps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new, accept = (root / name for name in ("old.ics", "new.ics", "accept.txt"))
            old.write_bytes(file_bytes(event("old", "Old", start=";VALUE=DATE:19980101")))
            new.write_bytes(file_bytes(event("new", "New", start=";VALUE=DATE:19990101")))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["stable", "--changes", "--json", str(old), str(new)]), 2)
            accept.write_text(json.loads(out.getvalue())["replacement"]["fingerprint"])
            for reason, summary in (("too_few_eligible_events", "New"), ("invalid_events", "")):
                new.write_bytes(file_bytes(event("new", summary, start=";VALUE=DATE:19990101")))
                self.check("overlaps", [new], 2, OVERLAPS, reason=reason)
                self.check("overlaps", ["--accept", accept, new], 2)

    def test_accept_file_grammar(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accept.txt"
            prefix, digest = "a" * 20, "b" * 64
            path.write_bytes(
                f"# reviewed\r\n\r\n  {prefix}\t # ok\r\n{digest}\r\n{prefix}".encode()
            )
            self.assertEqual(_accept_entries(path), [prefix, digest, prefix])
            for invalid in ("a" * 19, "a" * 65, prefix.upper(), "g" * 20, "ab " + prefix):
                with self.subTest(invalid=invalid):
                    path.write_text(f"{prefix}\n{invalid}\n", encoding="utf-8")
                    with self.assertRaisesRegex(
                        InputError, "malformed fingerprint on accept file line 2"
                    ):
                        _accept_entries(path)

    def test_fingerprint_vectors(self):
        old = Event(1, "café", ((b"X", b"Y"),), None)
        duplicate = Event(2, old.uid, old.recurrence, None)
        new = Event(1, "new", (), None)
        feeds = [[new], [old, duplicate, duplicate]]
        cases = {
            "duplicate": "f1a622b77a3b9d6dde0943b2e778c8330c39f5363a83b0c07022f254133e812d",
            "geo": "6a8f32719aef33103ebfcd5a3dfbea83536c41525f01d31eb741b75b1a17bac1",
            "undefined_timezone": "f311346dddd987c881696076305936be94fd234999359049810acdb8f16cd0cd",
            "missing": "fd277325be74cb85deab22da09d1c63088242e346b17b2ecb5e56aaaf3cb910c",
            "shifted": "77cbd8c28aeec8efa6a2393d0745c35a1d872d30195ea3ec3e9c923412ef2dfd",
            "rekeyed": "f52db32a68d2279d433a0028001e9fd61a98f4e1fbe7feb6610592da708a524e",
        }
        for kind, digest in cases.items():
            with self.subTest(kind=kind):
                finding = {"kind": kind, "refs": [[2, 1]]}
                if kind in {"shifted", "rekeyed"}:
                    finding["refs"].append([1, 1])
                issues = [finding]
                shape = GROUP
                if kind == "duplicate":
                    finding["refs"].append([2, 2])
                    issues.append({**finding, "refs": [[2, 1], [2, 3]]})
                elif kind == "shifted":
                    finding["offset"] = ("days", -1)
                    shape = {**GROUP, "offsets": [{"unit": str, "offset": int, "count": int}]}
                elif kind == "missing":
                    finding["inputs"] = [2, 1]
                groups, unmatched = _group_findings(
                    issues, feeds, [digest[:20], digest, "0" * 20]
                )
                (group,) = groups
                self.assert_shape(group, shape)
                self.assertEqual(
                    (group["fingerprint"], group["accepted"], unmatched), (digest, True, 1)
                )
