"""Audit identities in local iCalendar snapshots without printing calendar data."""

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import combinations
from pathlib import Path

from icalendar import Calendar

# Fields used to match two *candidate* versions of an event. Comparing the
# serialized parameters as well as values preserves TZID and date granularity.
FIELDS = (
    "SUMMARY",
    "DTSTART",
    "DTEND",
    "DURATION",
    "LOCATION",
    "RECURRENCE-ID",
    "RRULE",
    "RDATE",
    "EXDATE",
    "STATUS",
)


class InputError(ValueError):
    """An input cannot be compared without guessing."""


@dataclass(frozen=True)
class Event:
    number: int
    uid: str
    recurrence: tuple
    signature: tuple | None


@dataclass(frozen=True)
class AllDayEvent:
    number: int
    uid: str
    summary: str
    start: date
    end: date


def _values(event, name):
    values = event.get(name, [])
    if not isinstance(values, list):
        values = [values]
    return tuple(sorted((v.params.to_ical(), v.to_ical()) for v in values))


def _calendar(data: bytes) -> Calendar:
    try:
        calendar = Calendar.from_ical(data)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise InputError("could not parse calendar") from exc
    if calendar.name != "VCALENDAR" or calendar.errors:
        raise InputError("expected one readable VCALENDAR without parser errors")
    return calendar


def parse(data: bytes) -> list[Event]:
    try:
        calendar = _calendar(data)
        parts = calendar.walk()
        events = [part for part in parts if part.name == "VEVENT"]
        invalid = [(n, event) for n, event in enumerate(events, 1) if event.errors]
        if invalid:
            n, event = invalid[0]
            error = "GEO parser error" if event.errors[0][0] == "GEO" else "parser error"
            count = len(invalid)
            noun = "event" if count == 1 else "events"
            raise InputError(f"event {n} has a {error} ({count} {noun} with parser errors)")
        if any(part.errors for part in parts):
            raise InputError("expected one readable VCALENDAR without parser errors")
        result = []
        for n, event in enumerate(events, 1):
            uid = event.get("UID")
            if isinstance(uid, list) or uid is None or not str(uid).strip():
                raise InputError(f"event {n} must have exactly one nonempty UID")
            recurrence = _values(event, "RECURRENCE-ID")
            if len(recurrence) > 1:
                raise InputError(f"event {n} has multiple RECURRENCE-ID properties")
            signature = None
            if event.get("DTSTART") is not None and str(event.get("SUMMARY", "")).strip():
                signature = tuple(_values(event, field) for field in FIELDS)
            result.append(Event(n, str(uid), recurrence, signature))
        return result
    except InputError:
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise InputError("could not parse calendar") from exc


def _all_day_event(event, n: int) -> AllDayEvent | str:
    if event.errors:
        return "invalid"
    if any(
        isinstance(event.get(field), list)
        for field in ("UID", "SUMMARY", "DTSTART", "DTEND", "DURATION", "STATUS")
    ):
        return "invalid"
    if str(event.get("STATUS", "")).upper() == "CANCELLED":
        return "cancelled"
    if any(field in event for field in ("RECURRENCE-ID", "RRULE", "RDATE", "EXDATE", "EXRULE")):
        return "recurring"

    uid = str(event.get("UID", ""))
    summary = str(event.get("SUMMARY", ""))
    if not uid.strip() or not summary.strip() or "DTSTART" not in event:
        return "invalid"
    try:
        start = event.decoded("DTSTART")
        if isinstance(start, datetime):
            return "timed"
        if not isinstance(start, date):
            return "invalid"
        if "DTEND" in event and "DURATION" in event:
            return "invalid"
        if "DTEND" in event:
            end = event.decoded("DTEND")
            if not isinstance(end, date) or isinstance(end, datetime):
                return "invalid"
        else:
            duration = event.decoded("DURATION", timedelta(days=1))
            if (
                not isinstance(duration, timedelta)
                or duration.days <= 0
                or duration.seconds
                or duration.microseconds
            ):
                return "invalid"
            end = start + duration
        if end <= start:
            return "invalid"
        return AllDayEvent(n, uid, summary, start, end)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
        return "invalid"


def audit_overlaps(data: bytes) -> dict:
    calendar = _calendar(data)
    groups = defaultdict(list)
    excluded = dict.fromkeys(("timed", "recurring", "cancelled", "invalid"), 0)
    events = calendar.walk("VEVENT")
    for n, event in enumerate(events, 1):
        candidate = _all_day_event(event, n)
        if isinstance(candidate, str):
            excluded[candidate] += 1
        else:
            groups[candidate.summary].append(candidate)

    issues = []
    for group in groups.values():
        for a, b in combinations(group, 2):
            if a.uid != b.uid and a.start < b.end and b.start < a.end:
                issues.append({"kind": "overlap", "refs": [[1, a.number], [1, b.number]]})
    issues.sort(key=lambda issue: issue["refs"])
    return {
        "mode": "overlaps",
        "events": [len(events)],
        "eligible_events": len(events) - sum(excluded.values()),
        "excluded_events": excluded,
        "issues": issues,
    }


def audit(mode: str, feeds: list[list[Event]], *, uid_counts: bool = False) -> dict:
    if mode == "unique":
        if len(feeds) != 1:
            raise InputError("use unique with exactly one feed")
    elif (
        mode not in ("disjoint", "stable")
        or len(feeds) < 2
        or (mode == "stable" and len(feeds) != 2)
    ):
        raise InputError("use disjoint with at least two feeds or stable with exactly two")
    if uid_counts and mode != "stable":
        raise InputError("--uid-counts is only available with stable")
    issues = []
    owners = defaultdict(dict)
    matches = defaultdict(lambda: defaultdict(list))
    excluded = 0
    for index, events in enumerate(feeds, 1):
        if not events and not uid_counts:
            raise InputError(f"input {index} contains no VEVENTs")
        seen = {}
        for event in events:
            ref = [index, event.number]
            key = (event.uid, event.recurrence)
            if key in seen:
                issues.append({"kind": "duplicate", "refs": [seen[key], ref]})
            else:
                seen[key] = ref
            if mode == "disjoint":
                owners[event.uid].setdefault(index, ref)
            elif mode == "stable":
                if event.signature is None:
                    excluded += 1
                else:
                    matches[event.signature][index].append(event)

    compared = ambiguous = 0
    if mode == "disjoint":
        for files in owners.values():
            if len(files) > 1:
                issues.append({"kind": "shared", "refs": list(files.values())})
    elif mode == "stable":
        for files in matches.values():
            if len(files) < 2:
                continue
            if len(files[1]) != 1 or len(files[2]) != 1:
                ambiguous += 1
                continue
            compared += 1
            old, new = files[1][0], files[2][0]
            if old.uid != new.uid:
                issues.append({"kind": "rekeyed", "refs": [[1, old.number], [2, new.number]]})
        if not compared and not issues and not uid_counts:
            raise InputError("no unique event pairs to compare")
    report = {"mode": mode, "events": [len(f) for f in feeds], "issues": issues}
    if mode == "stable":
        report.update(compared=compared, ambiguous_groups=ambiguous, excluded_events=excluded)
        if uid_counts:
            before, after = ({event.uid for event in events} for events in feeds)
            report["uid_counts"] = {
                "before": len(before),
                "after": len(after),
                "added": len(after - before),
                "removed": len(before - after),
                "retained": len(before & after),
            }
    return report


def _git(directory: Path, *args: str) -> subprocess.CompletedProcess:
    command = ["git", "--literal-pathspecs", "-c", "log.showSignature=false", *args]
    try:
        return subprocess.run(
            command,
            cwd=directory,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise InputError("Git could not be run for input 1") from None


def _versions(path: Path, ref: str | None):
    """Yield the working copy and committed versions of one file, newest first."""
    directory, name = path.parent, f"./{path.name}"
    if ref is not None and not directory.is_dir():
        directory, name = Path(), f"./{path.as_posix()}"
    candidate = None
    if ref is None:
        try:
            candidate = path.read_bytes()
        except OSError:
            raise InputError("input 1 cannot be read") from None
    if _git(directory, "rev-parse", "--git-dir").returncode:
        raise InputError("input 1 is not in a Git repository")

    start = ref if ref is not None else "HEAD"
    commit = None
    if not start.startswith("-"):
        found = _git(directory, "rev-parse", "--verify", "--quiet", f"{start}^{{commit}}")
        commit = (
            found.stdout.decode("ascii", "replace").strip() if not found.returncode else None
        )
    if ref is not None and commit is None:
        raise InputError("--ref does not name a commit in this repository")

    tip = None
    if commit is not None:
        blob = _git(directory, "cat-file", "blob", f"{commit}:{name}")
        if not blob.returncode:
            tip = blob.stdout
    if ref is not None and tip is None:
        raise InputError("input 1 does not exist at the requested commit")
    # Only HEAD can make a working file redundant; older versions may predate a deletion.
    if candidate is not None and (
        tip is None or candidate.replace(b"\r\n", b"\n") != tip.replace(b"\r\n", b"\n")
    ):
        yield "worktree", candidate
    if commit is None:
        return

    # Each step on the first-parent chain is a state the branch actually had.
    log = _git(
        directory,
        "log",
        "--first-parent",
        "--diff-filter=d",
        "--format=%H",
        commit,
        "--",
        name,
    )
    if log.returncode:
        raise InputError("the Git history of input 1 cannot be read")
    previous = None
    for revision in log.stdout.decode("ascii").split():
        data = tip if revision == commit else None
        if data is None:
            blob = _git(directory, "cat-file", "blob", f"{revision}:{name}")
            if blob.returncode:
                raise InputError("a committed version of input 1 cannot be read")
            data = blob.stdout
        content = data.replace(b"\r\n", b"\n")
        if content == previous:
            continue
        previous = content
        yield revision, data


def audit_history(path: Path, revisions: int = 10, ref: str | None = None) -> dict:
    """Compare consecutive usable versions of a feed stored in Git."""
    if revisions < 2:
        raise InputError("--revisions must be at least 2")
    labels, feeds, skipped = [], [], 0
    for label, data in _versions(path, ref):
        try:
            events = parse(data)
            if not events:
                raise InputError("contains no VEVENTs")
        except InputError as exc:
            if not feeds:
                raise InputError(f"newest version of input 1: {exc}") from None
            skipped += 1
            continue
        labels.append(label)
        feeds.append(events)
        if len(feeds) == revisions:
            break
    if not feeds:
        raise InputError("input 1 has no versions at this commit")
    if len(feeds) < 2:
        directory = path.parent if path.parent.is_dir() else Path()
        shallow = _git(directory, "rev-parse", "--is-shallow-repository")
        if shallow.stdout.strip() == b"true":
            raise InputError(
                "a shallow clone hides earlier versions of input 1, fetch the full history first"
            )

    issues = []
    for index, events in enumerate(feeds, 1):
        for issue in audit("unique", [events])["issues"]:
            refs = [[index, number] for _, number in issue["refs"]]
            issues.append({"kind": "duplicate", "refs": refs})
    comparisons = []
    for newer in range(1, len(feeds)):
        result = audit("stable", [feeds[newer], feeds[newer - 1]], uid_counts=True)
        rekeyed = [issue["refs"] for issue in result["issues"] if issue["kind"] == "rekeyed"]
        for (_, old), (_, new) in rekeyed:
            issues.append({"kind": "rekeyed", "refs": [[newer + 1, old], [newer, new]]})
        comparisons.append(
            {
                "inputs": [newer + 1, newer],
                "compared": result["compared"],
                "rekeyed": len(rekeyed),
                "ambiguous_groups": result["ambiguous_groups"],
                "excluded_events": result["excluded_events"],
                "uid_counts": result["uid_counts"],
            }
        )
    return {
        "mode": "history",
        "revisions": labels,
        "events": [len(events) for events in feeds],
        "skipped_versions": skipped,
        "comparisons": comparisons,
        "issues": issues,
    }


def _render_history(report: dict) -> str:
    versions = report["revisions"]
    rows = [f"history | versions {len(versions)} | findings {len(report['issues'])}"]
    duplicates = dict.fromkeys(range(1, len(versions) + 1), 0)
    for issue in report["issues"]:
        if issue["kind"] == "duplicate":
            duplicates[issue["refs"][0][0]] += 1
    for index, (label, events) in enumerate(zip(versions, report["events"], strict=True), 1):
        row = f"{label[:12]:<12}  events {events} | duplicates {duplicates[index]}"
        if index <= len(report["comparisons"]):
            result = report["comparisons"][index - 1]
            row += (
                f" | matched {result['compared']} | rekeyed {result['rekeyed']}"
                f" | ambiguous {result['ambiguous_groups']}"
            )
        rows.append(row)
    if report["comparisons"]:
        rows.append("each version is compared with the one below it")
    else:
        rows.append("no earlier version to compare")
    if report["skipped_versions"]:
        rows.append(f"skipped versions {report['skipped_versions']} (empty or unreadable)")
    return "\n".join(rows)


def render(report: dict) -> str:
    if report["mode"] == "history":
        return _render_history(report)
    rows = [
        f"{report['mode']} | events per input {report['events']} | findings {len(report['issues'])}"
    ]
    if report["mode"] == "stable":
        rows.append(
            f"matched pairs {report['compared']} | ambiguous groups {report['ambiguous_groups']}"
            f" | missing summary/start {report['excluded_events']}"
        )
        if "uid_counts" in report:
            counts = report["uid_counts"]
            rows.append(
                f"unique UIDs | before {counts['before']} | after {counts['after']}"
                f" | added {counts['added']} | removed {counts['removed']}"
                f" | retained {counts['retained']}"
            )
    elif report["mode"] == "overlaps":
        excluded = ", ".join(
            f"{reason} {count}" for reason, count in report["excluded_events"].items()
        )
        rows.append(f"eligible events {report['eligible_events']} | excluded: {excluded}")
    for item in report["issues"]:
        rows.append(
            item["kind"] + "  " + ", ".join(f"input {i} event {n}" for i, n in item["refs"])
        )
    return "\n".join(rows)


def _read_input(path, index, parse_input):
    try:
        return parse_input(path.read_bytes())
    except OSError:
        raise InputError(f"input {index} cannot be read") from None
    except InputError as exc:
        raise InputError(f"input {index}: {exc}") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=["disjoint", "stable", "overlaps", "unique", "history"],
        help="disjoint for separate feeds, stable for two versions, overlaps and unique for one"
        " feed, history for the versions of one feed in Git",
    )
    parser.add_argument("files", nargs="+", type=Path, help="local .ics snapshots")
    parser.add_argument("--json", action="store_true", help="print a machine-readable report")
    parser.add_argument(
        "--uid-counts", action="store_true", help="include unique UID changes in stable reports"
    )
    parser.add_argument(
        "--revisions",
        type=int,
        metavar="N",
        help="number of usable versions to read with history (default 10)",
    )
    parser.add_argument(
        "--ref", help="branch or commit to read with history instead of the working copy"
    )
    parser.add_argument(
        "--allow-first",
        action="store_true",
        help="let history pass when there is no earlier version to compare",
    )
    args = parser.parse_args(argv)
    try:
        if args.mode != "history":
            for option, used in (
                ("--revisions", args.revisions is not None),
                ("--ref", args.ref is not None),
                ("--allow-first", args.allow_first),
            ):
                if used:
                    raise InputError(f"{option} is only available with history")
        if args.uid_counts and args.mode != "stable":
            raise InputError("--uid-counts is only available with stable")
        if args.mode == "unique" and len(args.files) != 1:
            raise InputError("use unique with exactly one feed")
        if args.mode == "history":
            if len(args.files) != 1:
                raise InputError("use history with exactly one feed")
            revisions = 10 if args.revisions is None else args.revisions
            report = audit_history(args.files[0], revisions, args.ref)
        elif args.mode == "overlaps":
            if len(args.files) != 1:
                raise InputError("use overlaps with exactly one feed")
            report = _read_input(args.files[0], 1, audit_overlaps)
        else:
            feeds = [_read_input(path, i, parse) for i, path in enumerate(args.files, 1)]
            report = audit(args.mode, feeds, uid_counts=args.uid_counts)
    except InputError as exc:
        print(f"ical-uid-audit: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True) if args.json else render(report))
    if args.mode == "history" and not report["issues"]:
        if not report["comparisons"]:
            return 0 if args.allow_first else 2
        return 0 if report["comparisons"][0]["compared"] else 2
    if args.mode == "stable" and not report["compared"] and not report["issues"]:
        return 2
    if (
        args.mode == "overlaps"
        and not report["issues"]
        and (report["eligible_events"] < 2 or report["excluded_events"]["invalid"])
    ):
        return 2
    return int(bool(report["issues"]))


if __name__ == "__main__":
    sys.exit(main())
