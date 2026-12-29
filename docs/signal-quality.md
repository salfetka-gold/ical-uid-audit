# Signal quality on public feeds

## How often would the check flag a release?

In the first study, some feeds were chosen because they already had defects. We replayed `history --changes` at `4e497d3`, without an accept file, on 4,765 pairs of neighboring usable versions. There were 4,228 passes, 513 comparisons with findings (exit 1), and 24 inconclusive comparisons (exit 2).

Counting files updated in the same publisher release together, 478 of 1,597 releases had findings and another 7 were inconclusive. Across 29 sources with comparisons, the median was 1.69 releases with findings per 100 releases. Every observed release had findings for seven sources, one of which had only one observed release. Unfixed problems could block repeatedly.

## What did findings mean?

| Kind | Sources | Groups | Findings | Reviewed groups | Defect | Intentional, worth confirming | False signal | Unclear |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `duplicate` | 3 | 227 | 33,946 | 25 | 25 | 0 | 0 | 0 |
| `rekeyed` | 12 | 209 | 115,091 | 25 | 14 | 4 | 3 | 4 |
| `missing` | 8 | 26 | 2,128 | 25 | 3 | 9 | 0 | 13 |
| `shifted` | 1 | 2 | 16 | 2 | 0 | 0 | 0 | 2 |
| `geo` | 1 | 238 | 1,416 | 25 | 25 | 0 | 0 | 0 |
| `undefined_timezone` | 1 | 118 | 36,098 | 25 | 25 | 0 | 0 | 0 |
| Total reviewed | — | — | — | 127 | 92 | 13 | 3 | 19 |

A group can contain many findings; its judgment does not apply to every member. Most reviewed groups contained defects that could affect subscribers. Some captured intentional changes worth confirming, especially `missing` groups. The three false signals were all `rekeyed` groups. These judgments do not represent all blocked runs.

## First runs on 31 other feeds

We used GitHub code and repository searches to select public calendar outputs by topic, not by known audit findings: one `.ics` file per publisher, with at least 10 distinct snapshots in Git. None of those repositories were in the first study. This was not a random sample and excludes feeds without enough history in Git.

On the latest saved snapshot of each feed, we ran the [documented release check](check-before-publishing.md#run-the-same-check-locally) with 1.2.0 and no accept file. All 31 runs had an earlier version to compare: 27 passed and 4 would have blocked, all for real UID changes. In one feed, only past events were affected. Replaying the same snapshots with 1.3.1 gave the same exit codes and findings.

Of 1,585 older runs, 304 had findings (exit 1) and 17 could not complete or reach a conclusion (exit 2). Three feeds had findings on every older run tested. Three of the reviewed exit-2 runs were normal changes to the date range, not feed defects.

We reviewed 19 older blocks alongside the latest runs to cover each finding type or inconclusive reason seen per feed. One contained a false `rekeyed` signal in both versions: the old entry kept its UID and URL, but the check matched it to a different entry. In 9 of the 19 older blocks, we could not determine whether at least one reported issue reflected a feed defect. This targeted review does not estimate the false-block rate.

## New releases from the same feeds

We took all available versions the same feeds published in the days after the earlier samples were frozen. The versions were new to the studies, but the feeds were not randomly sampled. Of the 329 feed files we could still read, 81 from 41 repositories had new versions. We ran 1.4.0 without an accept file on 857 distinct pairs, including adjacent versions and comparisons from the saved baseline to the latest version: 806 passed, 48 had findings, and 3 were inconclusive.

All 63 finding groups were reviewed against calendar and commit evidence and judged to be defects: 31 `rekeyed`, 16 `duplicate`, 14 `undefined_timezone`, and 2 `geo`. Findings occurred in 10 feeds from 10 repositories; the same defect can recur across releases.

The review of the 40 passing pairs with the most event edits, from 17 feeds, found removals below threshold in 6 pairs and a single start-time shift in each of 9 pairs. One pair lost two unbounded recurring series; the recurrence count in the summary does not measure schedule changes. The review found no missed change that met the documented rules. It does not estimate how often the check misses a defect, and publisher intent and client behavior were not verified.

## What did it miss?

A green `history --changes` run does not mean nothing is missing or that the schedule is right.

- Events vanished and came back within a few versions. We found 17 cases in three independent sources, 15 of them in one. The check reported 3 as `missing`. The other 14 were below the missing threshold, and 13 of those runs were green.
- Start times moved and then moved back. The shift check missed them when UIDs changed too or fewer than three events moved.
- Wrong end dates and durations can pass. The release checks do not look for errors in those values.

We looked for changes that were later reversed in saved feed histories. These examples do not measure a miss rate, and we do not know what the publishers intended.

Even on a green run, the compared pair shows `upcoming N | missing candidates M`. JSON gives the same counts as `upcoming` and `missing` under the comparison's `changes` object.

In an invented feed, one of 20 upcoming events was removed from the working copy:

```sh
ical-uid-audit history --changes --revisions 2 feed.ics
```

The run exited 0 and printed `upcoming 20 | missing candidates 1`. If the missing candidate count is not zero, review what disappeared before publishing.

## What this cannot tell you

- The first study reviewed up to 25 groups per kind, spread across sources rather than in proportion to how often kinds appeared. Each of `shifted`, `geo`, and `undefined_timezone` came from just one source for that kind.
- The findings were judged from file and commit evidence, leaving 19 of 127 groups unclear in the first study. No publishers were asked to confirm the judgments, and calendar clients were not tested.
- Among 25 green comparisons with substantial edits in the first study, the review found no missed change that met the documented rules. That does not rule out the [misses above](#what-did-it-miss).

None of these studies estimates how often your job will fail or how often its findings will be wrong. Before blocking publishing, try the check on your own feed history and review the findings.
