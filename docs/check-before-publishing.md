# Check a feed before publishing

## When the feed is in Git

Run the Action on Linux or macOS with Python 3.11–3.15. Set `fetch-depth: 0` on the existing checkout of the publishing branch, and keep its version, branch and authentication settings. The audit doesn't need credentials, but a later `git push` may use the credentials saved by checkout. In a separate read-only job, use `contents: read` and `persist-credentials: false`; don't copy those settings into a job that needs to push.

Generate the candidate at the same path as the last published snapshot in Git. Run the audit before the first commit or upload, including an artifact upload in an earlier job. If one script generates and commits the feed in the same step, split generation and publication into separate steps with the audit between them. Keep the published snapshot at that path in Git for the next run.

For one feed, set `files: dist/calendar.ics`. For a fixed list, use a YAML `files: |` block with one checkout-relative path per line. If a feed is unreadable, check that the generator wrote it and the audit can read it.

For a changing set of feeds, use `files: 'calendars/*.ics'` (or `'calendars/**/*.ics'` to include subdirectories). Match only the paths this job publishes. When a line expands as a pattern, a match from the previous Git release must still be a regular file in the candidate; a stale regular file still counts as present. See the [action inputs](contract.md#action-inputs) for when an entry stays literal, how matches are selected, and the warning-mode rules.

The summary numbers feeds without printing paths. Pattern matches also show the input line and match position. To see the paths, run `AUDIT_FILES='calendars/*.ics' bash /path/to/ical-uid-audit/scripts/check-history.sh --list` locally using the Action's source at the same release and the feed checkout at the same `HEAD` with the same generated files. Use the same `AUDIT_REF` if the workflow sets `ref`.

### When a shallow checkout is enough

With the default `revisions: '2'`, the existing depth-1 checkout can suffice: `HEAD` must contain the last published, usable feed at the same path, and the generated file must differ from that copy (a line-ending-only change does not count). The uncommitted candidate and the `HEAD` copy supply both snapshots. No extra checkout or Action input is needed.

If the job also checks unchanged files, use `fetch-depth: 0`. With depth 1, an unchanged candidate and `HEAD` are the same snapshot, so the Action exits 2. If your job already skips publishing an unchanged feed, you can audit only on the branch of the workflow that publishes it, before the commit or upload.

Keep full history if the `HEAD` copy can be absent or unusable but there are older usable versions at the same path. If the feed moved or the published copy isn't kept in this checkout, [use the previous published file](#when-the-feed-is-not-in-git) instead.

## Run the same check locally

Use a supported [Python version](contract.md#compatibility-policy) to create a virtual environment. The command below installs the [published `1.4.0` wheel](https://github.com/salfetka-gold/ical-uid-audit/releases/tag/v1.4.0), and pip verifies its SHA-256. Dependencies are resolved at install time.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v1.4.0/ical_uid_audit-1.4.0-py3-none-any.whl#sha256=5144a036d7a9d4352ced307c7a7e318874cb175c2d1e2d6d1d302c2ebe9a1fee'
```

To check one generated or downloaded file for duplicate identities, use `unique`. It does not need Git or an earlier snapshot. Replace `dist/calendar.ics` with your file's path:

```sh
ical-uid-audit unique -- dist/calendar.ics
```

To compare a candidate with the last release committed at the same path, run this from the root of the feed checkout, once per feed:

```sh
ical-uid-audit history --changes --revisions 2 --allow-first -- dist/calendar.ics
```

- Without `--ref`, a changed working file is the newest version, even if the file was deleted at `HEAD` and the candidate matches an older version. If the file matches `HEAD` (ignoring CRLF/LF differences), the newest version is the committed one.
- Use `--ref origin/gh-pages` (or the action's `ref`) only for committed versions after fetching that branch. It ignores the working file, and the feed must exist at the selected commit. In a bare repository, run from its root and use `--ref` with a path relative to that root.
- The check walks first-parent changes to that path, without following renames. It compares adjacent usable versions, skipping older empty or unreadable snapshots and consecutive identical contents. The newest snapshot must be usable.
- With only one usable version, the audit checks that snapshot but cannot compare releases. With no findings it passes with `--allow-first`, which the action always supplies. This also happens on every run if the generated path is ignored and has never been committed; [use two snapshots instead](#when-the-feed-is-not-in-git). If there is only one usable version in a shallow clone, the audit exits 2 rather than assuming first publication.
- Review match and missing candidate counts even on a pass: one comparable event can be enough. Accepted findings stay visible until they leave the revision window. The CLI defaults to 10 usable versions; the action defaults to 2.

## Try an intentional removal

From a checkout of `ical-uid-audit` (not your feed repository), with the CLI installed and a Git author name and email configured, create a synthetic feed in a separate local repository:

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

In the Action, put the reviewed file in the checkout and set `accept: accept.txt` under the audit step's `with:`. Keep the entry for as long as that finding is still in the revision window. Once the affected pair is outside the window, `unmatched accept entries` is informational, not a failure. Remove the entry after confirming it is no longer needed for any feed using the file.

For a season change with `no comparable events`, compare the new feed with the intended schedule. Fix defects before recording the replacement fingerprint: content fixes can change it. If the replacement is intended, add the reported prefix to `accept.txt` as above. If the prefix changes every time you rebuild the same release, first keep event and calendar UIDs fixed and remove build times from the feed. It stops matching once the pair is no longer the newest, even if both versions are still in the revision window. Review `missing` findings separately; they have their own fingerprints. For feeds replaced on every release, use `unique` if you only want duplicate checks.

## When the feed is not in Git

Download the published copy as `old.ics`, then run `ical-uid-audit stable --changes -- old.ics site/calendar.ics` before uploading. To match CI, run from the checkout root with the same candidate path; the OLD filename can differ. `stable --changes` requires ical-uid-audit 1.2.0 or newer. It uses the current UTC time as its cutoff. Both local files must contain events and end with `END:VCALENDAR` (ignoring trailing blank lines).

If a variant is published only as a release asset, set `previous-file` to a downloaded copy of that same variant from the previous release, not to a different variant stored in Git.

For Pages, enable GitHub Actions as the Pages source. Set the repository Actions variable `CALENDAR_URL` to the public URL of the `.ics` file, not the Pages homepage, and replace `./build-calendar.sh` with your generator for `site/calendar.ics`. The downloaded copy stays outside `site`.

```yaml
name: Publish calendar
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      first_publication:
        description: No previous publication exists; compare the candidate with itself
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
      - name: Prepare baseline
        shell: bash
        env:
          CALENDAR_URL: ${{ vars.CALENDAR_URL }}
          FIRST_PUBLICATION: ${{ inputs.first_publication }}
        run: |
          mkdir -p .uid-audit
          if [[ "$FIRST_PUBLICATION" == true ]]; then
            cp site/calendar.ics .uid-audit/old.ics
          else
            curl --fail --silent --show-error --location --max-time 30 \
              --output .uid-audit/old.ics.download -- "$CALENDAR_URL"
            mv .uid-audit/old.ics.download .uid-audit/old.ics
          fi
      - name: Audit candidate
        uses: salfetka-gold/ical-uid-audit@v1.5.0
        with:
          files: site/calendar.ics
          previous-file: .uid-audit/old.ics
          changes: 'true'
          # accept: accept.txt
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

If there is no published copy yet, the `push` trigger cannot supply a baseline. Once the workflow is on the default branch, dispatch it manually with `first_publication` checked to compare the candidate with itself. This checks that the file is complete and has no duplicates, bad coordinates or undefined time zones, but does not check for changes. Like any `stable --changes` run it needs a [conclusive pair](contract.md#exit-codes): if no event has both a summary and a start, it can exit 2 without findings.

Later runs need the published feed to exist at `CALENDAR_URL`. An HTTP error, a file the audit cannot parse, a missing final `END:VCALENDAR` line or a calendar without events stops the job; the audit cannot verify that a valid feed is the latest one from the intended source.

Use one Action step per `previous-file`. For an intentional change, review the finding or replacement and record its fingerprint using the same [accept file rules](contract.md#accept-file) as for Git history. Use `--accept accept.txt` locally. In CI, commit `accept.txt` to the checkout and uncomment `accept: accept.txt` in the audit step.
