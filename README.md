# ski-mcp

An MCP server that wraps a premium [snow-forecast.com](https://www.snow-forecast.com) membership,
so Claude can pull real logged-in forecast data — snow accumulation, wind, temperature, freezing
level — for ski guides. Any resort on the site can be queried; Morzine, Les Gets and Avoriaz are
kept pre-warmed in cache.

## Architecture

```
Claude ──POST /mcp──> [MCP Lambda: Flask, Zappa, ski-mcp.tcla.me]
                           │
                           └─ reads S3 cache only (ski-mcp-cache-*) — never scrapes itself

[Scraper: core/scraper.py, runs OUTSIDE AWS]
    │
    ├─ today: scripts/local_scrape.py via cron/launchd on a Mac
    ├─ soon: ski-mcp-scraper-addon/ as a Home Assistant add-on (always-on, residential IP)
    │
    ├─ logs into snow-forecast.com (SNOW_USER/SNOW_PASS)
    └─ writes results to S3
```

- **`server/app.py`** — a lightweight Flask app exposing a hand-rolled MCP JSON-RPC endpoint at
  `POST /mcp`. No Playwright dependency — it only ever reads cached results from S3. Deployed via
  **Zappa** to `ski-mcp.tcla.me`, mirroring the [`rttcli`](https://github.com/tramsdale/rttcli)
  hosting pattern.
- **`core/`** — shared code: `resorts.py` (resort-name normalization), `s3cache.py` (the S3-backed
  forecast cache + shared login session state), `scraper.py` (the actual Playwright login/scrape
  logic, runtime-agnostic — called from whatever's actually doing the scraping).
- **`scraper_lambda/`** — a container-image Lambda that *can* run the scraper, deployed but with
  its schedule disabled. Kept for reference/possible reuse, but doesn't work in practice — see below.
- **`ski-mcp-scraper-addon/`** — a Home Assistant add-on wrapping the same `core/scraper.py`,
  meant to run on your own HA hardware (HAOS + Supervisor). See its own README for install steps.

### Why doesn't the scraper run in AWS?

snow-forecast.com sits behind Cloudflare, which serves a JS bot-challenge ("Just a moment...") to
AWS's own IP ranges instead of the real page — confirmed empirically, not a credentials or
Chromium-flag issue. No server-side fix changes this, so scraping has to run somewhere with a
non-datacenter IP: initially a cron/launchd job on a home Mac, with a Home Assistant add-on as the
intended long-term home (always-on, same residential network). The MCP Lambda never attempts a
live scrape itself — it just reads whatever's in S3 and reports its age.

### Why Zappa/Lambda for the MCP server, then?

The MCP endpoint does no scraping — it's just reading small JSON blobs from S3, which is exactly
what Lambda is good at and cheap for. The Cloudflare problem is specific to driving a real browser
against snow-forecast.com, not to "AWS" in general.

## Tools exposed

- `get_forecast(resort, elevation="mid", days=6, max_age_minutes=180)` — reads S3 cache for any
  resort; returns a clear error if it's never been scraped. Result includes `age_minutes`/`stale`.
- `compare_resorts(resorts=None, elevation="mid", days=6)` — side-by-side; defaults to the 3 favorites.

## Local development

```bash
uv sync --group scraper   # playwright, bs4, lxml — for running core/scraper.py directly
uv run playwright install chromium
export SNOW_USER=... SNOW_PASS=...
uv run python -c "from core.scraper import scrape_resort; print(scrape_resort('Morzine'))"
```

Run the MCP server locally:

```bash
uv sync --group server
export SKI_MCP_CACHE_BUCKET=ski-mcp-cache-758655430746
uv run python server/app.py   # http://localhost:5050/mcp
```

## Running the scraper

**Now (local cron/launchd):**

```bash
cp .env.deploy.example .env.deploy   # fill in your real SNOW_USER/SNOW_PASS — never committed
uv run --group scraper python scripts/local_scrape.py
```

See `launchd/` instructions (given separately — writing launchd plists is a durable background
automation, so install it yourself) to run this automatically every few hours.

**Soon (Home Assistant add-on):** see `ski-mcp-scraper-addon/README.md`.

## Deploying the MCP server (Zappa)

```bash
./scripts/deploy_server.sh
```

The custom domain is bound as a **regional** API Gateway custom domain via plain `aws apigateway
create-domain-name`/`create-base-path-mapping` CLI calls, not `zappa certify` — that command only
supports edge-optimized domains (hardcodes `certificateArn`, never `regionalCertificateArn`),
which demands a us-east-1 cert. The ACM cert lives in `eu-west-2` to match `rtt.tcla.me`'s working
setup, so the regional path is what actually works here.

## Deploying the (currently unused) scraper Lambda

```bash
./scripts/deploy_scraper.sh
```

Builds+pushes the container image and deploys via plain CloudFormation (not SAM — SAM's own
containerized build has no network access to download Chromium in this environment). Its
EventBridge schedule is disabled since it can never successfully scrape (see above) — this exists
mostly as a record of what was tried, and as a possible fallback if a future workaround appears.

## Credentials

`SNOW_USER`/`SNOW_PASS` live only in `.env.deploy` (gitignored) locally, and as HA add-on
configuration options on actual HA hardware — never in a tracked file. The MCP Lambda never sees
these credentials at all; it only knows the cache bucket's name, which isn't sensitive. The HA
add-on uses a dedicated IAM user (`ski-mcp-ha-addon`) scoped to only
`s3:GetObject`/`s3:PutObject` on the cache bucket, not root/admin AWS credentials.
