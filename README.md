# Furnishka Meta Lead Fetcher

A self-serve CLI starter kit solution for evaluating interaction with Meta's Graph API, parsing Lead Ads data, and building a robust, idempotent tool.

## What It Does

- Fetches Lead Ads data from Meta Graph API (`v16.0/{LEAD_FORM_ID}/leads`), or runs in **Offline Mode** against `data/meta_leads_sample.json`.
- Normalizes and flattens raw `field_data` into a simple schema: `lead_id`, `name`, `email`, `phone`, `created_time` (extra custom fields are flattened too).
- Skips and logs leads that have no email or phone.
- Persists seen lead IDs in SQLite (`data/seen_leads.db`) so repeated runs only output new leads, and skips duplicate IDs within the same run.
- Follows pagination (`paging.next`) until all pages are retrieved.
- Retries transient failures (network errors, HTTP `429`, `5xx`) with exponential backoff and a guard against pagination loops.
- Outputs new leads as `new_leads.json` or `new_leads.csv`.

## Project Structure

- `.gitignore` — excludes `.env`, virtualenvs, Python caches, local DBs, and generated output files.
- `.env.sample` — template for Meta credentials and Lead Form ID.
- `requirements.txt` — `requests` and `python-dotenv`.
- `data/meta_leads_sample.json` — sample payload used by Offline Mode.
- `data/seen_leads.db` — auto-generated SQLite database tracking seen lead IDs.
- `src/fetcher.py` — CLI entry point: fetching, normalization, deduplication, and output writing.
- `src/utils/db.py` — SQLite helper (`LeadDB`) for seen-lead tracking.

## Prerequisites

- Python 3.8+ installed and on your PATH
- Git installed
- A Meta (Facebook) developer account with Lead Ads access (Live API mode only)

## Meta Credentials

You can complete this assignment either with **Live API** access (**Option A**) or using **Offline Mode** (**Option B**). Offline Mode is accepted if you do not have Page/App access.

### What you need

- A Facebook **Page** that owns the **Lead Ads Form** you want to read
- A token that can access that Page with at least:
  - `leads_retrieval` (read Lead Ads data)
  - `pages_read_engagement` (general page read)
  - (often helpful) `pages_show_list`, `pages_manage_metadata`
- The **Lead Form ID** (the object whose `/leads` edge you query)

### Option A — Live API (recommended)

#### A1) Business System User token (long-lived; best for servers)
1. Create or pick a **Business** under Meta Business settings.
2. Create a **System User**, assign the **Page** as an **Asset**, and grant access relevant to Lead Ads.
3. Generate a **System User Access Token** for the App connected to that Business.
4. Store the token in your `.env` as `META_ACCESS_TOKEN`.

> If labels differ in the UI, look for: *Business Settings → Users → System Users*, *Add Assets*, *Generate Token/Access Token*, and make sure the **Page** asset is attached to the token.

#### A2) Page Access Token via Graph API Explorer (good for quick tests)
1. Open **Graph API Explorer**.
2. Select your App (any type that can read Page data).
3. Under **Permissions**, add `leads_retrieval` and `pages_read_engagement`.
4. Click **Get Page Access Token**, choose your Page, and approve.
5. Copy the token and use it as `META_ACCESS_TOKEN`.

> These tokens can be short-lived; acceptable for the assignment. If you know how, you may extend the token using the standard **long-lived exchange** with your App secret.

### Verify your token works

Replace placeholders and run these read-only checks:

```bash
# 1) Who am I? (basic check)
curl "https://graph.facebook.com/v16.0/me?access_token=${META_ACCESS_TOKEN}"

# 2) List lead forms on a Page
curl "https://graph.facebook.com/v16.0/${PAGE_ID}/leadgen_forms?access_token=${META_ACCESS_TOKEN}"

# 3) Fetch leads from a specific form
curl "https://graph.facebook.com/v16.0/${LEAD_FORM_ID}/leads?fields=id,created_time,field_data&access_token=${META_ACCESS_TOKEN}&limit=5"
```

### Obtain Meta Credentials (step by step)

1. **Create a Meta App**
   - Go to https://developers.facebook.com → **My Apps > Create App** → Choose **Business** → Next.
   - Under **Add Products**, select **Facebook Login** and **Leads Ads**, then **Set Up**.
2. **Generate a System User Access Token**
   - In Business Settings → **Users > System Users** → Create or select a system user.
   - Under **Add Assets**, assign your Facebook Page and grant `pages_read_user_content` and `leads_retrieval`.
   - Click **Generate New Token**, choose your system user and Page, then copy the long-lived token.
3. **Retrieve Lead Form ID**
   - In Ads Manager → **Lead Ads Forms**, click your form and copy the Form ID from the URL.
   - Or via Graph API Explorer:
     ```http
     GET /v16.0/{page_id}/leadgen_forms?access_token={META_ACCESS_TOKEN}
     ```

### Option B — Offline Mode (no Meta credentials needed)

Run with `--offline` to load `data/meta_leads_sample.json` instead of calling Meta:

```bash
python -m src.fetcher --offline --output json
```

The bundled sample contains two leads: lead `1001` has contact info, while lead `1002` has no email/phone and is skipped and logged.

## Setup

### 1. Install Dependencies

```bash
python -m venv .venv
# Windows (PowerShell): .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment (Live API only)

```bash
cp .env.sample .env
```

Open `.env` and fill in your credentials:

```dotenv
META_APP_ID=<your_meta_app_id>
META_APP_SECRET=<your_meta_app_secret>
META_ACCESS_TOKEN=<your_system_user_token>
LEAD_FORM_ID=<your_lead_form_id>
```

## Usage

Run commands from the project root:

```bash
# Live API: fetch leads since 2025-07-01 and output JSON
python -m src.fetcher --since 2025-07-01T00:00:00+0000 --output json

# Live API: output CSV
python -m src.fetcher --since 2025-07-01T00:00:00+0000 --output csv

# Offline Mode (uses data/meta_leads_sample.json)
python -m src.fetcher --offline --since 2025-07-01T00:00:00+0000 --output json
```

CLI options:

| Option | Description |
| --- | --- |
| `--since TIMESTAMP` | Only include leads created at/after this ISO-8601 timestamp (Unix timestamps also accepted). |
| `--output {json,csv}` | Output format (default: `json`). |
| `--offline` | Use `data/meta_leads_sample.json` instead of the Meta Graph API. |

## Output

- **`new_leads.json`** or **`new_leads.csv`**: contains only new, deduplicated leads from the current run (an empty array or header-only CSV if there are no new leads).
- **`data/seen_leads.db`**: SQLite database with a `seen_leads(lead_id TEXT PRIMARY KEY)` table tracking processed lead IDs.
- **Console logs**: skipped records, duplicates, API errors, and the final summary line.

Example normalized JSON output (`new_leads.json`):

```json
[
  {
    "lead_id": "1001",
    "name": "Alice Singh",
    "email": "alice@example.com",
    "phone": "+918123456789",
    "created_time": "2025-07-24T12:34:56+0000"
  }
]
```

CSV output uses the canonical columns plus any custom fields:

```csv
lead_id,name,email,phone,created_time
1001,Alice Singh,alice@example.com,+918123456789,2025-07-24T12:34:56+0000
```

## Idempotency Test & Sample Output Logs

Run Offline Mode twice. The first run writes lead `1001` and logs skipped lead `1002`; the second run finds no new leads:

```text
$ python -m src.fetcher --offline --since 2025-07-01T00:00:00+0000 --output json
2026-12-17 22:27:35 WARNING Skipping lead 1002 missing contact info
2026-12-17 22:27:35 INFO Wrote 1 lead(s) to new_leads.json
2026-12-17 22:27:35 INFO 0 duplicate(s) skipped, 1 lead(s) skipped without contact info
Fetched 2 leads, 1 new

$ python -m src.fetcher --offline --since 2025-07-01T00:00:00+0000 --output json
2026-12-17 22:27:35 WARNING Skipping lead 1002 missing contact info
2026-12-17 22:27:35 INFO Wrote 0 lead(s) to new_leads.json
2026-12-17 22:27:35 INFO 1 duplicate(s) skipped, 1 lead(s) skipped without contact info
Fetched 2 leads, 0 new
```

## Error Handling & Reliability

- **Transient failures**: network timeouts/connection errors, HTTP `429`, and HTTP `5xx` are retried up to 3 times with exponential backoff (`1s`, `2s`, `4s`) and `Retry-After` support; retry delays are capped at 30 seconds.
- **Non-retryable errors**: HTTP `4xx` responses and Graph API error payloads are logged with their message/code and exit with status `1`.
- **Pagination**: follows `paging.next` until exhausted and stops if a page URL repeats.
- **Missing contact info**: leads without an email and phone are skipped and logged, never written to output.
- **Missing configuration**: live mode fails fast with a clear message if `META_ACCESS_TOKEN`/`LEAD_FORM_ID` are missing or still placeholders; use `--offline` to run without credentials.
- **Database safety**: `data/seen_leads.db` is auto-created; an invalid/corrupt placeholder file is detected and recreated automatically. Leads are marked seen only after the output file is written.

## Submission Guidelines

1. Create a ZIP of your project directory (exclude `.env`, `.venv`, `.git`, `data/*.db`, generated `new_leads.json`/`new_leads.csv`, and `__pycache__`).
2. Include your `.env.sample` with dummy values.
3. Ensure your README clearly explains how to:
   - Install dependencies
   - Configure credentials
   - Run your tool
   - Interpret output
4. Provide sample output logs or screenshots (see the Idempotency Test section above).
5. Submit the ZIP via the link provided in the assignment brief (or email to the hiring address).

## Publishing to GitHub

1. **Create the repository** on GitHub named `tech_assignment` (skip README init).
2. **Initialize & Push**:

   ```bash
   git init
   git add .
   git commit -m "Complete Meta lead fetcher assignment"
   git branch -M main
   git remote add origin https://github.com/<your-username>/tech_assignment.git
   git push -u origin main
   ```

3. **Verify** `.env` is in `.gitignore` to avoid leaking credentials.
4. **Optional**: Enable branch protection and CI/secrets in Settings.
5. **Share URL**: `https://github.com/<your-username>/tech_assignment`
