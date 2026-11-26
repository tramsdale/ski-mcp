# ski-mcp

An MCP server that wraps a premium [snow-forecast.com](https://www.snow-forecast.com) membership,
so Claude can pull real logged-in forecast data — snow accumulation, wind, temperature, freezing
level — for ski guides. Any resort on the site can be queried; Morzine, Les Gets and Avoriaz are
kept pre-warmed in cache.

## Architecture

Two Lambda functions, one S3 cache bucket:

- **`scraper_lambda/`** — a container-image Lambda (Playwright + headless Chromium baked into the
  image, see `scraper_lambda/Dockerfile`) that logs into snow-forecast.com and scrapes one
  `(resort, elevation)` forecast page at a time. Runs on an EventBridge schedule (every 3 hours) to
  pre-warm Morzine/Les-Gets/Avoriaz, and is also invoked directly by the MCP server for any other
  resort requested on demand. Deployed via **AWS SAM**.
- **`server/app.py`** — a lightweight Flask app exposing a hand-rolled MCP JSON-RPC endpoint at
  `POST /mcp` (no Playwright dependency — it reads cached results from S3 and invokes the scraper
  Lambda on a cache miss). Deployed via **Zappa** to `ski-mcp.tcla.me`, mirroring the
  [`rttcli`](https://github.com/tramsdale/rttcli) hosting pattern.
- **`core/`** — shared code: `resorts.py` (resort-name normalization), `s3cache.py` (the S3-backed
  forecast cache + shared login session state), `scraper.py` (the actual Playwright scraping logic
  — only used inside `scraper_lambda`).

```
Claude ──POST /mcp──> [MCP Lambda: Flask, Zappa]
                           │
                           ├─ cache hit  → read S3 (ski-mcp-cache-*)
                           └─ cache miss → invoke [Scraper Lambda: Playwright, SAM/Docker]
                                               │
                                               ├─ logs into snow-forecast.com (SNOW_USER/SNOW_PASS)
                                               └─ writes result to S3, returns it
```

**Why two Lambdas?** API Gateway hard-caps request timeout at 29 seconds, and headless-Chromium
scraping is too heavy to bundle into a Zappa zip reliably. Splitting keeps the MCP endpoint's
package small and fast, while the scraper gets the memory/timeout/container image it actually needs.

## Tools exposed

- `get_forecast(resort, elevation="mid", days=6, max_age_minutes=180)` — any resort, cache-or-scrape.
- `compare_resorts(resorts=None, elevation="mid", days=6)` — side-by-side; defaults to the 3 favorites.
- `refresh_forecast(resort, elevation="mid")` — force a fresh live scrape, bypassing cache.

## Local development

```bash
uv sync --group scraper   # playwright, bs4, lxml — for testing core/scraper.py directly
uv run playwright install chromium
export SNOW_USER=... SNOW_PASS=...
uv run python -c "from core.scraper import scrape_resort; print(scrape_resort('Morzine'))"
```

Run the MCP server locally:

```bash
uv sync --group server
export SCRAPER_FUNCTION_NAME=ski-mcp-scraper SKI_MCP_CACHE_BUCKET=ski-mcp-cache-758655430746
uv run python server/app.py   # http://localhost:5050/mcp
```

## Deploying

### 1. Scraper Lambda (SAM)

```bash
cp .env.deploy.example .env.deploy   # fill in your real SNOW_USER/SNOW_PASS — never committed
./scripts/deploy_scraper.sh
```

### 2. MCP Lambda (Zappa)

First, request an ACM certificate for `ski-mcp.tcla.me` in `eu-west-2` and add its DNS validation
record at wherever `tcla.me` is actually hosted (there's no Route53 zone for it in this AWS
account). Once issued, fill `certificate_arn` into `zappa_settings.json`, then:

```bash
./scripts/deploy_server.sh
source .venv-server/bin/activate && zappa certify production
```

`zappa certify` will print the API Gateway custom-domain target — add that as a CNAME for
`ski-mcp.tcla.me` at your DNS provider.

### Updating after code changes

```bash
./scripts/deploy_scraper.sh   # scraper changes
./scripts/deploy_server.sh    # MCP server changes
```

## Credentials

`SNOW_USER`/`SNOW_PASS` live only as SAM deployment parameters (`.env.deploy`, gitignored) and as
Lambda environment variables on the scraper function — never in a tracked file. The MCP Lambda
never sees these credentials at all; it only knows the scraper function's name and the cache
bucket's name, neither of which is sensitive.
