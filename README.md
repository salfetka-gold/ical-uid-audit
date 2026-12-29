# ical-uid-audit

Check your `.ics` feed before publishing. Catch duplicate event identities and UID changes on unchanged events. Release checks also catch large losses of upcoming events, common time shifts, invalid coordinates and undefined time zones.

## Add the GitHub Action

Use this example when your publishing branch keeps previous releases of the feed in Git at the same path. In your publishing job on Linux or macOS, set `fetch-depth` on the existing checkout and run the audit after generating the candidate but before committing or publishing it. Keep the checkout's version, branch and authentication settings: the audit doesn't need credentials, but a later `git push` may depend on the credentials saved by checkout. In a read-only job, you can set `persist-credentials: false`. Use a path relative to the checkout.

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 0
# Generate your feed here.
- uses: salfetka-gold/ical-uid-audit@v1.4.0
  with:
    files: dist/calendar.ics
    changes: 'true'
```

If `dist/calendar.ics` is generated but never committed, the example only checks the candidate, not what changed since publication. The step warns when it passes without comparing two versions. [Compare with a downloaded copy instead](docs/check-before-publishing.md#when-the-feed-is-not-in-git).

Already using a shallow checkout? [Keep it only when the working candidate and the checked-out release supply both snapshots](docs/check-before-publishing.md#when-a-shallow-checkout-is-enough).

When a candidate drops its only upcoming event but keeps the past events, the step exits 1. The job summary includes a finding like this:

```text
missing | versions 2 -> 1 | count 1 | e2d5f43acdd21ea712df
```

Version 1 is the newest. Review the change; if it is intentional, [accept its fingerprint](docs/contract.md#accept-file). Exit 0 means the check passed; exit 2 means it could not complete or reach a conclusion. If the newest calendar contains no events, the step exits 2 without a `missing` finding, even if the previous version had upcoming events. Reports omit event titles and raw calendar details.

- [Install locally, check one file, or check multiple feeds](docs/check-before-publishing.md)
- [Check a feed published without Git history](docs/check-before-publishing.md#when-the-feed-is-not-in-git)
- [Fix UIDs that change on every export](docs/checks.md#fix-uids-that-change-on-every-export)
- [What each check does and when it can miss a change](docs/checks.md)
- [What the check flagged on first runs and in public feed histories](docs/signal-quality.md)
- [CI contract: exit codes, JSON, fingerprints, action inputs and compatibility](docs/contract.md)
- [Defects found in public feeds](docs/public-feeds.md)

[MIT license](LICENSE). To contribute a regression case, use a minimal synthetic calendar. From the checkout, run `python -m pip install .` in a virtual environment, then `python -m unittest discover -s tests -v`.
