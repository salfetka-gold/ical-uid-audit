# Check a feed before publishing

Keep the generated `.ics` file in Git. Give the audit job `contents: read` permission and keep publishing permissions separate. Check out the publishing branch with full history, generate the candidate in that checkout and run the audit before uploading or committing it. For multiple feeds use a YAML `files: |` block with one checkout-relative path per line. The [action inputs](contract.md#action-inputs) describe the defaults and warning mode.

## Run the same check locally

From the root of your feed checkout, use a supported [Python version](contract.md#compatibility-policy) to create a virtual environment. Until the `1.1.0` wheel is published, the command below installs the [published `1.0.0` wheel](https://github.com/salfetka-gold/ical-uid-audit/releases/tag/v1.0.0) and makes pip verify its SHA-256. After publication, update the release link, wheel URL and SHA-256 to match the published `1.1.0` asset. Dependencies are resolved at install time.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install 'https://github.com/salfetka-gold/ical-uid-audit/releases/download/v1.0.0/ical_uid_audit-1.0.0-py3-none-any.whl#sha256=7531036d865050f014e7d44f9e0581ee2f48abbcb58236f313d473cbfb738813'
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
