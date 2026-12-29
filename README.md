# Talent Market Scout

Talent Market Scout helps hiring teams answer three questions about a role and location: who is hiring, what pay do employers disclose, and which skills do they request? Start with **Data Analyst, Bangalore**, review the evidence behind each finding, and download the brief as JSON or Markdown. Signed-in users can reopen previous reports from History.

## Run locally

Use Python 3.12. In PowerShell, from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [Scout](http://127.0.0.1:8000), create an account, and submit a search. The default demo uses synthetic postings and needs no API credentials. Try **Engineer, Texas** to see a clarification pause, or enable plan review to edit the target, titles and search window. See the [sample runs](samples/) for completed examples.

## Live configuration

Copy [.env.example](.env.example) to `.env`, set the values below, and restart the relevant processes. Keep credentials private.

| Setting | Purpose |
| --- | --- |
| `DEMO_MODE=false` | Enable Gemini and Adzuna. Check `/healthz` for the active mode. |
| `GOOGLE_API_KEY`, `MODEL_NAME` | Gemini credentials and a model supporting structured responses and tool calls. |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Search live postings through Adzuna's country-specific API. |
| `SESSION_SECRET` | Stable signing secret for browser sessions. Required in live mode. |
| `DATABASE_URL` | PostgreSQL for accounts, sessions, checkpoints, preferences and distributed task status. Local development can use SQLite files under `.local`. |
| `CELERY_BROKER_URL` | Select RabbitMQ/Celery execution. Leave blank for the two-thread executor. |
| `METRICS_TOKEN` | Enable the bearer-protected Prometheus endpoint. |

## Architecture

```mermaid
flowchart LR
  Browser -->|Start, poll, resume| API[FastAPI]
  API -->|Default| Pool[Two background threads]
  API -->|Optional publish| MQ[RabbitMQ]
  MQ -->|scout.research| Worker[Celery worker]
  Pool --> Graph[LangGraph workflow]
  Worker --> Graph
  Graph --> Gemini[Gemini: interpret and extract]
  Graph --> Adzuna[Adzuna: search postings]
  Graph -->|Save checkpoints and report| DB[(Storage)]
  Worker -->|Record invocation status| DB
  API <-->|Account, status and history| DB
  Grafana -->|Query| Prometheus
  Prometheus -->|Scrape web metrics| API
```

FastAPI returns a run ID when a submission is accepted. The browser polls for progress. Both execution modes run the same graph. In Celery mode a separate process consumes the message and records whether that invocation is queued, running, done or failed. A completed invocation can leave the search paused for human input.

## Search workflow

```mermaid
flowchart TD
  Start([New search]) --> Intake
  Intake -->|Missing details| Clarify
  Clarify -->|Resume with answers| Intake
  Intake -->|Unsupported or unresolved| Stop([Explain limitation])
  Intake -->|Clear| Plan
  Plan -->|Review enabled| Review
  Review -->|Cancel| Cancelled
  Review -->|Approve or edit| Choose
  Plan -->|Proceed| Choose
  Choose -->|Approved tool calls| Fetch
  Fetch -->|Shortfall and budget available| Broaden
  Broaden --> Choose
  Choose -->|No more calls| Split
  Fetch -->|Ready to analyse| Split
  Split -->|Send posting batches| Analyse
  Analyse -->|Merge by batch| Report
  Split -->|No matches| Empty[Downloadable run notes]
```

The live workflow validates model-selected titles and pages, filters postings, removes duplicates and can broaden a search twice. A round can fetch up to six pages of 25 ads. Batches are analysed in parallel. Python pools the evidence before calculating salary percentiles and counts each skill once per posting.

## Read a report

- **Demand** covers unique matching ads, posting dates and known employers in the sample.
- **Compensation** uses comparable advertised pay in the local currency. The suggested annual band spans P25–P75 and requires five comparable ads. Predicted pay is excluded. Currency preferences do not enable FX conversion.
- **Skills** are ranked by distinct supporting ads, with aliases merged. The appendix includes distinct recognized skills and the JSON links findings to posting IDs.
- **Coverage** depends on Adzuna's supported markets, the search budget and the available description text. The hiring outlook estimates competition from demand. It does not measure candidate supply.

## Run with RabbitMQ

For a local Windows setup, start Docker Desktop and run:

```powershell
docker compose -f monitoring/compose.yaml up -d rabbitmq
```

Set `CELERY_BROKER_URL=amqp://guest:guest@127.0.0.1:5672//` in the local `.env`. Restart FastAPI. In a second terminal, from the same repository root, run:

```powershell
.\.venv\Scripts\python.exe -m celery -A app.tasks.celery_app worker -Q scout.research --pool=threads --concurrency=2 --prefetch-multiplier=1 --loglevel=INFO
```

After the worker prints **ready**, submit a search and look for **scout.execute_run received** in that terminal. Use shared PostgreSQL for separate hosts. Admission is capped at six outstanding runs per web process. Adding workers alone does not change that limit. Automatic reclamation after a worker dies mid-run is not implemented.

## Monitoring and load testing

Follow the [monitoring guide](monitoring/README.md) for Grafana credentials, Prometheus targets and Locust commands. Prometheus scrapes the web process every five seconds. Its worker gauges describe the in-process executor; measuring distributed worker latency requires a worker scrape target or aggregation. A Gemini 429 in the worker log indicates a provider limit. A busy 429 from `POST /runs` indicates application capacity.

The [recorded workloads](loadtest/results/) include synthetic and live observations. Compare like workloads using the same provider mode, worker count and query. A five-minute rolling P95 and a whole-run mean describe different statistics.

## Deployment and development

The [Render Blueprint](render.yaml) deploys the web service from `main` on commit. Configure live secrets and PostgreSQL in Render, then check `/healthz`. Hosted Celery execution also requires a reachable broker and a separately deployed worker sharing the database and provider settings. The Blueprint does not provision those services or the local monitoring stack.

| Code | Responsibility |
| --- | --- |
| `app/main.py`, `app/api.py`, `app/auth.py` | Startup, authenticated routes and account access |
| `app/runs.py`, `app/tasks.py`, `app/task_status.py` | Admission, execution and invocation status |
| `app/graph.py`, `app/workflow/` | Routing, interruptions, search rounds and batch analysis |
| `app/providers.py`, `app/adzuna.py` | Gemini and job search clients |
| `app/metrics.py`, `app/presentation.py` | Market statistics and report rendering |
| `app/monitoring.py`, `monitoring/` | Operational metrics and dashboard provisioning |

Run the offline test suite with `.\.venv\Scripts\python.exe -m pytest -q`. For the batch-processing example, run `python -m pytest -q -s tests/test_scout.py::test_parallel_225` in the activated environment.
