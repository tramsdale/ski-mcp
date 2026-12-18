# Ski MCP Scraper (Home Assistant Add-on)

Logs into snow-forecast.com with your premium credentials and caches
Morzine/Les-Gets/Avoriaz (all three elevations) to S3 every few hours, for
the [ski-mcp](https://github.com/tramsdale/ski-mcp) Claude MCP server to
read. Runs on your own HA hardware specifically because it has a
residential IP — snow-forecast.com sits behind Cloudflare, which blocks
AWS's own IP ranges outright (see `core/scraper.py`'s module docstring).

## Install

1. In Home Assistant: **Settings → Add-ons → Add-on Store → ⋮ (top right) → Repositories**
2. Add `https://github.com/tramsdale/ski-mcp`
3. Find **Ski MCP Scraper** in the store and install it
4. Open the add-on's **Configuration** tab and fill in:
   - `snow_user` / `snow_pass` — your snow-forecast.com premium login
   - `aws_access_key_id` / `aws_secret_access_key` — an IAM user scoped to
     only `s3:GetObject`/`s3:PutObject` on the `ski-mcp-cache-*` bucket
     (don't use root/admin AWS credentials here)
   - `aws_region` — `eu-west-2` (unless you redeployed elsewhere)
   - `cache_bucket` — the bucket name, e.g. `ski-mcp-cache-758655430746`
   - `interval_hours` — how often to re-scrape (default 3)
5. Start the add-on. Check its **Log** tab for `ok, N periods` lines per resort/elevation.

Once this is running reliably, you can stop the local launchd job on your
Mac (`scripts/local_scrape.py` / `~/Library/LaunchAgents/com.tramsdale.ski-mcp.scraper.plist`)
— both write to the same S3 cache, so there's no harm running both during
the transition, but no need to keep the Mac one going afterward.

## Home Assistant sensors (1.3.0+)

After each scrape cycle the add-on also publishes every resort to Home Assistant via **MQTT discovery** (`ha_publish.py`). Broker credentials come from the Supervisor (`services: mqtt:want`), so it works with the Mosquitto add-on and needs no extra config. Publishing is best-effort: a failure is logged and scraping carries on.

One device per resort (**Snow forecast – Morzine / Les Gets / Avoriaz**) with:

| Entity | From | Notes |
|---|---|---|
| `sensor.<resort>_snow_24h` / `_snow_72h` / `_snow_total` | mid | cm of new snow from the current period onwards |
| `sensor.<resort>_temperature` / `_wind_chill` / `_wind` / `_freezing_level` / `_conditions` | mid | current 3-hour period |
| `sensor.<resort>_next_powder_day` / `_best_day` | mid | first day with ≥ 10 cm; biggest snow day in the forecast |
| `sensor.<resort>_snow_72h_top` / `_temperature_top` / `_wind_top` | top | |
| `sensor.<resort>_snow_72h_bottom` / `_temperature_bottom` | bot | village level |
| `sensor.<resort>_forecast` | all | state = scrape time; attributes `daily_snow`, `periods_mid` (full), `periods_top`, `periods_bot` (time/snow/temp), 6 days, kept < 16 KB for the recorder |

`<resort>` is `morzine`, `les_gets`, `avoriaz`. Sensors go unavailable if two cycles are missed (`expire_after`), so stale snow never shows as current.
