# Check a feed before publishing

Keep the generated `.ics` file in Git. Add this check to your publishing job on Linux or macOS. Use `permissions: { contents: read }` for the audit, and give any separate publishing job only the permissions it needs.

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 0
    persist-credentials: false
# If the job generates the feed, add that step here.
- uses: salfetka-gold/ical-uid-audit@v0.6.0
  with:
    files: dist/calendar.ics
```

Check out the publishing branch, generate the candidate in that checkout, and run the audit before committing or uploading it. Omit the audit action's `ref` input so it compares the working file with the last usable committed version. Use `ref: origin/gh-pages` only to audit already-committed versions after fetching that branch; it ignores the working copy. Give the feed path relative to the checkout.

For a first publication the action checks for duplicates, but there is no older version to compare. Set `fail-on-findings: 'false'` to review findings in the job summary without blocking publication. Input errors and inconclusive comparisons still fail.

## Run the same check locally

Install in a virtual environment with Python 3.11 or newer. Dependencies are resolved at install time. Generate the candidate in a checkout of the publishing branch and run `history` there without `--ref`.

```sh
python -m pip install --only-binary=:all: 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v0.6.0/ical_uid_audit-0.6.0-py3-none-any.whl#sha256=3ea376982735a74f9d5f470b4751784d5650c723526975ded71bb2f87e6c6d63'
ical-uid-audit history --revisions 2 --allow-first -- dist/calendar.ics
```

Check the number of matched events, not just the exit code. A changed summary or date can prevent a match. Review an expected migration before accepting it. It stays visible until that comparison leaves the revision window. See [release checks and acceptance](../README.md#check-what-a-release-changes).
