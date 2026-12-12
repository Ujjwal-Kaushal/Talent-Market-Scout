# Talent Market Scout

Explore a hiring market from a role and location. The app can ask for clarification, pause for plan edits and return a structured brief with evidence IDs, hiring demand, salary quartiles and skill counts.

**Default mode uses synthetic fixtures.** It runs without keys and labels the output accordingly. Do not use these results for a hiring decision or publish them as market research.

## Run locally

Use Python 3.12. From the project root in PowerShell run

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Linux or macOS use `.venv/bin/python` in place of `.venv\Scripts\python.exe`. Open http://127.0.0.1:8000 in a browser. Run tests with `.venv\Scripts\python.exe -m pytest -q`.

1. Try **Data Analyst, Bangalore** with review off. Download both reports.
2. Try **Engineer, Texas** with review on. Answer **Software Engineer** and **Austin**. Refresh the page while paused. Change the target to 20, then approve or cancel.
3. Save INR, run a US search and inspect the currency warning. Choose Local currency and save again to forget the preference.

Offline parsing supports simple role and location examples. Fixtures are capped at 62 ads. Tests use separate generated records to exercise parallel analysis above 200 postings.

## Live configuration

Copy .env.example to .env and set DEMO_MODE=false. Supply GOOGLE_API_KEY, MODEL_NAME, ADZUNA_APP_ID, ADZUNA_APP_KEY and a long random SESSION_SECRET. Choose an available Gemini model supporting structured output and tool calls. Restart the server. Check the mode label before searching.

Obtain credentials from [Google AI Studio](https://aistudio.google.com/) and [Adzuna](https://developer.adzuna.com/). Live requests send hiring inputs and posting excerpts to Gemini and search terms to Adzuna. Check quotas, costs and [provider permissions](https://developer.adzuna.com/docs/terms_of_service) before using live data. Disable verbose HTTP logging to avoid exposing query credentials. Keep .env private.

Local development uses SQLite checkpoints and an in-memory LangGraph Store with a local currency file under .local. To use persistent Postgres checkpoints and Store, set DATABASE_URL to a PostgreSQL connection string. The database user needs permission to create tables. Plain HTTP sessions work when both ends are on loopback. Use HTTPS in deployment. Keep SESSION_SECRET stable. A browser cookie identifies the anonymous session.

## Execution

```mermaid
flowchart TD
  intake -->|ambiguous| clarify
  clarify -->|resume| intake
  intake -->|clear| plan
  plan -->|optional| review
  review -->|cancel| cancelled
  review -->|approve edits| choose
  plan -->|direct| choose
  choose --> fetch
  fetch -->|too few| broaden
  broaden -->|up to twice| choose
  fetch -->|enough or exhausted| split
  split -->|Send| analyse
  analyse --> report
  split -->|no ads| empty
```

- app/main.py creates session-bound threads and runs work in a bounded in-process executor. POST /runs returns a run ID. GET /runs/{id} reports progress. POST /runs/{id}/resume consumes the current interrupt ID once.
- app/graph.py defines conditional edges, retries and parallel workers. app/models.py holds state, the merge reducer and Pydantic contracts.
- app/providers.py isolates Gemini and the LangChain jobs tool. The model selects permitted queries and pages. The tool handles transport retries separately from two graph expansions.
- app/metrics.py computes all counts and renders the same validated MarketBrief in JSON and Markdown. Posting IDs in each insight reference the evidence map. Skills count once per posting with usable text.
- Annual range midpoints are pooled before computing inclusive quartiles. Pay flagged as predicted is excluded. At least five comparable records are needed to recommend a band. Salary disclosure and comparable pay have separate counts.
- Confidence uses at least 30 supporting records with 70% coverage for High, or 10 with 40% for Medium. Other findings are Low. A short or interrupted search caps confidence at Medium. Outlook estimates competition from recent postings and employer breadth. Candidate supply is unknown.

## Search retries and run notes

To follow new requests in a second PowerShell terminal, run

```powershell
Get-Content .\.local\scout.log -Encoding UTF8 -Tail 20 -Wait
```

Each JSON line has a UTC timestamp and shortened run identifier. The log includes structured Gemini intake and title responses, proposed tool calls, a sample of extracted skills, actual search calls and graph decisions. It excludes raw prompts, job descriptions and private model reasoning. Keep it private because search details from multiple sessions can appear. The log rotates at 2 MB with two backups.

The initial search uses the primary title. When the unique relevant count falls short of the target, the graph can run up to two more searches. It prioritizes approved alternatives, then widens the time window up to 90 days when permitted. A single-title search can widen dates on the first retry. With fixed dates, the graph can try unused titles or pages within the same window. Updating the day range starts a separate run with fixed dates.

One search round can include several pages. A retry counts only when a new round reaches the jobs tool. Network retries for a single page are separate. The graph stops on reaching the target or on a terminal provider error. Partial results carry a warning. A successful search with zero matches returns downloadable notes without a hiring outlook.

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
