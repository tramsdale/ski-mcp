"""
ski-mcp server — deployable to AWS Lambda via Zappa.

MCP endpoint: POST /mcp  (Claude / any MCP client)

This Flask app only ever reads cached forecast data from S3 — it never runs
Playwright and never invokes a scraper on demand. Scraping happens outside
AWS entirely (initially a local cron job, eventually a Home Assistant
add-on — see core/scraper.py's docstring), because snow-forecast.com sits
behind Cloudflare, which flags AWS's own IP ranges as bots and serves a JS
challenge instead of the real page. A Lambda can never reliably solve that
challenge, so there's no point in this app trying to trigger one.

Environment variables:
    SKI_MCP_CACHE_BUCKET — S3 bucket the external scraper writes into (read here via core.s3cache)
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, request

# Allow importing core/ from the parent directory (local dev). When deployed
# via Zappa from the repo root, core/ is packaged alongside this file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import s3cache  # noqa: E402
from core.resorts import FAVORITES, normalize_resort_slug, validate_elevation  # noqa: E402

app = Flask(__name__)


# ── Core logic (shared between MCP tools) ──────────────────────────────────────

def _trim_to_days(data: dict, days: int | None) -> dict:
    if not days:
        return data
    seen_dates: list[str] = []
    trimmed = []
    for period in data["periods"]:
        d = period.get("date")
        if d not in seen_dates:
            if len(seen_dates) >= days:
                break
            seen_dates.append(d)
        trimmed.append(period)
    return {**data, "periods": trimmed}


def _get_forecast(resort: str, elevation: str = "mid", days: int = 6, max_age_minutes: int = 180) -> dict:
    resort = normalize_resort_slug(resort)
    elevation = validate_elevation(elevation)
    data = s3cache.get_cached_forecast(resort, elevation)
    if data is None:
        raise RuntimeError(
            f"No cached forecast yet for {resort!r} ({elevation}). Scraping currently runs on a "
            f"schedule outside AWS (not live, see server docstring) — this resort just hasn't been "
            f"fetched yet. Favorites (Morzine, Les-Gets, Avoriaz) are scraped regularly; anything "
            f"else needs a manual local/Home-Assistant scrape run first."
        )

    scraped_at = datetime.fromisoformat(data["scraped_at"])
    age_minutes = (datetime.now(timezone.utc) - scraped_at).total_seconds() / 60
    data = {**data, "age_minutes": round(age_minutes), "stale": age_minutes > max_age_minutes}
    return _trim_to_days(data, days)


def _get_snow_history(resort: str, elevation: str = "mid", days: int = 30) -> dict:
    resort = normalize_resort_slug(resort)
    elevation = validate_elevation(elevation)
    history = s3cache.get_history(resort, elevation)

    recent_dates = sorted(history.keys(), reverse=True)[:days]
    by_date = {}
    total_snow_cm = 0.0
    for date in recent_dates:
        day_total = 0.0
        for period in history[date]:
            try:
                day_total += float(period.get("snow_amount_cm", 0) or 0)
            except ValueError:
                pass
        by_date[date] = {"periods": history[date], "day_total_snow_cm": round(day_total, 1)}
        total_snow_cm += day_total

    return {
        "resort": resort,
        "elevation": elevation,
        "days_covered": len(by_date),
        "total_snow_cm": round(total_snow_cm, 1),
        "by_date": dict(sorted(by_date.items())),
    }


def _compare_resorts(resorts: list[str] | None, elevation: str = "mid", days: int = 6) -> dict:
    resorts = resorts or FAVORITES
    out = {}
    for resort in resorts:
        slug = normalize_resort_slug(resort)
        try:
            out[slug] = _get_forecast(resort, elevation, days)
        except Exception as e:  # noqa: BLE001 — one bad resort shouldn't fail the whole comparison
            out[slug] = {"error": str(e)}
    return {"elevation": validate_elevation(elevation), "resorts": out}


# ── MCP endpoint (Streamable HTTP, protocol version 2024-11-05) ────────────────

_MCP_TOOLS = [
    {
        "name": "get_forecast",
        "description": (
            "Get the snow-forecast.com forecast for a ski resort — snow accumulation, wind, "
            "temperature, freezing level and weather phrase per time period. "
            "Pass the resort name roughly as it appears on the site (e.g. 'Morzine', 'Les Gets', "
            "'Val d'Isere'); it's normalized to the site's URL slug automatically. "
            "Scraping runs on a schedule OUTSIDE this tool (not live-on-demand), so this only "
            "returns resorts that have actually been scraped already — Morzine, Les-Gets and "
            "Avoriaz are kept pre-warmed and will normally be available; anything else returns a "
            "clear 'not cached yet' error rather than data. The result includes age_minutes and a "
            "stale flag so you know how fresh it is."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "resort":           {"type": "string",  "description": "Resort name, e.g. 'Morzine', 'Les Gets', 'Avoriaz', 'Chamonix'"},
                "elevation":        {"type": "string",  "description": "Mountain elevation band: 'top', 'mid', or 'bot' (default 'mid')"},
                "days":             {"type": "integer", "description": "Number of forecast days to return (default 6)"},
                "max_age_minutes":  {"type": "integer", "description": "Age threshold in minutes above which the result is flagged 'stale': true (default 180). Data is still returned either way."},
            },
            "required": ["resort"],
        },
    },
    {
        "name": "compare_resorts",
        "description": (
            "Compare the forecast across several resorts side by side for the same elevation and "
            "date range — handy for 'where's the best snow this week' questions. "
            "Defaults to your 3 favorites (Morzine, Les-Gets, Avoriaz) if no resort list is given. "
            "Only ever reads cached data (see get_forecast) — a resort that's never been scraped "
            "shows up with an 'error' entry instead of data rather than failing the whole call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "resorts":    {"type": "array", "items": {"type": "string"}, "description": "Resort names to compare (default: Morzine, Les-Gets, Avoriaz)"},
                "elevation":  {"type": "string", "description": "Mountain elevation band: 'top', 'mid', or 'bot' (default 'mid')"},
                "days":       {"type": "integer", "description": "Number of forecast days to return (default 6)"},
            },
        },
    },
    {
        "name": "get_snow_history",
        "description": (
            "Look back at actual recent conditions for a resort, built from our own archive of "
            "past scrapes (snow-forecast.com has no clean 'actual snowfall by day' feed of its own — "
            "its /history page is long-term climatological averages, not this-season actuals). Each "
            "day's entry is the latest-known forecast for that date, captured just before it rolled "
            "off the forecast window, which is a decent approximation of what actually happened. "
            "This only has data from whenever scraping started — there's no retroactive history "
            "before that, so early on this may cover very few days."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "resort":     {"type": "string",  "description": "Resort name, e.g. 'Morzine', 'Les Gets', 'Avoriaz'"},
                "elevation":  {"type": "string",  "description": "Mountain elevation band: 'top', 'mid', or 'bot' (default 'mid')"},
                "days":       {"type": "integer", "description": "How many of the most recent archived days to return (default 30)"},
            },
            "required": ["resort"],
        },
    },
]


@app.route("/mcp", methods=["GET"])
def mcp_get():
    # Some MCP clients probe with GET before sending POST requests.
    return jsonify({"name": "ski-mcp", "version": "0.1.0", "protocol": "mcp"}), 200


@app.route("/mcp", methods=["POST"])
def mcp():
    body = request.get_json(force=True) or {}
    method = body.get("method")
    msg_id = body.get("id")
    params = body.get("params") or {}

    def ok(result):
        return jsonify({"jsonrpc": "2.0", "id": msg_id, "result": result})

    def err(code, msg):
        return jsonify({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": msg}})

    if method == "initialize":
        return ok({
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ski-mcp", "version": "0.1.0"},
            "instructions": (
                "This server provides logged-in snow-forecast.com data for ski guides.\n"
                "\n"
                "SCRAPING IS SCHEDULED, NOT LIVE: data is fetched by a process outside AWS (a local "
                "job, migrating to a Home Assistant add-on) roughly every few hours — snow-forecast.com "
                "sits behind Cloudflare, which blocks AWS's own IP ranges, so this server cannot "
                "trigger a scrape itself. get_forecast/compare_resorts only ever read whatever's "
                "already cached, and tell you its age (age_minutes, stale). Morzine, Les-Gets and "
                "Avoriaz are the resorts kept regularly refreshed; any other resort needs a manual "
                "scrape run first and will otherwise return a clear 'not cached yet' error.\n"
                "\n"
                "ELEVATION: 'top'/'mid'/'bot' correspond to the top of the lift system, mid-mountain, "
                "and the valley/base — conditions can differ a lot between them, especially late "
                "season. Default 'mid' is usually the best single number for 'how's the snow', but "
                "pull 'top' too for an accurate ski guide about upper-mountain conditions.\n"
                "\n"
                "FIELDS: each forecast period includes snow_amount_cm, wind_speed/wind_direction, "
                "temperature_max_c/temperature_min_c/temperature_chill_c, freezing_level_m, "
                "humidity_pct, and a weather_phrase summary.\n"
                "\n"
                "HISTORY: get_snow_history looks backwards using our own archive (built from each "
                "day's last-known forecast before it rolled off the window), not anything "
                "snow-forecast.com itself provides as 'actuals'. Only has data from whenever "
                "scraping started — don't expect deep history yet."
            ),
        })

    if method in ("notifications/initialized",):
        return "", 204

    if method == "tools/list":
        return ok({"tools": _MCP_TOOLS})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "get_forecast":
                result = _get_forecast(
                    args["resort"],
                    args.get("elevation", "mid"),
                    int(args.get("days", 6)),
                    int(args.get("max_age_minutes", 180)),
                )
            elif name == "compare_resorts":
                result = _compare_resorts(
                    args.get("resorts"),
                    args.get("elevation", "mid"),
                    int(args.get("days", 6)),
                )
            elif name == "get_snow_history":
                result = _get_snow_history(
                    args["resort"],
                    args.get("elevation", "mid"),
                    int(args.get("days", 30)),
                )
            else:
                return err(-32601, f"Unknown tool: {name!r}")
        except KeyError as e:
            return err(-32602, f"Missing required argument: {e}")
        except Exception as e:  # noqa: BLE001 — surfaced to the MCP client as a tool error
            return err(-32603, f"{type(e).__name__}: {e}")

        return ok({"content": [{"type": "text", "text": json.dumps(result, indent=2, default=str)}]})

    return err(-32601, f"Method not found: {method!r}")


if __name__ == "__main__":
    app.run(port=5050, debug=True)
