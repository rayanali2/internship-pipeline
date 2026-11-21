# Internship pipeline

Python 3.12 job for Summer 2027 discovery → schema-safe Notion tracking → a personal Gmail digest. No auto-applying, browser automation, LinkedIn scraping, or outreach sending. **Notion rows are never deleted, `Apply Lane` is read-only, and properties/options are never created.**

## Setup

```sh
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

Create a Notion internal integration, grant read/insert/update content, and share the Internship Tracker with it. The API uses `Notion-Version: 2025-09-03`, querying and creating pages with data source `4a02e0fa-d9bd-8358-b850-0744000ec40d` (not the database ID). At startup it reads the live data source schema. Missing properties and invalid select/status/multi-select values are skipped with warnings, never invented. Share the parent database through its Connections menu if the API says it cannot find the database/data source.

Set these six environment variables locally and as GitHub Actions repository secrets (never commit them):

| Secret | Purpose |
|---|---|
| `NOTION_TOKEN` | Internal integration token |
| `GEMINI_API_KEY` | Gemini AI Studio key |
| `GMAIL_CLIENT_ID` | Google Cloud **Desktop app** OAuth client ID |
| `GMAIL_CLIENT_SECRET` | Same OAuth client's secret |
| `GMAIL_REFRESH_TOKEN` | One-time flow below |
| `DIGEST_TO` | Your single plain email address; the only allowed recipient |

### One-time Gmail OAuth (on your own computer)

Enable Gmail API in Google Cloud. Configure the OAuth consent screen and add your Gmail as a test user if in testing. Create a Desktop-app OAuth client. With `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET` exported, run:

```sh
python scripts/get_gmail_token.py
```

This uses `InstalledAppFlow.run_local_server(port=0)` and opens your local browser; approve `gmail.readonly` and `gmail.send`. Copy the printed refresh token directly into `GMAIL_REFRESH_TOKEN` locally/GitHub Secrets. It is not saved to a file. Do not paste the token into issues or logs. Testing-mode OAuth refresh tokens can expire after seven days: move the consent app out of testing when appropriate. No compose/modify scope is requested. The only send operation constructs a digest addressed directly to `DIGEST_TO`; there is no arbitrary-recipient send interface.

## Run manually

```sh
# Public network only; no Notion, Gmail or Gemini credentials required:
python -m pipeline discover-preview

# First run: real schema + existing rows read, but NO writes or email:
python -m pipeline run --dry-run

# Read-only digest preview, no sends; can be used with only NOTION_TOKEN:
python -m pipeline digest --dry-run --digest-preview artifacts/digest.html

# Writes steps 1–5, but does not send a digest:
python -m pipeline run

# Step 6 only, after human/Claude triage:
python -m pipeline digest
```

`--dry-run` works with **only `NOTION_TOKEN`**: missing LLM key yields `⚠️ unclassified`; missing Gmail configuration is recorded and Gmail steps skip. Proposed new rows and health/backfill updates print as property/value tables; requested values are followed by the schema-approved write-property names. No Notion writes, Gmail sends or automatic run-report file writes occur in dry-run. `--digest-preview PATH` is also read-only and writes only the explicitly requested HTML preview. Real Notion dry-run, one real write, and Gmail delivery must be checked after credentials and database sharing are ready. HTML is responsive and escaped, but has not yet been visually checked in an email client or on mobile.

Each step is isolated; errors are printed in the final summary and collected for the digest. A real pipeline run saves `artifacts/run-report.json` (contains private message subjects/links and row IDs: keep private). The pipeline workflow uploads it as a short-lived artifact; the digest workflow downloads the latest completed main-branch run. Missing, unreadable or stale reports are explicitly noted in the digest. Do not commit report files. Repeated manual digest runs send again; use dry-run/preview to inspect instead.

## Configuration and safety

Edit `config.yaml` for source URLs, ATS watchlists, keyword filters, allowed large/well-funded US companies, model IDs and the ≤25-row cap. Each source has its own parser module backed by shared table parsing. Date-unknown/stale postings are not new; unclear terms on ordinary sources are retained with a warning, while Jobright feeds require an explicit Summer/May–Sep 2027 term. US companies not on the editable allowlist are dropped conservatively. Source inactive/hidden entries remain in discovery inventory for cautious aggregator health checks. Aggregator-only missing inventory is not enough evidence to close a row; an explicit inactive match adds `Closed?` only. Direct links and expired fixed deadlines can close Wishlist/Preparing rows, never Applied or later. A temporary HTTP error does not close a row. Backfill requires an exact cleaned URL/Job ID or unique normalized company+position match; ambiguous matches suppress adds without risky backfill.

`jobright_mode: github_only` is the default and blocks every jobright.ai request, including redirects. Explicitly set `pages_ok` to allow **plain HTTPS GETs to `jobright.ai/jobs/info/<id>` only**, at most one request per 5.05 seconds. No cookies, authentication, ambient netrc credentials, custom request payloads or API calls are used. All other paths (especially `/swan/`), subdomains and nonstandard ports remain blocked in both modes. In pages_ok mode, new candidates' public pages are read to resolve a direct ATS/employer application link from HTML/embedded JSON before dedup; if no link is exposed, the cached public page can supply a deadline. Jobright 2026-named GitHub feeds contain current listings; their 2027 variants currently 404. Discovery preview itself only reads the GitHub feeds in either mode.

Public requests use an identifying User-Agent, run-local GET caching, manual redirect handling and at most one request per 1.05 seconds per host (5.05 seconds for opt-in Jobright pages). Notion uses this same conservative limit (below 3/sec). Redirects are revalidated against the Jobright mode/path policy; plaintext HTTP and literal private IPs are blocked, and authenticated cross-host redirects are refused. Redirectors are resolved on new candidates before dedup, preferring direct employer links. ATS polling is limited to the public documented APIs; Workday health checks use the public posting endpoint specified in the brief. No login or user cookies are used.

Classification: one `classify(batch)` function; maximum 15 per call, body truncated to 4k characters, strict Pydantic/JSON response schema for Gemini, validated JSON mode for OpenAI. `LLM_PROVIDER=gemini` is default; optional `LLM_PROVIDER=openai` uses `OPENAI_API_KEY` and the configured mini model (add that secret yourself if selecting OpenAI). Failed/quota-limited batches degrade to unclassified. 429/503/404 have bounded exponential backoff with configured fallback models. `gemini-2.5-flash` appeared in public docs but was **404/retired for the provided key**; the current configured `gemini-3.5-flash-lite` returned 200 in the setup probe; `gemini-3.8-flash` returned 503 and is a fallback. Model availability varies; update IDs in config as needed.

Outreach defaults to **To find + LinkedIn, no draft** for newly confirmed applications. The separate Claude task owns lanes/drafts. Set `DRAFT_OUTREACH: true` only to enable the optional Gemini fallback draft. Sent/reply matching reads Gmail; it never sends those drafts. Application updates require a single company+role match; ambiguous emails go to Needs confirmation. OA/interview/rejection signals are advisory, not automatic status changes.

## GitHub Actions

Create a **private** GitHub repository, add a remote and push main yourself when ready (this project is initially local only). Add the six secrets, enable Actions and review the first dry-run before enabling real writes.

* `.github/workflows/pipeline.yml`: `0 11 * * *`, steps 1–5 via `python -m pipeline run`.
* `.github/workflows/digest.yml`: `0 13 * * *`, step 6 via `python -m pipeline digest`.
* Both support **workflow_dispatch** in the Actions UI. Crons are fixed UTC as requested; at 13:00 UTC the digest is 08:00 Toronto standard time / 09:00 daylight time. Actions scheduled delivery is best effort. Claude triage should run between the two workflows (~07:15 standard time).

## Live source verification and tests

All configured feed URLs and all 20 ATS board slugs were checked with paced `curl` and an identifying User-Agent on **2026-11-21 UTC**. Every configured URL/slug returned **200**. No starter watchlist slugs were dropped. Repeat manually with `python scripts/verify_sources.py` to generate `artifacts/source-verification.json` and raw responses locally. The entire `artifacts/` directory is ignored and is not part of the committed project.

Dead optional sources, not configured:
* `jobright-ai/2027-Software-Engineer-Internship/master/README.md` — 404
* `jobright-ai/2027-Product-Management-Internship/master/README.md` — 404
* `jobright-ai/2027-Data-Analysis-Internship/master/README.md` — 404

Format reality: Simplify has a live `.github/scripts/listings.json` array with `active`, `is_visible`, epoch `date_posted`, `terms`, degree/sponsorship fields; its README is HTML tables with Age. Canadian feed is Markdown with full dates and nested image links. Vansh is Markdown with HTML links and yearless dates. SpeedyApply uses Position/Salary/Posting/Age columns. Zapply uses Role/Posted/Visa/Apply with hour/day ages. Jobright uses Job Title links and yearless dates, including non-intern/full-time roles that are filtered out. Saved representative fixtures (some reduced ATS records) cover these formats. No network in pytest (requests blocked automatically).

```sh
pytest -q
python -m pipeline discover-preview
```

The second command is a **live public-source smoke check**, not literally offline: it is independent of private services and credentials, and prints per-source pre-filter/accepted counts, cross-source unique total, and the Canadian feed's remaining count after each filter. Deadline checks, Notion dedup, and LLM classification are not run by discovery preview. End-to-end acceptance remains pending actual database access and Gmail OAuth.

Canadian feed investigation (2026-11-21): its newest rows are dated **November 17**, older than 48 hours; zero new candidates is expected, not a freshness-parser failure. Without the freshness filter, many Canadian roles qualify. The parser now also retains closed rows with no Apply link in the inventory (for health checks), and categories recognize Computer Vision Intern / Data Intern. Frozen-date fixture tests show the newest qualifying rows are accepted when actually fresh; the freshness cutoff was not relaxed.
