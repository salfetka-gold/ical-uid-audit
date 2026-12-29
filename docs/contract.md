# CI contract

## Compatibility policy

The CLI modes, options and defaults, action inputs and defaults, exit decisions, JSON field meanings and types, and fingerprint and accept-file rules below are public. Removing or renaming one, changing its type, or changing which valid inputs pass under an existing check is breaking and requires a new major release. Bug fixes can restore documented behavior; release notes will identify fixes that can change a result. Pin the release in CI and review the release notes before updating.

Readers should ignore unknown JSON keys. New optional, informational keys may appear without changing `format_version`. New checks that can change an exit decision require a new explicit CLI switch and corresponding action opt-in, or a new major release. The meaning of existing check switches, including `--changes`, does not expand silently. Breaking JSON or fingerprint changes require a new `format_version` as well as a major release. Text and diagnostic wording are for people and may change. Internal Python functions are not a public interface.

Python 3.11 through 3.15 are tested and supported in 1.5.0. New Python versions can be added in a minor release after testing. Dropping a supported version requires advance notice in release notes and a major release, normally after upstream support ends. Install metadata sets the minimum; a newer untested Python may install without being supported. For reproducible runs, pin the parser and time zone data as well as the audit release. Updates to civil time rules and names can change the result of resolving local dates.

### Before freezing 1.0.0

- `history --changes` could report an unresolved start yet pass. It now fails on an undefined reference unless accepted. This is an exit-decision change only for the opt-in release check. The action still defaults to `changes: 'false'`.
- JSON had no format marker. Every JSON report now includes integer `format_version: 1`. This is additive, but exact-key consumers of earlier JSON must allow the field.
- `stable` names a rekey check, not a guarantee of full equality. Renaming it or changing both revision defaults to match each other would cause churn without making CI safer. The existing names, flags, CLI default of 10 revisions, action default of 2 and first-publication behavior are unchanged.
- Grouping is opt-in with `--changes` or `--accept`. Making it universal or changing existing fingerprints would break consumers or invalidate accepted findings, so both report profiles and existing fingerprints are retained.

## Exit codes

Input, option or parsing errors exit 2 in every mode and do not emit a report. Valid invocations can also exit 2 when inconclusive, as described below. With `--json`, a report, when produced, is one JSON object followed by a newline on stdout. Usage and input diagnostics go to stderr; there is no JSON error envelope. `--help` exits 0 and prints help, not a report.

If stdout's pipe closes before the write completes, the CLI exits 2 without a traceback.

| Mode | 0: pass | 1: findings | 2: invalid or inconclusive |
| --- | --- | --- | --- |
| `unique` | No duplicates | At least one duplicate | Empty or invalid feed, wrong input count |
| `disjoint` | No duplicates or shared UIDs | Duplicate or shared UID | Any empty or invalid feed, fewer than two inputs |
| `stable` | At least one unique match, no findings | Duplicate or rekey | No unique matches and no findings, or invalid inputs. Without `--uid-counts`, an empty feed is invalid and an inconclusive comparison emits no report. With it, inconclusive comparisons and empty feeds can emit a report. |
| `stable --changes OLD NEW` | Conclusive pair, no unaccepted findings | Any unaccepted finding | Either input is unavailable, invalid, has no VEVENTs or fails the check that its last non-blank line is `END:VCALENDAR` (no report), or an inconclusive pair with no unaccepted findings (report emitted). |
| `overlaps` | At least two eligible events, no invalid events or findings | At least one overlapping pair, even if some events are invalid | No findings and fewer than two eligible events or at least one invalid event (report emitted); or invalid input |
| `history` | No unaccepted findings and newest pair is conclusive, or one usable version with `--allow-first` | Unaccepted finding in any audited version or pair | Invalid newest version, unavailable history, only one usable version in a shallow clone, or otherwise inconclusive with no unaccepted findings. A completed but inconclusive audit emits a report. |

For `history`, a conclusive newest pair has a unique match or, with `--changes`, a shift-eligible pair or a comparable identity whose time type changed. A finding spanning the newest pair is also evidence of comparison; an unaccepted finding still fails. A finding in one version does not make the pair conclusive. `--allow-first` never overrides findings or invalid input. The same rules for a conclusive pair apply to `stable --changes`, but `--allow-first`, `--ref`, and `--revisions` are only available in `history`. Two-file checks use one current UTC cutoff for the run. With `--changes`, accepting the newest pair's replacement fingerprint waives only `no_comparable_events`; findings and input errors still decide as before.

The newest `history` version must contain at least one VEVENT. An empty newest calendar is an input error (exit 2, no report), even with `--changes` and upcoming events in the previous version. The audit cannot distinguish an intentional empty feed from a failed export, so it does not emit a `missing` finding that could be accepted.

## JSON format 1

The following tables list guaranteed keys, except where marked conditional. Arrays can be empty. `int` denotes a JSON integer, not a boolean. Counts and positions are nonnegative, and positions are one-based. Ordering of object keys is not meaningful. Do not depend on finding order.

| All reports | Type and meaning |
| --- | --- |
| `format_version` | int, currently `1` |
| `mode` | string, exactly one CLI mode |
| `events` | array of int VEVENT counts in input order (`history`: newest first) |
| `issues` | array of finding objects, including accepted groups |

| Mode or switch | Additional top-level keys |
| --- | --- |
| `unique`, `disjoint` | None |
| `stable` | `compared` (int unique matches), `ambiguous_groups` (int keys on both sides but not unique), `excluded_events` (int entries missing summary/start) |
| `stable --uid-counts` | `uid_counts` object in addition to `stable` keys |
| `stable --changes` | In addition to `stable` keys: `changes` object (same as a history comparison), `unresolved_start_timezones` and `iana_timezones_without_definition` (same counts as in history, in OLD, NEW order), `unmatched_accept_entries` (int), grouped `issues` |
| `overlaps` | `eligible_events` (int), `excluded_events` (object with int counts `timed`, `recurring`, `cancelled`, `invalid`) |
| `history` | `revisions` (array of strings: full Git IDs or `worktree`, newest first, aligned with `events`), `skipped_versions` (int), `comparisons` (array of adjacent comparison objects, newest pair first) |
| `history --changes` or `history --accept FILE` | `unmatched_accept_entries` (int, zero if no entries), and grouped `issues` in place of ungrouped ones |
| `history --changes` only | `unresolved_start_timezones` and `iana_timezones_without_definition` (arrays of int event counts, aligned with `events`); the latter counts events using at least one IANA name without a definition, even if another reference on the same event is undefined |

- `inconclusive_reason` (optional string) explains a report that exits 2 with no unaccepted findings. Values: `no_comparable_events` for an inconclusive newest `history` pair or a `stable` comparison; `no_earlier_version` for `history` without `--allow-first` and with only one usable version; `invalid_events` for `overlaps` with invalid events, otherwise `too_few_eligible_events` if fewer than two events are eligible. Text reports explain the same condition. Input errors still print to stderr without emitting a report.
- `replacement` (optional object with `fingerprint`, a 64-character lowercase hex string, and `accepted`, a boolean) means the newest pair in `history --changes` or the pair in `stable --changes` had no comparable events, even if separate findings exist. This is not a finding; comparison counts are unchanged. If accepted, `inconclusive_reason` is omitted.
- `uid_counts` has five int keys: `before`, `after`, `added`, `removed`, `retained`. Each UID contributes once per version, even with recurrence exceptions or duplicate entries.
- Each history comparison has `inputs` (two ints `[older, newer]`), `compared`, `rekeyed`, `ambiguous_groups`, `excluded_events` (all int), and `uid_counts`. With `--changes` it also has a `changes` object with int keys: `upcoming` (distinct judged upcoming identities), `missing` (candidate losses before thresholds), `recurrences_not_judged` (old events with recurrences that could not be judged), `shift_eligible` (comparable pairs, including zero offsets), `value_type_changes` (pairs not compared because their time types differ).
- An ungrouped finding has `kind` (string) and `refs` (array of `[input, event]` int pairs). The first VEVENT in the second input is `[2, 1]`. In history, input 1 is the newest version. Possible kinds: `duplicate` in `unique`, `disjoint`, `stable`, `history`; `shared` in `disjoint`; `rekeyed` in `stable` and `history`; `overlap` in `overlaps`.
- A grouped finding also has `inputs` (one int for a version or two `[older, newer]` ints for a comparison), `count` (int number of findings, not refs), `fingerprint` (64-character lowercase hex string), and `accepted` (boolean). `refs` concatenates all member refs. Grouping is by kind and version or adjacent comparison. In `stable --changes`, input 1 is OLD and input 2 is NEW, and text uses `OLD` and `NEW` instead of filenames. `--changes` also allows `missing`, `shifted`, `geo`, `undefined_timezone`; `missing` refers only to older events, `shifted` to pairs. A `shifted` group adds `offsets`, an array of objects with `unit` (string `days` or `seconds`), `offset` (signed int), `count` (int).

A `missing` group may include `possible_replacements` (int, omitted if zero): the number of members with one counterpart by `SUMMARY` and `DTSTART`, with the key unique among all entries on both sides, where the counterpart is not cancelled and its UID is absent from the older version. This hint does not affect `count`, `refs`, the fingerprint, acceptance or the exit decision.

A `rekeyed` group may include `uid_reuse` (int, omitted if zero): the number of pairs whose old UID occurs anywhere in the newer version or whose new UID occurs anywhere in the older version, counted once per pair. This hint does not prove a false match or affect `count`, `refs`, the fingerprint, acceptance or the exit decision.

## Fingerprints

A group fingerprint is lowercase SHA-256 hex over the ASCII JSON encoding of `[kind, sorted_members]`, with non-ASCII characters escaped, separators `,` and `:` and no extra whitespace or newline. Sort members lexicographically by their components before serializing, comparing strings by Unicode code point and offsets numerically within their unit. Preserve duplicates. An encoded identity is `[uid, recurrence]`: `uid` is parsed UID text and `recurrence` is empty without RECURRENCE-ID, or contains one pair `[parameter_hex, value_hex]`. These lowercase hex strings encode the parser's serialized RECURRENCE-ID parameters and value, separately.

| Kind | One member of the sorted list |
| --- | --- |
| `duplicate` | Encoded identity, once for each extra occurrence |
| `geo`, `undefined_timezone` | Encoded identity, once per affected event, regardless of coordinates or number of references |
| `missing` | Encoded identity of each removed occurrence counted by the check |
| `rekeyed` | `[old_identity, new_identity]`; direction and pairing matter |
| `shifted` | `[old_identity, [unit, signed_offset]]`; offset is newer minus older |

Feed paths, commit IDs, event positions, finding order and DTSTAMP do not contribute. A change to a RECURRENCE-ID or its parameters can change the identity and fingerprint. In JSON use the full digest; text currently shows a 20-character prefix.

A replacement fingerprint hashes `["replacement-v1", candidate_path, old_snapshot_digest, new_snapshot_digest]` with the same SHA-256 and JSON encoding. The candidate path is normalized relative to the working directory (absolute on another Windows drive), with `/` separators; use the same working directory relative to the feed for review and CI. Repository identity, Git IDs, cutoffs and the OLD filename do not contribute.
Each snapshot uses source content lines after removing the UTF-8 BOM, unfolding and splitting LF/CRLF, ignoring empty lines and `DTSTAMP`, `CREATED`, `LAST-MODIFIED`, and `SEQUENCE` properties (names matched case-insensitively). All other lines are kept verbatim, including parameters, custom properties, alarms, calendar metadata and time zone definitions.
Hash each component as `[BEGIN_line, body, sorted_VEVENT_digests, END_line]`, and the snapshot as `[body, sorted_VEVENT_digests]`. The body keeps remaining lines in order and represents each non-VEVENT child by a one-element array containing its digest. Only sibling VEVENT order is ignored; multiplicity is preserved.

## Accept file

Use `history --accept FILE`, with or without `--changes`, or `stable --changes --accept FILE OLD NEW`. Each UTF-8 line has a lowercase hex fingerprint or a prefix of 20 to 64 characters. Strip leading and trailing whitespace; `#` begins a comment, and blank lines are ignored. A prefix matching more than one distinct digest in the audit, a malformed line or an unreadable file exits 2. Identical digests across groups all match. Unmatched entries are counted but do not fail the audit. An accepted finding remains in the report but no longer triggers exit 1. In `history`, `--accept` alone groups and accepts duplicate and rekeyed findings; it does not turn on release checks.
Replacement and finding digests share the same prefix matching. A replacement entry applies only to that directed pair at that candidate path while it is the newest pair. It is not a general allowance for that feed.

## Action inputs

| Input | Default | Contract |
| --- | --- | --- |
| `files` | Required | Checkout-relative feed paths or patterns, one per line. Spaces in paths work; whitespace-only lines are ignored. |
| `revisions` | `'2'` | Integer of at least 2 usable versions, newest first. |
| `ref` | Empty | If set, a commit or branch already available locally; ignores the working file. |
| `previous-file` | Empty | If set, one checkout-relative path to the previously published file (no `..` components, CR or LF). Requires `changes: 'true'`, exactly one literal path in `files` (no expansion), an empty `ref` and the default `revisions: '2'`. The caller downloads the file; the action passes it as OLD and the `files` entry as NEW to `stable --changes`. |
| `fail-on-findings` | `'true'` | Lowercase `'true'` or `'false'` only. With `'false'`, findings warn rather than fail; exit 2 still fails. |
| `changes` | `'false'` | Lowercase `'true'` or `'false'` only. `'true'` enables `--changes` in the selected mode. |
| `accept` | Empty | One checkout-relative path, used for all feeds. Accept entries are matched independently per feed. |
| `python` | `python3` | Executable with Python 3.11 or newer. The action installs into a private virtual environment and does not change `PATH`. |

In history mode, the action passes `--allow-first` and checks every listed feed. In both modes it writes numbered summaries. A history check that passes without comparing versions also emits one warning annotation for that feed, including on a real first publication. The action exits 2 if any check is invalid or inconclusive, even if another found issues. Otherwise it exits 1 for unaccepted findings unless warning mode is enabled, and 0 otherwise. It declares no action outputs.

If the pattern itself names an existing path or one tracked in the index or either Git tree used for selection, that line checks only the literal path. Otherwise, inside the checkout, `*` matches zero or more characters and `?` matches one character, neither crossing `/`. An entire `**` component before the file name matches zero or more directories. Matching is case-sensitive; other characters, including brackets, are literal. Absolute paths and paths with `..` or `.git` components are not expanded.

Patterns match regular files in the candidate or the previous tree. For a working candidate, the previous tree is `HEAD`, which must represent the previous release; new untracked files are selected only if not ignored. With `ref`, the candidate is that commit and the previous tree is its first parent; a shallow boundary hiding that parent is an error. Patterns do not follow symlinks or select files inside nested repositories. If a published match is missing or no longer regular, or a pattern matches neither side, the action exits 2 even in warning mode. A rename does not pair two paths.

Lines are processed in input order. Pattern matches are sorted bytewise by path and checked once across patterns. Literal entries, including duplicates, keep their order and take precedence, except that a missing or non-regular published match is reported once under its first matching pattern instead. The summary identifies each pattern match by its nonblank input line and sorted match position (before skipping duplicates), without printing paths.
