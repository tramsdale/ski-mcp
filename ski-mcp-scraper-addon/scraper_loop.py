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


def scrape_once():
    for resort in FAVORITES:
        for elevation in VALID_ELEVATIONS:
            try:
                data = scrape_resort(resort, elevation)
                print(f"{resort} ({elevation}): ok, {len(data['periods'])} periods", flush=True)
            except (LoginError, ResortNotFoundError) as e:
                print(f"{resort} ({elevation}): FAILED - {e}", flush=True)
            time.sleep(PAUSE_BETWEEN_SCRAPES_SECONDS)


def main():
    while True:
        print("--- scrape cycle starting ---", flush=True)
        scrape_once()
        print(f"--- scrape cycle done, sleeping {interval_hours}h ---", flush=True)
        time.sleep(interval_hours * 3600)


if __name__ == "__main__":
    main()
