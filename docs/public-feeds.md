# Public feed defects

GitHub states checked 2026-12-26. We did not find public use of ical-uid-audit in these projects. An open pull request is not an accepted fix.

| Defect | Cause | Report and state |
| --- | --- | --- |
| One-hour shifts | The exporter treated London wall time as host time. | [hu5-events #1](https://github.com/cking1100/hu5-events/pull/1), open pull request |
| Duplicate UIDs | Different editions shared a series URL that was used as their UID seed. | [infosec-events #419](https://github.com/xsa/infosec-events/pull/419), open pull request |
| Undefined zones | The merge kept events but discarded the time zone definitions they reference. | [paper-deadlines #1](https://github.com/espressolee/paper-deadlines/pull/1), open pull request |
| Changed UIDs | Amending an annual feed renumbered otherwise unchanged holidays. | [srilanka-holidays #87](https://github.com/Dilshan-H/srilanka-holidays/issues/87), open issue |
| Invalid coordinates | Missing venue coordinates were written as non-finite numbers. | [pk-jam-calendar #97](https://github.com/Schluggi/pk-jam-calendar/pull/97), open pull request |
| Changed UIDs | Each export generated fresh random IDs for unchanged matches. | [VCT calendar #4](https://github.com/Ashinch/vct-cn-calendar-subscription/pull/4), open pull request |
