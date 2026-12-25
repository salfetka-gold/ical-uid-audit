import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ical_uid_audit import main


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
        for option in (["--revisions", "3"], ["--ref", "main"], ["--allow-first"]):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["unique", *option, str(self.feed)]), 2)
            self.assertIn("only available with history", err.getvalue())
        self.assertEqual(self.run_cli("--revisions", "1")[0], 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["history", str(self.feed), str(self.feed)]), 2)


if __name__ == "__main__":
    unittest.main()
