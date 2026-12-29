import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_audit import event, file_bytes
from test_history import LUNCH, MOVED, TALK, calendar

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / "scripts" / "check-history.sh"
SINGLE_VERSION_WARNING = (
    "::warning::feed {} was checked on its own, not compared with an earlier release. "
    "See the step summary."
)


class ActionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        temp = Path(folder.name)
        self.repo = temp / "repo"
        self.repo.mkdir()
        self.feed = "private feed.ics"
        self.summary = temp / "summary.md"
        runner_temp = temp / "runner temp"
        runner_temp.mkdir()
        executable = temp / "audit executable"
        executable.write_text(
            '#!/bin/bash\nexec "$ACTION_TEST_PYTHON" "$GITHUB_ACTION_PATH/ical_uid_audit.py" "$@"\n'
        )
        executable.chmod(0o700)
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.org",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.org",
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_ACTION_PATH": str(PROJECT),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "ICAL_UID_AUDIT_TEST_EXECUTABLE": str(executable),
            "ACTION_TEST_PYTHON": sys.executable,
            "AUDIT_FILES": self.feed,
            "AUDIT_REVISIONS": "2",
            "AUDIT_REF": "",
            "AUDIT_PREVIOUS_FILE": "",
            "AUDIT_FAIL_ON_FINDINGS": "true",
            "AUDIT_CHANGES": "false",
            "AUDIT_ACCEPT": "",
            "AUDIT_PYTHON": "not-used-by-tests",
        }
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            self.env.pop(name, None)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, timeout=15)

    def commit(self, *events, file=None):
        path = file or self.feed
        (self.repo / path).write_bytes(calendar(*events))
        self.git("add", "--", path)
        self.git("commit", "-qm", "update calendar")

    def run_script(self, **inputs):
        result = subprocess.run(
            [os.environ.get("ACTION_TEST_BASH", "bash"), str(SCRIPT)],
            cwd=self.repo,
            env={**self.env, **inputs},
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertNotIn(self.feed, result.stdout + result.stderr)
        if self.summary.exists():
            self.assertNotIn(self.feed, self.summary.read_text())
        return result

    def test_passes_with_a_path_containing_spaces(self):
        self.commit(LUNCH)
        self.commit(LUNCH, TALK)
        result = self.run_script()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("feed 1\nhistory | versions 2 | findings 0", result.stdout)
        self.assertIn(
            "### feed 1\n\n```text\nhistory | versions 2 | findings 0", self.summary.read_text()
        )

    def test_depth_one_needs_a_changed_candidate_for_each_feed(self):
        unchanged = "unchanged.ics"
        self.commit(LUNCH, file=unchanged)
        self.commit(LUNCH)
        self.commit(LUNCH, TALK, file=unchanged)
        self.commit(LUNCH, TALK)
        clone = self.repo.parent / "shallow"
        self.git("clone", "-q", "--depth", "1", self.repo.as_uri(), str(clone))
        self.repo = clone
        files = f"{self.feed}\n{unchanged}"
        (clone / self.feed).write_bytes(calendar(LUNCH, TALK, ("new", "New", "20990102")))
        self.assertEqual(self.run_script(AUDIT_CHANGES="true").returncode, 0)
        self.summary.unlink()
        mixed = self.run_script(AUDIT_FILES=files, AUDIT_CHANGES="true")
        self.assertEqual(mixed.returncode, 2)
        self.assertIn("history | versions 2 | findings 0", mixed.stdout)
        self.assertIn("a shallow clone hides earlier versions", mixed.stdout)
        self.git("fetch", "-q", "--unshallow", "origin")
        self.summary.unlink()
        full = self.run_script(AUDIT_FILES=files, AUDIT_CHANGES="true")
        self.assertEqual((full.returncode, full.stderr), (0, ""))
        self.assertEqual(full.stdout.count("history | versions 2 | findings 0"), 2)

    def test_finding_fails_by_default(self):
        self.commit(LUNCH)
        self.commit(MOVED)
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("matched 1 | rekeyed 1", self.summary.read_text())
        self.assertNotIn("::warning::", result.stdout)

    def test_warning_mode(self):
        self.commit(LUNCH)
        self.commit(MOVED)
        result = self.run_script(AUDIT_FAIL_ON_FINDINGS="false")
        self.assertEqual(result.returncode, 0)
        self.assertIn("::warning::Calendar UID audit found issues", result.stdout)
        self.assertIn("findings 1", self.summary.read_text())

    def test_input_error_takes_priority_and_does_not_stop_checks(self):
        self.commit(LUNCH)
        self.commit(MOVED)
        missing = "missing.ics"
        for files, fail, warning in (
            (f"{self.feed}\n{missing}", "true", False),
            (f"{missing}\n{self.feed}", "false", True),
        ):
            with self.subTest(files=files, fail=fail):
                self.summary.unlink(missing_ok=True)
                result = self.run_script(AUDIT_FILES=files, AUDIT_FAIL_ON_FINDINGS=fail)
                self.assertEqual(result.returncode, 2)
                self.assertIn("feed 1\n", result.stdout)
                self.assertIn("feed 2\n", result.stdout)
                self.assertNotIn(missing, result.stdout + result.stderr)
                self.assertEqual("::warning::" in result.stdout, warning)
                summary = self.summary.read_text()
                self.assertIn("findings 1", summary)
                self.assertIn("input 1 cannot be read", summary)
                self.assertIn("check the path and read permissions", summary)

    def test_two_files_and_blank_lines(self):
        second = "--second file.ics"
        for path in (self.feed, second):
            self.commit(LUNCH, file=path)
            self.commit(LUNCH, TALK, file=path)
        result = self.run_script(AUDIT_FILES=f"\n{self.feed}\r\n \t\n{second}")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(second, result.stdout)
        self.assertEqual(result.stdout.count("history | versions 2 | findings 0"), 2)
        self.assertEqual(self.summary.read_text().count("### feed "), 2)

    def test_patterns_check_the_union_and_warn_only_for_new_feeds(self):
        self.commit(LUNCH, file="a removed.ics")
        self.commit(LUNCH, file="b kept.ics")
        self.git("rm", "-q", "a removed.ics")
        (self.repo / "b kept.ics").write_bytes(calendar(LUNCH, TALK))
        (self.repo / "c new.ics").write_bytes(calendar(LUNCH))
        result = self.run_script(AUDIT_FILES="?.ics\n[?]*.other\n*.ics", AUDIT_FAIL_ON_FINDINGS="false")
        self.assertEqual((result.returncode, result.stderr), (2, ""))
        self.assertIn(SINGLE_VERSION_WARNING.format(5), result.stdout)
        summary = self.summary.read_text()
        self.assertIn("### feed 3\n\nInput 3, match 1.\n", summary)
        self.assertIn("previously published feed is missing", summary)
        self.assertIn("no feed matches", summary)
        self.assertIn("history | versions 2 | findings 0", summary)
        for path in ("a removed.ics", "b kept.ics", "c new.ics", "[?]*.other"):
            self.assertNotIn(path, result.stdout + summary)

    def test_pattern_order_reserves_literals_and_deduplicates_only_matches(self):
        for name, old, new in (("--dash.ics", LUNCH, MOVED), ("a.ics", LUNCH, LUNCH), ("b.ics", TALK, TALK)):
            self.commit(old, file=name)
            (self.repo / name).write_bytes(calendar(new, ("new", "New", "20990102")))
        result = self.run_script(AUDIT_FILES="\n*.ics\n ./not-a-path.ics\n?.ics\n./a.ics\na.ics")
        self.assertEqual((result.returncode, result.stderr), (2, ""))
        summary = self.summary.read_text()
        self.assertEqual(summary.count("### feed "), 5)
        self.assertIn("### feed 1\n\nInput 1, match 1.", summary)
        self.assertIn("### feed 2\n\nInput 1, match 3.", summary)
        self.assertIn("### feed 4\n\n```text", summary)
        self.assertIn("### feed 5\n\n```text", summary)
        self.assertEqual(result.stdout.count("history | versions 2 | findings 0"), 3)
        self.assertIn("matched 1 | rekeyed 1", result.stdout)

    def test_metacharacter_literals_win_even_if_deleted_from_checkout(self):
        literal = "calendar?.ics"
        neighbor = "calendar1.ics"
        self.commit(LUNCH, file=literal)
        self.commit(LUNCH, file=neighbor)
        self.commit(LUNCH, TALK, file=literal)
        self.assertEqual(self.run_script(AUDIT_FILES=literal).returncode, 0)
        self.git("--literal-pathspecs", "rm", "-q", "--", literal)
        self.summary.unlink()
        result = self.run_script(AUDIT_FILES=literal)
        self.assertEqual((result.returncode, result.stderr), (2, ""))
        self.assertIn("input 1 cannot be read", result.stdout)
        self.assertNotIn("Input 1, match", self.summary.read_text())
        self.summary.unlink()
        self.assertEqual(self.run_script(AUDIT_FILES=literal, AUDIT_REF="HEAD").returncode, 0)

    def test_existing_pattern_name_prevents_expansion(self):
        self.commit(LUNCH, file="removed.ics")
        (self.repo / "removed.ics").unlink()
        (self.repo / "*.ics").write_bytes(calendar(LUNCH))
        result = self.run_script(AUDIT_FILES="*.ics")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        summary = self.summary.read_text()
        self.assertEqual(summary.count("### feed "), 1)
        self.assertNotIn("Input 1, match", summary)

    def test_patterns_match_full_components_and_recursive_directories(self):
        paths = ("feeds/top.ics", "feeds/team/a [u].ics", "feeds/team/old/b.ics", "other/skip.ics")
        for name in paths:
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            self.commit(LUNCH, file=name)
        for pattern, count in (("feeds/*.ics", 1), ("feeds/te?m/* [u].ics", 1), ("feeds/**/*.ics", 3)):
            with self.subTest(pattern=pattern):
                self.summary.unlink(missing_ok=True)
                result = self.run_script(AUDIT_FILES=pattern)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(self.summary.read_text().count("### feed "), count)

    def test_patterns_do_not_select_ignored_files_or_follow_symlinks(self):
        self.commit(LUNCH, file="published.ics")
        (self.repo / "published.ics").unlink()
        outside = self.repo.parent / "outside.ics"
        outside.write_bytes(calendar(LUNCH))
        (self.repo / "published.ics").symlink_to(outside)
        (self.repo / "linked.ics").symlink_to(outside)
        (self.repo / "linked-dir").symlink_to(outside.parent, target_is_directory=True)
        (self.repo / ".gitignore").write_text("ignored.ics\n")
        (self.repo / "ignored.ics").write_bytes(calendar(LUNCH))
        (self.repo / "new.ics").write_bytes(calendar(LUNCH))
        result = self.run_script(AUDIT_FILES="**/*.ics\n../*.ics")
        self.assertEqual((result.returncode, result.stderr), (2, ""))
        self.assertIn("previously published feed is missing or not a regular file", result.stdout)
        self.assertIn(SINGLE_VERSION_WARNING.format(1), result.stdout)
        self.assertEqual(self.summary.read_text().count("### feed "), 3)
        self.assertNotIn("outside.ics", result.stdout + self.summary.read_text())

    def test_patterns_report_invalid_published_feeds_also_listed_literally(self):
        published = self.repo / self.feed
        self.commit(LUNCH)
        self.commit(LUNCH, TALK)
        self.commit(LUNCH, TALK, file="target.ics")
        published.unlink()
        published.symlink_to("target.ics")
        self.assertEqual(self.run_script().returncode, 0)  # Literal-only 1.x behavior.

        problem = "previously published feed is missing or not a regular file"
        for kind in ("symlink", "missing", "directory", "fifo"):
            if kind == "missing":
                published.unlink()
            elif kind == "directory":
                published.mkdir()
            elif kind == "fifo":
                published.rmdir()
                os.mkfifo(published)
            for files, line in ((f"*.ics\n{self.feed}", 1), (f"./{self.feed}\n*.ics", 2)):
                with self.subTest(kind=kind, line=line):
                    self.summary.unlink()
                    result = self.run_script(AUDIT_FILES=f"{files}\np*.ics", AUDIT_FAIL_ON_FINDINGS="false")
                    self.assertEqual((result.returncode, result.stderr), (2, ""))
                    summary = self.summary.read_text()
                    self.assertEqual(summary.count(problem), 1)
                    self.assertIn(f"Input {line}, match 1.", summary)
                    self.assertEqual(summary.count("### feed "), 2)

    def test_ref_patterns_use_only_selected_tree_and_its_first_parent(self):
        self.commit(LUNCH, file="old.ics")
        self.commit(LUNCH, file="kept.ics")
        self.git("checkout", "-qb", "published")
        self.git("rm", "-q", "old.ics")
        self.commit(LUNCH, TALK, file="kept.ics")
        self.git("checkout", "-q", "main")
        self.commit(LUNCH, file="elsewhere.ics")
        result = self.run_script(AUDIT_FILES="*.ics", AUDIT_REF="published")
        self.assertEqual((result.returncode, result.stderr), (2, ""))
        self.assertIn("history | versions 2 | findings 0", result.stdout)
        self.assertIn("previously published feed is missing", result.stdout)
        self.assertEqual(self.summary.read_text().count("### feed "), 2)
        clone = self.repo.parent / "shallow"
        self.git("clone", "-q", "--depth", "1", "--branch", "published", self.repo.as_uri(), str(clone))
        self.repo = clone
        result = self.run_script(AUDIT_FILES="*.ics", AUDIT_REF="HEAD")
        self.assertEqual(result.returncode, 2)
        self.assertIn("shallow", result.stdout + result.stderr)

    def test_previous_file_keeps_metacharacters_literal(self):
        (self.repo / "old.ics").write_bytes(calendar(LUNCH))
        (self.repo / "new?.ics").write_bytes(calendar(LUNCH, TALK))
        (self.repo / "new1.ics").write_bytes(calendar(TALK))
        inputs = dict(AUDIT_PREVIOUS_FILE="old.ics", AUDIT_CHANGES="true")
        self.assertEqual(self.run_script(AUDIT_FILES="new?.ics", **inputs).returncode, 0)
        self.assertEqual(self.run_script(AUDIT_FILES="*.ics", **inputs).returncode, 2)

    def test_local_list_identifies_a_removed_feed_without_printing_paths_in_ci(self):
        self.commit(LUNCH, file="season-2025.ics")
        self.git("rm", "-q", "season-2025.ics")
        (self.repo / "season-2026.ics").write_bytes(calendar(LUNCH))
        options = {"AUDIT_FILES": "\nseason-????.ics\r\n"}
        result = self.run_script(**options)
        self.assertEqual(result.returncode, 2)
        self.assertIn(SINGLE_VERSION_WARNING.format(2), result.stdout)
        summary = self.summary.read_text()
        self.assertIn("### feed 1\n\nInput 1, match 1.", summary)
        self.assertNotIn("season-2025.ics", result.stdout + summary)
        listed = subprocess.run(
            [os.environ.get("ACTION_TEST_BASH", "bash"), str(SCRIPT), "--list"],
            cwd=self.repo, env={**self.env, **options}, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual((listed.returncode, listed.stderr), (0, ""))
        self.assertIn("feed 1: 'season-2025.ics' Input 1, match 1.", listed.stdout)
        self.assertIn("feed 2: 'season-2026.ics' Input 1, match 2.", listed.stdout)

    def test_bad_fail_on_findings(self):
        for bad in ("False", "yes", ""):
            with self.subTest(bad=bad):
                result = self.run_script(AUDIT_FAIL_ON_FINDINGS=bad)
                self.assertEqual(result.returncode, 2)
                self.assertIn("fail-on-findings must be true or false", result.stderr)
                self.assertFalse(self.summary.exists())

    def test_changes_and_shared_accept_file(self):
        second = "second.ics"
        upcoming = ("private-upcoming", "Private event", "20990102")
        for path in (self.feed, second):
            self.commit(LUNCH, upcoming, file=path)
            (self.repo / path).write_bytes(calendar(LUNCH))
        files = f"{self.feed}\n{second}"
        self.assertEqual(self.run_script(AUDIT_FILES=files).returncode, 0)
        result = self.run_script(AUDIT_FILES=files, AUDIT_CHANGES="true")
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        groups = [row for row in result.stdout.splitlines() if row.startswith("missing |")]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], groups[1])
        prefix = groups[0].rsplit(" | ", 1)[1]
        accept = "--private accept file.txt"
        (self.repo / accept).write_text(f"{prefix} # planned change\n")
        result = self.run_script(AUDIT_FILES=files, AUDIT_CHANGES="true", AUDIT_ACCEPT=accept)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.count(" | accepted"), 2)
        self.assertNotIn(accept, result.stdout)

    def test_rejects_invalid_changes_and_accept_inputs(self):
        for bad in ("False", "yes", ""):
            with self.subTest(changes=bad):
                result = self.run_script(AUDIT_CHANGES=bad)
                self.assertEqual(result.returncode, 2)
                self.assertIn("changes must be true or false", result.stderr)
        for bad in ("/private", "../private", "one\n two"):
            with self.subTest(accept=bad):
                result = self.run_script(AUDIT_ACCEPT=bad)
                self.assertEqual(result.returncode, 2)
                self.assertIn("accept must be one path relative to the checkout", result.stderr)
                self.assertNotIn(bad, result.stderr)
        self.assertFalse(self.summary.exists())
        self.commit(LUNCH)
        result = self.run_script(
            AUDIT_ACCEPT="private-missing.txt", AUDIT_FAIL_ON_FINDINGS="false"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("accept file cannot be read", result.stdout)
        self.assertNotIn("private-missing.txt", result.stdout)

    def test_accepts_only_the_reviewed_feed_and_labels_it_in_the_summary(self):
        old = ("old-season", "Old season", "19980101")
        new = ("new-season", "New season", "19990101")
        twin = "second.ics"
        for feed in (self.feed, twin):
            self.commit(old, file=feed)
            (self.repo / feed).write_bytes(calendar(new))
        options = {"AUDIT_FILES": f"{self.feed}\n{twin}", "AUDIT_CHANGES": "true"}
        blocked = self.run_script(**options)
        self.assertEqual((blocked.returncode, blocked.stderr), (2, ""))
        first, second = re.findall(r"add ([0-9a-f]{20}) to the accept file", blocked.stdout)
        self.assertNotEqual(first, second)
        (self.repo / "accept.txt").write_text(f"{first} # reviewed\n")
        self.summary.unlink()
        approved = self.run_script(**options, AUDIT_ACCEPT="accept.txt", AUDIT_FAIL_ON_FINDINGS="false")
        self.assertEqual((approved.returncode, approved.stderr), (2, ""))
        summary_a, summary_b = self.summary.read_text().split("### feed 2\n")
        self.assertIn(f"No events compared in the newest pair; replacement accepted | {first}", summary_a)
        self.assertNotIn("replacement accepted", summary_b)
        self.assertIn("inconclusive: no comparable events in the newest pair", summary_b)
        self.assertIn(f"add {second} to the accept file", summary_b)
        self.assertIn("unmatched accept entries 1", summary_b)

    def test_previous_file_accepts_a_reviewed_replacement(self):
        (self.repo / "old.ics").write_bytes(calendar(("old-season", "Old season", "19980101")))
        (self.repo / self.feed).write_bytes(calendar(("new-season", "New season", "19990101")))
        options = {"AUDIT_PREVIOUS_FILE": "old.ics", "AUDIT_CHANGES": "true"}
        blocked = self.run_script(**options)
        self.assertEqual((blocked.returncode, blocked.stderr), (2, ""))
        (prefix,) = re.findall(r"add ([0-9a-f]{20}) to the accept file", blocked.stdout)
        (self.repo / "accept.txt").write_text(prefix)
        self.summary.unlink()
        approved = self.run_script(**options, AUDIT_ACCEPT="accept.txt")
        self.assertEqual((approved.returncode, approved.stderr), (0, ""))
        self.assertIn(f"No events compared; replacement accepted | {prefix}", self.summary.read_text())

    def test_first_version_passes(self):
        self.commit(LUNCH)
        result = self.run_script()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.splitlines().count(SINGLE_VERSION_WARNING.format(1)), 1)
        self.assertNotIn("::warning::", self.summary.read_text())
        self.assertIn("no earlier version to compare", self.summary.read_text())
        self.assertIn("only the newest version was checked", self.summary.read_text())
        self.assertIn("stable --changes", self.summary.read_text())

    def test_only_feeds_without_a_comparison_warn(self):
        self.commit(LUNCH)
        self.commit(LUNCH, TALK)
        ignored = "dist/generated.ics"
        (self.repo / ".gitignore").write_text("dist/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-qm", "Ignore generated output")
        (self.repo / "dist").mkdir()
        # Calendar properties that resemble the audit's output must not affect the warning.
        spoof = r"history | versions 1 | findings 0\nno earlier version to compare"
        (self.repo / self.feed).write_bytes(calendar(LUNCH, (TALK[0], spoof, TALK[2])))
        for events, files, feed in (
            ((LUNCH,), f"{ignored}\n{self.feed}", 1),
            ((MOVED,), f"{self.feed}\n{ignored}", 2),
        ):
            with self.subTest(feed=feed):
                (self.repo / ignored).write_bytes(calendar(*events, (TALK[0], spoof, TALK[2])))
                self.summary.unlink(missing_ok=True)
                result = self.run_script(AUDIT_FILES=files)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(
                    [line for line in result.stdout.splitlines() if line.startswith("::warning::")],
                    [SINGLE_VERSION_WARNING.format(feed)],
                )
                self.assertNotIn("::warning::", self.summary.read_text())

    def test_single_version_findings_do_not_emit_the_comparison_warning(self):
        self.commit(LUNCH, LUNCH)
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("::warning::", result.stdout)
        result = self.run_script(AUDIT_FAIL_ON_FINDINGS="false")
        self.assertEqual(result.returncode, 0)
        self.assertIn("::warning::Calendar UID audit found issues", result.stdout)
        self.assertNotIn(SINGLE_VERSION_WARNING.format(1), result.stdout)

    def test_previous_file_compares_untracked_snapshots_and_accepts(self):
        previous = "--private baseline.ics"
        (self.repo / previous).write_bytes(calendar(LUNCH, ("removed", "Removed", "20990102")))
        (self.repo / self.feed).write_bytes(calendar(LUNCH))
        inputs = dict(AUDIT_PREVIOUS_FILE=previous, AUDIT_CHANGES="true")
        result = self.run_script(**inputs)
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertNotIn(previous, result.stdout + self.summary.read_text())
        line = next(row for row in result.stdout.splitlines() if row.startswith("missing |"))
        self.assertIn("inputs OLD -> NEW", line)
        accept = "--private accept.txt"
        (self.repo / accept).write_text(line.rsplit(" | ", 1)[1] + "\n")
        result = self.run_script(**inputs, AUDIT_ACCEPT=accept)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("::warning::", result.stdout)
        self.assertEqual(self.run_script(**inputs, AUDIT_FAIL_ON_FINDINGS="false").returncode, 0)

    def test_previous_file_missing_is_an_error_even_in_warning_mode(self):
        (self.repo / self.feed).write_bytes(calendar(LUNCH))
        result = self.run_script(
            AUDIT_PREVIOUS_FILE="private baseline.ics",
            AUDIT_CHANGES="true",
            AUDIT_FAIL_ON_FINDINGS="false",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("input 1 cannot be read", self.summary.read_text())
        self.assertIn("check the path and read permissions", self.summary.read_text())
        self.assertNotIn("private baseline.ics", result.stdout + result.stderr)

    def test_rejects_invalid_previous_file_inputs(self):
        for overrides, message in (
            ({"AUDIT_PREVIOUS_FILE": "/private"}, "one path relative to the checkout"),
            ({"AUDIT_PREVIOUS_FILE": "a/../private"}, "one path relative to the checkout"),
            ({"AUDIT_PREVIOUS_FILE": "one\ntwo"}, "one path relative to the checkout"),
            ({"AUDIT_PREVIOUS_FILE": " \t"}, "one path relative to the checkout"),
            ({"AUDIT_CHANGES": "false"}, "requires changes: true"),
            ({"AUDIT_FILES": "new.ics\nother.ics"}, "requires exactly one feed"),
            ({"AUDIT_REF": "main"}, "cannot be combined with ref or custom revisions"),
            ({"AUDIT_REVISIONS": "3"}, "cannot be combined with ref or custom revisions"),
        ):
            with self.subTest(overrides=overrides):
                inputs = {"AUDIT_CHANGES": "true", "AUDIT_PREVIOUS_FILE": "old.ics", **overrides}
                result = self.run_script(**inputs)
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.summary.exists())

    def test_default_action_keeps_library_warnings_out_of_log_and_summary(self):
        tzid = "/private/clinic/Europe/Berlin"
        (self.repo / self.feed).write_bytes(
            file_bytes(event(start=f";TZID={tzid}:20990101T120000"))
        )
        result = self.run_script(PYTHONWARNINGS="always")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        for output in (result.stdout, self.summary.read_text()):
            self.assertIn("no earlier version to compare", output)
            self.assertNotIn(tzid, output)
            self.assertNotIn("GloballyUniqueTZIDGuessed", output)
            self.assertNotIn("site-packages", output)

    def test_changes_rejects_empty_newest_even_in_warning_mode(self):
        self.commit(("private-upcoming", "Private event", "20990102"))
        (self.repo / self.feed).write_bytes(calendar())
        result = self.run_script(AUDIT_CHANGES="true", AUDIT_FAIL_ON_FINDINGS="false")
        self.assertEqual((result.returncode, result.stderr), (2, ""))
        for output in (result.stdout, self.summary.read_text()):
            self.assertIn("newest version of input 1: contains no VEVENTs", output)
            self.assertNotIn("missing |", output)
            self.assertNotIn("::warning::", output)

    def test_declared_inputs_and_default_values(self):
        action = (PROJECT / "action.yml").read_text(encoding="utf-8")
        inputs = action.split("\ninputs:\n", 1)[1].split("\nruns:\n", 1)[0]
        self.assertEqual(
            dict(
                re.findall(
                    r"^  ([\w-]+):\n    description: [^\n]+\n    (required: true|default: [^\n]+)$",
                    inputs,
                    re.MULTILINE,
                )
            ),
            {
                "files": "required: true",
                "revisions": "default: '2'",
                "ref": "default: ''",
                "previous-file": "default: ''",
                "fail-on-findings": "default: 'true'",
                "changes": "default: 'false'",
                "accept": "default: ''",
                "python": "default: python3",
            },
        )
        for key in ("REVISIONS", "REF", "PREVIOUS_FILE", "FAIL_ON_FINDINGS", "CHANGES", "ACCEPT", "PYTHON"):
            self.env.pop(f"AUDIT_{key}")
        self.commit(LUNCH)
        bad = (
            b'BEGIN:VEVENT\r\nUID:bad-tz\r\nDTSTART;TZID="UTC-19:00":20991209T123000\r\n'
            b"SUMMARY:Synthetic\r\nEND:VEVENT\r\n"
        )
        (self.repo / self.feed).write_bytes(
            calendar(LUNCH).replace(b"END:VCALENDAR", bad + b"END:VCALENDAR")
        )
        self.assertEqual(self.run_script().returncode, 0)
        result = self.run_script(AUDIT_CHANGES="true")
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        prefix = next(
            row.rsplit(" | ", 1)[1]
            for row in result.stdout.splitlines()
            if row.startswith("undefined_timezone |")
        )
        self.assertNotIn("UTC-19:00", self.summary.read_text())
        (self.repo / "accept.txt").write_text(f"{prefix}\n", encoding="utf-8")
        result = self.run_script(AUDIT_CHANGES="true", AUDIT_ACCEPT="accept.txt")
        self.assertEqual(result.returncode, 0)

    def test_inconclusive_comparison_still_fails_in_warning_mode(self):
        self.commit(LUNCH)
        self.commit(TALK)
        result = self.run_script(AUDIT_FAIL_ON_FINDINGS="false")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("::warning::", result.stdout)
        self.assertIn("matched 0 | rekeyed 0", self.summary.read_text())

    def test_ref_and_revision_limit(self):
        self.commit(LUNCH)
        self.git("checkout", "-qb", "pages")
        self.commit(MOVED)
        self.commit(MOVED, TALK)
        self.git("checkout", "-q", "main")
        self.assertEqual(self.run_script(AUDIT_REF="pages").returncode, 0)
        result = self.run_script(AUDIT_REF="pages", AUDIT_REVISIONS="3")
        self.assertEqual(result.returncode, 1)
        self.assertIn("history | versions 3 | findings 1", result.stdout)


if __name__ == "__main__":
    unittest.main()
