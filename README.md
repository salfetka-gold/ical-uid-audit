# ical-uid-audit

Catch two mistakes before publishing generated calendar feeds. A combined calendar can reuse IDs from another feed by accident. A generator update can also give existing events new IDs, breaking continuity for subscribers.

This command-line tool checks local iCalendar files. Its reports identify each event by its input number and position in that file. They omit event titles, paths and UIDs.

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

## Choose a check

| Mode | Inputs | Findings |
| --- | --- | --- |
| `disjoint` | Two or more independent feeds | A UID occurs in multiple feeds. One finding per shared UID. |
| `stable` | Old and new snapshots of one feed | A uniquely matching event changed its UID. |

Both checks report repeated pairs of UID and RECURRENCE-ID inside a snapshot. Recurrence exceptions can use the series UID when their recurrence IDs differ. See [RFC 5545 on UID](https://datatracker.ietf.org/doc/html/rfc5545#section-3.8.4.7) and [RECURRENCE-ID](https://datatracker.ietf.org/doc/html/rfc5545#section-3.8.4.4).

Use `disjoint` only if your publishing policy requires independent IDs. Mirrors, shared events and intentionally filtered views may legitimately carry the same UID. A finding calls for review.

### How stable matching works

The key uses the parsed summary, start, end, duration, location, recurrence identifier, recurrence rules, recurrence dates, exclusions and status, including parameters such as TZID. DTSTAMP is ignored. Both snapshots must contain exactly one event for that key. Changed details can prevent a match. Unchanged details can also describe different events.

Reports count matching pairs, ambiguous groups shared by both snapshots and entries excluded for missing summary or start. Review the matched count. Additions, deletions, different representations of equivalent times and expanded recurrences are outside this check. Only VEVENTs are inspected. Use a separate validator for full RFC compliance.

## CI

```sh
ical-uid-audit stable last-release.ics candidate.ics --json > audit.json
```

Exit status 0 means no findings, 1 means review the findings, and 2 means invalid input or an inconclusive comparison with no unique matches and no duplicate findings. On input errors the CLI writes to stderr. In JSON, `refs` contains one-based pairs `[input, event]`. The first VEVENT in the second file is `[2, 1]`.

## Contributing

Run `python -m unittest discover -s tests -v`. Please include a minimal synthetic calendar and the expected finding when reporting a bug. Avoid posting real appointments or subscription URLs. Useful cases include recurrence exceptions, calendar export changes and time-zone round trips. Keep changes focused and explain which false alarm or missed result they address.

Released under the [MIT license](LICENSE). Uses the [icalendar](https://icalendar.readthedocs.io/) parser.

## Real exporter example

With this tool and the [holidays library](https://github.com/vacanza/holidays) installed in one environment, run `python examples/check_holidays.py`. It compares 2026 US holidays to the US + NYSE calendar, then reverses the operands and checks for stable identifiers.

On [this upstream revision](https://github.com/vacanza/holidays/tree/e539db2905df51be872f786de186c4d520653918) the first check reports 12 shared UIDs. A local change that includes both country and market in the exporter’s identifier prefix brings that count to zero. All 13 events in the combined calendar keep their new identifiers when the operands are reversed. This example assumes the two subscriptions should be independent.
