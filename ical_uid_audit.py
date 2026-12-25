"""Audit identities in local iCalendar snapshots without printing calendar data."""

import argparse
import json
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


def render(report: dict) -> str:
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
        choices=["disjoint", "stable", "overlaps", "unique"],
        help="disjoint for separate feeds, stable for two versions, overlaps and unique for one feed",
    )
    parser.add_argument("files", nargs="+", type=Path, help="local .ics snapshots")
    parser.add_argument("--json", action="store_true", help="print a machine-readable report")
    parser.add_argument(
        "--uid-counts", action="store_true", help="include unique UID changes in stable reports"
    )
    args = parser.parse_args(argv)
    try:
        if args.uid_counts and args.mode != "stable":
            raise InputError("--uid-counts is only available with stable")
        if args.mode == "unique" and len(args.files) != 1:
            raise InputError("use unique with exactly one feed")
        if args.mode == "overlaps":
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
