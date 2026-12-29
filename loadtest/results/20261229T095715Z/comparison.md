# Thread-pool baseline

| Metric | Earlier seven-tab test (reported) | Seven-client Locust demo |
| --- | ---: | ---: |
| Accepted submissions | 7/8 | 259/259 |
| Submission rejection rate | 12.5% | 0% |
| Average queue wait | 98.94 s | 4.23 ms |
| Average worker execution | 101.92 s | 111.52 ms |
| Average queue wait plus execution | 200.86 s | 115.75 ms |
| Average analysis batch duration | 70.25 s | 13.49 ms |
| Postings analysed across reports | 329 | 12,950 |
| Execution success among accepted submissions | 100% | 100% |

The earlier figures are from the supplied seven-tab summary. For the Locust run, [metrics.prom](metrics.prom) contains cumulative sums and counts from an isolated process. Queue and execution means use 259 observations each. The analysis mean uses 518 batch observations. The combined duration excludes HTTP and polling delays.

Locust repeatedly searched synthetic postings with seven clients and two worker threads. The 12,950 postings include repeated fixture data across 259 reports. Use this workload again to compare execution backends. The difference from the manual test does not establish a speedup from changing histogram buckets.
