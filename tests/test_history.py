import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from test_audit import event, file_bytes

from ical_uid_audit import (
    MISSING_MIN,
    MISSING_PERCENT,
    SHIFTED_MIN,
    SHIFTED_PERCENT,
    Event,
    _group_findings,
    audit_history,
    main,
)


def calendar(*events):
    body = "".join(
        f"BEGIN:VEVENT\nUID:{uid}\nDTSTAMP:20260801T000000Z\n"
        f"DTSTART;VALUE=DATE:{day}\nSUMMARY:{name}\nEND:VEVENT\n"
        for uid, name, day in events
    )
    text = f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Demo//EN\n{body}END:VCALENDAR\n"
    return text.replace("\n", "\r\n").encode()


LUNCH = ("lunch", "Private lunch", "20261019")
TALK = ("talk", "Private talk", "20261020")
MOVED = ("random-7f", "Private lunch", "20261019")


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "repo"
        self.feed = self.root / "dist" / "private feed.ics"
        self.feed.parent.mkdir(parents=True)
        identity = {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.org",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.org",
        }
        patcher = mock.patch.dict(os.environ, identity)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            os.environ.pop(name, None)
        self.git("init", "-q", "-b", "main")

    def git(self, *args, cwd=None):
        result = subprocess.run(
            ["git", *args], cwd=cwd or self.root, capture_output=True, check=True
        )
        return result.stdout.decode().strip()

    def commit(self, data, message="update"):
        self.feed.parent.mkdir(exist_ok=True)
        self.feed.write_bytes(data)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def run_cli(self, *args, feed=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["history", *args, "--", str(feed or self.feed)])
        return code, out.getvalue(), err.getvalue()

    def report(self, *args, feed=None):
        code, out, err = self.run_cli("--json", *args, feed=feed)
        self.assertFalse(err)
        return code, json.loads(out)

    def test_stable_history_passes(self):
        first = self.commit(calendar(LUNCH))
        second = self.commit(calendar(TALK, LUNCH))
        code, report = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(report["revisions"], [second, first])
        self.assertEqual(report["events"], [2, 1])
        self.assertEqual(report["comparisons"][0]["inputs"], [2, 1])
        self.assertEqual(report["comparisons"][0]["compared"], 1)

    def test_only_the_newest_inconclusive_replacement_can_be_accepted(self):
        old = calendar(("old", "Old season", "19980101"))
        new = calendar(("new", "New season", "19990101"))
        self.commit(old)
        self.feed.write_bytes(new)
        code, blocked = self.report("--changes")
        self.assertEqual((code, blocked["inconclusive_reason"]), (2, "no_comparable_events"))
        digest = blocked["replacement"]["fingerprint"]
        accept = self.root.parent / "accept.txt"
        accept.write_text(digest)
        code, without_changes = self.report("--accept", str(accept))
        self.assertEqual((code, without_changes["unmatched_accept_entries"]), (2, 1))
        self.assertNotIn("replacement", without_changes)

        for commit in (False, True):
            with self.subTest(committed=commit):
                if commit:
                    self.commit(new)
                code, approved = self.report("--changes", "--accept", str(accept))
                self.assertEqual(code, 0)
                self.assertEqual(approved["replacement"], {"fingerprint": digest, "accepted": True})
                self.assertEqual(approved["comparisons"][0]["compared"], 0)
                self.assertNotIn("inconclusive_reason", approved)

        self.commit(calendar(("new", "New season", "19990101"), ("extra", "Added", "19990102")))
        code, conclusive = self.report("--changes", "--accept", str(accept))
        self.assertEqual((code, conclusive["unmatched_accept_entries"]), (0, 1))
        self.assertEqual([pair["compared"] for pair in conclusive["comparisons"]], [1, 0])
        self.assertNotIn("replacement", conclusive)

        self.feed.write_bytes(calendar(("later", "Later season", "20000101")))
        code, later = self.report("--changes", "--accept", str(accept))
        self.assertEqual((code, later["unmatched_accept_entries"]), (2, 1))
        self.assertFalse(later["replacement"]["accepted"])
        self.assertNotEqual(later["replacement"]["fingerprint"], digest)

    def test_accepted_replacement_leaves_an_older_pair_finding_in_force(self):
        self.commit(calendar(("any-uid", "Old season", "19980101")))
        self.commit(calendar(("new-uid", "Old season", "19980101")))
        self.feed.write_bytes(calendar(("next", "New season", "19990101")))
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        (finding,) = report["issues"]
        self.assertEqual((finding["kind"], finding["inputs"]), ("rekeyed", [3, 2]))
        accept = self.root.parent / "accept.txt"
        accept.write_text(report["replacement"]["fingerprint"])
        code, accepted = self.report("--changes", "--accept", str(accept))
        self.assertEqual((code, accepted["issues"]), (1, [finding]))
        self.assertTrue(accepted["replacement"]["accepted"])
        self.assertNotIn("inconclusive_reason", accepted)

    def test_replacement_does_not_apply_to_the_first_publication(self):
        first = self.commit(calendar(("old", "Old season", "19980101")))
        self.feed.write_bytes(calendar(("new", "New season", "19990101")))
        accept = self.root.parent / "accept.txt"
        accept.write_text(self.report("--changes")[1]["replacement"]["fingerprint"])
        for flags, expected in (([], 2), (["--allow-first"], 0)):
            code, report = self.report("--changes", "--accept", str(accept), "--ref", first, *flags)
            self.assertEqual((code, report["unmatched_accept_entries"]), (expected, 1))
            self.assertEqual(report.get("inconclusive_reason"), "no_earlier_version" if expected else None)
            self.assertNotIn("replacement", report)

    def test_finds_the_revision_that_changed_an_identifier(self):
        self.commit(calendar(LUNCH, TALK))
        self.commit(calendar(TALK, MOVED))
        self.commit(calendar(TALK, MOVED, ("new", "Later", "20261101")))
        code, report = self.report()
        self.assertEqual(code, 1)
        self.assertEqual(report["issues"], [{"kind": "rekeyed", "refs": [[3, 1], [2, 2]]}])
        self.assertEqual([c["rekeyed"] for c in report["comparisons"]], [0, 1])

    def test_uncommitted_candidate_is_compared_with_the_last_commit(self):
        old = self.commit(calendar(LUNCH))
        self.feed.write_bytes(calendar(MOVED))
        code, report = self.report()
        self.assertEqual(code, 1)
        self.assertEqual(report["revisions"], ["worktree", old])
        self.assertEqual(report["issues"], [{"kind": "rekeyed", "refs": [[2, 1], [1, 1]]}])

    def test_line_ending_conversion_is_not_a_new_version(self):
        self.commit(calendar(LUNCH))
        head = self.commit(calendar(LUNCH, TALK))
        self.feed.write_bytes(calendar(LUNCH, TALK).replace(b"\r\n", b"\n"))
        self.assertEqual(self.report()[1]["revisions"][0], head)

    def test_revision_limit_leaves_out_older_changes(self):
        self.commit(calendar(LUNCH))
        self.commit(calendar(MOVED))
        self.commit(calendar(MOVED, TALK))
        self.assertEqual(self.report("--revisions", "2")[0], 0)
        self.assertEqual(self.report("--revisions", "3")[0], 1)

    def test_duplicates_are_reported_once_per_version(self):
        self.commit(calendar(LUNCH, TALK))
        self.commit(calendar(LUNCH, TALK, ("lunch", "Private copy", "20261021")))
        code, report = self.report()
        self.assertEqual(code, 1)
        self.assertEqual(report["issues"], [{"kind": "duplicate", "refs": [[1, 1], [1, 3]]}])

    def test_unusable_older_versions_are_skipped(self):
        first = self.commit(calendar(LUNCH))
        self.commit(calendar())
        self.commit(b"<html>rate limited</html>")
        last = self.commit(calendar(MOVED))
        code, report = self.report("--revisions", "2")
        self.assertEqual(code, 1)
        self.assertEqual(report["revisions"], [last, first])
        self.assertEqual(report["skipped_versions"], 2)

    def test_unusable_newest_version_is_an_error(self):
        self.commit(calendar(LUNCH))
        for data in (calendar(), b"<html>rate limited</html>"):
            self.feed.write_bytes(data)
            code, out, err = self.run_cli()
            self.assertEqual((code, out), (2, ""))
            self.assertIn("newest version", err)

    def test_changes_rejects_empty_newest_after_an_upcoming_event(self):
        self.release(event("private-upcoming", start=";VALUE=DATE:20990102"))
        self.feed.write_bytes(file_bytes())
        for options in ((), ("--json",), ("--allow-first", "--json")):
            with self.subTest(options=options):
                self.assertEqual(
                    self.run_cli("--changes", *options),
                    (2, "", "ical-uid-audit: newest version of input 1: contains no VEVENTs\n"),
                )

    def test_first_version_needs_an_explicit_choice(self):
        self.commit(calendar(LUNCH))
        self.assertEqual(self.report()[0], 2)
        self.assertEqual(self.report("--allow-first")[0], 0)
        self.commit(calendar(LUNCH, LUNCH))
        self.git("checkout", "-q", "--orphan", "fresh")
        self.git("commit", "-q", "-m", "first")
        self.assertEqual(self.report("--allow-first")[0], 1)

    def test_untracked_file_and_empty_repository(self):
        self.feed.write_bytes(calendar(LUNCH))
        code, report = self.report("--allow-first")
        self.assertEqual((code, report["revisions"]), (0, ["worktree"]))

    def test_newest_comparison_without_matches_is_inconclusive(self):
        self.commit(calendar(LUNCH))
        self.commit(calendar(LUNCH, TALK))
        self.commit(calendar(("other", "Something else", "20270101")))
        code, report = self.report("--allow-first")
        self.assertEqual(code, 2)
        self.assertEqual([c["compared"] for c in report["comparisons"]], [0, 1])

    def test_release_history_explains_inconclusive_newest_comparison(self):
        self.commit(calendar(("first", "Synthetic first", "20000101")))
        self.commit(calendar(("second", "Synthetic second", "20000102")))
        args = ("--changes", "--revisions", "2", "--allow-first")
        code, out, err = self.run_cli(*args)
        self.assertEqual((code, err), (2, ""))
        self.assertIn("inconclusive: no comparable events in the newest pair", out)
        code, report = self.report(*args)
        self.assertEqual(code, 2)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["inconclusive_reason"], "no_comparable_events")
        self.commit(calendar(("second", "Synthetic second", "20000102"), LUNCH))
        code, report = self.report(*args)
        self.assertEqual(code, 0)
        self.assertNotIn("inconclusive_reason", report)

    def test_shallow_clone_does_not_pass_as_a_first_version(self):
        self.commit(calendar(LUNCH))
        self.commit(calendar(MOVED))
        clone = self.root.parent / "clone"
        self.git("clone", "-q", "--depth", "1", self.root.as_uri(), str(clone))
        feed = clone / "dist" / "private feed.ics"
        code, _, err = self.run_cli("--allow-first", feed=feed)
        self.assertEqual(code, 2)
        self.assertIn("shallow", err)
        self.git("fetch", "-q", "--depth", "2", "origin", "main", cwd=clone)
        self.assertEqual(self.report("--allow-first", feed=feed)[0], 1)

    def test_shallow_clone_can_check_an_uncommitted_candidate(self):
        self.commit(calendar(LUNCH))
        clone = self.root.parent / "clone"
        self.git("clone", "-q", "--depth", "1", self.root.as_uri(), str(clone))
        feed = clone / "dist" / "private feed.ics"
        feed.write_bytes(calendar(MOVED))
        self.assertEqual(self.report(feed=feed)[0], 1)

    def test_deleted_and_restored_feed(self):
        first = self.commit(calendar(LUNCH))
        self.feed.unlink()
        self.git("commit", "-q", "-a", "-m", "remove")
        last = self.commit(calendar(MOVED))
        for args in ((), ("--ref", last)):
            with self.subTest(args=args):
                code, report = self.report(*args)
                self.assertEqual((code, report["revisions"]), (1, [last, first]))

    def test_ref_rejects_a_deleted_feed_even_if_it_was_restored(self):
        self.commit(calendar(LUNCH))
        self.commit(calendar(LUNCH, TALK))
        self.feed.unlink()
        self.git("commit", "-q", "-a", "-m", "remove")
        ref = "deleted-feed"
        self.git("branch", ref)
        self.commit(calendar(LUNCH, TALK))

        code, out, err = self.run_cli("--ref", ref, "--revisions", "2")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("does not exist at the requested commit", err)
        self.assertNotIn(self.feed.name, err)
        self.assertNotIn(ref, err)

    def test_uncommitted_restoration_is_compared_even_if_it_matches_older_history(self):
        self.commit(calendar(LUNCH))
        published = self.commit(calendar(LUNCH, TALK))
        self.feed.unlink()
        self.git("commit", "-q", "-a", "-m", "remove")
        self.feed.write_bytes(calendar(LUNCH, TALK))

        for staged in (False, True):
            with self.subTest(staged=staged):
                if staged:
                    self.git("add", "--", str(self.feed))
                code, report = self.report("--revisions", "2")
                self.assertEqual((code, report["revisions"]), (0, ["worktree", published]))
                self.assertEqual(report["comparisons"][0]["compared"], 2)

    def test_merges_follow_the_published_branch(self):
        first = self.commit(calendar(LUNCH))
        self.git("checkout", "-q", "-b", "topic")
        self.commit(calendar(MOVED))
        self.commit(calendar(LUNCH, TALK))
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        merge = self.git("rev-parse", "HEAD")
        code, report = self.report()
        self.assertEqual((code, report["revisions"]), (0, [merge, first]))

    def test_ref_reads_another_branch_without_a_checkout(self):
        self.commit(calendar(LUNCH))
        self.git("checkout", "-q", "-b", "pages")
        self.commit(calendar(MOVED))
        self.git("checkout", "-q", "main")
        self.feed.write_bytes(b"not a calendar")
        self.assertEqual(self.report("--ref", "pages")[0], 1)
        for ref in ("missing", "--output=x"):
            code, _, err = self.run_cli(f"--ref={ref}")
            self.assertEqual(code, 2)
            self.assertNotIn(ref, err)

    def test_ref_works_when_the_folder_is_not_checked_out(self):
        (self.root / "README").write_text("main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs")
        self.git("checkout", "-q", "-b", "pages")
        self.commit(calendar(LUNCH))
        self.commit(calendar(LUNCH, TALK))
        self.git("checkout", "-q", "main")
        self.assertFalse(self.feed.parent.exists())
        with contextlib.chdir(self.root):
            relative = self.feed.relative_to(self.root)
            self.assertEqual(self.report("--ref", "pages", feed=relative)[0], 0)
            self.assertEqual(self.report("--ref", "pages", feed=self.feed)[0], 0)

    def test_ref_reads_a_bare_repository(self):
        self.feed = self.root / "refs" / "feed.ics"
        first = self.commit(calendar(LUNCH))
        second = self.commit(calendar(MOVED))
        bare = self.root.parent / "bare"
        self.git("clone", "-q", "--bare", str(self.root), str(bare))
        with contextlib.chdir(bare):
            code, report = self.report("--ref=main", feed=Path("refs/feed.ics"))
        self.assertEqual((code, report["revisions"]), (1, [second, first]))

    def test_file_name_is_not_a_pattern(self):
        self.feed = self.feed.with_name("[ab].ics")
        self.commit(calendar(LUNCH))
        self.feed.with_name("a.ics").write_bytes(calendar(MOVED))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "other")
        self.assertEqual(len(self.report()[1]["revisions"]), 1)

    def test_text_output_has_no_calendar_data(self):
        first = self.commit(calendar(LUNCH, TALK))
        self.commit(b"junk")
        self.commit(calendar(TALK, MOVED))
        code, out, err = self.run_cli()
        self.assertEqual((code, err), (1, ""))
        self.assertIn("history | versions 2 | findings 1", out)
        self.assertIn("matched 2 | rekeyed 1", out)
        self.assertIn(first[:12], out)
        self.assertIn("skipped versions 1", out)
        for private in ("Private", "random-7f", "lunch", "feed.ics", "2026"):
            self.assertNotIn(private, out.replace(first[:12], ""))

    def test_missing_file_and_missing_repository(self):
        self.commit(calendar(LUNCH))
        missing = self.feed.with_name("secret.ics")
        code, _, err = self.run_cli(feed=missing)
        self.assertEqual(code, 2)
        self.assertNotIn("secret", err)
        with tempfile.TemporaryDirectory() as folder:
            ceiling = Path(folder).resolve()
            outside = ceiling / "outside" / "calendar.ics"
            outside.parent.mkdir()
            outside.write_bytes(calendar(LUNCH))
            with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(ceiling)}):
                code, _, err = self.run_cli(feed=outside)
        self.assertEqual(code, 2)
        self.assertIn("Git repository", err)

    def test_options_belong_to_history(self):
        self.commit(calendar(LUNCH))
        for option in (
            ["--revisions", "3"],
            ["--ref", "main"],
            ["--allow-first"],
            ["--changes"],
            ["--accept", "private.txt"],
        ):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["unique", *option, str(self.feed)]), 2)
            self.assertIn("only available with history", err.getvalue())
        self.assertEqual(self.run_cli("--revisions", "1")[0], 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["history", str(self.feed), str(self.feed)]), 2)

    def release(self, *events):
        # The author date is deliberately too late and differs from the committer date.
        with mock.patch.dict(
            os.environ,
            {
                "GIT_AUTHOR_DATE": "2030-01-01T00:00:00+00:00",
                "GIT_COMMITTER_DATE": "2026-09-01T12:00:00+00:00",
            },
        ):
            return self.commit(file_bytes(*events))

    def test_no_opt_in_preserves_05_text_and_json(self):
        before = self.release(event("private-uid"))
        self.feed.write_bytes(file_bytes(event("replacement")))
        self.assertEqual(
            self.run_cli(),
            (
                1,
                (
                    "history | versions 2 | findings 1\n"
                    "worktree      events 1 | duplicates 0 | matched 1 | rekeyed 1 | ambiguous 0\n"
                    f"{before[:12]}  events 1 | duplicates 0\n"
                    "each version is compared with the one below it\n"
                ),
                "",
            ),
        )
        self.assertEqual(
            self.report()[1],
            {
                "format_version": 1,
                "mode": "history",
                "revisions": ["worktree", before],
                "events": [1, 1],
                "skipped_versions": 0,
                "issues": [{"kind": "rekeyed", "refs": [[2, 1], [1, 1]]}],
                "comparisons": [
                    {
                        "inputs": [2, 1],
                        "compared": 1,
                        "rekeyed": 1,
                        "ambiguous_groups": 0,
                        "excluded_events": 0,
                        "uid_counts": {
                            "before": 1,
                            "after": 1,
                            "added": 1,
                            "removed": 1,
                            "retained": 0,
                        },
                    }
                ],
            },
        )

    def test_missing_all_uses_committer_and_injected_worktree_time(self):
        future, past = event("gone"), event("keep", start=";VALUE=DATE:20260831")
        self.release(future, past)
        self.feed.write_bytes(file_bytes(past))
        for day, expected in ((1, ["missing"]), (20, [])):
            report = audit_history(
                self.feed, changes=True, now=datetime(2026, 10, day, tzinfo=UTC)
            )
            self.assertEqual([i["kind"] for i in report["issues"]], expected)
        self.release(past)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(
            [(i["kind"], i["refs"]) for i in report["issues"]], [("missing", [[2, 1]])]
        )
        self.feed.write_bytes(file_bytes())
        self.assertEqual(self.run_cli("--changes")[0], 2)

    def test_missing_ignores_past_cancelled_and_paired_rekeys(self):
        self.release(
            event("replace"),
            event("past", start=":20260901T115959Z"),
            event("cancelled", extra="STATUS:CANCELLED\n"),
        )
        self.release(event("replacement"))
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual([i["kind"] for i in report["issues"]], ["rekeyed"])
        self.assertEqual(report["comparisons"][0]["changes"]["missing"], 0)

    def test_rekeyed_uid_reuse_is_informational(self):
        digest = "50dd4d299cb56bd4da3acf23c447b20012a9a7ae1463e2a4c71a38302e0819e7"
        original = {
            "kind": "rekeyed", "inputs": [2, 1], "count": 1, "refs": [[2, 1], [1, 1]],
            "fingerprint": digest, "accepted": False,
        }
        accept = self.root / "accept.txt"
        accept.write_text(digest[:20] + "\n")
        previous = event(
            "new", "Past", start=";VALUE=DATE:20260831",
            extra="RECURRENCE-ID;VALUE=DATE:20260831\n",
        ).replace("SUMMARY:Past\n", "")
        retained = event(
            "old", "Cancelled", start=";VALUE=DATE:20260831", extra="STATUS:CANCELLED\n",
        )
        for case, before, after, hint in (
            ("old UID kept", (), (retained,), {"uid_reuse": 1}),
            ("new UID used before", (previous,), (), {"uid_reuse": 1}),
            ("both", (previous,), (retained,), {"uid_reuse": 1}),
            ("neither", (), (), {}),
        ):
            with self.subTest(case=case):
                self.release(event("old", "Meeting"), *before)
                self.release(event("new", "Meeting"), *after)
                flags = ("--changes", "--revisions=2")
                code, report = self.report(*flags)
                self.assertEqual(code, 1)
                self.assertEqual(report["issues"], [original | hint])
                self.assertEqual(report["comparisons"][0]["changes"]["missing"], 0)
                code, out, err = self.run_cli(*flags)
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(" | UID reuse 1" in out, bool(hint))

        self.release(event("old", "Meeting"), previous)
        self.release(event("new", "Meeting"), retained)
        for flags in ((), ("--changes",)):
            code, report = self.report("--revisions=2", "--accept", str(accept), *flags)
            self.assertEqual(code, 0)
            self.assertEqual(report["unmatched_accept_entries"], 0)
            self.assertEqual(report["issues"], [original | {"uid_reuse": 1, "accepted": True}])
        code, report = self.report("--revisions=2")
        self.assertEqual(code, 1)
        self.assertEqual(report["issues"], [{"kind": "rekeyed", "refs": [[2, 1], [1, 1]]}])

    def test_rekeyed_uid_reuse_counts_each_pair_in_a_cycle_once(self):
        self.release(event("a", "First"), event("b", "Second"), event("c", "Third"))
        self.release(event("b", "First"), event("a", "Second"), event("d", "Third"))
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        (issue,) = report["issues"]
        self.assertEqual((issue["kind"], issue["count"], issue.get("uid_reuse")), ("rekeyed", 3, 2))
        self.assertEqual(issue["refs"], [[2, 1], [1, 1], [2, 2], [1, 2], [2, 3], [1, 3]])

    def test_missing_possible_replacement_is_informational(self):
        self.release(event("old", "Meeting"))
        self.release(event("new", "Unrelated", extra="LOCATION:Room\n"))
        code, without_hint = self.report("--changes", "--revisions=2")
        self.assertEqual(code, 1)
        (original,) = without_hint["issues"]
        self.assertEqual(
            (original["kind"], original["count"], original["refs"]), ("missing", 1, [[2, 1]])
        )
        self.assertEqual(
            original["fingerprint"],
            "47dcbad66e2932799c8201746f81742be84a6b0f902315d28cef96cb1dace8c2",
        )
        self.assertNotIn("possible_replacements", original)
        accept = self.root / "accept.txt"
        accept.write_text(original["fingerprint"] + "\n")

        self.release(event("old", "Meeting"))
        self.release(event("new", "Meeting", extra="LOCATION:Room\n"))
        code, with_hint = self.report("--changes", "--revisions=2")
        self.assertEqual(code, 1)
        self.assertEqual(with_hint["issues"], [original | {"possible_replacements": 1}])
        self.assertEqual(with_hint["comparisons"], without_hint["comparisons"])
        code, out, err = self.run_cli("--changes", "--revisions=2")
        self.assertEqual((code, err), (1, ""))
        self.assertIn(" | possible replacements 1", out)
        code, accepted = self.report("--changes", "--revisions=2", "--accept", str(accept))
        self.assertEqual(code, 0)
        self.assertEqual(accepted["unmatched_accept_entries"], 0)
        self.assertEqual(accepted["issues"], [with_hint["issues"][0] | {"accepted": True}])

    def test_missing_possible_replacement_excludes_cancelled_counterpart(self):
        old = event("old", "Meeting")
        cancelled = event("cancelled", "Meeting", extra="STATUS:CANCELLED\n")
        active = event("active", "Meeting", extra="STATUS:CONFIRMED\n")
        for after in ((cancelled,), (cancelled, active)):
            with self.subTest(counterparts=len(after)):
                self.release(old)
                self.release(*after)
                code, report = self.report("--changes", "--revisions=2")
                self.assertEqual(code, 1)
                (issue,) = report["issues"]
                self.assertEqual(
                    (issue["kind"], issue["count"], issue["refs"]), ("missing", 1, [[2, 1]])
                )
                self.assertEqual(
                    issue["fingerprint"],
                    "47dcbad66e2932799c8201746f81742be84a6b0f902315d28cef96cb1dace8c2",
                )
                self.assertNotIn("possible_replacements", issue)

    def test_missing_replacement_requires_unique_keys_and_new_uid(self):
        old = event("old", "Meeting")
        new = event("new", "Meeting", extra="STATUS:CONFIRMED\n")
        for case, before, after in (
            ("ambiguous older", (old, event("old-2", "Meeting")), (new,)),
            (
                "ambiguous newer",
                (old,),
                (new, event("new-2", "Meeting", extra="STATUS:TENTATIVE\n")),
            ),
            ("existing UID", (old, event("new", "Past", start=";VALUE=DATE:20260831")), (new,)),
        ):
            with self.subTest(case=case):
                self.release(*before)
                self.release(*after)
                code, report = self.report("--changes", "--revisions=2")
                self.assertEqual(code, 1)
                (issue,) = report["issues"]
                self.assertEqual(issue["kind"], "missing")
                self.assertNotIn("possible_replacements", issue)

    def test_missing_possible_replacements_for_series_and_exception(self):
        def series(uid, location):
            return (
                event(uid, "Class", extra=f"RRULE:FREQ=WEEKLY\nLOCATION:{location}\n"),
                event(
                    uid, "Class", start=";VALUE=DATE:20261027",
                    extra=f"RECURRENCE-ID;VALUE=DATE:20261026\nLOCATION:{location}\n",
                ),
            )

        self.release(*series("old", "One"), event("removed", "Other"))
        self.release(*series("new", "Two"))
        code, report = self.report("--changes", "--revisions=2")
        self.assertEqual(code, 1)
        (issue,) = report["issues"]
        self.assertEqual(
            (issue["kind"], issue["count"], issue["possible_replacements"]), ("missing", 3, 2)
        )
        self.assertEqual(issue["refs"], [[2, 1], [2, 2], [2, 3]])

    def test_missing_recurring_masters_and_exception(self):
        past = ";VALUE=DATE:20260831"
        keep = event("keep", start=past)
        self.release(
            keep,
            event("series", start=past, extra="RRULE:FREQ=DAILY\n"),
            event("series", extra="RECURRENCE-ID;VALUE=DATE:20261019\n"),
            event(
                "bounded",
                start=":20260831T120000Z",
                extra="RRULE:FREQ=DAILY;UNTIL=20260901T120000Z\n",
            ),
            event("ended", start=past, extra="RRULE:FREQ=DAILY;UNTIL=20260831\n"),
            event("count", extra="RRULE:FREQ=DAILY;COUNT=100\n"),
            event("rdate", extra="RDATE;VALUE=DATE:20261020\n"),
        )
        self.release(keep)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(report["issues"][0]["refs"], [[2, 2], [2, 3], [2, 4]])
        counts = report["comparisons"][0]["changes"]
        self.assertEqual((counts["upcoming"], counts["recurrences_not_judged"]), (3, 2))
        # Retaining the master does not retain its exception.
        self.release(
            event("series", start=past, extra="RRULE:FREQ=DAILY\n"),
            event("series", extra="RECURRENCE-ID;VALUE=DATE:20261019\n"),
        )
        self.release(event("series", start=past, extra="RRULE:FREQ=DAILY\n"))
        self.assertEqual(
            self.report("--changes", "--revisions=2")[1]["comparisons"][0]["changes"][
                "missing"
            ],
            1,
        )

    def test_history_text_limits_recurrence_counter_to_upcoming_status(self):
        recurrence = {"start": ";VALUE=DATE:20260831", "extra": "RRULE:FREQ=WEEKLY\n"}
        keep = event("keep", "A", **recurrence)
        self.release(keep, event("gone", "B", **recurrence))
        self.release(keep)
        code, report = self.report("--changes", "--revisions=2")
        self.assertEqual((code, report["issues"]), (0, []))
        counts = report["comparisons"][0]["changes"]
        self.assertEqual((counts["upcoming"], counts["missing"], counts["shift_eligible"]), (2, 1, 0))
        self.assertEqual(counts["recurrences_not_judged"], 0)
        code, out, err = self.run_cli("--changes", "--revisions=2")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("older recurrences with unknown upcoming status 0", out)

    def test_missing_unbounded_series_with_unresolved_tzid(self):
        past = event("keep", start=";VALUE=DATE:20260831")
        series = event(
            "series",
            start=";TZID=Audit/Unresolved:20260831T120000",
            extra="RRULE:FREQ=WEEKLY\n",
        )
        self.release(past, series)
        self.release(past)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(
            [(i["kind"], i["refs"]) for i in report["issues"]],
            [("undefined_timezone", [[2, 2]]), ("missing", [[2, 2]])],
        )
        counts = report["comparisons"][0]["changes"]
        self.assertEqual((counts["upcoming"], counts["recurrences_not_judged"]), (1, 0))
        self.assertEqual(report["unresolved_start_timezones"], [0, 1])

    def test_counts_unresolved_tzids_in_both_versions_without_guessing(self):
        unknown = ";TZID=Audit/Unresolved:20261019T100000"
        utc = ":20261019T100000Z"
        keep = event("keep", "Kept", start=utc)
        self.release(
            keep,
            event("removed", start=unknown),
            event("retained", start=utc),
            event("count", start=unknown, extra="RRULE:FREQ=WEEKLY;COUNT=2\n"),
            event("exception", start=unknown, extra="RECURRENCE-ID:20261019T100000Z\n"),
        )
        self.release(keep, event("retained", start=unknown), event("added", start=unknown))
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(
            [(i["kind"], i["refs"]) for i in report["issues"]],
            [
                ("undefined_timezone", [[1, 2], [1, 3]]),
                ("undefined_timezone", [[2, 2], [2, 4], [2, 5]]),
            ],
        )
        counts = report["comparisons"][0]["changes"]
        self.assertEqual((counts["upcoming"], counts["recurrences_not_judged"]), (2, 1))
        self.assertEqual((counts["shift_eligible"], counts["value_type_changes"]), (1, 0))
        self.assertEqual(report.get("unresolved_start_timezones"), [2, 3])
        code, out, err = self.run_cli("--changes")
        self.assertEqual((code, err), (1, ""))
        for count in (2, 3):
            self.assertIn(f"unresolved start time zones {count}", out)
        self.assertNotIn("Audit/Unresolved", out)

    def test_utc_until_is_comparable_with_unresolved_start_tzid(self):
        keep = event("keep", start=";VALUE=DATE:20260831")
        self.release(
            keep,
            *(
                event(
                    f"series-{n}",
                    start=";TZID=Audit/Unresolved:20260801T120000",
                    extra=f"RRULE:FREQ=WEEKLY;UNTIL={limit}\n",
                )
                for n, limit in enumerate(("20260901T120000Z", "20260901T115959Z"))
            ),
        )
        self.release(keep)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(
            [(i["kind"], i["refs"]) for i in report["issues"]],
            [("undefined_timezone", [[2, 2], [2, 3]]), ("missing", [[2, 2]])],
        )
        self.assertEqual(report["comparisons"][0]["changes"]["recurrences_not_judged"], 0)

    def test_undefined_timezone_groups_properties_by_event_and_accepts_fingerprint(self):
        keep = event("kept")
        self.release(keep)
        local = "20271215T130000"
        unknown = ';TZID="UTC+01:15"'
        self.release(
            keep,
            event(
                "start",
                start=f'{unknown};X-NOTE="other:parameter":{local}',
                extra=f"DTEND{unknown}:{local}\n",
            ),
            event("end", extra=f'DTEND;TZID="Audit/Un\n defined":{local}\n'),
            event(
                "exclusion",
                extra=f"EXDATE;TZID=Europe/Berlin:{local}\nEXDATE{unknown}:{local}\n",
            ),
            event("exception", extra=f"RECURRENCE-ID{unknown}:{local}\n"),
            event("addition", extra=f"RDATE{unknown}:{local},{local}\n"),
        )
        self.assertEqual(self.run_cli()[0], 0)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(report["iana_timezones_without_definition"], [1, 0])
        self.assertEqual(report["unresolved_start_timezones"], [1, 0])
        (finding,) = report["issues"]
        digest = finding["fingerprint"]
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(
            finding,
            {
                "kind": "undefined_timezone",
                "inputs": [1],
                "count": 5,
                "refs": [[1, n] for n in range(2, 7)],
                "fingerprint": digest,
                "accepted": False,
            },
        )
        for flags in ((), ("--json",)):
            code, out, err = self.run_cli("--changes", *flags)
            self.assertEqual((code, err), (1, ""))
            for private in (
                "UTC+01:15",
                "Audit/Undefined",
                "Europe/Berlin",
                "Private meeting",
                local,
            ):
                self.assertNotIn(private, out)
        accept = self.root / "accept.txt"
        accept.write_text(f"{digest[:20]} # reviewed\n", encoding="utf-8")
        self.assertEqual(self.report("--accept", str(accept))[1]["unmatched_accept_entries"], 1)
        code, accepted = self.report("--changes", "--accept", str(accept))
        self.assertEqual(code, 0)
        self.assertEqual(accepted["issues"], [{**finding, "accepted": True}])

    def test_custom_definition_is_local_to_each_version_and_iana_is_informational(self):
        definition = (
            "BEGIN:VTIMEZONE\nTZID:Audit/Local\nBEGIN:STANDARD\nDTSTART:19700101T000000\n"
            "TZOFFSETFROM:+0200\nTZOFFSETTO:+0200\nEND:STANDARD\nEND:VTIMEZONE\n"
        )
        timed = event("local", start=";TZID=Audit/Local:20991210T100000")
        iana = event("iana", start=";TZID=Europe/Berlin:20991210T100000")
        alias = event("alias", start=";TZID=US/Eastern:20991210T100000")
        self.commit(file_bytes(definition, timed, iana, alias))
        self.commit(file_bytes(definition, timed, iana, alias, event("other")))
        code, report = self.report("--changes")
        self.assertEqual((code, report["issues"]), (0, []))
        self.assertEqual(report["iana_timezones_without_definition"], [2, 2])
        self.assertEqual(report["unresolved_start_timezones"], [0, 0])
        self.commit(file_bytes(timed, iana, alias, event("other")))
        code, report = self.report("--changes", "--revisions=2")
        self.assertEqual(code, 1)
        self.assertEqual(report["unresolved_start_timezones"], [1, 0])
        self.assertEqual([i["refs"] for i in report["issues"]], [[[1, 1]]])

    def test_missing_threshold_boundaries(self):
        minimum = MISSING_MIN
        # With exactly minimum removals, this is the largest denominator that flags.
        limit = minimum * 100 // MISSING_PERCENT
        for total, removed, expected in (
            (minimum + 1, minimum - 1, 0),
            (limit, minimum, 1),
            (limit + 1, minimum, 0),
        ):
            with self.subTest(total=total, removed=removed):
                events = [event(f"uid-{i}", f"Title {i}") for i in range(total)]
                self.release(*events)
                self.release(*events[removed:])
                code, report = self.report("--changes", "--revisions=2")
                self.assertEqual(code, expected)
                self.assertEqual(report["comparisons"][0]["changes"]["missing"], removed)

    def test_shift_threshold_and_floating_and_date_values(self):
        minimum = SHIFTED_MIN
        limit = minimum * 100 // SHIFTED_PERCENT
        for start, moved, unit, amount in (
            (":20261019T120000", ":20261019T113000", "seconds", -1800),
            (";VALUE=DATE:20261019", ";VALUE=DATE:20261020", "days", 1),
        ):
            for total, changed, expected in (
                (minimum, minimum - 1, 0),
                (limit, minimum, 1),
                (limit + 1, minimum, 0),
            ):
                with self.subTest(unit=unit, total=total, changed=changed):
                    original = [
                        event(f"uid-{i}", f"Title {i}", start=start) for i in range(total)
                    ]
                    self.release(*original)
                    self.release(
                        *(
                            item.replace(f"DTSTART{start}", f"DTSTART{moved}")
                            if i < changed
                            else item
                            for i, item in enumerate(original)
                        )
                    )
                    code, report = self.report("--changes", "--revisions=2")
                    self.assertEqual(code, expected)
                    if expected:
                        self.assertEqual(
                            report["issues"][0]["offsets"],
                            [
                                {"unit": unit, "offset": amount, "count": changed},
                            ],
                        )

    def test_offset_only_in_dst_season_in_both_directions(self):
        zoned, exported = [], []
        for i in range(SHIFTED_MIN):
            for month, key in (("01", "winter"), ("07", "summer")):
                uid = f"{key}{i}"
                zoned.append(event(uid, uid, start=f";TZID=Europe/Berlin:2027{month}19T120000"))
                exported.append(event(uid, uid, start=f":2027{month}19T110000Z"))
        self.release(*zoned)
        self.release(*exported)
        self.release(*zoned)
        code, report = self.report("--changes", "--revisions=3")
        self.assertEqual(code, 1)
        self.assertEqual(
            [i["offsets"] for i in report["issues"]],
            [
                [{"unit": "seconds", "offset": -3600, "count": SHIFTED_MIN}],
                [{"unit": "seconds", "offset": 3600, "count": SHIFTED_MIN}],
            ],
        )

    def test_offsets_crossing_spring_and_fall_transitions_share_one_group(self):
        starts, moved = [], []
        for n in range(SHIFTED_MIN):
            for season, day, before, after in (
                ("spring", "20270314", "013000", "033000"),
                ("fall", "20271107", "003000", "023000"),
            ):
                uid = f"{season}-{n}"
                prefix = f";TZID=America/New_York:{day}T"
                starts.append(event(uid, uid, start=prefix + before))
                moved.append(event(uid, uid, start=prefix + after))
        self.release(*starts)
        self.release(*moved)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        (group,) = report["issues"]
        self.assertEqual(group["kind"], "shifted")
        self.assertEqual(
            group["offsets"],
            [
                {"unit": "seconds", "offset": 3600, "count": SHIFTED_MIN},
                {"unit": "seconds", "offset": 10800, "count": SHIFTED_MIN},
            ],
        )

    def test_same_instant_and_type_changes_and_ineligible_pairs(self):
        old, new = [], []
        for i in range(SHIFTED_MIN):
            for key, start, moved, extra in (
                ("equivalent", ":20261019T100000Z", ";TZID=Europe/Berlin:20261019T120000", ""),
                ("type", ";VALUE=DATE:20261019", ":20261019T120000Z", ""),
                ("floating", ":20261019T120000Z", ":20261019T120000", ""),
                ("recurring", ":20261019T100000Z", ":20261019T120000Z", "RRULE:FREQ=DAILY\n"),
                (
                    "exception",
                    ":20261019T100000Z",
                    ":20261019T120000Z",
                    "RECURRENCE-ID:20261019T100000Z\n",
                ),
                ("cancelled", ":20261019T100000Z", ":20261019T120000Z", "STATUS:CANCELLED\n"),
                ("past", ":20260801T100000Z", ":20260801T120000Z", ""),
            ):
                uid = f"{key}{i}"
                old.append(event(uid, uid, start=start, extra=extra))
                new.append(event(uid, uid, start=moved, extra=extra))
        self.release(*old)
        self.release(*new)
        code, report = self.report("--changes")
        self.assertEqual((code, report["issues"]), (0, []))
        counts = report["comparisons"][0]["changes"]
        self.assertEqual(counts["shift_eligible"], SHIFTED_MIN)
        self.assertEqual(counts["value_type_changes"], 2 * SHIFTED_MIN)

    def test_changed_vtimezone_is_used_even_for_known_tzid(self):
        for tzid in ("Audit/Custom", "Europe/Berlin"):
            with self.subTest(tzid=tzid):
                for offset in ("+0400", "+0300"):
                    zone = (
                        f"BEGIN:VTIMEZONE\nTZID:{tzid}\nBEGIN:STANDARD\nDTSTART:19700101T000000\n"
                        f"TZOFFSETFROM:{offset}\nTZOFFSETTO:{offset}\nEND:STANDARD\nEND:VTIMEZONE\n"
                    )
                    self.release(
                        *(
                            event(
                                f"id-{i}", f"Title {i}", start=f";TZID={tzid}:20261019T120000"
                            )
                            for i in range(SHIFTED_MIN)
                        ),
                        zone,
                    )
                code, report = self.report("--changes", "--revisions=2")
                self.assertEqual(code, 1)
                self.assertEqual(
                    report["issues"][0]["offsets"],
                    [
                        {"unit": "seconds", "offset": 3600, "count": SHIFTED_MIN},
                    ],
                )

    def test_vtimezone_gap_uses_pre_transition_offset_and_fold_uses_first_occurrence(self):
        zone = (
            "BEGIN:VTIMEZONE\nTZID:Europe/Berlin\n"
            "BEGIN:DAYLIGHT\nDTSTART:19700329T020000\nTZOFFSETFROM:+0100\nTZOFFSETTO:+0200\n"
            "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\nEND:DAYLIGHT\n"
            "BEGIN:STANDARD\nDTSTART:19701025T030000\nTZOFFSETFROM:+0200\nTZOFFSETTO:+0100\n"
            "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\nEND:STANDARD\nEND:VTIMEZONE\n"
        )
        for day, correct, wrong, offset in (
            ("20300331", "013000", "003000", -3600),
            ("20301027", "003000", "013000", 3600),
        ):
            local = f";TZID=Europe/Berlin:{day}T023000"
            for time, expected in ((correct, 0), (wrong, 1)):
                with self.subTest(day=day, time=time):
                    self.release(
                        *(event(f"event-{n}", start=local) for n in range(SHIFTED_MIN)), zone
                    )
                    utc = f":{day}T{time}Z"
                    self.release(*(event(f"event-{n}", start=utc) for n in range(SHIFTED_MIN)))
                    code, report = self.report("--changes", "--revisions=2")
                    self.assertEqual(code, expected)
                    if expected:
                        (finding,) = report["issues"]
                        self.assertEqual(finding["kind"], "shifted")
                        self.assertEqual(
                            finding["offsets"],
                            [{"unit": "seconds", "offset": offset, "count": SHIFTED_MIN}],
                        )
                    else:
                        self.assertEqual(report["issues"], [])

    def test_geo_only_is_a_finding_and_other_parser_errors_remain_errors(self):
        keep = event("clean-private", extra="GEO:-90;180\n")
        invalid = ("private;0", "91;0", "0;-181", "nan;0", "0;inf")
        bad = [
            event(f"private-{i}", f"Title {i}", extra=f"GEO:{value}\n")
            for i, value in enumerate(invalid)
        ]
        self.release(keep, *bad)
        self.release(keep, *bad[::-1])
        self.assertEqual(self.run_cli()[0], 2)
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        self.assertEqual(report["skipped_versions"], 0)
        self.assertEqual([(i["kind"], i["count"]) for i in report["issues"]], [("geo", 5)] * 2)
        self.assertEqual(report["comparisons"][0]["compared"], 6)
        a, b = report["issues"]
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        accept = self.root / "geo-accept.txt"
        accept.write_text(a["fingerprint"][:20])
        self.assertEqual(self.report("--changes", "--accept", str(accept))[0], 0)
        for value in ("clean-private", "Title", "91;0", "20261019", "feed.ics"):
            self.assertNotIn(value, self.run_cli("--changes")[1])
        self.feed.write_bytes(
            file_bytes(keep, event("mixed", start=":invalid", extra="GEO:bad\n"))
        )
        code, out, err = self.run_cli("--changes")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("parser error", err)
        self.assertNotIn("invalid", err)

    def test_accept_rekeyed_and_duplicate_with_no_changes(self):
        original, renamed = event("private-old"), event("private-new")
        self.release(original)
        self.release(renamed, event("private-new", "Second title"))
        accept = self.root / "private allow.txt"
        accept.write_text("# empty\n")
        code, report = self.report("--accept", str(accept))
        self.assertEqual(code, 1)
        duplicate, rekeyed = report["issues"]
        self.assertEqual([duplicate["kind"], rekeyed["kind"]], ["duplicate", "rekeyed"])
        accept.write_text(
            f"{duplicate['fingerprint']} # full\n{rekeyed['fingerprint'][:20]}\n{'0' * 20}\n"
        )
        code, report = self.report("--accept", str(accept))
        self.assertEqual((code, report["unmatched_accept_entries"]), (0, 1))
        self.assertTrue(all(i["accepted"] for i in report["issues"]))
        code, out, err = self.run_cli("--accept", str(accept))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("findings 0", out)
        self.assertIn(f"{rekeyed['fingerprint'][:20]} | accepted", out)
        self.assertIn("unmatched accept entries 1", out)
        self.assertNotIn(rekeyed["fingerprint"], out)

    def test_history_never_emits_guessed_tzid_warning(self):
        tzid = "/private/clinic/Europe/Berlin"
        start = f";TZID={tzid}:20261019T120000"
        self.release(event("old", start=start))
        self.release(event("new", start=start))
        accept = self.root / "accept.txt"
        accept.write_text("")
        # Each CLI invocation needs a fresh parser time zone cache.
        script = Path(__file__).resolve().parents[1] / "ical_uid_audit.py"
        for args in ((), ("--changes",), ("--accept", str(accept)), ("--json",)):
            with self.subTest(args=args):
                result = subprocess.run(
                    [sys.executable, "-Walways", str(script), "history", *args, str(self.feed)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stderr), (1, ""))
                self.assertNotIn(tzid, result.stdout)
                self.assertNotIn("GloballyUniqueTZIDGuessed", result.stdout)

    def test_accept_rekeyed_covers_pairing_and_direction(self):
        before = [event("A", "One"), event("B", "Two")]
        after = [event("C", "One"), event("D", "Two")]
        self.release(*before)
        self.feed.write_bytes(file_bytes(*after))
        accept = self.root / "accept.txt"
        accept.write_text("")
        args = ("--accept", str(accept), "--revisions=2")
        code, found = self.report(*args)
        self.assertEqual(code, 1)
        (original,) = found["issues"]
        accept.write_text(original["fingerprint"])
        self.feed.write_bytes(file_bytes(*after[::-1]))
        self.assertEqual(self.report(*args)[0], 0)
        for old, new in ((before, [event("D", "One"), event("C", "Two")]), (after, before)):
            with self.subTest(new=new):
                if old is after:
                    self.release(*old)
                self.feed.write_bytes(file_bytes(*new))
                code, found = self.report(*args)
                (finding,) = found["issues"]
                self.assertEqual(
                    (code, finding["accepted"], found["unmatched_accept_entries"]),
                    (1, False, 1),
                )
                self.assertNotEqual(finding["fingerprint"], original["fingerprint"])

    def test_accept_shifted_covers_each_identity_and_its_signed_offset(self):
        def snapshot(first, second):
            return [
                event(f"{group}-{n}", start=f":20271019T{hour}0000Z")
                for group, hour in enumerate((first, second))
                for n in range(SHIFTED_MIN)
            ]

        before = snapshot("12", "12")
        self.release(*before)
        self.release(*snapshot("13", "14"))
        code, found = self.report("--changes", "--revisions=2")
        self.assertEqual(code, 1)
        (original,) = found["issues"]
        accept = self.root / "accept.txt"
        accept.write_text(original["fingerprint"])
        args = ("--changes", "--accept", str(accept), "--revisions=2")
        self.release(*before)
        self.release(*snapshot("13", "14")[::-1])
        self.assertEqual(self.report(*args)[0], 0)
        for hours in (("13", "15"), ("14", "13"), ("11", "14")):
            with self.subTest(hours=hours):
                self.release(*before)
                self.release(*snapshot(*hours))
                code, found = self.report(*args)
                (finding,) = found["issues"]
                self.assertEqual(
                    (code, finding["accepted"], found["unmatched_accept_entries"]),
                    (1, False, 1),
                )
                self.assertNotEqual(finding["fingerprint"], original["fingerprint"])

    def test_fingerprint_stable_under_order_stamps_and_commit_and_addition_changes_it(self):
        past = event("past", start=";VALUE=DATE:20260801")
        one = event("series", extra="RECURRENCE-ID;VALUE=DATE:20261019\n")
        two = event("series", extra="RECURRENCE-ID;VALUE=DATE:20261020\n")
        digests = []
        for feed, events in (
            (self.feed, [past, one]),
            (
                self.feed.with_name("other.ics"),
                [one.replace("DTSTAMP:20260801", "DTSTAMP:20260802"), past],
            ),
            (self.feed, [past, one, two]),
        ):
            self.feed = feed
            self.release(*events)
            self.release(past.replace("DTSTAMP:20260801", "DTSTAMP:20260802"))
            code, report = self.report("--changes", "--revisions=2")
            self.assertEqual(code, 1)
            digest = report["issues"][0]["fingerprint"]
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            digests.append(digest)
        self.assertEqual(digests[0], digests[1])
        self.assertNotEqual(digests[0], digests[2])

    def test_accept_missing_without_signature_matches_and_errors(self):
        self.release(event("old"))
        self.release(event("unrelated", "Unrelated", start=";VALUE=DATE:20270719"))
        code, report = self.report("--changes")
        self.assertEqual(code, 1)
        accept = self.root / "private allow.txt"
        accept.write_text(report["issues"][0]["fingerprint"])
        self.assertEqual(self.report("--changes", "--accept", str(accept))[0], 0)
        for invalid in (None, b"\xff", b"# comment\nprivate malformed line", b"deadbeef\n"):
            if invalid is None:
                accept.unlink()
            else:
                accept.write_bytes(invalid)
            code, out, err = self.run_cli("--changes", "--accept", str(accept))
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn("private", err)

    def test_ambiguous_accept_prefix_is_an_error(self):
        self.release(event("a"))
        self.release(event("new"), event("new", "Other title"))
        prefix = "a" * 20
        accept = self.root / "private allow.txt"
        accept.write_text(prefix + "\n")
        with mock.patch(
            "ical_uid_audit._fingerprint", side_effect=[prefix + "b" * 44, prefix + "c" * 44]
        ):
            code, out, err = self.run_cli("--accept", str(accept))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ambiguous fingerprint prefix", err)
        self.assertNotIn(prefix, err)

    def test_accept_prefixes_do_not_scan_every_distinct_fingerprint(self):
        scans = 0

        class CountedFingerprint(str):
            def startswith(self, prefix):
                nonlocal scans
                scans += 1
                return super().startswith(prefix)

        n = 100
        findings = [{"kind": "duplicate", "refs": [[i, 1], [i, 2]]} for i in range(1, n + 1)]
        feeds = [[Event(1, "uid", (), None), Event(2, "uid", (), None)]] * n
        digests = [CountedFingerprint(f"{i:020x}" + "a" * 44) for i in range(n)]
        entries = [f"{i:020x}" for i in range(0, n, 2)] + [
            f"{i:020x}" for i in range(n, n + n // 2)
        ]
        with mock.patch("ical_uid_audit._fingerprint", side_effect=digests):
            groups, unmatched = _group_findings(findings, feeds, entries)
        self.assertEqual([item["accepted"] for item in groups], [i % 2 == 0 for i in range(n)])
        self.assertEqual(unmatched, n // 2)
        self.assertLessEqual(scans, 2 * len(entries))


if __name__ == "__main__":
    unittest.main()
