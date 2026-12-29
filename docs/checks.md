# What the checks do

| Mode | Inputs | Findings |
| --- | --- | --- |
| `unique` | One feed | `duplicate`: a UID and RECURRENCE-ID pair occurs more than once. |
| `disjoint` | At least two feeds | `shared`: one finding per UID occurring in more than one feed. Also checks each feed for duplicates. |
| `stable` | Before and after snapshots | `rekeyed`: a uniquely matching event changed its UID. Also checks each snapshot for duplicates. |
| `stable --changes` | Published and candidate snapshots, in that order | The same release checks as `history --changes`, without reading Git. |
| `overlaps` | One feed | `overlap`: a pair of non-recurring all-day events with different UIDs, identical summaries and intersecting date ranges. |
| `history` | One feed in Git | Checks for duplicates per version and rekeys between adjacent usable versions. Add `--changes` for the release checks below. |

An identity is the parsed UID and optional RECURRENCE-ID, including the latter's parameters. Recurrence exceptions can share a series UID when their recurrence IDs differ. Each duplicate finding points to the first occurrence and one later occurrence. Review both before merging or removing either. Use `disjoint` only when independent IDs are required; mirrors and filtered views can legitimately share UIDs.

## Matching snapshots

`stable` and `history` match each candidate key only if it occurs exactly once on each side. The key uses the parsed summary, start, end, duration, location, recurrence identifier, recurrence rules, recurrence dates, exclusions and status, including parameters. DTSTAMP does not count. Changed details can prevent a match; unchanged details can also describe different events. Check the match count before interpreting a pass. `--uid-counts` compares sets of UIDs, not identities or entries. No matching step expands recurrences.

In grouped `history` output (`--changes` or `--accept`) and `stable --changes` output, “UID reuse” counts rekeyed pairs whose old UID still occurs in the newer version or whose new UID already occurred in the older one. The hint does not prove a false match or change the result.

`overlaps` compares exact parsed SUMMARY text for non-cancelled all-day events. A non-cancelled, non-recurring event without a summary is invalid here, even if it is timed. DTEND is exclusive. DURATION, if used instead of DTEND, must be a positive number of whole days. With neither, the event lasts one day. Intersecting all-day events can be legitimate. The check reports pairs for review, not which entry to keep.

## Release checks

`history --changes` and `stable --changes` add four finding kinds:

- `missing`: every upcoming identity disappeared, or at least 5 and at least 25% disappeared. The older event must not be cancelled. Events paired as `rekeyed` are not missing. A possible replacement is not cancelled and has the same parsed `SUMMARY` and `DTSTART` (including parameters), unique among all entries in both versions, and a UID absent from the older version. The hint does not expand recurrences, prove the events are the same, or remove them from the finding.
- `shifted`: a nonzero common offset affects at least 3 and at least 25% of comparable upcoming pairs. Pairs must have the same unique identity in both versions and be non-recurring, non-cancelled and the same time type. The older start decides whether a pair is upcoming; the newer start may be before the cutoff. Whole dates use days; timed pairs use seconds. Floating times use wall time. Zoned times compare instants, using the version's own VTIMEZONE when present. For repeated clock times take the first occurrence; for gaps use the offset before the change.
- `geo`: unusable coordinates, including non-finite numbers and values outside latitude or longitude bounds. Parser errors limited to GEO on events are findings with `--changes`, not fatal input errors.
- `undefined_timezone`: a TZID on `DTSTART`, `DTEND`, `EXDATE`, `RDATE` or `RECURRENCE-ID` has neither a matching VTIMEZONE in that version nor an exact IANA name or link in `tzdata`. These are per-version findings, one per affected VEVENT regardless of how many references are bad. Names inferred by stripping a vendor prefix are not definitions. Time comparisons can still use a zone the parser infers from such a name, or from a Windows name such as `Eastern Standard Time`, even after you accept the finding. Define the zone in the feed if you do not want to rely on that. Events using an IANA name without a definition are counted separately and do not fail this check. They can resolve directly against IANA data, even though [RFC 5545](https://datatracker.ietf.org/doc/html/rfc5545#section-3.2.19) calls for definitions. If portability matters, include VTIMEZONE.

For comparisons, the cutoff is the newer Git version's committer time, or the current UTC time for a working candidate or two local snapshots. All-day events use the UTC cutoff date and floating times use the UTC clock without its zone. Unresolved starts cannot establish a shift or an upcoming start. An unbounded RRULE still counts as upcoming, and a comparable `UNTIL` can bound a series. `COUNT` and schedules that require expansion are counted but not judged. `unresolved_start_timezones` describes start-time resolution for comparisons, not all missing definitions.

Recurrence schedules are not compared. A series that moves by an hour, changes its interval or loses its `RRULE` under the same identity can pass. “older recurrences with unknown upcoming status” counts entries for which `missing` could not tell whether an occurrence is upcoming, so 0 does not mean that the schedules were compared.

Only VEVENTs are audited. Neither this check nor the others validate every iCalendar rule or prove that the feed contains every event from its source.

## Fix UIDs that change on every export

`rekeyed` means a matched event has a different UID. If this was not intentional, fix the generator rather than accepting a new fingerprint on each run. Reuse the UID already published for the same event if you can recover the mapping. For new events, derive the UID from a persistent source ID and a namespace you control, or generate it once and store it. Do not use a fresh random ID, an event's position, or a title or date that can change.

Set the UID explicitly: `event["UID"] = uid` in Python `icalendar`, `event.id(uid)` in JavaScript `ical-generator`, or `event.uid = uid` in Ruby `icalendar`. A bare Python `icalendar.Event()` leaves UID unset; `Event.new()` assigns a random UID if omitted. JavaScript `ical-generator` and Ruby `icalendar` also assign random UIDs to new events. Both libraries named `ics` default to random UIDs too: set `event.uid = uid` in Python or pass `uid` in each event's attributes in JavaScript.

Generate twice from unchanged source data and compare the snapshots; then compare the candidate against what subscribers actually downloaded. A deliberate one-time UID migration can still report `rekeyed` against the published copy. A pass after a rename or time change does not prove the edited event kept its UID: it may no longer match. Compare its exported UID by persistent source ID before and after the edit.

## Try the bundled examples

Run these from a checkout with the CLI installed:

| Command | Exit | Result |
| --- | ---: | --- |
| `ical-uid-audit disjoint examples/base.ics examples/combined.ics` | 1 | One shared UID. |
| `ical-uid-audit disjoint examples/base.ics examples/fixed.ics` | 0 | No shared UIDs. |
| `ical-uid-audit stable --uid-counts examples/combined.ics examples/fixed.ics` | 1 | One of two matching events was rekeyed. |
| `ical-uid-audit unique examples/fixed.ics` | 0 | No duplicate identities. |
| `ical-uid-audit overlaps examples/overlaps.ics` | 1 | Two overlapping pairs. |
