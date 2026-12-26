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

Download the previously published copy to a separate local path, then run `ical-uid-audit stable --changes -- old.ics site/calendar.ics` before uploading the candidate. Use a build of the audit that includes this mode (the 1.1.0 wheel above does not). The audit reads only local files. Both snapshots must be readable calendars with at least one event. The cutoff is the audit's current UTC time, not the result of inspecting file metadata or the published server's headers.

Here is a Pages workflow. Set the repository variable `CALENDAR_URL` to the already-published feed URL and `ICAL_UID_AUDIT_REF` to a full commit SHA that includes this feature. Enable GitHub Actions as the Pages source and replace `./build-calendar.sh` with your generator (it must write `site/calendar.ics`). Store the downloaded file outside `site` so it is never uploaded.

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
      - uses: actions/checkout@v7
        with:
          repository: salfetka-gold/ical-uid-audit
          ref: ${{ vars.ICAL_UID_AUDIT_REF }}
          path: .uid-audit-tool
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
        uses: ./.uid-audit-tool
        with:
          files: site/calendar.ics
          previous-file: .uid-audit/old.ics
          changes: 'true'
      - name: Check first publication without a baseline
        if: ${{ inputs.first_publication }}
        shell: bash
        run: |
          python -m venv "$RUNNER_TEMP/first-audit"
          "$RUNNER_TEMP/first-audit/bin/python" -m pip install ./.uid-audit-tool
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

For a genuine first publication, dispatch the workflow manually with `first_publication` checked: `unique` validates the input and checks for duplicate identities, but does not run the release checks. On later runs, an HTTP error (including 404) stops the job rather than allowing publication without comparison. A successful download containing an error page or a calendar without events fails the audit instead. No check can tell whether a valid downloaded calendar came from the intended URL or represents the latest release; keep the URL and publish workflow in sync.

For a release with many assets, pair each candidate with the matching published asset and repeat the step per feed, use a matrix, or loop over explicit pairs with the CLI; there is no directory or URL input. To allow an intentional change, review the `OLD -> NEW` finding and add its fingerprint to an accept file using the same [rules](contract.md#accept-file) as for Git history.
