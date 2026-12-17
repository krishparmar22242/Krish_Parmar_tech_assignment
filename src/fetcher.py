#!/usr/bin/env python3
"""Fetch Meta Lead Ads leads, normalize them, and write only new leads."""

import argparse
import csv
import json
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from dotenv import load_dotenv

try:
    from src.utils.db import LeadDB
except ImportError:  # Support both `python -m src.fetcher` and `python src/fetcher.py`.
    from utils.db import LeadDB

GRAPH_API_VERSION = "v16.0"
GRAPH_API_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
REQUEST_TIMEOUT = 30
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 1.0
MAX_RETRY_DELAY = 30.0

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_LEADS_PATH = BASE_DIR / "data" / "meta_leads_sample.json"
DB_PATH = BASE_DIR / "data" / "seen_leads.db"

CANONICAL_FIELDS = ["lead_id", "name", "email", "phone", "created_time"]

FIELD_ALIASES = {
    "full_name": "name",
    "name": "name",
    "email": "email",
    "e-mail": "email",
    "email_address": "email",
    "phone": "phone",
    "phone_number": "phone",
    "mobile": "phone",
    "mobile_number": "phone",
}


def _has_value(value):
    return value is not None and str(value).strip() != ""


def parse_timestamp(value):
    """Parse ISO-8601 strings or Unix timestamps into a UTC-aware datetime."""
    if value is None:
        return None

    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            return parse_timestamp(float(text))

        normalized = text
        if normalized.endswith(("Z", "z")):
            normalized = normalized[:-1] + "+00:00"

        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            dt = None
            for fmt in (
                "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S.%f%z",
                "%Y-%m-%d %H:%M:%S%z",
                "%Y-%m-%d",
            ):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            if dt is None:
                return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_unix_timestamp(value):
    parsed = parse_timestamp(value)
    if parsed is None:
        raise ValueError(f"Invalid timestamp value: {value!r}")
    return int(parsed.timestamp())


def _retry_delay(attempt):
    return min(RETRY_BACKOFF_BASE * (2 ** attempt), MAX_RETRY_DELAY)


def _retry_after_seconds(response):
    header = response.headers.get("Retry-After")
    if not header:
        return None
    try:
        return min(max(float(header), 0.0), MAX_RETRY_DELAY)
    except (TypeError, ValueError):
        return None


def _log_api_error(response):
    message = ""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
            code = error.get("code")
            subcode = error.get("error_subcode")
            if code is not None:
                suffix = f"/{subcode}" if subcode is not None else ""
                message = f"{message} (code {code}{suffix})".strip()
    if not message:
        message = (response.text or "").strip()[:300] or str(response.reason)
    logging.error(
        "Meta API request failed with HTTP %d: %s", response.status_code, message
    )


def _request_with_retries(
    url, params=None, timeout=REQUEST_TIMEOUT, max_retries=MAX_RETRIES
):
    """GET a URL, retrying transient network errors and throttling/5xx responses."""
    attempt = 0
    while True:
        try:
            response = requests.get(url, params=params, timeout=timeout)
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ) as exc:
            if attempt >= max_retries:
                raise
            delay = _retry_delay(attempt)
            attempt += 1
            logging.warning(
                "Network error (%s); retrying in %.1fs (retry %d/%d)",
                exc.__class__.__name__,
                delay,
                attempt,
                max_retries,
            )
            time.sleep(delay)
            continue
        except requests.exceptions.RequestException:
            raise

        if response.status_code == 429 or 500 <= response.status_code < 600:
            if attempt >= max_retries:
                _log_api_error(response)
                response.raise_for_status()
            delay = _retry_after_seconds(response)
            if delay is None:
                delay = _retry_delay(attempt)
            attempt += 1
            logging.warning(
                "Transient HTTP %d; retrying in %.1fs (retry %d/%d)",
                response.status_code,
                delay,
                attempt,
                max_retries,
            )
            time.sleep(delay)
            continue

        if response.status_code >= 400:
            _log_api_error(response)
            response.raise_for_status()

        return response


def fetch_leads(access_token, form_id, since=None):
    """Fetch every lead for a form from the Graph API, following pagination."""
    if not _has_value(access_token):
        raise ValueError("META_ACCESS_TOKEN is required")
    if not _has_value(form_id):
        raise ValueError("LEAD_FORM_ID is required")

    url = f"{GRAPH_API_URL}/{str(form_id).strip()}/leads"
    params = {
        "access_token": str(access_token).strip(),
        "fields": "field_data,created_time,id",
    }
    if since is not None:
        params["since"] = _to_unix_timestamp(since)

    all_leads = []
    seen_urls = set()
    while url:
        if url in seen_urls:
            logging.warning(
                "Pagination loop detected; stopping before requesting a page twice"
            )
            break
        seen_urls.add(url)

        response = _request_with_retries(url, params=params)
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("Meta API returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Meta API returned an unexpected response format")
        if payload.get("error"):
            error = payload["error"]
            message = error.get("message") if isinstance(error, dict) else error
            raise RuntimeError(f"Meta API error: {message}")

        page = payload.get("data") or []
        if not isinstance(page, list):
            raise RuntimeError("Meta API response 'data' is not a list")
        all_leads.extend(page)

        paging = payload.get("paging") or {}
        next_url = paging.get("next") if isinstance(paging, dict) else None
        url = urljoin(url, next_url) if next_url else None
        params = None

    return all_leads


def fetch_leads_offline(sample_path=SAMPLE_LEADS_PATH):
    """Load leads from the bundled JSON sample (Offline Mode, Option B)."""
    path = Path(sample_path)
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except OSError as exc:
        raise RuntimeError(f"Could not read sample leads file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Sample leads file {path} is not valid JSON: {exc}") from exc

    if isinstance(payload, dict):
        leads = payload.get("data")
    elif isinstance(payload, list):
        leads = payload
    else:
        leads = None
    if not isinstance(leads, list):
        raise RuntimeError(f"Sample leads file {path} must contain a 'data' list")
    return leads


def normalize_lead(raw):
    """Flatten raw Meta lead JSON into the canonical lead schema."""
    raw = raw if isinstance(raw, dict) else {}
    lead = {
        "lead_id": raw.get("id"),
        "name": None,
        "email": None,
        "phone": None,
        "created_time": raw.get("created_time"),
    }
    first_name = None
    last_name = None

    for field in raw.get("field_data") or []:
        if not isinstance(field, dict):
            continue
        field_name = field.get("name")
        if not field_name:
            continue
        key = str(field_name).strip().lower()
        values = field.get("values") or []
        value = values[0] if values else None

        if key in ("first_name", "last_name"):
            if key == "first_name":
                first_name = value
            else:
                last_name = value
            continue

        canonical = FIELD_ALIASES.get(key)
        if canonical:
            if not _has_value(lead.get(canonical)):
                lead[canonical] = value
        else:
            extra_name = str(field_name)
            if extra_name not in lead:
                lead[extra_name] = value

    if not _has_value(lead.get("name")):
        name_parts = [
            str(part).strip()
            for part in (first_name, last_name)
            if _has_value(part)
        ]
        if name_parts:
            lead["name"] = " ".join(name_parts)

    return lead


def _csv_fieldnames(leads):
    fieldnames = list(CANONICAL_FIELDS)
    for lead in leads:
        for key in lead:
            if key not in fieldnames:
                fieldnames.append(key)
    return fieldnames


def write_output(leads, output_format):
    """Write the new leads to new_leads.json or new_leads.csv."""
    if output_format == "json":
        path = Path("new_leads.json")
        with path.open("w", encoding="utf-8") as handle:
            json.dump(leads, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
    else:
        path = Path("new_leads.csv")
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=_csv_fieldnames(leads))
            writer.writeheader()
            writer.writerows(leads)
    logging.info("Wrote %d lead(s) to %s", len(leads), path)
    return path


def _is_configured(value):
    if not _has_value(value):
        return False
    normalized = str(value).strip().lower()
    return not (normalized.startswith("your_") or normalized.startswith("<your"))


def main(argv=None):
    load_dotenv()
    parser = argparse.ArgumentParser(description="Fetch Meta leads from a Lead Ads form")
    parser.add_argument(
        "--since",
        help="Only include leads created at/after this ISO-8601 timestamp",
    )
    parser.add_argument(
        "--output",
        choices=["json", "csv"],
        default="json",
        help="Output file format (default: json)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Use data/meta_leads_sample.json instead of calling the Meta API",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    since_dt = None
    if args.since is not None:
        since_dt = parse_timestamp(args.since)
        if since_dt is None:
            parser.error(
                f"Invalid --since timestamp: {args.since!r}. "
                "Use ISO-8601, e.g. 2025-07-01T00:00:00+0000"
            )

    if args.offline:
        try:
            raw_leads = fetch_leads_offline()
        except RuntimeError as exc:
            logging.error("Offline mode failed: %s", exc)
            return 1
    else:
        access_token = os.getenv("META_ACCESS_TOKEN")
        form_id = os.getenv("LEAD_FORM_ID")
        if not _is_configured(access_token) or not _is_configured(form_id):
            logging.error(
                "META_ACCESS_TOKEN and LEAD_FORM_ID must be set in .env. "
                "Copy .env.sample to .env, or pass --offline to use "
                "data/meta_leads_sample.json."
            )
            return 1
        try:
            raw_leads = fetch_leads(access_token, form_id, since=since_dt)
        except (requests.exceptions.RequestException, RuntimeError, ValueError) as exc:
            logging.error("Failed to fetch leads from Meta: %s", exc)
            return 1

    try:
        db = LeadDB(str(DB_PATH))
    except (sqlite3.Error, OSError) as exc:
        logging.error("Could not initialize leads database: %s", exc)
        return 1

    new_leads = []
    seen_in_run = set()
    duplicates = 0
    skipped_contact = 0
    try:
        for raw in raw_leads:
            if not isinstance(raw, dict):
                logging.warning("Skipping malformed lead entry (expected a JSON object)")
                continue

            lead = normalize_lead(raw)
            lead_id = lead.get("lead_id")
            if not _has_value(lead_id):
                logging.warning("Skipping lead missing an id")
                continue
            lead_id = str(lead_id).strip()
            lead["lead_id"] = lead_id

            if since_dt is not None:
                created_dt = parse_timestamp(lead.get("created_time"))
                if created_dt is None:
                    logging.warning(
                        "Lead %s has missing/invalid created_time; "
                        "cannot apply --since filter",
                        lead_id,
                    )
                elif created_dt < since_dt:
                    continue

            if not _has_value(lead.get("email")) and not _has_value(lead.get("phone")):
                logging.warning("Skipping lead %s missing contact info", lead_id)
                skipped_contact += 1
                continue

            if lead_id in seen_in_run or db.is_seen(lead_id):
                duplicates += 1
                continue

            seen_in_run.add(lead_id)
            new_leads.append(lead)

        try:
            write_output(new_leads, args.output)
        except OSError as exc:
            logging.error("Failed to write output file: %s", exc)
            return 1

        # Mark only after the output file has been written successfully.
        db.mark_seen_many([lead["lead_id"] for lead in new_leads])
    except sqlite3.Error as exc:
        logging.error("Database error: %s", exc)
        return 1
    finally:
        db.close()

    logging.info(
        "%d duplicate(s) skipped, %d lead(s) skipped without contact info",
        duplicates,
        skipped_contact,
    )
    print(f"Fetched {len(raw_leads)} leads, {len(new_leads)} new")
    return 0


if __name__ == "__main__":
    sys.exit(main())
