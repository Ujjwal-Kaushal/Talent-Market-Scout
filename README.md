# Talent Market Scout

[Local monitoring with Prometheus and Grafana](monitoring/README.md) covers setup, dashboard panels and example queries.

Enter a role and location such as **Registered Nurse, Texas** to explore who is hiring, what employers advertise for pay, and which skills appear in their ads. Review the search plan, adjust the date range and posting target, then download a market brief as **Markdown** or **JSON**.

[Quick start](#run-locally) · [Architecture](#architecture) · [Live configuration](#live-configuration) · [Workflow](#execution) · [Deployment](#deploy-on-render)

**Default mode uses synthetic fixtures.** It runs without keys and labels the output accordingly. Do not use these results for a hiring decision or publish them as market research.

## Architecture

```mermaid
flowchart TB
  user["Browser · HTML, CSS and JavaScript"]
  subgraph service["Python 3.12 · single web service"]
    api["FastAPI · signed sessions and run API"]
    executor["Background executor"]
    workflow["LangGraph · clarify, plan and review"]
    search["Search tool · fetch, filter and deduplicate"]
    workers["Parallel skill analysis · up to 25 ads per batch"]
    brief["Merge evidence and compute market metrics"]
    api --> executor --> workflow
    workflow --> search --> workers --> brief
    brief -->|JSON and Markdown| api
  end
  user -->|Start, poll or resume| api
  api -->|Progress, questions and downloads| user
  workflow <-->|Checkpoints and preferences| db[("PostgreSQL or local storage")]
  workflow <-->|Live intake and planning| gemini["Google Gemini"]
  search <-->|Live job listings| jobs["Adzuna"]
  workers <-->|Live skill suggestions| gemini
  classDef external fill:#e7f4ee,stroke:#126450,color:#103d34
  classDef core fill:#ededff,stroke:#5450b7,color:#22204c
  class gemini,jobs,db external
  class workflow,search,workers,brief core
```

The browser receives a run ID immediately and polls for progress. At a clarification or review step, LangGraph saves the state and releases the worker. The browser can close the connection and resume later with the same session. Demo mode replaces external API calls with local fixtures.

### Reading a brief

| Section | What to look for |
| --- | --- |
| Summary | Matches retained after filtering and deduplication, plus any shortfall against the requested target |
| Insights | Recent demand, leading employers, pay disclosure, salary percentiles and skill mentions, with supporting counts and confidence |
| Recommendations | Suggested title, annual salary band when supported, and skills to highlight |
| Hiring outlook | A demand-based estimate of hiring competition and the reason for the rating |
| Run notes | Clarifications, plan edits, search attempts, assumptions and limitations |

## Run locally

Use Python 3.12. From the project root in PowerShell run

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Linux or macOS use `.venv/bin/python` in place of `.venv\Scripts\python.exe`. Open http://127.0.0.1:8000 in a browser. Run tests with `.venv\Scripts\python.exe -m pytest -q`.

Choose **Create an account** and enter a company, email and password (8–128 characters). For an offline demo, use a test address like `recruiter@example.com` and a unique test password. No email is sent. Sign out from the dashboard header.

1. Try **Data Analyst, Bangalore** with review off. Download both reports.
2. Try **Engineer, Texas** with review on. Answer **Software Engineer** and **Austin**. Refresh the page while paused. Change the target to 20, then approve or cancel.
3. Save INR, run a US search and inspect the currency warning. Choose Local currency and save again to forget the preference.

Offline parsing supports simple role and location examples. Fixtures are capped at 62 ads. Tests use separate generated records to exercise parallel analysis above 200 postings.

### Verify parallel processing

Run this offline test from the project root to check that 225 distinct postings are split into nine batches of 25 and merged once. It prints the peak number of concurrent workers and checks the pooled median and skill counts.

```powershell
.venv\Scripts\python.exe -m pytest -q -s tests/test_scout.py::test_parallel_225
```

## Live configuration

Search any of the 19 markets in the [Adzuna Jobs API specification](https://developer.adzuna.com/swagger/spec/test2.json). Enter a country for a nationwide search or include a city to narrow it. The saved currency preference does not change the country or convert salaries.

| Market | Local currency |
| --- | --- |
| Austria, Belgium, France, Germany, Italy, Netherlands, Spain | EUR |
| Australia, Brazil, Canada, India | AUD, BRL, CAD, INR respectively |
| Mexico, New Zealand, Poland, Singapore | MXN, NZD, PLN, SGD respectively |
| South Africa, Switzerland, United Kingdom, United States | ZAR, CHF, GBP, USD respectively |

Copy .env.example to .env and set DEMO_MODE=false. Supply GOOGLE_API_KEY, MODEL_NAME, ADZUNA_APP_ID, ADZUNA_APP_KEY and a long random SESSION_SECRET. Choose an available Gemini model supporting structured output and tool calls. Restart the server. Check the mode label before searching.

Obtain credentials from [Google AI Studio](https://aistudio.google.com/) and [Adzuna](https://developer.adzuna.com/). Live requests send hiring inputs and posting excerpts to Gemini and search terms to Adzuna. Check quotas, costs and [provider permissions](https://developer.adzuna.com/docs/terms_of_service) before using live data. Disable verbose HTTP logging to avoid exposing query credentials. Keep .env private.

Local development uses SQLite checkpoints, `.local/accounts.sqlite` for accounts and sessions, and an in-memory LangGraph Store with a local currency file under .local. With DATABASE_URL set, PostgreSQL stores all three, including the new `scout_accounts` and `scout_sessions` tables. The database user needs permission to create tables. Plain HTTP sessions work when both ends are on loopback. Use HTTPS in deployment. Keep SESSION_SECRET stable.

### Account access

Each account owns its runs and preferences. Two people entering the same company still have separate accounts. Open **History** at `/history` to search completed reports by role or location, reopen a saved brief and download JSON or Markdown. Opening a brief reads its saved checkpoint without calling the job or model providers. The first visit indexes existing signed-in reports. Anonymous runs from before signup remain separate. Email verification and password recovery are outside this version.

Passwords use Argon2id. A signed HTTP-only cookie identifies a revocable session lasting up to 14 days. Sign-out revokes the current session. The single-process server allows 12 authentication attempts per minute per client IP, with a shared ceiling of 300. API clients must keep the cookie from `POST /auth/signup` or `POST /auth/login` when accessing preferences or runs.

## Execution

```mermaid
flowchart TD
  intake -->|ambiguous| clarify
  intake -->|unsupported country| unsupported
  intake -->|still unclear after clarification limit| unresolved
  clarify -->|resume| intake
  intake -->|clear| plan
  plan -->|optional| review
  review -->|cancel| cancelled
  review -->|approve edits| choose
  plan -->|direct| choose
  choose -->|queries available| fetch
  choose -->|no queries| split
  fetch -->|too few and retry available| broaden
  broaden -->|up to twice| choose
  fetch -->|target reached, stopped or exhausted| split
  split -->|Send| analyse
  analyse --> report
  split -->|no ads| empty
```

### Code guide

Start with `app/main.py` for application startup or `app/graph.py` to follow a search. The table follows one request through the system.

| Responsibility | Where to look |
| --- | --- |
| Browser | `app/index.html` loads `app/static/app.js` for forms and polling. `report.js` displays saved evidence using helpers in `dom.js`. |
| Session and API | `app/api.py` scopes each run to a signed session. `POST /runs` returns a run ID. `GET /runs/{id}` reports progress. `POST /runs/{id}/resume` consumes a pending interrupt ID once. |
| Execution and persistence | `app/runs.py` manages worker capacity and status. `app/storage.py` opens checkpoint and preference stores. |
| Routing and state | `app/graph.py` connects the nodes. `app/models.py` defines contracts, checkpoint state and the parallel batch reducer. |
| Search | In `app/workflow/`, `intake.py` handles clarification and review, `search.py` manages search rounds, and `postings.py` screens ads and selects extra pages. |
| External services | `app/providers.py` handles Gemini and validates tool calls. `app/adzuna.py` owns HTTP retries. `app/markets.py` maps countries to currencies. `app/demo.py` supplies offline data. |
| Analysis | `app/workflow/analysis.py` dispatches batches. `app/skills.py` checks skill mentions against the ad text. `app/metrics.py` counts each skill once per posting. |
| Reports | `app/notes.py` records coverage and limitations. `app/presentation.py` prepares report labels and Markdown. Insight IDs reference the JSON evidence map. |

Run `python -m pytest -q` in the activated virtual environment. With Ruff installed, use `ruff check app tests` and `ruff format --check app tests` for Python style checks.

### Reading the evidence

- Annual range midpoints are pooled before computing inclusive quartiles. Pay flagged as predicted is excluded. At least five comparable records are needed to recommend a band. Salary disclosure and comparable pay have separate counts.
- Confidence uses at least 30 supporting records with 70% coverage for High, or 10 with 40% for Medium. Other findings are Low. A short or interrupted search caps confidence at Medium. Outlook estimates competition from recent postings and employer breadth. Candidate supply is unknown.

## Skill counts

The most-requested list ranks skills by the number of distinct ads that require them, prefer them or describe their use in a duty. The model classifies context and Python checks for literal evidence, merges known aliases such as Postgres and PostgreSQL, and counts each posting ID once per skill. Ties sort alphabetically. The five leading skills appear in recommendations. Expand the full list to see every recognized skill, including incidental mentions, with supporting posting IDs. Keyword-only fallback preserves mentions without claiming demand. The JSON includes the complete request ranking and per-ad evidence. Older reports retain their original mention counts.

## Search retries and run notes

To follow new requests in a second PowerShell terminal, run

```powershell
Get-Content .\.local\scout.log -Encoding UTF8 -Tail 20 -Wait
```

Each JSON line has a UTC timestamp and shortened run identifier. The log includes structured Gemini intake and title responses, proposed tool calls, a sample of extracted skills, actual search calls and graph decisions. It excludes raw prompts, job descriptions and private model reasoning. Keep it private because search details from multiple sessions can appear. The log rotates at 2 MB with two backups.

The initial search uses the primary title. When the unique relevant count falls short of the target, the graph can run up to two more searches. It prioritizes approved alternatives, then widens the time window up to 90 days when permitted. A single-title search can widen dates on the first retry. With fixed dates, the graph can try unused titles or pages within the same window. Updating the day range starts a separate run with fixed dates.

Each live round can request up to six pages of 25 records, including the pages chosen by the model. When a full page yields matches spanning less than half the requested window, the graph also samples by relevance to reach older ads. It can fetch additional pages when filtering or duplicates leave a shortfall. Pagination keeps the same approved titles, location and date window. A round can finish above target because it keeps the final page and can check for older ads even after reaching the target.

The initial round and two possible expansions share a maximum of 18 page requests, excluding network retries. A retry counts only when a new round reaches the jobs tool. The brief shows the earliest and latest posting dates and the number of distinct dates represented. This sample cannot establish daily market totals. A single-date sample for a multi-day search caps confidence at Medium and makes the outlook provisional. A successful search with zero matches returns downloadable notes without a hiring outlook.

If an individual page stays unavailable after transport retries, the graph keeps successful pages and continues when the round has usable responses. An interrupted report with retries remaining offers **Retry search**. This preserves prior postings and the retry count in a separate thread. Reopening that report links to its existing continuation. **Update results** starts a fresh search for a selected date range instead.

The page and Markdown show questions and answers, plan review, postings analysed, assumptions, limitations and per-round counts. JSON includes these fields plus the plan history, individual page requests and supporting posting IDs. The count of new matches excludes duplicates across all rounds.

## Current limits

Live providers and Postgres require separate integration checks. Local tests mock network responses. Source dates and employers drive demand metrics. Salary fields are assumed annual in local currency unless an explicit period is supplied. No exchange rates are fetched. Strict title matching can miss synonyms and remote screening uses keywords. Location filtering relies on the provider. Descriptions are clipped to 2,000 characters and may omit skills. The brief uses deterministic templates.

Run one server process. Pending human decisions survive restart, but in-flight workers do not resume automatically.

## Deploy on Render

1. Push the reviewed files to `main`. In Render, create a Blueprint from this repository using `render.yaml`. Check the free web service plan and Singapore region before applying.
2. For live mode, enter `GOOGLE_API_KEY`, `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` and a TLS-enabled PostgreSQL `DATABASE_URL` in Render. Use a separate database or Neon branch to isolate hosted runs. The database user needs permission to create the LangGraph tables. Keep the generated `SESSION_SECRET` stable across releases so returning browsers can access their runs.
3. Visit `/healthz` on the service URL. Expect HTTP 200 and `{"ok":true,"demo":false}` in live mode. This checks access to the checkpoint and store tables. It does not call Gemini or Adzuna.
4. Search for `data, Hyderabad` with review enabled. Answer the clarification, refresh at plan review and confirm the same run resumes. Approve a small search, then verify the JSON and Markdown downloads. Check that a private browser window cannot open the same report.

The service URL is public. Live research shares a rolling limit of 60 submissions per hour across all users by default (`HOURLY_ACTIONS`). Starts, resumes and retries submitted through the API count. The counter resets on restart and one submission can make multiple provider calls. Configure provider quotas separately and review data retention before sharing. Automatic code deploys are disabled. Deploy reviewed commits manually from Render.
