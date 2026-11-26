"""Scraper Lambda entry point.

Two invocation shapes:
  - EventBridge schedule (no "resort" in the event) -> pre-warm sweep over
    core.resorts.FAVORITES so Morzine/Les-Gets/Avoriaz are (almost) always
    a cache hit for the MCP server.
  - Direct invoke from the MCP server ({"resort": ..., "elevation": ...}) ->
    scrape exactly that one resort, used for both the synchronous on-demand
    path (RequestResponse) and the fire-and-forget refresh tool (Event).
"""
from core.resorts import FAVORITES
from core.scraper import LoginError, ResortNotFoundError, scrape_resort


def lambda_handler(event, context):
    resort = event.get("resort")
    elevation = event.get("elevation", "mid")

    if resort:
        try:
            data = scrape_resort(resort, elevation)
            return {"ok": True, "data": data}
        except (ResortNotFoundError, LoginError) as e:
            return {"ok": False, "error": str(e)}

    results = {}
    for favorite in FAVORITES:
        try:
            scrape_resort(favorite, elevation)
            results[favorite] = "ok"
        except Exception as e:  # noqa: BLE001 — pre-warm sweep must not abort on one resort failing
            results[favorite] = f"error: {e}"
    return {"ok": True, "prewarm": results}
