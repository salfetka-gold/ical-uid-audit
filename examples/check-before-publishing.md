# Check a feed before publishing

Use `unique` when checking a single generated file for duplicate event identities. For the `stable` check, use two snapshots of **the same subscription**. Compare the last published file with a newly generated candidate. For an exporter test, run the generator twice with identical input. A random UID on each run should show up as a change even when both files contain the same number of events.

## Install with pip

Use a virtual environment with Python 3.11 or newer. This command pins the audit wheel to release 0.4.1 and checks its SHA-256. The dependency versions are resolved at install time.

```sh
python -m pip install --only-binary=:all: 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v0.4.1/ical_uid_audit-0.4.1-py3-none-any.whl#sha256=ffd90f3bd06e84fa012d9a545bb55d29401267b9d30cdf9f91529327a18d02ac'
```

## Check one file

Run this after generating the calendar and before uploading it. The check does not require Git history.

```sh
ical-uid-audit unique candidate.ics
```

If the command flags a pair, compare those VEVENTs by their positions in the export. A repeated UID with no RECURRENCE-ID can be a duplicate listing, or it can mean that two separate events were assigned the same ID. Preserve meaningful details from both records when fixing the generator. Use `stable` separately if you also need to check for identifier changes across releases.

## Try a known change

In a checkout of this repository, compare the two sample files.

```sh
ical-uid-audit stable examples/combined.ics examples/fixed.ics --uid-counts
```

```text
stable | events per input [2, 2] | findings 1
matched pairs 2 | ambiguous groups 0 | missing summary/start 0
unique UIDs | before 2 | after 2 | added 1 | removed 1 | retained 1
rekeyed  input 1 event 1, input 2 event 1
```

Exit 1 is expected here. The first event changed UID. The numbers in the last line refer to VEVENT order starting at 1 in each file. The two files have the same event count, so checking the count alone would miss the change.

## Add a check to an existing GitHub Actions job

This example is for a generator that overwrites a tracked file **before committing it**. The checked-out commit must contain the last published calendar at the same path. Use a Linux runner with Git and Python 3.11+ and install the tool as above. Insert the step after generation and before the commit or upload. Adjust the path to your feed.

```yaml
- name: Compare calendar identities
  shell: bash
  env:
    FEED: dist/calendar.ics
  run: |
    set -eu
    baseline=$(mktemp)
    trap 'rm -f "$baseline"' EXIT
    git show "HEAD:$FEED" > "$baseline"
    ical-uid-audit stable "$baseline" "$FEED" --uid-counts
```

The step needs only read access. It does not upload either file. To observe the results before making them a release gate, add `continue-on-error: true` to this step temporarily. Check the logs after each run.

If the candidate is **already committed**, HEAD contains the candidate. Comparing against it can produce a misleading pass. Use a known previous release or an archived baseline instead. For the first publication there is no baseline yet.

## Decide what to do

- **0** — Inspect the number of matched pairs. A pass can cover only a subset of the feed.
- **1** — Review each flagged pair. If the same event moved in the file, keep its existing UID. When the UID change is intentional, review the migration before replacing the baseline.
- **2** — Check the input files and matching statistics. With no unique pairs, the comparison can be inconclusive even when all UIDs are retained.

Dates, summaries and other fields are part of the match. A rescheduled event may no longer match. The counts tell you which sets changed in size, but cannot prove why an individual UID changed or how a subscriber handled it.
