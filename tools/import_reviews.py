"""Import a ratings export (JSON) into a Vinkoll cellar over the HTTP API.

Reads an export array and, for every wine entry, imports the wine by
Systembolaget article number and posts the owner's review. Built to be re-run
safely: wines that already exist are looked up, and every review carries a
deterministic Idempotency-Key derived from the article number and rating date,
so a re-run replays the original operations instead of duplicating them.

Expected JSON fields per entry (extra fields are ignored):
  article_number  full Systembolaget article number (string)
  name            wine name
  producer        producer (may be null)
  category        Swedish category string, used for the wine-only filter and
                  the wine_type mapping
  country         country (may be null)
  region          region (may be null)
  volume_ml       bottle size in ml (may be null; defaults to 750)
  rating          0-5; rating 0 means "no review" (the app scale is 1.0-5.0)
  comment         review note (may be null)
  rated_at        rating date, YYYY-MM-DD

Only wine categories are imported: the category must contain "vin"
(case-insensitive) or match the word "port" with a word boundary, so beer
styles such as "porter" are excluded. Excluded entries are logged.

The token is read only from an environment variable (VINKOLL_TOKEN by
default, override with --token-env) and is never written to disk or logged.

Usage:
  export VINKOLL_TOKEN=<your-token>
  python tools/import_reviews.py export.json
  python tools/import_reviews.py export.json --base-url https://cellar.example.com
  python tools/import_reviews.py export.json --base-url https://cellar.example.com \
      --create-missing --delay 0.5

--base-url is the server root; "/api/v1" is appended unless already present.
--create-missing also creates wines the provider no longer lists (import
answers 404), from the export data alone: name, producer, type, country,
region, volume and article number. No provider tasting data, image or retail
price is available for those.

Exit codes: 0 = every entry imported or replayed cleanly, 1 = completed with
failures or aborted after 5 consecutive server/network errors, 2 = usage or
configuration error (missing token, unreadable export).
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

DEFAULT_BASE_URL = "http://127.0.0.1:8003"
DEFAULT_DELAY_SECONDS = 0.4
DEFAULT_TOKEN_ENV = "VINKOLL_TOKEN"
REQUEST_TIMEOUT_SECONDS = 60
MAX_CONSECUTIVE_SERVER_ERRORS = 5
API_PREFIX = "/api/v1"

# The review Idempotency-Key scheme. Do not change: keys already stored in a
# cellar must keep replaying, so the derivation is fixed forever.
REVIEW_KEY_PREFIX = "vinkoll-betyg-review"

SUMMARY_KEYS = (
    "imported",
    "already_existing",
    "created_missing",
    "import_failed",
    "reviews_added",
    "reviews_skipped_rating_zero",
    "review_replay",
    "review_failed",
    "excluded_non_wine",
)


def log(line):
    print(line, flush=True)


def configure_stdout():
    """Emit UTF-8 so Swedish names and comments round-trip on any console."""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError, ValueError, OSError:
        pass  # Older Python or a replaced stream: keep the default encoding.


def is_wine(category):
    """Wine categories only: no beer, cider, rum, cognac or mixed drinks.

    Word-boundary match for port so "porter" (a beer style) does not match.
    """
    text = (category or "").lower()
    return "vin" in text or re.search(r"\bport\b", text) is not None


def wine_type(category):
    """Map a Swedish category to the API's wine_type choices."""
    text = (category or "").lower()
    if "mousserande" in text:
        return "sparkling"
    if "vitt" in text:
        return "white"
    if "rosé" in text or "rose" in text:
        return "rose"
    if "rött" in text:
        return "red"
    return "other"


def review_key(article_number, rated_at):
    """The deterministic review Idempotency-Key. Never change this derivation."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{REVIEW_KEY_PREFIX}:{article_number}:{rated_at}"))


def error_code(body):
    return body.get("error", {}).get("code") if isinstance(body, dict) else None


def instant_second(value):
    """The YYYY-MM-DDTHH:MM:SS part of an API timestamp, for string comparison.

    Both generated_at and operation.created_at are UTC instants from the same
    server, so comparing their second-precision prefixes needs no local clock
    and no datetime parsing.
    """
    return (value or "")[:19]


class ApiClient:
    """Minimal JSON client for the Vinkoll API. The token stays in memory."""

    def __init__(self, base_url, token):
        base = base_url.rstrip("/")
        self.base = base if base.endswith(API_PREFIX) else base + API_PREFIX
        self.token = token
        self.consecutive_errors = 0
        # Second-precision prefix of the first response's generated_at: the
        # server's clock at the start of this run, used to tell a clean replay
        # (operation created before the run) from a fresh write.
        self.run_started = None

    def call(self, method, path, body=None, idempotency_key=None):
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            request.add_header("Content-Type", "application/json; charset=utf-8")
        if idempotency_key:
            request.add_header("Idempotency-Key", idempotency_key)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        except urllib.error.URLError as exc:
            status, raw = 0, str(exc)[:200].encode("utf-8", "replace")
        if status >= 500 or status == 0:
            self.consecutive_errors += 1
        else:
            self.consecutive_errors = 0
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError, json.JSONDecodeError:
            parsed = {"raw": raw.decode("utf-8", "replace")[:200]}
        if self.run_started is None and isinstance(parsed, dict):
            self.run_started = instant_second(parsed.get("generated_at"))
        return status, parsed

    def aborted(self):
        return self.consecutive_errors >= MAX_CONSECUTIVE_SERVER_ERRORS


def is_replay(client, operation):
    """A 200 can be a clean replay: the operation predates this run.

    Both timestamps come from the server, so no local clock is involved. A
    write made during this run is stamped at or after the run's first
    response; a replayed operation keeps its original creation time.
    """
    created = instant_second(operation.get("created_at") if isinstance(operation, dict) else None)
    return bool(created) and bool(client.run_started) and created < client.run_started


def import_wine(client, entry, create_missing, stats):
    """Import one wine; return its id, or None when the import failed."""
    article = entry.get("article_number") or ""
    status, body = client.call("POST", "/wines/import", {"article_number": article})
    if status in (200, 201):
        stats["imported"] += 1
        return body["wine"]["id"]
    if status == 409 and error_code(body) == "already_imported":
        stats["already_existing"] += 1
        return body["error"]["details"]["wine_id"]
    if status == 404 and create_missing:
        return create_missing_wine(client, entry, stats)
    stats["import_failed"] += 1
    return None


def create_missing_wine(client, entry, stats):
    """Create a delisted wine from the export data; return its id or None."""
    article = entry.get("article_number") or ""
    payload = {
        "name": entry.get("name") or "",
        "producer": entry.get("producer") or "",
        "wine_type": wine_type(entry.get("category")),
        "country": entry.get("country") or "",
        "region": entry.get("region") or "",
        "volume_ml": entry.get("volume_ml") or 750,
        "article_number": article,
    }
    status, body = client.call("POST", "/wines", payload)
    if status == 201:
        stats["created_missing"] += 1
        return body["wine"]["id"]
    if status == 422:
        # Already created by an earlier run: find it by article number.
        query = urllib.parse.quote(str(article), safe="")
        _status, listing = client.call("GET", f"/wines?q={query}&limit=100")
        wine_id = next(
            (
                item["id"]
                for item in listing.get("items", [])
                if item.get("article_number") == article
            ),
            None,
        )
        if wine_id is not None:
            stats["already_existing"] += 1
            return wine_id
    stats["import_failed"] += 1
    return None


def add_review(client, entry, wine_id, stats):
    """Post the entry's review; return a short status word for the log line."""
    rating = entry.get("rating") or 0
    if rating == 0:
        stats["reviews_skipped_rating_zero"] += 1
        return "skipped(rating 0)"
    article = entry.get("article_number") or ""
    rated_at = entry.get("rated_at") or ""
    payload = {
        "date": rated_at,
        "score": rating,
        "notes": entry.get("comment") or "",
    }
    status, body = client.call(
        "POST", f"/wines/{wine_id}/reviews", payload, idempotency_key=review_key(article, rated_at)
    )
    if status in (200, 201):
        if is_replay(client, body.get("operation")):
            stats["review_replay"] += 1
            return "replay"
        stats["reviews_added"] += 1
        return "ok"
    if status == 409 and error_code(body) == "idempotency_key_reused":
        stats["review_replay"] += 1
        return "replay"
    stats["review_failed"] += 1
    return f"failed {status} {error_code(body) or ''}".strip()


def abort_if_needed(client, index):
    """Log and report when too many consecutive server/network errors occurred."""
    if not client.aborted():
        return False
    errors = client.consecutive_errors
    log(f"ABORT: {errors} consecutive server/network errors at entry {index}")
    return True


def load_entries(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        log(f"error: cannot read {path}: {exc}")
        raise SystemExit(2) from exc
    except json.JSONDecodeError as exc:
        log(f"error: {path} is not valid JSON: {exc}")
        raise SystemExit(2) from exc
    if not isinstance(data, list):
        log(f"error: expected a JSON array of entries in {path}")
        raise SystemExit(2)
    return data


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="import_reviews.py",
        description="Import a ratings export (JSON) into a Vinkoll cellar over the API.",
    )
    parser.add_argument("export", help="path to the JSON export (an array of entries)")
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"server root URL; {API_PREFIX} is appended unless present (default: %(default)s)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help="seconds to wait between entries (default: %(default)s)",
    )
    parser.add_argument(
        "--create-missing",
        action="store_true",
        help="create wines the provider no longer lists, from the export data",
    )
    parser.add_argument(
        "--token-env",
        default=DEFAULT_TOKEN_ENV,
        help="environment variable holding the API token (default: %(default)s)",
    )
    return parser.parse_args(argv)


def main(argv=None):
    configure_stdout()
    args = parse_args(argv)
    token = os.environ.get(args.token_env, "").strip()
    if not token:
        log(f"error: set the {args.token_env} environment variable to an API token")
        return 2
    entries = load_entries(args.export)
    client = ApiClient(args.base_url, token)
    stats = {key: 0 for key in SUMMARY_KEYS}

    wines = [entry for entry in entries if is_wine(entry.get("category"))]
    excluded = [entry for entry in entries if not is_wine(entry.get("category"))]
    stats["excluded_non_wine"] = len(excluded)
    for entry in excluded:
        log(f"EXCLUDED {entry.get('article_number')} {entry.get('name')} | {entry.get('category')}")
    log(f"importing {len(wines)} wine entries from {args.export}")
    log(f"{len(excluded)} non-wine entries excluded")

    total = len(wines)
    for index, entry in enumerate(wines, 1):
        article = entry.get("article_number") or ""
        name = entry.get("name") or ""
        wine_id = import_wine(client, entry, args.create_missing, stats)
        if abort_if_needed(client, index):
            log("SUMMARY " + json.dumps(stats, ensure_ascii=False))
            return 1
        if wine_id is None:
            log(f"[{index}/{total}] {article} wine - import failed {name}")
            time.sleep(args.delay)
            continue
        review_status = add_review(client, entry, wine_id, stats)
        log(f"[{index}/{total}] {article} wine {wine_id} review {review_status} {name}")
        if abort_if_needed(client, index):
            log("SUMMARY " + json.dumps(stats, ensure_ascii=False))
            return 1
        time.sleep(args.delay)

    log("SUMMARY " + json.dumps(stats, ensure_ascii=False))
    failed = stats["import_failed"] + stats["review_failed"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
