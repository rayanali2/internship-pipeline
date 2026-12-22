# Internship pipeline

Python 3.12 job for Summer 2027 discovery → schema-safe Notion tracking → a personal Gmail digest. No auto-applying, browser automation, LinkedIn scraping, or outreach sending. **Notion rows are never deleted, `Apply Lane` is read-only except for clearing it during healthcheck closure, and properties/options are never created.**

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
| `REPORT_KEY` | Optional. Passphrase that encrypts the `pipeline-report` artifact; falls back to `NOTION_TOKEN` when unset |

### One-time Gmail OAuth (on your own computer)

Enable Gmail API in Google Cloud. Configure the OAuth consent screen and add your Gmail as a test user if in testing. Create a Desktop-app OAuth client. With `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET` exported, run:

```sh
python scripts/get_gmail_token.py
```

This uses `InstalledAppFlow.run_local_server(port=0)` and opens your local browser; approve `gmail.readonly` and `gmail.send`. Copy the printed refresh token directly into `GMAIL_REFRESH_TOKEN` locally/GitHub Secrets. It is not saved to a file. Do not paste the token into issues or logs. **Google OAuth apps in Testing mode issue refresh tokens that expire after seven days for these Gmail scopes.** Before relying on unattended runs, use **Publish app** on the OAuth consent screen / Audience page to move to Production, then generate a fresh refresh token and replace the local and GitHub secret values. Publishing is not the same as completing Google's verification; follow any account-specific consent or verification requirements. No compose/modify scope is requested. The only send operation constructs a digest addressed directly to `DIGEST_TO`; there is no arbitrary-recipient send interface.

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

`--dry-run` works with **only `NOTION_TOKEN`**: missing LLM key yields rule-based categories/resumes and an `auto-classified` note; missing Gmail configuration is recorded and Gmail steps skip. Proposed new rows and health/backfill updates print as property/value tables; requested values are followed by the schema-approved write-property names. No Notion writes or Gmail sends occur in dry-run. Pipeline dry-runs save `artifacts/run-report.json`, marked `dry_run: true`, with proposed changes. `--digest-preview PATH` is also read-only and writes only the explicitly requested HTML preview. Live Notion writes/readback and Gmail digest delivery have been exercised. A full-page digest preview was visually checked in headless Chrome at 390px width with no horizontal overflow; email-client-specific rendering still needs checking.

Each step is isolated; errors are printed in the final summary and collected for the digest. Pipeline runs, including dry-runs, save `artifacts/run-report.json` (contains private message subjects/links and row IDs: keep private). The pipeline workflow uploads it as a short-lived artifact. The digest workflow uses the latest main-branch pipeline run only if completed and started today in **America/Toronto**, including its UTC/DST boundaries. Otherwise, or if its artifact is unavailable, the digest shows **Today's pipeline run didn't complete** with an Actions link. Dry-run reports are explicitly labeled as proposals. The sent digest HTML is saved to `artifacts/digest.html` and uploaded as `digest-html`. Do not commit report files. Repeated manual digest runs send again; use dry-run/preview to inspect instead.

## Configuration and safety

Edit `config.yaml` for source URLs, ATS watchlists, keyword filters, the US defense/government-contractor blocklist, model IDs and `max_new` (default 40). Each source has its own parser module backed by shared table parsing. Date-unknown/stale postings are not new; unclear terms from every source, including Jobright, are retained with `⚠️ term not stated`, while explicit other terms are dropped. Citizenship, clearance and sponsorship exclusions remain in force. Gemini reports `established` for public companies, big tech, unicorns and well-funded startups; only explicit false drops an otherwise eligible US row. Unknown or failed classifications do not exclude it. Pipeline counts include each feed/watchlist as `name kept/fresh48h`: eligible fresh rows / all parsed rows within the existing 48-hour or reported-age window, before cross-source dedup and classification. Empty and failed sources remain visible as `0/0`. Source inactive/hidden entries remain in discovery inventory for cautious aggregator health checks. Aggregator-only missing inventory is not enough evidence to close a row; an explicit inactive match adds `Closed?` only. Direct links and expired fixed deadlines can close Wishlist/Preparing rows, never Applied or later. A temporary HTTP error does not close a row. Backfill requires an exact cleaned URL/Job ID or unique normalized company+position match; ambiguous matches suppress adds without risky backfill.

`jobright_mode: github_only` is the default and blocks every jobright.ai request, including redirects. Explicitly set `pages_ok` to allow **plain HTTPS GETs to `jobright.ai/jobs/info/<id>` only**, at most one request per 5.05 seconds. No cookies, authentication, ambient netrc credentials, custom request payloads or API calls are used. All other paths (especially `/swan/`), subdomains and nonstandard ports remain blocked in both modes. In pages_ok mode, new candidates' public pages are read to resolve a direct ATS/employer application link from HTML/embedded JSON before dedup; if no link is exposed, the cached public page can supply a deadline. Jobright 2026-named GitHub feeds contain current listings; their 2027 variants currently 404. Discovery preview itself only reads the GitHub feeds in either mode.

Public requests use an identifying User-Agent, run-local GET caching, manual redirect handling and at most one request per 1.05 seconds per host (5.05 seconds for opt-in Jobright pages). The sole UA exception is GET requests to Workday's `/wday/cxs/` JSON endpoint, which use a normal browser UA and `Accept: application/json`; redirects immediately revert to the identifying UA outside that endpoint. Pacing is unchanged. Notion uses this same conservative limit (below 3/sec). Redirects are revalidated against the Jobright mode/path policy; plaintext HTTP and literal private IPs are blocked, and authenticated cross-host redirects are refused. Redirectors are resolved on new candidates before dedup, preferring direct employer links. Workday failures, including HTTP/JSON failures, leave rows unchanged and count under **Workday checks skipped: N**; non-Workday 403s count under **403 checks skipped: N** instead of individual errors. Per-row diagnostic details, including each hop's HTTP status and Location, remain in the private run report. No login or user cookies are used.

Direct apply URLs from any source's full inventory, including stale source rows, replace Jobright links for the same company/title before new-row dedup. Existing Wishlist/Preparing rows can have Website and Job ID replaced together via backfill, even if Job ID is already filled; Applied/later Websites are untouched. Missing, inactive, homepage-only or ambiguous direct links are not guessed. This lookup never fetches Jobright.

Classification: one `classify(batch)` function; maximum 15 per call, body truncated to 4k characters, strict Pydantic/JSON response schema for Gemini, validated JSON mode for OpenAI. `LLM_PROVIDER=gemini` is default; optional `LLM_PROVIDER=openai` uses `OPENAI_API_KEY` and the configured mini model (add that secret yourself if selecting OpenAI). A failed batch is retried once in two halves (a singleton is retried once); failed halves use regex-based categories, category-based resumes and `auto-classified` fit notes. Underlying errors are logged. 429/503/404 retain bounded exponential backoff with configured fallback models. `gemini-2.5-flash` appeared in public docs but was **404/retired for the provided key**; the current configured `gemini-3.5-flash-lite` returned 200 in the setup probe; `gemini-3.8-flash` returned 503 and is a fallback. Model availability varies; update IDs in config as needed.

Outreach defaults to **To find + LinkedIn, no draft** for newly confirmed applications. The separate Claude task owns lanes/drafts. Set `DRAFT_OUTREACH: true` only to enable the optional Gemini fallback draft. Sent/reply matching reads Gmail; it never sends those drafts. Application matching compares role titles across all of a company's rows, regardless of Status. Only a confident Wishlist/Preparing match may become Applied. Exact/near-title Applied/later confirmations are silently skipped even when the company has Wishlist rows. A best match whose Notes say not applied, dropped or withdrawn is also silently skipped without changing Status; unresolved ambiguity goes to Needs confirmation. Skipped email IDs and decisions are retained only in the private run report for verification. Security/verification codes are ignored, and confirmations never become actions. A rejection email containing “unfortunately” or “not moving forward” changes exactly one confidently matched Applied row to Rejected and logs the change in the report. Other status changes remain prohibited. Action needed contains only online assessments, interview scheduling, and recruiter replies.

Closed/Closed? rows are excluded from Apply batch, Needs human, Manual apply and Deadlines. Healthcheck closure clears Apply Lane in the same update; other lane writes remain prohibited. Needs human shows only decision flags (Custom resume, Grad window, 12-month, French, Essay questions), Notes containing “term not stated”, and unresolved confirmation groups, capped at ten items plus a remainder count; Auto/Review rows never appear. Manual apply is a single count of Manual-lane rows with account-required/Workday forms and no other blockers or decisions. J-1 is informational only: its flag remains, but visa/sponsorship caveats are omitted from fit notes.

## GitHub Actions

The repository is `rayanali2/internship-pipeline`. For a new installation, create a repository (public keeps Actions minutes free; the report artifact is encrypted and the digest HTML is never uploaded), push main, add the six repository secrets above, and enable Actions. Review a dry-run before allowing real writes. GitHub CLI commands below require an authenticated `gh` session or a process-local `GH_TOKEN` with repository/Actions access; that token is separate from the six pipeline secrets and must not be committed.

* `.github/workflows/pipeline.yml`: AM primary `17 10 * * *` + backup `47 12 * * *`, PM primary `17 19 * * *` + backup `17 20 * * *` (one write per half-day slot), steps 1–5 via `python -m pipeline run`. Each run is capped by `run_budget_minutes` (config.yaml, default 40): posting fetches stop at 45% of it, classification at 70%, health checks at 92%, and the rest rolls to the next run (shown as "Deferred to next run" in the digest). LLM calls time out after 90s.
* `.github/workflows/digest.yml`: primary `3 13 * * *`, backup `33 15 * * *`, step 6 via `python -m pipeline digest`.
* Both support **workflow_dispatch** in the Actions UI. Pipeline has a boolean **dry_run** input, default **false**. Check it for a read-only validation; leaving it unchecked permits real writes. Scheduled runs do not supply the input and continue to write normally.
* Crons are fixed UTC. Pipeline primary: 05:17 Toronto standard / 06:17 daylight; backup: 07:47 standard / 08:47 daylight. Digest primary: 08:03 standard / 09:03 daylight; backup: 10:33 standard / 11:33 daylight. An external Toronto-aware cron may also dispatch at 05:17 and 08:03 local time. Actions delivery is best effort; triage should run between the primary pipeline and digest.
* Real pipeline runs check successful Actions runs and their report artifacts for today's Toronto date; a verified non-dry-run with no failed stages makes later invocations exit successfully without writes. Duplicate runs retain the original report for the digest. GitHub API/artifact failures stop the writing run rather than risking duplicates. Local real runs also require authenticated `gh`; Actions uses its read-only `github.token` with `actions: read`. Existing concurrency groups serialize scheduled and externally dispatched invocations.
* Digests check Gmail Sent for today's Toronto digest addressed only to `DIGEST_TO` and exit successfully if it was already sent. Sent-check failures prevent sending. Dry runs and previews bypass both daily guards and never satisfy them.
* Calendar dates, digest subjects, new-today, health checks and posting dates use `America/Toronto`. Timestamp freshness remains an inclusive 48 elapsed hours, including across DST changes; date-only source postings are interpreted at Toronto midnight.

```sh
# Read-only Actions validation (all six secrets remain available):
gh workflow run pipeline.yml --repo rayanali2/internship-pipeline --ref main -f dry_run=true
gh run list --repo rayanali2/internship-pipeline --workflow pipeline.yml --limit 1
gh run watch RUN_ID --repo rayanali2/internship-pipeline --exit-status

# REAL writes; omit dry_run or explicitly set it false only when intended:
gh workflow run pipeline.yml --repo rayanali2/internship-pipeline --ref main -f dry_run=false

# Sends today's digest to DIGEST_TO only if not already sent; run after the pipeline finishes:
gh workflow run digest.yml --repo rayanali2/internship-pipeline --ref main
```

A dry-run prints proposals in the Actions log and uploads a marked `run-report.json` artifact. A subsequent digest can use it when that run started today in Toronto, but clearly labels it as proposed changes only. Repeated real manual runs are subject to the same daily guards; `--dry-run` and `--digest-preview` remain available for repeated read-only checks.

## Live source verification and tests

All configured feed URLs and all 20 ATS board slugs were checked with paced `curl` and an identifying User-Agent on **2026-11-21 UTC**. Every configured URL/slug returned **200**. No starter watchlist slugs were dropped. Repeat manually with `python scripts/verify_sources.py` to generate `artifacts/source-verification.json` and raw responses locally. The entire `artifacts/` directory is ignored and is not part of the committed project.

### Dropped slugs and unavailable optional sources

**Dropped ATS watchlist slugs: none.** All 20 starter Greenhouse/Ashby/Lever slugs returned 200 in the dated check above and remain in `config.yaml`. This is a point-in-time check, not a guarantee of future availability.

Dead optional GitHub sources, not configured (the configured 2026-named Jobright feeds are used instead):
* `jobright-ai/2027-Software-Engineer-Internship/master/README.md` — 404
* `jobright-ai/2027-Product-Management-Internship/master/README.md` — 404
* `jobright-ai/2027-Data-Analysis-Internship/master/README.md` — 404

Format reality: Simplify has a live `.github/scripts/listings.json` array with `active`, `is_visible`, epoch `date_posted`, `terms`, degree/sponsorship fields; its README is HTML tables with Age. Canadian feed is Markdown with full dates and nested image links. Vansh is Markdown with HTML links and yearless dates. SpeedyApply uses Position/Salary/Posting/Age columns. Zapply uses Role/Posted/Visa/Apply with hour/day ages. Jobright uses Job Title links and yearless dates, including non-intern/full-time roles that are filtered out. Saved representative fixtures (some reduced ATS records) cover these formats. No network in pytest (requests blocked automatically).

```sh
pytest -q
python -m pipeline discover-preview
```

The second command is a **live public-source smoke check**, not literally offline: it is independent of private services and credentials, and prints per-source pre-filter/accepted counts, cross-source unique total, and the Canadian feed's remaining count after each filter. Deadline checks, Notion dedup, and LLM classification are not run by discovery preview. Live discovery can change between dry-run and execution; a real run recomputes proposals rather than applying a frozen approval snapshot.

Canadian feed investigation (2026-11-21): its newest rows are dated **November 17**, older than 48 hours; zero new candidates is expected, not a freshness-parser failure. Without the freshness filter, many Canadian roles qualify. The parser now also retains closed rows with no Apply link in the inventory (for health checks), and categories recognize Computer Vision Intern / Data Intern. Frozen-date fixture tests show the newest qualifying rows are accepted when actually fresh; the freshness cutoff was not relaxed.
