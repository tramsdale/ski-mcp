"""
ski-mcp server — deployable to AWS Lambda via Zappa.

MCP endpoint: POST /mcp  (Claude / any MCP client)

This Flask app is intentionally lightweight (no Playwright) — it reads
cached forecast data from S3 and, on a cache miss, invokes the separate
scraper Lambda (see ../scraper_lambda) which actually runs the headless
browser. That split keeps this app's Zappa package small and keeps the
29-second API Gateway timeout in mind: only ever waits on ONE on-demand
single-resort scrape per tool call, never a multi-resort sweep.

Environment variables:
    SCRAPER_FUNCTION_NAME  — name of the scraper Lambda to invoke
    SKI_MCP_CACHE_BUCKET   — S3 bucket the scraper caches results into (read here via core.s3cache)
"""
import json
import os
import sys
from pathlib import Path

import boto3
from flask import Flask, jsonify, request

# Allow importing core/ from the parent directory (local dev). When deployed
# via Zappa from the repo root, core/ is packaged alongside this file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import s3cache  # noqa: E402
from core.resorts import FAVORITES, normalize_resort_slug, validate_elevation  # noqa: E402

SCRAPER_FUNCTION_NAME = os.environ.get("SCRAPER_FUNCTION_NAME", "ski-mcp-scraper")

_lambda = boto3.client("lambda")

app = Flask(__name__)


# ── Core logic (shared between MCP tools) ──────────────────────────────────────

def _invoke_scraper(resort: str, elevation: str) -> dict:
    response = _lambda.invoke(
        FunctionName=SCRAPER_FUNCTION_NAME,
        InvocationType="RequestResponse",
        Payload=json.dumps({"resort": resort, "elevation": elevation}).encode("utf-8"),
    )
    body = json.loads(response["Payload"].read())
    if not body.get("ok"):
        raise RuntimeError(body.get("error", "scrape failed for an unknown reason"))
    return body["data"]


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
    data = s3cache.get_cached_forecast(resort, elevation, max_age_minutes=max_age_minutes)
    if data is None:
        data = _invoke_scraper(resort, elevation)
    return _trim_to_days(data, days)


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


def _refresh_forecast(resort: str, elevation: str = "mid") -> dict:
    resort = normalize_resort_slug(resort)
    elevation = validate_elevation(elevation)
    return _invoke_scraper(resort, elevation)


# ── MCP endpoint (Streamable HTTP, protocol version 2024-11-05) ────────────────

_MCP_TOOLS = [
    {
        "name": "get_forecast",
        "description": (
            "Get the snow-forecast.com forecast for a ski resort — snow accumulation, wind, "
            "temperature, freezing level and weather phrase per time period. "
            "Works for ANY resort on snow-forecast.com, not just your favorites — pass the resort "
            "name roughly as it appears on the site (e.g. 'Morzine', 'Les Gets', 'Val d'Isere'); "
            "it's normalized to the site's URL slug automatically. "
            "Morzine, Les-Gets and Avoriaz are kept pre-warmed in cache and will usually respond "
            "fastest; other resorts are scraped live on demand, which can occasionally be slow — "
            "if a call times out, just retry, the result will be cached by then."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "resort":           {"type": "string",  "description": "Resort name, e.g. 'Morzine', 'Les Gets', 'Avoriaz', 'Chamonix'"},
                "elevation":        {"type": "string",  "description": "Mountain elevation band: 'top', 'mid', or 'bot' (default 'mid')"},
                "days":             {"type": "integer", "description": "Number of forecast days to return (default 6)"},
                "max_age_minutes":  {"type": "integer", "description": "Serve cached data up to this old before re-scraping (default 180)"},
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
            "Comparing several resorts that AREN'T already cached at once can be slow (each one may "
            "need a live scrape) — safest with the favorites or resorts you've already queried recently."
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
        "name": "refresh_forecast",
        "description": (
            "Force a fresh live scrape of one resort, bypassing the cache — use when the user "
            "explicitly wants the very latest data right now rather than whatever's cached."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "resort":     {"type": "string", "description": "Resort name"},
                "elevation":  {"type": "string", "description": "Mountain elevation band: 'top', 'mid', or 'bot' (default 'mid')"},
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
                "This server provides live, logged-in snow-forecast.com data for ski guides.\n"
                "\n"
                "FAVORITES: Morzine, Les-Gets and Avoriaz are scraped every 3 hours in the "
                "background, so get_forecast/compare_resorts for those three is normally fast.\n"
                "\n"
                "ANY RESORT: get_forecast and refresh_forecast accept any resort on "
                "snow-forecast.com, not just the favorites — pass a natural resort name, it's "
                "normalized to the site's URL slug. A first-ever call for an uncached resort does "
                "a live scrape and can occasionally be slow enough to time out; if that happens, "
                "just call it again — it'll be cached the second time.\n"
                "\n"
                "ELEVATION: 'top'/'mid'/'bot' correspond to the top of the lift system, mid-mountain, "
                "and the valley/base — conditions can differ a lot between them, especially late "
                "season. Default 'mid' is usually the best single number for 'how's the snow', but "
                "pull 'top' too for an accurate ski guide about upper-mountain conditions.\n"
                "\n"
                "FIELDS: each forecast period includes snow_amount_cm, wind_speed/wind_direction, "
                "temperature_max_c/temperature_min_c/temperature_chill_c, freezing_level_m, "
                "humidity_pct, and a weather_phrase summary."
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
            elif name == "refresh_forecast":
                result = _refresh_forecast(args["resort"], args.get("elevation", "mid"))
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
