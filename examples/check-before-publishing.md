# Check a feed before publishing

Keep the generated `.ics` file in Git. Add this check to your publishing job on Linux or macOS. Use `permissions: { contents: read }` for the audit, and give any separate publishing job only the permissions it needs.

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 0
    persist-credentials: false
# If the job generates the feed, add that step here.
- uses: salfetka-gold/ical-uid-audit@v0.5.0
  with:
    files: dist/calendar.ics
```

Run the audit after generating the file and before committing or uploading it. An uncommitted file is compared with the previous committed version. If the candidate is already committed, it is compared with the previous usable commit that changed the file. If you publish from a different branch, use `ref: origin/gh-pages` after fetching that branch, and give the path as it appears there.

For a first publication the action checks for duplicates, but there is no older version to compare. Set `fail-on-findings: 'false'` to review findings in the job summary without blocking publication. Input errors and inconclusive comparisons still fail.

## Run the same check locally

Install in a virtual environment with Python 3.11 or newer. The command checks the release wheel's SHA-256. Dependencies are resolved at install time.

```sh
python -m pip install --only-binary=:all: 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v0.5.0/ical_uid_audit-0.5.0-py3-none-any.whl#sha256=SHA256_TO_FILL'
ical-uid-audit history --revisions 2 --allow-first -- dist/calendar.ics
```

Check the number of matched events, not just the exit code. A changed summary or date can prevent a match. For a migration you expect, review the findings before publishing. The migration stays visible until that comparison leaves the revision window.
