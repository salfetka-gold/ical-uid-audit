# ical-uid-audit

Catch identity mistakes before publishing generated calendar feeds. A combined calendar can reuse IDs from another feed by accident. A generator update can also give existing events new IDs, breaking continuity for subscribers. A single snapshot can contain repeated event identities or separate IDs for all-day events with the same summary and overlapping dates.

This command-line tool checks local iCalendar files. Its reports identify each event by its input number and position in that file. They omit event titles, paths, dates and UIDs.

## Check a single calendar before publishing

With [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer, run this in the directory containing your export.

```sh
uvx --from 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v0.4.1/ical_uid_audit-0.4.1-py3-none-any.whl#sha256=ffd90f3bd06e84fa012d9a545bb55d29401267b9d30cdf9f91529327a18d02ac' \
  ical-uid-audit unique calendar.ics
```

A `duplicate` points to two events with the same UID and recurrence identifier. For example, two listings of a match might carry different broadcast details. Review both entries before merging or removing either. A series and its individual exceptions may share a UID when their recurrence identifiers differ. The command checks one file without a previous snapshot.

## Check two exports without cloning this repository

Save two exports of the same feed as `before.ics` and `after.ics`. With [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer, run this from the directory containing the files.

```sh
uvx --from 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v0.4.1/ical_uid_audit-0.4.1-py3-none-any.whl#sha256=ffd90f3bd06e84fa012d9a545bb55d29401267b9d30cdf9f91529327a18d02ac' \
  ical-uid-audit stable before.ics after.ics --uid-counts
```

The first run downloads the tool and its dependencies. The check reads the calendars locally. A `rekeyed` finding means an otherwise matching event has a different UID. Review the two event positions before publishing. Exit codes are 0 for a completed check with no findings, 1 for findings and 2 for invalid input or an inconclusive comparison.

For a pip install and a GitHub Actions example, see [Check a feed before publishing](examples/check-before-publishing.md).

## Try the example

Use Python 3.11 or newer. From the project directory run these commands in a virtual environment.

```sh
python -m pip install .
ical-uid-audit disjoint examples/base.ics examples/combined.ics
```

The first event shares an identifier with the base calendar. The command exits with status 1.

```text
disjoint | events per input [1, 2] | findings 1
shared  input 1 event 1, input 2 event 1
```

The fixed feed separates the calendars. Comparing both versions also shows the cost of the correction.

```sh
ical-uid-audit disjoint examples/base.ics examples/fixed.ics
ical-uid-audit stable examples/combined.ics examples/fixed.ics --json
```

The first check passes. The second reports one rekeyed event and exits with status 1. For a planned migration, review the changes before replacing the baseline.

Add `--uid-counts` to the stable check to see how the sets of unique UIDs differ.

```sh
ical-uid-audit stable examples/combined.ics examples/fixed.ics --uid-counts
```

```text
stable | events per input [2, 2] | findings 1
matched pairs 2 | ambiguous groups 0 | missing summary/start 0
unique UIDs | before 2 | after 2 | added 1 | removed 1 | retained 1
rekeyed  input 1 event 1, input 2 event 1
```

Check for repeated event identities in a single feed.

```sh
ical-uid-audit unique examples/fixed.ics
```

The check exits with status 0 because each UID and RECURRENCE-ID pair is unique.

To look for overlapping all-day events in a single feed, run the synthetic example.

```sh
ical-uid-audit overlaps examples/overlaps.ics
```

```text
overlaps | events per input [4] | findings 2
eligible events 4 | excluded: timed 0, recurring 0, cancelled 0, invalid 0
overlap  input 1 event 1, input 1 event 2
overlap  input 1 event 3, input 1 event 4
```

The first pair has identical dates. The second pair starts on the same day and ends on different days. Both have different UIDs and produce an exit status of 1.

## Choose a check

| Mode | Inputs | Findings |
| --- | --- | --- |
| `disjoint` | Two or more independent feeds | A UID occurs in multiple feeds. One finding per shared UID. |
| `stable` | Old and new snapshots of one feed | A uniquely matching event changed its UID. |
| `unique` | One feed | A UID and RECURRENCE-ID pair occurs more than once. |
| `overlaps` | One feed | Two non-recurring all-day events have different UIDs, the same summary and intersecting date ranges. One finding per pair. |

The `unique`, `disjoint` and `stable` checks report repeated pairs of UID and RECURRENCE-ID inside a snapshot (including repeated UIDs among events without a RECURRENCE-ID). Each duplicate finding refers to the first occurrence and one later occurrence of the same pair. `unique` checks identity even when other event details differ. Recurrence exceptions can use the series UID when their recurrence IDs differ. See [RFC 5545 on UID](https://datatracker.ietf.org/doc/html/rfc5545#section-3.8.4.7) and [RECURRENCE-ID](https://datatracker.ietf.org/doc/html/rfc5545#section-3.8.4.4).

Use `disjoint` only if your publishing policy requires independent IDs. Mirrors, shared events and intentionally filtered views may legitimately carry the same UID. A finding calls for review.

### How stable matching works

The key uses the parsed summary, start, end, duration, location, recurrence identifier, recurrence rules, recurrence dates, exclusions and status, including parameters such as TZID. DTSTAMP is ignored. Both snapshots must contain exactly one event for that key. Changed details can prevent a match. Unchanged details can also describe different events.

Reports count matching pairs, ambiguous groups shared by both snapshots and entries excluded for missing summary or start. Review the matched count. Matching pairs does not classify additions, deletions, different representations of equivalent times or expanded recurrences. Only VEVENTs are inspected. Use a separate validator for full RFC compliance.

With `stable --uid-counts`, reports also count unique VEVENT UIDs in the first and second snapshots (`before`, `after`), UIDs present only in the second (`added`), only in the first (`removed`) and in both (`retained`). JSON includes a `uid_counts` object with these five integer fields. Recurrence exceptions and repeated events with the same UID count once per snapshot. All parsed VEVENTs with valid UIDs contribute, even when matching excludes them. Changing a detail such as DTEND can prevent a match while the UID remains retained. UID counts describe snapshot membership. They cannot establish whether an event was deleted, recreated or reimported.

### How overlaps matching works

The check compares exact parsed SUMMARY text and different UIDs within one VCALENDAR. Each event must have an all-day DTSTART (a DATE value) and a valid effective end. DTEND is exclusive, so an event that ends on the day the next begins does not overlap it. With a DURATION of positive whole days, the effective end is calculated from DTSTART. With neither DTEND nor DURATION, the event lasts one day. Both identical ranges and partially overlapping ranges can yield findings.

Results suggest pairs for review because independent events may legitimately use the same summary and dates. The original feed is read-only. Reports give the total and eligible VEVENT counts along with the excluded counts for timed events, recurring events or exceptions, cancelled events, and invalid events. Invalid events include missing or repeated required fields, parser errors and invalid all-day ranges. The check skips events in those categories and does not expand recurrences or validate all iCalendar properties.

## CI

```sh
ical-uid-audit stable last-release.ics candidate.ics --uid-counts --json > audit.json
ical-uid-audit unique candidate.ics --json > unique-audit.json
ical-uid-audit overlaps candidate.ics --json > overlap-audit.json
```

Exit status 0 means no findings, 1 means review the findings, and 2 means invalid input or an inconclusive comparison. For `unique`, an empty calendar or invalid identity input causes exit status 2. The `stable` check is inconclusive when there are no unique matches and no duplicate findings. With `--uid-counts` it still prints a report for an inconclusive comparison, including when either calendar contains zero VEVENTs. UID counts alone do not change the findings or turn an inconclusive check into a pass. For `overlaps`, when there are no findings, fewer than two eligible events or any invalid events cause exit status 2. The overlaps report is still printed so the exclusion counts are available. On input errors the CLI writes to stderr. In JSON, `refs` contains one-based pairs `[input, event]`. The first VEVENT in the second file is `[2, 1]`.

When the parser can identify affected events, `disjoint`, `stable`, and `unique` report the input number, the position of the first affected VEVENT (starting at 1), and the number of affected events. For example, `input 1: event 3 has a GEO parser error (2 events with parser errors)` means you should check the coordinates of the third event first. The diagnostic omits paths, property values, and raw parser messages. Other parsing failures can still produce a file-level error.

## Contributing

Run `python -m unittest discover -s tests -v`. Please include a minimal synthetic calendar and the expected finding when reporting a bug. Avoid posting real appointments or subscription URLs. Useful cases include recurrence exceptions, calendar export changes and time-zone round trips. Keep changes focused and explain which false alarm or missed result they address.

Released under the [MIT license](LICENSE). Uses the [icalendar](https://icalendar.readthedocs.io/) parser.

## Real exporter example

With this tool and the [holidays library](https://github.com/vacanza/holidays) installed in one environment, run `python examples/check_holidays.py`. It compares 2026 US holidays to the US + NYSE calendar, then reverses the operands and checks for stable identifiers.

On [this upstream revision](https://github.com/vacanza/holidays/tree/e539db2905df51be872f786de186c4d520653918) the first check reports 12 shared UIDs. A local change that includes both country and market in the exporter’s identifier prefix brings that count to zero. All 13 events in the combined calendar keep their new identifiers when the operands are reversed. This example assumes the two subscriptions should be independent.
