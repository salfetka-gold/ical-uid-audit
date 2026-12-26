# ical-uid-audit

Calendar apps use an event's UID to recognize it across updates. If your exporter gives an existing event a new UID, subscribers may see it as a new event.

## Check a feed in GitHub Actions

Add the audit step to your publishing job on a Linux or macOS runner. Check out the full history and use a path relative to the checkout.

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 0
    persist-credentials: false
- uses: salfetka-gold/ical-uid-audit@v0.6.0
  with:
    files: dist/calendar.ics
```

To check an unpublished candidate, check out the publishing branch, generate the feed in that checkout before running the audit, and omit the audit action's `ref` input. The action compares the newest version with the previous usable version and writes a report to the job summary. The job only needs `contents: read` permission.

## Check Git history locally

With [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer, run this from the root of the repository that holds your feed:

```sh
uvx --from 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v0.6.0/ical_uid_audit-0.6.0-py3-none-any.whl' \
  ical-uid-audit history --revisions 2 -- dist/calendar.ics
```

```text
history | versions 2 | findings 1
worktree      events 2 | duplicates 0 | matched 2 | rekeyed 1 | ambiguous 0
80bdcc2f19ce  events 2 | duplicates 0
each version is compared with the one below it
```

Here, one of the two matching events changed its UID. The first run downloads the tool and its dependencies. The check reads calendars locally. Reports omit event titles, UIDs, dates, coordinates and paths. They can show commit IDs, event positions, counts, shift offsets and fingerprints.

- Exit 0 means the check passed. Exit 1 means there are findings. Exit 2 means invalid input or an inconclusive comparison.
- To check an uncommitted candidate locally, generate it in a checkout of the publishing branch and omit `--ref`. `history` compares the working file with the last usable committed version, even if the file was deleted at `HEAD` and the candidate matches an older version. If the working file matches `HEAD` (ignoring CRLF/LF differences), `history` compares the committed version with the previous usable version instead.
- Use `--ref origin/gh-pages` (or the action's `ref` input) only to audit versions already committed to a branch or commit available locally. This ignores the working copy and exits 2 if the file is absent at the selected commit.
- Each pair compares consecutive usable versions on the first-parent history. Older empty or unreadable versions are skipped. The newest version must be usable. Renames are not followed. By default, with no findings, the check is inconclusive if the newest pair has no unique matches.
- A shallow clone can hide the previous version. If `history` cannot find two usable versions in a shallow clone, it exits 2 rather than treating the file as a first publication. Use `fetch-depth: 0` in Actions or `git fetch --unshallow` locally.
- On a first publication, the action still checks for duplicate identities and, with release checks enabled, unusable coordinates. If there are no findings, it passes and reports that there is no earlier version. The CLI requires `--allow-first` for that pass.
- An intentional migration stays visible, even if accepted, until the affected versions leave the revision window. The CLI checks up to 10 usable versions by default. Set `--revisions N` to change the window.

For several feeds, use a YAML `files: |` block with one path per line. Spaces in names work and blank lines are ignored. The action checks every feed and numbers the reports.

Any exit 2 takes priority over findings. Set `fail-on-findings: 'false'` to warn on findings without failing. Invalid or inconclusive checks still fail. Use the `revisions` input to check more than two usable versions.

Set `changes: 'true'` to check for release changes. Only `'true'` and `'false'` are valid. The default is `'false'`. The `accept` input defaults to empty. Set it to one file path relative to the checkout. The same file is used for all feeds, and unmatched entries are counted separately for each feed.

The `python` input defaults to `python3` and must point to Python 3.11 or newer. The action installs into a private virtual environment without changing `PATH`.

For a pip install that verifies the wheel's SHA-256 hash, and for publishing examples, see [Check a feed before publishing](examples/check-before-publishing.md).

## Check what a release changes

Add `--changes` to `history`. The cutoff is the newer version's Git committer time, or the current time for a working copy. The check looks at old start times at or after the cutoff. It uses the UTC date for all-day events and the UTC clock without a zone for floating times.

- `missing` flags loss of every upcoming identity, or loss of at least 5 and at least 25% of upcoming identities. Identity means UID and RECURRENCE-ID. Old cancellations and past events do not count. Events paired as `rekeyed` are not missing.
- `shifted` flags a nonzero offset shared by at least 3 and at least 25% of the comparable upcoming pairs with the same identity. Pairs must be unique, non-recurring and not cancelled. Zoned times are compared as instants using the feed's VTIMEZONE when present. At a clock change, a repeated time means its first occurrence and a skipped time uses the offset before the change. Floating times use wall time, and DATE values use whole days. Equivalent instants are not shifts. Changes of value type are counted but not compared.
- `geo` flags events with unusable coordinates in any audited version. An event with only GEO parser errors does not stop the rest of the audit. Other parser errors and an empty newest version are still errors.

Recurrences are not expanded. An unbounded RRULE counts as upcoming even if its start time zone cannot be resolved. For a rule with `UNTIL`, the check uses that limit when it can be compared. Rules with `COUNT` and schedules that cannot be judged without expansion are counted but not judged. The report counts events with unresolved start time zones in each version. Those starts are not used to judge whether an event is upcoming or shifted. `--changes` can conclude a comparison from comparable upcoming identities even when no stable signatures match.

### Accept an intentional change

Here a synthetic feed removes its only upcoming event and keeps a past entry. From this project's checkout, with the CLI installed, create a separate demo repository:

```sh
git init release-demo
sed 's/20260102/20990102/' examples/combined.ics > release-demo/sample.ics
git -C release-demo add sample.ics
git -C release-demo commit -m 'Publish synthetic baseline'
cp examples/base.ics release-demo/sample.ics
cd release-demo
ical-uid-audit history --changes --revisions 2 -- sample.ics
```

The command exits 1. Its finding line is:

```text
missing | versions 2 -> 1 | count 1 | e2d5f43acdd21ea712df
```

```sh
printf '%s\n' 'e2d5f43acdd21ea712df # intentional removal' > accept.txt
ical-uid-audit history --changes --revisions 2 --accept accept.txt -- sample.ics
```

The second run exits 0 and still shows the group:

```text
missing | versions 2 -> 1 | count 1 | e2d5f43acdd21ea712df | accepted
```

Use one lowercase hex fingerprint or prefix per line in the UTF-8 accept file. `#` starts a comment. Text prints the first 20 hex characters of the SHA-256 fingerprint. That is 80 bits, enough to make accidental prefix collisions very unlikely in an audit. JSON includes all 64 characters. Both formats show accepted groups. Unmatched entries do not fail the check. An unreadable file, malformed entry or ambiguous prefix exits 2.

Each fingerprint covers the kind and the following data, independent of event order, DTSTAMP, commit ID and feed path:

- `missing`: the removed identities.
- `shifted`: each shifted identity with its signed offset and unit (seconds or days).
- `rekeyed`: the directed pairs of old and new identities.
- `duplicate`: the repeated identity once for each extra occurrence in the version.
- `geo`: the identity of each affected event, not its coordinates.

`--accept` works without `--changes` for `rekeyed` and `duplicate`. It does not enable the release checks by itself.

## Other modes

| Mode | Inputs | Findings |
| --- | --- | --- |
| `disjoint` | Two or more independent feeds | A UID occurs in multiple feeds. One finding per shared UID. |
| `stable` | Old and new snapshots of one feed | A uniquely matching event changed its UID. |
| `unique` | One feed | A UID and RECURRENCE-ID pair occurs more than once. |
| `overlaps` | One feed | Two non-recurring all-day events have different UIDs, the same summary and intersecting date ranges. One finding per pair. |

The `unique`, `disjoint` and `stable` checks report repeated pairs of UID and RECURRENCE-ID inside a snapshot. This includes repeated UIDs among events without a RECURRENCE-ID. Each duplicate finding refers to the first occurrence and one later occurrence of the same pair. `unique` checks identity even when other event details differ, such as two listings of a match with different broadcast details. Review both entries before merging or removing either. Recurrence exceptions can use the series UID when their recurrence IDs differ. See [RFC 5545 on UID](https://datatracker.ietf.org/doc/html/rfc5545#section-3.8.4.7) and [RECURRENCE-ID](https://datatracker.ietf.org/doc/html/rfc5545#section-3.8.4.4).

Use `disjoint` only if your publishing policy requires independent IDs. Mirrors, shared events and intentionally filtered views may legitimately carry the same UID. A finding calls for review.

Use `stable before.ics after.ics --uid-counts` to compare two exports of the same feed without Git history. Use `unique calendar.ics` to check a single snapshot for duplicate identities.

### Try the examples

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

### How stable matching works

The key uses the parsed summary, start, end, duration, location, recurrence identifier, recurrence rules, recurrence dates, exclusions and status, including parameters such as TZID. DTSTAMP is ignored. Both snapshots must contain exactly one event for that key. Changed details can prevent a match. Unchanged details can also describe different events.

Reports count matching pairs, ambiguous groups shared by both snapshots and entries excluded for missing summary or start. Review the matched count. Matching pairs does not classify additions, deletions, different representations of equivalent times or expanded recurrences. `history` uses the same matching rules for each pair. Only VEVENTs are inspected. Use a separate validator for full RFC compliance.

With `stable --uid-counts`, reports also count unique VEVENT UIDs in the first and second snapshots (`before`, `after`), UIDs present only in the second (`added`), only in the first (`removed`) and in both (`retained`). JSON includes a `uid_counts` object with these five integer fields. Recurrence exceptions and repeated events with the same UID count once per snapshot. All parsed VEVENTs with valid UIDs contribute, even when matching excludes them. Changing a detail such as DTEND can prevent a match while the UID remains retained. UID counts describe snapshot membership. They cannot establish whether an event was deleted, recreated or reimported.

### How overlaps matching works

The check compares exact parsed SUMMARY text and different UIDs within one VCALENDAR. Each event must have an all-day DTSTART (a DATE value) and a valid effective end. DTEND is exclusive, so an event that ends on the day the next begins does not overlap it. With a DURATION of positive whole days, the effective end is calculated from DTSTART. With neither DTEND nor DURATION, the event lasts one day. Both identical ranges and partially overlapping ranges can yield findings.

Results suggest pairs for review because independent events may legitimately use the same summary and dates. The original feed is read-only. Reports give the total and eligible VEVENT counts along with the excluded counts for timed events, recurring events or exceptions, cancelled events, and invalid events. Invalid events include missing or repeated required fields, parser errors and invalid all-day ranges. The check skips events in those categories and does not expand recurrences or validate all iCalendar properties.

## JSON reports and diagnostics

```sh
ical-uid-audit history --revisions 2 --json -- dist/calendar.ics > history-audit.json
ical-uid-audit stable last-release.ics candidate.ics --uid-counts --json > audit.json
ical-uid-audit unique candidate.ics --json > unique-audit.json
ical-uid-audit overlaps candidate.ics --json > overlap-audit.json
```

For `unique`, an empty calendar or invalid identity input causes exit 2. The `stable` check is inconclusive when there are no unique matches and no duplicate findings. With `--uid-counts` it still prints a report for an inconclusive comparison, including when either calendar contains zero VEVENTs. UID counts alone do not change the findings or turn an inconclusive check into a pass. For `overlaps`, when there are no findings, fewer than two eligible events or any invalid events cause exit 2. The overlaps report is still printed so the exclusion counts are available.

On input errors the CLI writes to stderr. In JSON, `refs` contains one-based pairs `[input, event]`. The first VEVENT in the second file is `[2, 1]`. In `history`, inputs are versions numbered newest first. Its JSON report includes the full commit IDs and UID counts for each comparison.

With `--changes` or `--accept`, history groups `issues` by kind and adjacent comparison. `duplicate` and `geo` are grouped by version. Each group includes `inputs`, `count`, `refs`, `fingerprint` and `accepted`. `unmatched_accept_entries` counts entries that matched no group in that audit. With `--changes`, `unresolved_start_timezones` gives one count per version, in the same order as `events`.

When the parser can identify affected events, `disjoint`, `stable`, and `unique` report the input number, the position of the first affected VEVENT (starting at 1), and the number of affected events. For example, `input 1: event 3 has a GEO parser error (2 events with parser errors)` means you should check the coordinates of the third event first. The diagnostic omits paths, property values, and raw parser messages. Other parsing failures can still produce a file-level error.

## Contributing

This project is directed by @salfetka-gold and developed with AI coding agents. Every finding type is covered by regression tests.

Run `python -m unittest discover -s tests -v`. Please include a minimal synthetic calendar and the expected finding when reporting a bug. Avoid posting real appointments or subscription URLs. Useful cases include recurrence exceptions, calendar export changes and time-zone round trips. Keep changes focused and explain which false alarm or missed result they address.

Released under the [MIT license](LICENSE). Uses the [icalendar](https://icalendar.readthedocs.io/) parser.

## Real exporter example

With this tool and the [holidays library](https://github.com/vacanza/holidays) installed in one environment, run `python examples/check_holidays.py`. It compares 2026 US holidays to the US + NYSE calendar, then reverses the operands and checks for stable identifiers.

On [this upstream revision](https://github.com/vacanza/holidays/tree/e539db2905df51be872f786de186c4d520653918) the first check reports 12 shared UIDs. A local change that includes both country and market in the exporter’s identifier prefix brings that count to zero. All 13 events in the combined calendar keep their new identifiers when the operands are reversed. This example assumes the two subscriptions should be independent.
