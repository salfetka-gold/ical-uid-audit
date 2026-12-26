# Signal quality on public feeds

## How often would the check flag a release?

We replayed `history --changes` at `4e497d3`, without an accept file, on 4,765 pairs of neighboring usable versions of public calendar files. There were 4,228 passes, 513 comparisons with findings (exit 1), and 24 inconclusive comparisons (exit 2).

Counting files updated in the same publisher release together, 478 of 1,597 releases had findings and another 7 were inconclusive. Across 29 sources with comparisons, the median was 1.69 releases with findings per 100 releases. Seven sources tied for worst: every observed release had findings, including 59 of 59 for the [VCT calendar](public-feeds.md) and just one observed release for one of the other sources. Unfixed problems could block repeatedly.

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

A group can contain many findings; its judgment does not apply to every member. Most reviewed groups contained a defect that could affect subscribers. Some captured intentional changes worth confirming, especially among `missing` groups. All reviewed false signals were `rekeyed` groups. These are judgments about sampled groups, not about all red runs.

## What this cannot tell you

- Some feeds were chosen because they already had defects. The review took up to 25 groups per kind and spread them across sources, not in proportion to how often kinds or sources appeared. Each of `shifted`, `geo`, and `undefined_timezone` came from just one source for that kind.
- AI agents judged the groups from file and commit evidence. They left 19 of 127 groups unclear. No publishers were asked to confirm the judgments, and calendar clients were not tested.
- In 25 sampled green comparisons with substantial edits, the review found no missed change covered by the documented checks. Smaller losses and isolated moves can still pass.

To decide whether to block publishing, try the check on your own feed history and review the findings first. This study does not estimate how often your job will fail or how often its findings will be wrong.
