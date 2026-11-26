"""S3-backed forecast cache + shared login session state.

Both Lambdas (the scheduled scraper and the on-demand MCP server) read/write
through this module so a login session and scraped data can be shared across
cold starts and across the two functions.
"""
import json
import os
import time
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

BUCKET = os.environ.get("SKI_MCP_CACHE_BUCKET", "ski-mcp-cache-758655430746")
SESSION_KEY = "session/storage_state.json"

_s3 = boto3.client("s3")


def _forecast_key(resort: str, elevation: str) -> str:
    return f"forecast/{resort}/{elevation}.json"


def get_cached_forecast(resort: str, elevation: str, max_age_minutes: int | None = None) -> dict | None:
    """Return the cached forecast for (resort, elevation), or None if missing/stale."""
    try:
        obj = _s3.get_object(Bucket=BUCKET, Key=_forecast_key(resort, elevation))
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise

    data = json.loads(obj["Body"].read())

    if max_age_minutes is not None:
        scraped_at = datetime.fromisoformat(data["scraped_at"])
        age_minutes = (datetime.now(timezone.utc) - scraped_at).total_seconds() / 60
        if age_minutes > max_age_minutes:
            return None

    return data


def put_cached_forecast(resort: str, elevation: str, data: dict) -> None:
    _s3.put_object(
        Bucket=BUCKET,
        Key=_forecast_key(resort, elevation),
        Body=json.dumps(data).encode("utf-8"),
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
