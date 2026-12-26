# Check a feed before publishing

## When the feed is in Git

Give the audit job `contents: read` permission and keep publishing permissions separate. Check out the publishing branch with full history, generate the candidate in that checkout and run the audit before uploading or committing it. For multiple feeds use a YAML `files: |` block with one checkout-relative path per line. The [action inputs](contract.md#action-inputs) describe the defaults and warning mode.

## Run the same check locally

From the root of your feed checkout, use a supported [Python version](contract.md#compatibility-policy) to create a virtual environment. The command below installs the [published `1.1.0` wheel](https://github.com/salfetka-gold/ical-uid-audit/releases/tag/v1.1.0), and pip verifies its SHA-256. Dependencies are resolved at install time.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v1.1.0/ical_uid_audit-1.1.0-py3-none-any.whl#sha256=6256e82913234e070ecc232d75edd7a18930f30272af8bac3d4174b4edb57096'
ical-uid-audit history --changes --revisions 2 --allow-first -- dist/calendar.ics
```

- Without `--ref`, a changed working file is the newest version, even if the file was deleted at `HEAD` and the candidate matches an older version. If the file matches `HEAD` (ignoring CRLF/LF differences), the newest version is the committed one.
- Use `--ref origin/gh-pages` (or the action's `ref`) only for committed versions after fetching that branch. It ignores the working file, and the feed must exist at the selected commit.
- The check walks first-parent changes to that path, without following renames. It compares adjacent usable versions, skipping older empty or unreadable snapshots and consecutive identical contents. The newest snapshot must be usable.
- A first publication still checks the newest version for findings. With no findings it passes only with `--allow-first`, which the action always supplies. If there is only one usable version in a shallow clone, the audit exits 2 rather than assuming first publication.
- Review the match count as well as the exit code. An intentional migration remains visible, even after accepting it, until it leaves the revision window. The CLI defaults to 10 usable versions; the action defaults to 2.

## Try an intentional removal

From this checkout with the CLI installed and a Git author name and email configured, create a synthetic feed in a separate local repository:

```sh
git init release-demo
sed 's/20260102/20990102/' examples/combined.ics > release-demo/sample.ics
git -C release-demo add sample.ics
git -C release-demo commit -m 'Publish synthetic baseline'
cp examples/base.ics release-demo/sample.ics
cd release-demo
ical-uid-audit history --changes --revisions 2 -- sample.ics
```

The removal exits 1 and reports `missing | versions 2 -> 1 | count 1 | e2d5f43acdd21ea712df`. Record the prefix and rerun:

```sh
printf '%s\n' 'e2d5f43acdd21ea712df # intentional removal' > accept.txt
ical-uid-audit history --changes --revisions 2 --accept accept.txt -- sample.ics
```

The finding still appears, marked `accepted`, and the check exits 0.

## When the feed is not in Git

Download the published copy, then run `ical-uid-audit stable --changes -- old.ics site/calendar.ics` before uploading the candidate. The audit reads only local files and uses the current UTC time as its cutoff. Both files must contain at least one event and end with `END:VCALENDAR` (trailing blank lines are ignored).

For Pages, enable GitHub Actions as the source, set `CALENDAR_URL` to the published feed URL, and replace `./build-calendar.sh` with your generator for `site/calendar.ics`. The downloaded copy stays outside `site`.

```yaml
name: Publish calendar
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      first_publication:
        description: No previous publication exists; check only for duplicate identities
        type: boolean
        default: false
permissions: {}
concurrency:
  group: publish-calendar
  cancel-in-progress: false
jobs:
  build:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: actions/setup-python@v7
        with:
          python-version: '3.13'
      - name: Generate candidate
        run: ./build-calendar.sh
      - name: Download published feed
        if: ${{ !inputs.first_publication }}
        shell: bash
        env:
          CALENDAR_URL: ${{ vars.CALENDAR_URL }}
        run: |
          mkdir -p .uid-audit
          curl --fail --silent --show-error --location --max-time 30 \
            --output .uid-audit/old.ics.download -- "$CALENDAR_URL"
          mv .uid-audit/old.ics.download .uid-audit/old.ics
      - name: Compare candidate with published feed
        if: ${{ !inputs.first_publication }}
        uses: salfetka-gold/ical-uid-audit@v1.2.0
        with:
          files: site/calendar.ics
          previous-file: .uid-audit/old.ics
          changes: 'true'
      - name: Check first publication without a baseline
        if: ${{ inputs.first_publication }}
        shell: bash
        run: |
          python -m venv "$RUNNER_TEMP/first-audit"
          "$RUNNER_TEMP/first-audit/bin/python" -m pip install 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v1.1.0/ical_uid_audit-1.1.0-py3-none-any.whl#sha256=6256e82913234e070ecc232d75edd7a18930f30272af8bac3d4174b4edb57096'
          "$RUNNER_TEMP/first-audit/bin/ical-uid-audit" unique -- site/calendar.ics
      - uses: actions/upload-pages-artifact@v5
        with:
          path: site
  deploy:
    needs: build
    runs-on: ubuntu-latest
    permissions:
      pages: write
      id-token: write
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - uses: actions/deploy-pages@v5
        id: deployment
```

For the first publication, dispatch manually with `first_publication` checked to run `unique` only. The first run after publishing needs a feed that already exists at `CALENDAR_URL`. An HTTP error, an invalid calendar or a calendar without events stops the job; the audit cannot verify that a valid feed is the latest one from the intended source.

Repeat the check for each feed. To allow an intentional change, review the `OLD -> NEW` finding and record its fingerprint using the same [accept file rules](contract.md#accept-file) as for Git history.
