"""Audit identities in local iCalendar snapshots without printing calendar data."""

import argparse
import json
import os
import re
import subprocess
import sys
import warnings
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from heapq import heappop, heappush
from importlib import resources
from pathlib import Path

from icalendar import Calendar
from icalendar.parser import Contentlines
from icalendar.timezone import TZP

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
RECURRENCE_FIELDS = ("RECURRENCE-ID", "RRULE", "RDATE", "EXDATE", "EXRULE")
TZID_FIELDS = ("DTSTART", "DTEND", "EXDATE", "RDATE", "RECURRENCE-ID")
MISSING_MIN, MISSING_PERCENT = 5, 25
SHIFTED_MIN, SHIFTED_PERCENT = 3, 25
FINGERPRINT_LENGTH = 20
FORMAT_VERSION = 1
UNKNOWN_RECURRENCE = object()
FOLD = re.compile(rb"\r?\n[ \t]")
REPLACEMENT_BOOKKEEPING = frozenset(("DTSTAMP", "CREATED", "LAST-MODIFIED", "SEQUENCE"))


class InputError(ValueError):
    """An input cannot be compared without guessing."""


@dataclass(frozen=True)
class Event:
    number: int
    uid: str
    recurrence: tuple
    signature: tuple | None
    start: date | datetime | None = None
    recurring: bool = False
    until: date | object | None = None
    cancelled: bool = False
    bad_geo: bool = False
    unresolved_start_timezone: bool = False
    undefined_timezone: bool = False
    iana_timezone_without_definition: bool = False

    @property
    def identity(self):
        return self.uid, self.recurrence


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


def _calendar(data: bytes) -> tuple[Calendar, str]:
    if b"\0" in data:
        raise InputError("could not parse calendar")
    try:
        # RFC 5545 §3.1: unfold octets before decoding a split UTF-8 sequence.
        # Do not let a lossy decode silently change an event's identity.
        text = FOLD.sub(b"", data).decode("utf-8-sig")
        calendar = Calendar.from_ical(text)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
        raise InputError("could not parse calendar") from None
    if calendar.name != "VCALENDAR" or calendar.errors:
        raise InputError("expected one readable VCALENDAR without parser errors")
    return calendar, text


def _balanced_components(boundaries):
    stack = []
    for kind, name in boundaries:
        if kind == "BEGIN":
            stack.append(name)
        elif not stack or stack.pop() != name:
            return False
    return not stack


def _content_name(line):
    # Screen only the name here, using the lenient parser's whitespace rules.
    prefix = line.partition(";")[0].partition(":")[0]
    return prefix.strip().replace(" ", "").replace("\t", "").upper()


def _component_boundary(line, name):
    if name in ("BEGIN", "END"):
        try:
            kind, _, component = line.parts()
        except ValueError:
            return None  # The calendar parser has already handled this line.
        if (kind := kind.upper()) in ("BEGIN", "END"):
            return kind, component.rstrip(" \t").upper()


def _check_component_boundaries(text):
    # The parser pops components on END without checking the component name.
    boundaries = (
        boundary for line in Contentlines.from_ical(text)
        if (boundary := _component_boundary(line, _content_name(line))) is not None
    )
    if not _balanced_components(boundaries):
        raise InputError("could not parse calendar")


def _time_type(value):
    if isinstance(value, datetime):
        return "zoned" if value.utcoffset() is not None else "floating"
    return "date" if isinstance(value, date) else None


def _local_to_utc(value, zone):
    # RFC 5545 Section 3.3.5: take the first occurrence in a fold.
    local = value.replace(tzinfo=zone, fold=0)
    try:
        instant = local.astimezone(UTC)
    except OverflowError:
        # Keep the instant as a fixed-offset time when UTC is outside 1..9999.
        return local.replace(tzinfo=timezone(local.utcoffset()))
    # In a gap some providers pick the new offset even with fold=0. That
    # instant round-trips to an earlier wall time. Use the old offset instead.
    wall = value.replace(tzinfo=None)
    returned = instant.astimezone(zone).replace(tzinfo=None)
    return instant + (wall - returned) if returned < wall else instant


def _start(event, zones, provider):
    prop = event.get("DTSTART")
    value = getattr(prop, "dt", None)
    if isinstance(value, datetime):
        tzid = prop.params.get("TZID")
        if tzid:
            # The parser caches custom TZIDs globally and prefers built-in ones.
            # For comparisons, use this version's definition instead.
            zone = zones.get(tzid) or provider.timezone(tzid)
            if zone is None:
                return None, True
            return _local_to_utc(value, zone), False
        if value.utcoffset() is not None:
            value = value.astimezone(UTC)
    return (value if isinstance(value, date) else None), False


def _recurrence_end(event, start_kind):
    rule = event.get("RRULE")
    if isinstance(rule, list) or "EXRULE" in event or (rule and "COUNT" in rule):
        return UNKNOWN_RECURRENCE
    if rule and "UNTIL" not in rule:
        return None  # Finite inclusions or exclusions do not bound an RRULE.
    if "RDATE" in event or (not rule and "EXDATE" in event):
        return UNKNOWN_RECURRENCE
    if rule:
        until = rule["UNTIL"]
        if len(until) == 1 and _time_type(until[0]) == start_kind is not None:
            return until[0]
        return UNKNOWN_RECURRENCE
    return None


@lru_cache(maxsize=1)
def _iana_zones():
    # Use the portable IANA list, not local zone files or parser guesses.
    data = resources.files("tzdata").joinpath("zones").read_text(encoding="ascii")
    return frozenset(data.splitlines())


def _event_tzids(event):
    for field in TZID_FIELDS:
        properties = event.get(field, [])
        for prop in properties if isinstance(properties, list) else [properties]:
            if "TZID" in prop.params:
                tzids = prop.params["TZID"]
                for tzid in tzids if isinstance(tzids, list) else [tzids]:
                    yield field, tzid


def _release_event(event, zones, provider):
    start, unresolved = _start(event, zones, provider)
    undeclared = {tzid for _, tzid in _event_tzids(event) if tzid not in zones}
    iana = _iana_zones()
    geos = event.get("GEO", [])
    if not isinstance(geos, list):
        geos = [geos]
    bad_geo = bool(event.errors) or any(
        not (
            -90 <= getattr(geo, "latitude", float("nan")) <= 90
            and -180 <= getattr(geo, "longitude", float("nan")) <= 180
        )
        for geo in geos
    )
    return {
        "start": start,
        "recurring": any(field in event for field in RECURRENCE_FIELDS),
        "until": _recurrence_end(event, "zoned" if unresolved else _time_type(start)),
        "cancelled": str(event.get("STATUS", "")).upper() == "CANCELLED",
        "bad_geo": bad_geo,
        "unresolved_start_timezone": unresolved,
        "undefined_timezone": bool(undeclared - iana),
        "iana_timezone_without_definition": bool(undeclared & iana),
    }


def parse(data: bytes, *, changes: bool = False) -> list[Event]:
    # Parser warnings can include raw feed data and local paths. Keep the scope
    # through event extraction, which can also resolve time zones or decode fields.
    with warnings.catch_warnings(action="ignore"):
        return _parse(data, changes)


def _parse(data: bytes, changes: bool) -> list[Event]:
    try:
        calendar, text = _calendar(data)
        parts = calendar.walk()
        events = [part for part in parts if part.name == "VEVENT"]
        invalid = [
            (n, event)
            for n, event in enumerate(events, 1)
            if event.errors and not (changes and all(name == "GEO" for name, _ in event.errors))
        ]
        if invalid:
            n, event = invalid[0]
            error = "GEO parser error" if event.errors[0][0] == "GEO" else "parser error"
            count = len(invalid)
            noun = "event" if count == 1 else "events"
            raise InputError(f"event {n} has a {error} ({count} {noun} with parser errors)")
        if any(part.errors for part in parts if not changes or part.name != "VEVENT"):
            raise InputError("expected one readable VCALENDAR without parser errors")
        if changes:
            zones = {
                part.tz_name: part.to_tz(lookup_tzid=False)
                for part in parts
                if part.name == "VTIMEZONE" and "TZID" in part
            }
            provider = TZP()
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
            release = _release_event(event, zones, provider) if changes else {}
            result.append(Event(n, str(uid), recurrence, signature, **release))
        # Keep the more specific existing diagnostics for already-invalid events.
        _check_component_boundaries(text)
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
    if any(field in event for field in RECURRENCE_FIELDS):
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


def _overlap_pairs(group):
    active = defaultdict(set)
    endings = []
    for event in sorted(group, key=lambda candidate: candidate.start):
        while endings and endings[0][0] <= event.start:
            _, number, uid = heappop(endings)
            active[uid].remove(number)
            if not active[uid]:
                del active[uid]
        # Every remaining interval overlaps. Group by UID so that even many
        # simultaneous events with the same UID cost no pairwise comparisons.
        for uid, numbers in active.items():
            if uid != event.uid:
                for number in numbers:
                    if number < event.number:
                        yield number, event.number
                    else:
                        yield event.number, number
        active[event.uid].add(event.number)
        heappush(endings, (event.end, event.number, event.uid))


def audit_overlaps(data: bytes) -> dict:
    groups = defaultdict(list)
    excluded = dict.fromkeys(("timed", "recurring", "cancelled", "invalid"), 0)
    # As in parse(), silence only the calendar-reading phase, not CLI diagnostics.
    with warnings.catch_warnings(action="ignore"):
        calendar, text = _calendar(data)
        _check_component_boundaries(text)
        events = calendar.walk("VEVENT")
        for n, event in enumerate(events, 1):
            candidate = _all_day_event(event, n)
            if isinstance(candidate, str):
                excluded[candidate] += 1
            else:
                groups[candidate.summary].append(candidate)

    issues = []
    for group in groups.values():
        for a, b in _overlap_pairs(group):
            issues.append({"kind": "overlap", "refs": [[1, a], [1, b]]})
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
            key = event.identity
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


def _history_directory(path: Path) -> Path:
    return next((parent for parent in path.parents if parent.is_dir()), path)


def _versions(path: Path, ref: str | None, *, timestamps: bool = False):
    """Yield the working copy and committed versions of one file, newest first."""
    candidate = None
    if ref is None:
        try:
            candidate = path.read_bytes()
        except OSError:
            raise InputError("input 1 cannot be read; check the path and read permissions") from None
    directory = _history_directory(path)
    repository = _git(directory, "rev-parse", "--is-bare-repository", "--absolute-git-dir")
    if repository.returncode:
        raise InputError("input 1 is not in a Git repository")
    bare, _, git_dir = repository.stdout.partition(b"\n")
    if bare == b"true":
        directory = Path(os.fsdecode(git_dir.removesuffix(b"\n")))
        name = Path(os.path.relpath(path, directory)).as_posix()
    else:
        name = f"./{path.relative_to(directory).as_posix()}"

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
        yield "worktree", candidate, None
    if commit is None:
        return

    # Each step on the first-parent chain is a state the branch actually had.
    log = _git(
        directory,
        "log",
        "--first-parent",
        "--diff-filter=d",
        "--format=%H %ct" if timestamps else "--format=%H",
        commit,
        "--",
        name,
    )
    if log.returncode:
        raise InputError("the Git history of input 1 cannot be read")
    previous = None
    for line in log.stdout.decode("ascii").splitlines():
        revision, _, stamp = line.partition(" ")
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
        yield revision, data, int(stamp) if timestamps else None


def _at_or_after(value, reference):
    kind = _time_type(value)
    if kind == "date":
        return value >= reference.date()
    if kind == "floating":
        return value >= reference.replace(tzinfo=None)
    return kind == "zoned" and value >= reference


def _upcoming(event, reference):
    if event.until is not None:
        return _at_or_after(event.until, reference)
    if (
        event.recurring
        and not event.recurrence
        and (event.start is not None or event.unresolved_start_timezone)
    ):
        return True  # Unbounded master.
    return _at_or_after(event.start, reference)


def _release_changes(old, new, inputs, rekeyed, reference):
    before = Counter(event.identity for event in old)
    after = {event.identity: event for event in new}
    after_counts = Counter(event.identity for event in new)
    paired = {old[refs[0][1] - 1].identity for refs in rekeyed}
    upcoming = set()
    missing, offsets = {}, defaultdict(list)
    eligible = type_changes = unjudged = 0
    older, newer = inputs
    for event in old:
        if event.cancelled:
            continue
        if event.until is UNKNOWN_RECURRENCE:
            unjudged += 1
            continue
        if not _upcoming(event, reference):
            continue
        key = event.identity
        upcoming.add(key)
        other = after.get(key)
        if other is None:
            if key not in paired:
                missing.setdefault(key, event.number)
            continue
        if (
            event.recurring
            or other.recurring
            or other.cancelled
            or before[key] != 1
            or after_counts[key] != 1
        ):
            continue
        kind = _time_type(event.start)
        other_kind = _time_type(other.start)
        if kind is None or other_kind is None:
            continue
        if kind != other_kind:
            type_changes += 1
            continue
        eligible += 1
        delta = other.start - event.start
        if delta:
            unit, amount = (
                ("days", delta.days)
                if kind == "date"
                else ("seconds", int(delta.total_seconds()))
            )
            offsets[unit, amount].append([[older, event.number], [newer, other.number]])

    issues = []
    if missing and (
        len(missing) == len(upcoming)
        or (
            len(missing) >= MISSING_MIN
            and len(missing) * 100 >= len(upcoming) * MISSING_PERCENT
        )
    ):
        issues.extend(
            {"kind": "missing", "inputs": inputs, "refs": [[older, number]]}
            for number in missing.values()
        )
    for offset, pairs in sorted(offsets.items()):
        if len(pairs) >= SHIFTED_MIN and len(pairs) * 100 >= eligible * SHIFTED_PERCENT:
            issues.extend({"kind": "shifted", "refs": pair, "offset": offset} for pair in pairs)
    return {
        "upcoming": len(upcoming),
        "missing": len(missing),
        "recurrences_not_judged": unjudged,
        "shift_eligible": eligible,
        "value_type_changes": type_changes,
    }, issues


def _accept_entries(path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        raise InputError("accept file cannot be read") from None
    entries = []
    for number, line in enumerate(lines, 1):
        prefix = line.partition("#")[0].strip()
        if prefix:
            if not re.fullmatch(rf"[0-9a-f]{{{FINGERPRINT_LENGTH},64}}", prefix):
                raise InputError(f"malformed fingerprint on accept file line {number}")
            entries.append(prefix)
    return entries


def _encoded_identity(identity):
    uid, recurrence = identity
    return uid, [(p.hex(), v.hex()) for p, v in recurrence]


def _digest(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode("ascii")).hexdigest()


def _fingerprint(kind, affected):
    return _digest([kind, sorted(affected)])


def _replacement_snapshot(data):
    # Use source content lines, not parsed property values: the parser can
    # normalize or discard details (for instance a malformed GEO value).
    # Input validation has already checked these same component boundaries.
    text = FOLD.sub(b"", data).decode("utf-8-sig")
    stack = [("", [], [])]
    for line in Contentlines.from_ical(text):
        name = _content_name(line)
        boundary = _component_boundary(line, name)
        if boundary is None:
            if line and name not in REPLACEMENT_BOOKKEEPING:
                stack[-1][1].append(line)
        elif boundary[0] == "BEGIN":
            stack.append((line, [], []))
        else:
            begin, body, events = stack.pop()
            component = _digest([begin, body, sorted(events), line])
            parent = stack[-1]
            if boundary[1] == "VEVENT":
                parent[2].append(component)
            else:
                parent[1].append([component])  # Distinct from a raw content line.
    _, body, events = stack.pop()
    return _digest([body, sorted(events)])


def _replacement_fingerprint(path, old, new):
    try:
        scope = os.path.relpath(path)
    except ValueError:  # A Windows path can be on a different drive.
        scope = os.path.abspath(path)
    return _digest([
        "replacement-v1", Path(scope).as_posix(), _replacement_snapshot(old), _replacement_snapshot(new)
    ])


def _uid_reuse(old, new, group):
    old_uids = {event.uid for event in old}
    new_uids = {event.uid for event in new}
    return sum(
        old[old_number - 1].uid in new_uids or new[new_number - 1].uid in old_uids
        for (_, old_number), (_, new_number) in (issue["refs"] for issue in group)
    )


def _possible_replacements(old, new, refs):
    # The first two signature fields are SUMMARY and DTSTART, with parameters.
    old_keys = Counter(event.signature[:2] for event in old if event.signature is not None)
    old_uids = {event.uid for event in old}
    new_keys = defaultdict(list)
    for event in new:
        if event.signature is not None:
            new_keys[event.signature[:2]].append(event)
    count = 0
    for _, number in refs:
        event = old[number - 1]
        if event.signature is None:
            continue
        key = event.signature[:2]
        candidates = new_keys.get(key, ())
        if old_keys[key] == len(candidates) == 1:
            candidate = candidates[0]
            if not candidate.cancelled and candidate.uid not in old_uids:
                count += 1
    return count


def _finding_inputs(issue):
    return tuple(issue.get("inputs") or dict.fromkeys(i for i, _ in issue["refs"]))


def _group_findings(issues, feeds, entries, *, replacement=None):
    groups = defaultdict(list)
    for issue in issues:
        groups[issue["kind"], _finding_inputs(issue)].append(issue)
    result = []
    for (kind, inputs), group in groups.items():
        affected, refs = [], []
        for issue in group:
            refs.extend(issue["refs"])
            identities = [feeds[i - 1][n - 1].identity for i, n in issue["refs"]]
            if kind == "rekeyed":
                affected.append(tuple(map(_encoded_identity, identities)))
            elif kind == "shifted":
                affected.append((_encoded_identity(identities[0]), issue["offset"]))
            else:
                # Duplicate has two refs to the same identity. Count it once per finding.
                affected.append(_encoded_identity(identities[0]))
        item = {
            "kind": kind,
            "inputs": list(inputs),
            "count": len(group),
            "refs": refs,
            "fingerprint": _fingerprint(kind, affected),
            "accepted": False,
        }
        if kind == "shifted":
            offsets = Counter(issue["offset"] for issue in group)
            item["offsets"] = [
                {"unit": unit, "offset": amount, "count": count}
                for (unit, amount), count in sorted(offsets.items())
            ]
        elif kind == "rekeyed":
            old, new = (feeds[i - 1] for i in inputs)
            if reused := _uid_reuse(old, new, group):
                item["uid_reuse"] = reused
        elif kind == "missing":
            old, new = (feeds[i - 1] for i in inputs)
            if replacements := _possible_replacements(old, new, refs):
                item["possible_replacements"] = replacements
        result.append(item)
    candidates = result if replacement is None else [*result, replacement]
    fingerprints = sorted({item["fingerprint"] for item in candidates}) if entries else []
    accepted = set()
    unmatched = 0
    for prefix in entries:
        i = bisect_left(fingerprints, prefix)
        if i == len(fingerprints) or not fingerprints[i].startswith(prefix):
            unmatched += 1
            continue
        # Distinct digests sharing a prefix are adjacent in sorted order.
        if i + 1 < len(fingerprints) and fingerprints[i + 1].startswith(prefix):
            raise InputError("ambiguous fingerprint prefix in accept file")
        accepted.add(fingerprints[i])
    for item in candidates:
        item["accepted"] = item["fingerprint"] in accepted
    return result, unmatched


def audit_history(
    path: Path,
    revisions: int = 10,
    ref: str | None = None,
    *,
    changes: bool = False,
    accept: Path | None = None,
    now: datetime | None = None,
) -> dict:
    """Compare consecutive usable versions of a feed stored in Git."""
    if revisions < 2:
        raise InputError("--revisions must be at least 2")
    entries = _accept_entries(accept) if accept is not None else ([] if changes else None)
    labels, feeds, skipped = [], [], 0
    times, newest = [], []
    for label, data, stamp in _versions(path, ref, timestamps=changes):
        try:
            events = parse(data, changes=changes)
            if not events:
                raise InputError("contains no VEVENTs")
        except InputError as exc:
            if not feeds:
                raise InputError(f"newest version of input 1: {exc}") from None
            skipped += 1
            continue
        labels.append(label)
        feeds.append(events)
        if changes:
            if len(newest) < 2:
                newest.append(data)
            times.append(
                datetime.fromtimestamp(stamp, UTC)
                if stamp is not None
                else (now or _utc_now()).astimezone(UTC)
            )
        if len(feeds) == revisions:
            break
    if not feeds:
        raise InputError("input 1 has no versions at this commit")
    if len(feeds) < 2:
        directory = _history_directory(path)
        shallow = _git(directory, "rev-parse", "--is-shallow-repository")
        if shallow.stdout.strip() == b"true":
            raise InputError(
                "a shallow clone hides earlier versions of input 1, fetch the full history first"
            )

    pairs = (
        (newer + 1, newer, times[newer - 1] if changes else None)
        for newer in range(1, len(feeds))
    )
    return {
        "mode": "history",
        "revisions": labels,
        "skipped_versions": skipped,
        **_audit_snapshots(
            feeds, pairs, changes, entries,
            replacement_source=(path, newest[1], newest[0]) if len(newest) == 2 else None,
        ),
    }


def _audit_snapshots(feeds, pairs, changes, entries, *, replacement_source=None):
    """Audit parsed feeds and (older, newer, cutoff) triples with one-based indices."""
    issues = []
    for index, events in enumerate(feeds, 1):
        for issue in audit("unique", [events])["issues"]:
            refs = [[index, number] for _, number in issue["refs"]]
            issues.append({"kind": "duplicate", "refs": refs})
        if changes:
            for kind, attribute in (
                ("geo", "bad_geo"),
                ("undefined_timezone", "undefined_timezone"),
            ):
                issues.extend(
                    {"kind": kind, "refs": [[index, event.number]]}
                    for event in events
                    if getattr(event, attribute)
                )
    comparisons = []
    for older, newer, cutoff in pairs:
        old, new = feeds[older - 1], feeds[newer - 1]
        inputs = [older, newer]
        result = audit("stable", [old, new], uid_counts=True)
        rekeyed = [issue["refs"] for issue in result["issues"] if issue["kind"] == "rekeyed"]
        for (_, a), (_, b) in rekeyed:
            issues.append({"kind": "rekeyed", "refs": [[older, a], [newer, b]]})
        comparisons.append(
            {
                "inputs": inputs,
                "compared": result["compared"],
                "rekeyed": len(rekeyed),
                "ambiguous_groups": result["ambiguous_groups"],
                "excluded_events": result["excluded_events"],
                "uid_counts": result["uid_counts"],
            }
        )
        if changes:
            counts, findings = _release_changes(old, new, inputs, rekeyed, cutoff)
            comparisons[-1]["changes"] = counts
            issues.extend(findings)
    report = {
        "events": [len(events) for events in feeds],
        "comparisons": comparisons,
        "issues": issues,
    }
    if changes:
        report["unresolved_start_timezones"] = [
            sum(event.unresolved_start_timezone for event in events) for events in feeds
        ]
        report["iana_timezones_without_definition"] = [
            sum(event.iana_timezone_without_definition for event in events) for events in feeds
        ]
    if entries is not None:
        replacement = None
        if replacement_source is not None:
            latest = comparisons[0]
            if not _has_comparison_evidence(latest, issues, latest["inputs"]):
                replacement = {"fingerprint": _replacement_fingerprint(*replacement_source)}
                report["replacement"] = replacement
        report["issues"], report["unmatched_accept_entries"] = _group_findings(
            issues, feeds, entries, replacement=replacement
        )
    return report


def _utc_now():
    return datetime.now(UTC)


def _parse_release_snapshot(data):
    last_line = next((line for line in reversed(data.splitlines()) if line.strip()), b"")
    if last_line.upper() != b"END:VCALENDAR":
        raise InputError("could not parse calendar: expected a final END:VCALENDAR line")
    events = parse(data, changes=True)
    if not events:
        raise InputError("contains no VEVENTs")
    return events, data


def _audit_files(paths, *, uid_counts, accept):
    if len(paths) != 2:
        raise InputError("use stable with exactly two feeds")
    cutoff = _utc_now()
    entries = _accept_entries(accept) if accept is not None else []
    (old, old_data), (new, new_data) = (
        _read_input(path, i, _parse_release_snapshot) for i, path in enumerate(paths, 1)
    )
    report = _audit_snapshots(
        [old, new], [(1, 2, cutoff)], True, entries, replacement_source=(paths[1], old_data, new_data)
    )
    (pair,) = report.pop("comparisons")
    keys = ["compared", "ambiguous_groups", "excluded_events", "changes"]
    if uid_counts:
        keys.append("uid_counts")
    return {"mode": "stable", **report, **{key: pair[key] for key in keys}}


def _has_comparison_evidence(pair, issues, inputs):
    counts = pair.get("changes", {})
    inputs = tuple(inputs)
    return (
        pair["compared"]
        or counts.get("shift_eligible")
        or counts.get("value_type_changes")
        or any(_finding_inputs(item) == inputs for item in issues)
    )


def _inconclusive_reason(report, *, compare_files, allow_first):
    if report.get("replacement", {}).get("accepted"):
        return None
    if report["mode"] == "history":
        if not report["comparisons"]:
            return None if allow_first else "no_earlier_version"
        latest = report["comparisons"][0]
        if not _has_comparison_evidence(latest, report["issues"], latest["inputs"]):
            return "no_comparable_events"
    elif compare_files:
        if not _has_comparison_evidence(report, report["issues"], [1, 2]):
            return "no_comparable_events"
    elif report["mode"] == "stable" and not report["compared"]:
        return "no_comparable_events"
    elif report["mode"] == "overlaps":
        if report["excluded_events"]["invalid"]:
            return "invalid_events"
        if report["eligible_events"] < 2:
            return "too_few_eligible_events"
    return None


def _render_changes(counts):
    return (
        f"upcoming {counts['upcoming']} | missing candidates {counts['missing']}"
        f" | shift eligible {counts['shift_eligible']}"
        f" | value type changes {counts['value_type_changes']}"
        f" | older recurrences with unknown upcoming status {counts['recurrences_not_judged']}"
    )


def _render_groups(report, scope, labels):
    for item in report["issues"]:
        inputs = " -> ".join(labels[i - 1] for i in item["inputs"])
        prefix = item["fingerprint"][:FINGERPRINT_LENGTH]
        row = f"{item['kind']} | {scope} {inputs} | count {item['count']} | {prefix}"
        if "offsets" in item:
            row += " | " + ", ".join(
                f"{offset['offset']:+d} {offset['unit']} ({offset['count']})"
                for offset in item["offsets"]
            )
        if "possible_replacements" in item:
            row += f" | possible replacements {item['possible_replacements']}"
        if "uid_reuse" in item:
            row += f" | UID reuse {item['uid_reuse']}"
        if item["accepted"]:
            row += " | accepted"
        yield row
    if report["unmatched_accept_entries"]:
        yield f"unmatched accept entries {report['unmatched_accept_entries']}"


def _render_replacement(report):
    replacement = report["replacement"]
    prefix = replacement["fingerprint"][:FINGERPRINT_LENGTH]
    if replacement["accepted"]:
        scope = " in the newest pair" if report["mode"] == "history" else ""
        return f"No events compared{scope}; replacement accepted | {prefix}"
    return (
        "Compare the new feed with the intended schedule. If the replacement is intended, "
        f"add {prefix} to the accept file."
    )


def _render_history(report: dict) -> str:
    versions = report["revisions"]
    findings = sum(
        item.get("count", 1) for item in report["issues"] if not item.get("accepted")
    )
    rows = [f"history | versions {len(versions)} | findings {findings}"]
    duplicates = dict.fromkeys(range(1, len(versions) + 1), 0)
    for issue in report["issues"]:
        if issue["kind"] == "duplicate":
            duplicates[issue["refs"][0][0]] += issue.get("count", 1)
    for index, (label, events) in enumerate(zip(versions, report["events"], strict=True), 1):
        row = f"{label[:12]:<12}  events {events} | duplicates {duplicates[index]}"
        if "unresolved_start_timezones" in report:
            unresolved = report["unresolved_start_timezones"][index - 1]
            row += f" | unresolved start time zones {unresolved}"
            iana = report["iana_timezones_without_definition"][index - 1]
            row += f" | IANA zones without definitions (events) {iana}"
        if index <= len(report["comparisons"]):
            result = report["comparisons"][index - 1]
            row += (
                f" | matched {result['compared']} | rekeyed {result['rekeyed']}"
                f" | ambiguous {result['ambiguous_groups']}"
            )
            if counts := result.get("changes"):
                row += " | " + _render_changes(counts)
        rows.append(row)
    if report["comparisons"]:
        rows.append("each version is compared with the one below it")
    else:
        rows.append("no earlier version to compare; only the newest version was checked")
        rows.append(
            "To compare releases, keep snapshots at this Git path or use stable --changes with two files."
        )
    if report["skipped_versions"]:
        rows.append(f"skipped versions {report['skipped_versions']} (empty or unreadable)")
    if "unmatched_accept_entries" in report:
        rows.extend(_render_groups(report, "versions", list(map(str, range(1, len(versions) + 1)))))
    if report.get("inconclusive_reason") == "no_comparable_events":
        rows.append("inconclusive: no comparable events in the newest pair")
    if "replacement" in report:
        rows.append(_render_replacement(report))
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
    if "changes" in report:
        findings = sum(item["count"] for item in report["issues"] if not item["accepted"])
        rows[0] = f"stable | OLD -> NEW events {report['events']} | findings {findings}"
        rows.append(_render_changes(report["changes"]))
        for index, label in enumerate(("OLD", "NEW")):
            unresolved = report["unresolved_start_timezones"][index]
            iana = report["iana_timezones_without_definition"][index]
            rows.append(
                f"{label} | unresolved start time zones {unresolved}"
                f" | IANA zones without definitions (events) {iana}"
            )
        rows.extend(_render_groups(report, "inputs", ("OLD", "NEW")))
    else:
        for item in report["issues"]:
            rows.append(
                item["kind"] + "  " + ", ".join(f"input {i} event {n}" for i, n in item["refs"])
            )
    if reason := report.get("inconclusive_reason"):
        explanation = {
            "no_comparable_events": "no comparable events in the two inputs",
            "invalid_events": "some events could not be checked because they are invalid",
            "too_few_eligible_events": "fewer than two eligible all-day events",
        }
        rows.append(f"inconclusive: {explanation[reason]}")
    if "replacement" in report:
        rows.append(_render_replacement(report))
    return "\n".join(rows)


def _read_input(path, index, parse_input):
    try:
        return parse_input(path.read_bytes())
    except OSError:
        raise InputError(f"input {index} cannot be read; check the path and read permissions") from None
    except InputError as exc:
        raise InputError(f"input {index}: {exc}") from None


def main(argv=None) -> int:
    try:
        try:
            return _main(argv)
        finally:
            sys.stdout.flush()
    except BrokenPipeError:
        # Prevent a second failure while Python flushes stdout during shutdown.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        return 2


class _ArgumentParser(argparse.ArgumentParser):
    def print_help(self, file=None):
        # argparse may swallow OSError on an unbuffered write.
        (sys.stdout if file is None else file).write(self.format_help())


def _main(argv) -> int:
    parser = _ArgumentParser(description=__doc__)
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
    parser.add_argument(
        "--changes", action="store_true", help="check release changes in history"
    )
    parser.add_argument(
        "--accept", type=Path, metavar="FILE", help="accept listed history findings"
    )
    args = parser.parse_args(argv)
    compare_files = args.mode == "stable" and args.changes
    try:
        if args.mode != "history":
            for option, used in (
                ("--revisions", args.revisions is not None),
                ("--ref", args.ref is not None),
                ("--allow-first", args.allow_first),
                ("--changes", args.changes and not compare_files),
                ("--accept", args.accept is not None and not compare_files),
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
            report = audit_history(
                args.files[0], revisions, args.ref, changes=args.changes, accept=args.accept
            )
        elif args.mode == "overlaps":
            if len(args.files) != 1:
                raise InputError("use overlaps with exactly one feed")
            report = _read_input(args.files[0], 1, audit_overlaps)
        elif compare_files:
            report = _audit_files(args.files, uid_counts=args.uid_counts, accept=args.accept)
        else:
            feeds = [_read_input(path, i, parse) for i, path in enumerate(args.files, 1)]
            report = audit(args.mode, feeds, uid_counts=args.uid_counts)
    except InputError as exc:
        print(f"ical-uid-audit: {exc}", file=sys.stderr)
        return 2
    findings = any(not item.get("accepted") for item in report["issues"])
    if not findings and (reason := _inconclusive_reason(
        report, compare_files=compare_files, allow_first=args.allow_first
    )):
        report["inconclusive_reason"] = reason
    if args.json:
        print(json.dumps({"format_version": FORMAT_VERSION, **report}, sort_keys=True))
    else:
        print(render(report))
    status = 2 if "inconclusive_reason" in report else int(findings)
    # The composite action opens this private descriptor separately from the report.
    if (
        status == 0
        and args.mode == "history"
        and not report["comparisons"]
        and os.environ.get("ICAL_UID_AUDIT_ACTION_STATUS_FD") == "3"
    ):
        os.write(3, b"single-version\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
