# Monitoring Talent Market Scout

This local setup uses Docker Desktop on Windows for Grafana and Prometheus. FastAPI runs in your existing Python environment. The application still works without Docker. The default configuration leaves the HTTP metrics endpoint disabled.

## Start from PowerShell in the repository root

Start Docker Desktop and free ports 8000, 9090, 15672 and 3000. Stop any existing local Uvicorn server first. Use the project's activated virtual environment.

```powershell
uv pip install -r requirements.txt
python monitoring/start.py --demo
```

The demo uses a separate SQLite database under `.local/monitoring/.local` and synthetic jobs. Create a demo account there. To monitor your usual local app instead, stop the demo with Ctrl+C and run `python monitoring/start.py` without the flag. That reads your usual settings, including any live provider keys and database. Both modes use the same local monitoring volumes. Choose a time range that covers only the mode you want to inspect.

1. Open [Grafana](http://127.0.0.1:3000/d/scout/talent-market-scout) and sign in as **admin**. Retrieve the generated password privately using PowerShell. The command copies it to the clipboard.
   ```powershell
   (Get-Content -Raw .local/monitoring/admin_password).Trim() | Set-Clipboard
   ```
2. Check [Prometheus targets](http://127.0.0.1:9090/targets). The **scout** job should be UP. Wait for two five-second scrapes before testing a change in rate.
3. Open [Scout](http://127.0.0.1:8000), submit **Data Analyst, Bangalore**, and enable plan review. Leave it paused for a few seconds, approve it and return to Grafana. A pause and a completion count as two invocations of one search. View History and reopen the report. HTTP traffic increases while the report counter stays unchanged.
4. Stop Uvicorn with Ctrl+C. Stop the monitoring containers with the command below. Named volumes retain data between starts.
   ```powershell
   docker compose -f monitoring/compose.yaml down
   ```

RabbitMQ is included in this Compose file for the optional distributed worker
mode. Its management UI is at [RabbitMQ](http://127.0.0.1:15672), using the
default local `guest` account. Leave `CELERY_BROKER_URL` blank for the normal
two-thread executor. To enable the worker locally, start the stack, set
`CELERY_BROKER_URL=amqp://guest:guest@127.0.0.1:5672//` and
`CELERY_RESULT_BACKEND=rpc://`, run the web app, then start a worker with:

```powershell
python -m celery -A app.tasks.celery_app worker -Q scout.research --loglevel=INFO --pool=threads --concurrency=2 --prefetch-multiplier=1
```

The worker and web process must share `DATABASE_URL` in live mode. Do not use
the distributed path with the local SQLite fallback for a multi-process load.

## Follow a request

The browser calls FastAPI. The research executor admits a task, queues it, starts a thread and invokes LangGraph. Each node updates its own timer. A pause ends that invocation and frees its thread. A resume schedules another invocation. The browser's status checks are separate HTTP requests.

The Python Prometheus client stores observations in an in-memory registry per FastAPI app. Prometheus pulls a text snapshot from `/metrics` every five seconds and stores timestamped samples for seven days. Grafana sends PromQL queries to Prometheus and draws the results. It has no connection to the account database. Provisioning files register the data source and dashboard automatically.

## Read the dashboard

| Panel | What to look for |
| --- | --- |
| Scrape health | Prometheus generates `up`. A value of 1 means the last scrape succeeded. Provider and database health require separate checks. |
| Executing and waiting | Two occupied workers and a growing queue signal pressure. A queue of four with both workers busy fills all six slots. Fast demo tasks may finish between scrapes. |
| Postings analysed | Sum of postings in generated briefs since process startup. A new search can include previously seen ads. |
| Submissions | Accepted starts, retries, date updates and resumes versus capacity, hourly quota and executor errors. Authentication failures happen before submission. |
| Graph outcomes | Paused, completed with matches, empty brief, cancelled, insufficient input or unsupported market, and failed. A partial report with matches counts as completed. |
| Queue wait P95 | Approximate 95th percentile from submission to worker start. High queue wait with normal execution time suggests limited capacity. |
| Worker execution P95 | Time spent in the worker for one invocation. Excludes queue wait and time waiting for a human answer. |
| HTTP traffic and top routes | Includes status polling and history access. Repeated GETs do not imply extra Gemini or Adzuna calls. Metrics scrapes are excluded. |
| Node calls and mean time | Each analysis batch counts separately. A resumed interrupt can re-enter a node. Parallel durations overlap, so adding them overstates wall time. Fetch time includes filtering and transport retries. |
| Provider calls and latency | Gemini structured/tool-selection calls and Adzuna HTTP attempts, split by bounded operation and success/failure/rate-limit result. Retry reasons are counted separately. |

## PromQL examples

A metric plus one combination of labels identifies a time series. Labels are bounded categories such as node and outcome. Using a unique run ID as a label would create a new series per search and leak identifiers.

- **Gauge** values rise and fall. `scout_running + scout_queued` shows outstanding research work at the last scrape.
- **Counter** values accumulate until restart. `scout_submissions_total{decision="busy"}` counts capacity rejections. `increase(scout_submissions_total{decision="busy"}[15m])` estimates the increase over 15 minutes and handles resets.
- **Rate** estimates the per-second increase. `sum by (status) (rate(scout_http_requests_total[5m]))` groups HTTP requests by response class. Multiply by 60 for a per-minute average.
- **Histogram** observations populate cumulative upper-bound buckets, a sum and a count. `histogram_quantile(0.95, sum by (le) (rate(scout_queue_seconds_bucket[5m])))` estimates the wait at or below which 95% of observed tasks started. The label `le` means less than or equal to. Sparse samples and wide buckets reduce accuracy.
- **Mean** node time divides the rate of accumulated seconds by the rate of calls. No observations in the window can produce an empty chart. Check the counters before diagnosing an outage.
- **Provider latency** uses `histogram_quantile` over the finer buckets in `scout_provider_call_seconds`. Gemini token counters are populated only when the provider returns usage metadata; missing metadata is not estimated.

## Repeatable concurrency workload

The repository includes `loadtest/locustfile.py`. It logs in with a dedicated
test account, submits research runs, and polls them to completion. Use an
isolated demo database or test account; each task creates a real run and may
call Gemini and Adzuna when demo mode is off.

```powershell
$env:SCOUT_TEST_EMAIL = "loadtest@example.com"
$env:SCOUT_TEST_PASSWORD = "a-test-password"
uv tool run --from locust locust -f loadtest/locustfile.py --host http://127.0.0.1:8000 --users 7 --spawn-rate 7 --run-time 3m --headless
```

Record the same run settings before and after enabling Celery: accepted,
busy, completed, queue wait P95, worker P95, provider latency and HTTP error
rates. The comparison is meaningful only when the query, target, date range,
provider mode and number of users are unchanged.

Use [Prometheus](http://127.0.0.1:9090/query) or Grafana Explore to try these queries. A useful future alert is `up{job="scout"} == 0` sustained for one minute. No notifications are configured.

## Operations and limitations

- The launcher generates separate random credentials under ignored `.local/monitoring`. Grafana initializes its admin password on first startup. Keep those files private. A direct unauthenticated visit to `/metrics` should return 401. A normal launch without `METRICS_TOKEN` returns 404.
- The browser uses localhost. Inside Docker, Prometheus reaches the host through `host.docker.internal` and Grafana connects to `http://prometheus:9090` on the Compose network. A down target may indicate a stopped server, an unreachable host or a mismatched bearer token. Inspect the last scrape error in Targets.
- One app process owns these metrics. A restart resets the app counters. Historical samples remain in Prometheus. Multiple independent workers or replicas need separate scrape targets or multiprocess aggregation.
- This stack monitors the local app. For Render, configure an independent secret `METRICS_TOKEN` on the service and an authorized collector that scrapes the deployed HTTPS endpoint. Keep Grafana and Prometheus access controlled. Never put the application session secret or provider keys into monitoring settings.
- The dashboard measures application behaviour. It does not measure unique people, provider billing, job relevance accuracy or token usage.

References include [Prometheus metric types](https://prometheus.io/docs/concepts/metric_types/), [scrape configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/) and [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/).
