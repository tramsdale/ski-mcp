#!/usr/bin/env python3
"""Home Assistant add-on entry point — scrapes the favorites forever.

Reads its config from /data/options.json (how HA Supervisor passes add-on
options into the container) and maps it onto the env vars core/scraper.py
and core/s3cache.py already expect, then loops: scrape every favorite at
every elevation, sleep, repeat. Runs on the user's own HA hardware, which
has a residential IP Cloudflare doesn't block (see core/scraper.py).
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PAUSE_BETWEEN_SCRAPES_SECONDS = 10
# A transient failure (DNS not up yet after a reboot, a Cloudflare hiccup, a
# page timeout) gets one retry after this pause, then is skipped until the
# next cycle. Nothing a single scrape raises may kill the loop: before this,
# an ERR_NAME_NOT_RESOLVED right after an HA reboot crashed the add-on and
# no scrapes ran for ~38h (12-14 Dec 2026).
RETRY_PAUSE_SECONDS = 60

OPTIONS_FILE = Path("/data/options.json")
if OPTIONS_FILE.exists():
    options = json.loads(OPTIONS_FILE.read_text())
    os.environ["SNOW_USER"] = options["snow_user"]
    os.environ["SNOW_PASS"] = options["snow_pass"]
    os.environ["AWS_ACCESS_KEY_ID"] = options["aws_access_key_id"]
    os.environ["AWS_SECRET_ACCESS_KEY"] = options["aws_secret_access_key"]
    os.environ["AWS_DEFAULT_REGION"] = options["aws_region"]
    os.environ["SKI_MCP_CACHE_BUCKET"] = options["cache_bucket"]
    interval_hours = options.get("interval_hours", 3)
else:
    # Not running under Supervisor (e.g. local `docker run` testing) — fall
    # back to plain env vars, same names core/scraper.py already reads.
    interval_hours = int(os.environ.get("INTERVAL_HOURS", "3"))

from core.resorts import FAVORITES, VALID_ELEVATIONS  # noqa: E402
from core.scraper import LoginError, ResortNotFoundError, scrape_resort  # noqa: E402
from ha_publish import publish_all  # noqa: E402


def scrape_with_retry(resort, elevation):
    """Scrape one resort/elevation, retrying once on unexpected errors.

    Login and not-found errors aren't transient, so they aren't retried.
    Returns the scraped data on success, None on failure (already logged).
    """
    for attempt in (1, 2):
        try:
            data = scrape_resort(resort, elevation)
            print(f"{resort} ({elevation}): ok, {len(data['periods'])} periods", flush=True)
            return data
        except (LoginError, ResortNotFoundError) as e:
            print(f"{resort} ({elevation}): FAILED - {e}", flush=True)
            return None
        except Exception as e:  # noqa: BLE001 - must never kill the loop
            first_line = str(e).splitlines()[0] if str(e) else type(e).__name__
            if attempt == 1:
                print(f"{resort} ({elevation}): error ({type(e).__name__}: {first_line}), "
                      f"retrying in {RETRY_PAUSE_SECONDS}s", flush=True)
                time.sleep(RETRY_PAUSE_SECONDS)
            else:
                print(f"{resort} ({elevation}): FAILED after retry - {type(e).__name__}: {first_line}",
                      flush=True)
    return None


def scrape_once():
    ok = failed = 0
    results: dict[str, dict[str, dict]] = {}
    for resort in FAVORITES:
        for elevation in VALID_ELEVATIONS:
            data = scrape_with_retry(resort, elevation)
            if data is not None:
                results.setdefault(resort, {})[elevation] = data
                ok += 1
            else:
                failed += 1
            time.sleep(PAUSE_BETWEEN_SCRAPES_SECONDS)
    # Push this cycle's forecasts into Home Assistant (MQTT discovery). Best-effort:
    # publish_all() logs and swallows its own errors so it can never stop scraping.
    publish_all(results, interval_hours)
    return ok, failed


def main():
    while True:
        print("--- scrape cycle starting ---", flush=True)
        try:
            ok, failed = scrape_once()
            print(f"--- scrape cycle done ({ok} ok, {failed} failed), sleeping {interval_hours}h ---",
                  flush=True)
        except Exception as e:  # noqa: BLE001 - belt and braces: keep looping
            print(f"--- scrape cycle aborted ({type(e).__name__}: {e}), sleeping {interval_hours}h ---",
                  flush=True)
        time.sleep(interval_hours * 3600)


if __name__ == "__main__":
    main()
