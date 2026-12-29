# Manual seven-tab live baseline

Source: three user-supplied Grafana screenshots. Local dashboard activity around 16:30–16:37; 15-minute view, 5-minute rate window, 5-second refresh. Two worker slots.

| Reading | Value |
| --- | ---: |
| Scrape health at capture | Up |
| Executing / waiting at capture | 0 / 0 |
| Completed / failed graph invocations since startup | 4 / 2 |
| Postings analysed since startup | 163 |
| Accepted / busy submissions, inferred from rate plateaus and seven attempts | approximately 6 / 1 |
| Inferred submission rejection rate | 1/7 (14.3%) |
| Completion share among observed outcomes | 4/6 (66.7%) |
| Queue wait P95 near end of plotted data | approximately 175 s |
| Worker execution P95 near end of plotted data | approximately 88 s |
| Peak successful HTTP response rate (5-minute average) | approximately 0.96/s |
| Peak run-status polling rate (5-minute average) | approximately 0.87/s |
| Highest visible Gemini tool-selection P95 | approximately 42 s |

Both providers show successful and failed calls. The screenshots do not identify the cause of either failed invocation. Rolling P95 values are visual estimates. Whole-test mean queue, execution, combined and analysis-batch durations require histogram sum and count deltas and were unavailable from the screenshots.
