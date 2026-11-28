#!/usr/bin/env python3
"""Scrape the favorite resorts and cache results to S3 — run via cron/launchd.

Interim scraping location while Cloudflare blocks AWS's own IP ranges (see
core/scraper.py's module docstring). Longer-term this same scrape_resort()
call moves into a Home Assistant add-on running on the user's own hardware.

Reads SNOW_USER/SNOW_PASS from .env.deploy (same file the AWS scraper deploy
uses) so there's only one place credentials live locally.
"""
import os
import sys
import time
from pathlib import Path

PAUSE_BETWEEN_SCRAPES_SECONDS = 10

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

env_file = ROOT / ".env.deploy"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())

from core.resorts import FAVORITES, VALID_ELEVATIONS  # noqa: E402
from core.scraper import LoginError, ResortNotFoundError, scrape_resort  # noqa: E402


def main():
    for resort in FAVORITES:
        for elevation in VALID_ELEVATIONS:
            try:
                data = scrape_resort(resort, elevation)
                print(f"{resort} ({elevation}): ok, {len(data['periods'])} periods")
            except (LoginError, ResortNotFoundError) as e:
                print(f"{resort} ({elevation}): FAILED - {e}")
            time.sleep(PAUSE_BETWEEN_SCRAPES_SECONDS)


if __name__ == "__main__":
    main()
