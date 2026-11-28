"""S3-backed forecast cache + shared login session state.

Both Lambdas (the scheduled scraper and the on-demand MCP server) read/write
through this module so a login session and scraped data can be shared across
cold starts and across the two functions.
"""
import json
import os

import boto3
from botocore.exceptions import ClientError

BUCKET = os.environ.get("SKI_MCP_CACHE_BUCKET", "ski-mcp-cache-758655430746")
SESSION_KEY = "session/storage_state.json"

_s3 = boto3.client("s3")


def _forecast_key(resort: str, elevation: str) -> str:
    return f"forecast/{resort}/{elevation}.json"


def _history_key(resort: str, elevation: str) -> str:
    return f"history/{resort}/{elevation}.json"


def get_cached_forecast(resort: str, elevation: str) -> dict | None:
    """Return the cached forecast for (resort, elevation), or None if never scraped.

    No age filtering here — there's no live on-demand scrape to fall back to
    (scraping runs on a schedule outside AWS, see core/scraper.py's docstring),
    so callers decide what to do with a stale-but-present result themselves.
    """
    try:
        obj = _s3.get_object(Bucket=BUCKET, Key=_forecast_key(resort, elevation))
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise

    return json.loads(obj["Body"].read())


def put_cached_forecast(resort: str, elevation: str, data: dict) -> None:
    _s3.put_object(
        Bucket=BUCKET,
        Key=_forecast_key(resort, elevation),
        Body=json.dumps(data).encode("utf-8"),
        ContentType="application/json",
    )


def get_history(resort: str, elevation: str) -> dict:
    """Return the archived per-date history for (resort, elevation): {date: [periods]}."""
    try:
        obj = _s3.get_object(Bucket=BUCKET, Key=_history_key(resort, elevation))
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return {}
        raise
    return json.loads(obj["Body"].read())


def update_history(resort: str, elevation: str, periods: list[dict]) -> None:
    """Merge a freshly-scraped set of periods into the persistent history archive.

    Each date's periods are replaced wholesale with the latest scrape's view of
    that date (last-write-wins per date) — same-day forecasts firm up into a
    decent approximation of actuals by the time a date rolls off the forecast
    window, and this keeps capturing the latest known value for it until then.
    Unlike the forecast cache, this is never overwritten with a fresh empty
    dict — it only ever grows, building a real record over time.
    """
    history = get_history(resort, elevation)

    by_date: dict[str, list[dict]] = {}
    for period in periods:
        by_date.setdefault(period["date"], []).append(period)

    history.update(by_date)

    _s3.put_object(
        Bucket=BUCKET,
        Key=_history_key(resort, elevation),
        Body=json.dumps(history).encode("utf-8"),
        ContentType="application/json",
    )


def get_session_state() -> dict | None:
    """Playwright storage_state (cookies etc.) saved from the last successful login."""
    try:
        obj = _s3.get_object(Bucket=BUCKET, Key=SESSION_KEY)
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise
    return json.loads(obj["Body"].read())


def put_session_state(storage_state: dict) -> None:
    _s3.put_object(
        Bucket=BUCKET,
        Key=SESSION_KEY,
        Body=json.dumps(storage_state).encode("utf-8"),
        ContentType="application/json",
    )
