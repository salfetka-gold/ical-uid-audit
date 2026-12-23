"""Audit identities in local iCalendar snapshots without printing calendar data."""

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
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


def _values(event, name):
    values = event.get(name, [])
    if not isinstance(values, list):
        values = [values]
    return tuple(sorted((v.params.to_ical(), v.to_ical()) for v in values))


def parse(data: bytes) -> list[Event]:
    try:
        calendar = Calendar.from_ical(data)
        if calendar.name != "VCALENDAR" or any(part.errors for part in calendar.walk()):
            raise InputError("expected one readable VCALENDAR without parser errors")
        result = []
        for n, event in enumerate(calendar.walk("VEVENT"), 1):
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


def audit(mode: str, feeds: list[list[Event]]) -> dict:
    if (
        mode not in ("disjoint", "stable")
        or len(feeds) < 2
        or (mode == "stable" and len(feeds) != 2)
    ):
        raise InputError("use disjoint with at least two feeds or stable with exactly two")
    issues = []
    owners = defaultdict(dict)
    matches = defaultdict(lambda: defaultdict(list))
    excluded = 0
    for index, events in enumerate(feeds, 1):
        if not events:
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
            elif event.signature is None:
                excluded += 1
            else:
                matches[event.signature][index].append(event)

    compared = ambiguous = 0
    if mode == "disjoint":
        for files in owners.values():
            if len(files) > 1:
                issues.append({"kind": "shared", "refs": list(files.values())})
    else:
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
        if not compared and not issues:
            raise InputError("no unique event pairs to compare")
    report = {"mode": mode, "events": [len(f) for f in feeds], "issues": issues}
    if mode == "stable":
        report.update(compared=compared, ambiguous_groups=ambiguous, excluded_events=excluded)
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
    for item in report["issues"]:
        rows.append(
            item["kind"] + "  " + ", ".join(f"input {i} event {n}" for i, n in item["refs"])
        )
    return "\n".join(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=["disjoint", "stable"],
        help="disjoint for separate feeds, stable for two versions of one feed",
    )
    parser.add_argument("files", nargs="+", type=Path, help="local .ics snapshots")
    parser.add_argument("--json", action="store_true", help="print a machine-readable report")
    args = parser.parse_args(argv)
    feeds = []
    try:
        for i, path in enumerate(args.files, 1):
            try:
                feeds.append(parse(path.read_bytes()))
            except OSError:
                raise InputError(f"input {i} cannot be read") from None
            except InputError as exc:
                raise InputError(f"input {i}: {exc}") from None
        report = audit(args.mode, feeds)
    except InputError as exc:
        print(f"ical-uid-audit: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True) if args.json else render(report))
    return int(bool(report["issues"]))


if __name__ == "__main__":
    sys.exit(main())
