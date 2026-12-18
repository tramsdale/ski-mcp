"""Publish scraped snow forecasts to Home Assistant via MQTT discovery.

Called by scraper_loop.py at the end of each scrape cycle with everything
that scraped OK. Creates one HA device per resort ("Snow forecast – Morzine")
with sensors built from the mid-mountain forecast, plus a few top/bottom
extras, and a `forecast` sensor whose attributes carry the compact period list
so dashboards (apexcharts data_generator) can chart it.

Broker settings come from the Supervisor's MQTT service discovery
(config.yaml declares `services: mqtt:want`), so there's nothing to configure.
Outside Supervisor, set MQTT_HOST / MQTT_PORT / MQTT_USER / MQTT_PASS.

Publishing is best-effort: any failure is logged and the scrape loop carries on.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Paris")          # snow-forecast.com period times are resort-local
DISCOVERY_PREFIX = "homeassistant"
STATE_PREFIX = "ski_mcp"
FORECAST_PERIODS = 48                    # 6 days of 3-hour periods in the chart attributes
POWDER_DAY_CM = 10.0                     # a day with at least this much new snow (mid) counts as a powder day


# --------------------------------------------------------------------------- parsing
def _num(value) -> float | None:
    """'1.9' -> 1.9, '—' / '' / None -> None."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _period_time(p: dict) -> datetime:
    return datetime.strptime(f"{p['date']} {int(p['hour']):02d}", "%Y-%m-%d %H").replace(tzinfo=TZ)


def _compact(periods: list[dict]) -> list[dict]:
    """Small, chart-friendly version of the period list (keeps attributes well under HA limits)."""
    out = []
    for p in periods:
        out.append({
            "t": _period_time(p).isoformat(),
            "snow": _num(p.get("snow_amount_cm")) or 0.0,
            "rain": _num(p.get("rain_amount_mm")) or 0.0,
            "temp": _num(p.get("temperature_max_c")),
            "chill": _num(p.get("temperature_chill_c")),
            "fl": _num(p.get("freezing_level_m")),
            "wind": _num(p.get("wind_speed")),
            "dir": p.get("wind_direction"),
            "wx": p.get("weather_phrase"),
        })
    return out


def summarise(data: dict, now: datetime | None = None) -> dict:
    """Headline numbers from one resort/elevation forecast."""
    now = now or datetime.now(TZ)
    periods = _compact(data["periods"])
    # "current" = the 3-hour period we're in (or the next one if the scrape is ahead of us)
    future = [p for p in periods if datetime.fromisoformat(p["t"]) + timedelta(hours=3) > now]
    cur = future[0] if future else (periods[-1] if periods else {})

    def snow_within(hours: int) -> float:
        end = now + timedelta(hours=hours)
        return round(sum(p["snow"] for p in future if datetime.fromisoformat(p["t"]) < end), 1)

    daily = defaultdict(float)
    for p in future:
        daily[p["t"][:10]] += p["snow"]
    powder = next((d for d, cm in sorted(daily.items()) if cm >= POWDER_DAY_CM), None)
    best_day, best_cm = max(daily.items(), key=lambda kv: kv[1], default=(None, 0.0))

    return {
        "snow_24h": snow_within(24),
        "snow_72h": snow_within(72),
        "snow_total": round(sum(p["snow"] for p in future), 1),
        "temperature": cur.get("temp"),
        "wind_chill": cur.get("chill"),
        "freezing_level": cur.get("fl"),
        "wind": cur.get("wind"),
        "wind_direction": cur.get("dir"),
        "conditions": cur.get("wx"),
        "next_powder_day": powder,
        "best_day": best_day if best_cm > 0 else None,
        "best_day_cm": round(best_cm, 1),
        "daily_snow": {d: round(cm, 1) for d, cm in sorted(daily.items())},
        "periods": future,
        "scraped_at": data.get("scraped_at"),
    }


# --------------------------------------------------------------------------- entity model
# key, name, source elevation, summary field, unit, device_class, icon
SENSORS = [
    ("snow_24h", "Snow next 24 h", "mid", "snow_24h", "cm", "precipitation", "mdi:snowflake"),
    ("snow_72h", "Snow next 72 h", "mid", "snow_72h", "cm", "precipitation", "mdi:snowflake-variant"),
    ("snow_total", "Snow forecast total", "mid", "snow_total", "cm", "precipitation", "mdi:snowflake-melt"),
    ("temperature", "Temperature mid", "mid", "temperature", "°C", "temperature", "mdi:thermometer"),
    ("wind_chill", "Wind chill mid", "mid", "wind_chill", "°C", "temperature", "mdi:snowflake-thermometer"),
    ("freezing_level", "Freezing level", "mid", "freezing_level", "m", "distance", "mdi:arrow-collapse-vertical"),
    ("wind", "Wind mid", "mid", "wind", "km/h", "wind_speed", "mdi:weather-windy"),
    ("conditions", "Conditions", "mid", "conditions", None, None, "mdi:weather-partly-snowy"),
    ("next_powder_day", "Next powder day", "mid", "next_powder_day", None, None, "mdi:ski"),
    ("best_day", "Best snow day", "mid", "best_day", None, None, "mdi:calendar-star"),
    ("snow_72h_top", "Snow next 72 h top", "top", "snow_72h", "cm", "precipitation", "mdi:image-filter-hdr"),
    ("temperature_top", "Temperature top", "top", "temperature", "°C", "temperature", "mdi:image-filter-hdr"),
    ("wind_top", "Wind top", "top", "wind", "km/h", "wind_speed", "mdi:weather-windy-variant"),
    ("snow_72h_bottom", "Snow next 72 h village", "bot", "snow_72h", "cm", "precipitation", "mdi:home-variant"),
    ("temperature_bottom", "Temperature village", "bot", "temperature", "°C", "temperature", "mdi:home-thermometer"),
]


def _slug(resort: str) -> str:
    return resort.lower().replace("-", "_").replace(" ", "_")


# --------------------------------------------------------------------------- MQTT
def _supervisor_token() -> str | None:
    """The Supervisor API token.

    The HA base images run CMD under s6-overlay v3, which starts it with a reset
    environment, so SUPERVISOR_TOKEN usually isn't in os.environ. s6 keeps the
    original container environment as one file per variable, so fall back to that.
    """
    for name in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
        path = f"/run/s6/container_environment/{name}"
        try:
            with open(path, encoding="utf-8") as fh:
                value = fh.read().strip()
            if value:
                return value
        except OSError:
            pass
    return None


def _mqtt_settings():
    token = _supervisor_token()
    if token:
        req = urllib.request.Request("http://supervisor/services/mqtt",
                                     headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.load(resp)["data"]
        if not d.get("host"):
            raise RuntimeError("Supervisor has no MQTT service (is the Mosquitto add-on running?)")
        return d["host"], int(d["port"]), d.get("username"), d.get("password")
    host = os.environ.get("MQTT_HOST")
    if not host:
        return None
    return (host, int(os.environ.get("MQTT_PORT", "1883")),
            os.environ.get("MQTT_USER"), os.environ.get("MQTT_PASS"))


def build_messages(results: dict[str, dict[str, dict]], interval_hours: float,
                   now: datetime | None = None) -> list[tuple[str, str]]:
    """(topic, payload) pairs for discovery configs + states. Pure function: easy to test."""
    msgs: list[tuple[str, str]] = []
    # Go unavailable if two cycles are missed, so a dead scraper can't show stale snow as current.
    expire_after = int(interval_hours * 3600 * 2 + 1800)
    for resort, by_elev in results.items():
        slug = _slug(resort)
        summaries = {elev: summarise(data, now) for elev, data in by_elev.items()}
        device = {"identifiers": [f"ski_mcp_{slug}"], "name": f"Snow forecast – {resort.replace('-', ' ')}",
                  "manufacturer": "snow-forecast.com", "model": "ski-mcp scraper"}
        for key, name, elev, field, unit, dclass, icon in SENSORS:
            if elev not in summaries:
                continue
            uid = f"ski_mcp_{slug}_{key}"
            state_topic = f"{STATE_PREFIX}/{slug}/{key}"
            cfg = {"name": name, "unique_id": uid, "default_entity_id": f"sensor.{slug}_{key}", "state_topic": state_topic,
                   "icon": icon, "device": device, "expire_after": expire_after}
            if unit:
                cfg.update({"unit_of_measurement": unit, "state_class": "measurement"})
            if dclass:
                cfg["device_class"] = dclass
            msgs.append((f"{DISCOVERY_PREFIX}/sensor/{uid}/config", json.dumps(cfg)))
            value = summaries[elev][field]
            msgs.append((state_topic, "None" if value is None else str(value)))

        # Forecast sensor: state = scrape time, attributes = chartable periods for each elevation.
        uid = f"ski_mcp_{slug}_forecast"
        base = f"{STATE_PREFIX}/{slug}/forecast"
        msgs.append((f"{DISCOVERY_PREFIX}/sensor/{uid}/config", json.dumps({
            "name": "Forecast", "unique_id": uid, "default_entity_id": f"sensor.{slug}_forecast",
            "state_topic": base, "json_attributes_topic": f"{base}/attributes",
            "device_class": "timestamp", "icon": "mdi:chart-bar", "device": device,
            "expire_after": expire_after})))
        mid = summaries.get("mid") or next(iter(summaries.values()))
        msgs.append((base, mid["scraped_at"] or datetime.now(TZ).isoformat()))
        # Full detail for mid; top/village slimmed to time/snow/temp so the attributes stay
        # under HA's 16 KB recorder limit (bigger attributes aren't stored in history).
        attrs = {"daily_snow": mid["daily_snow"], "periods_mid": mid["periods"][:FORECAST_PERIODS]}
        for elev, s in summaries.items():
            if elev != "mid":
                attrs[f"periods_{elev}"] = [{"t": q["t"], "snow": q["snow"], "temp": q["temp"]}
                                            for q in s["periods"][:FORECAST_PERIODS]]
        msgs.append((f"{base}/attributes", json.dumps(attrs, separators=(",", ":"))))
    return msgs


def publish_all(results: dict[str, dict[str, dict]], interval_hours: float) -> None:
    """Best-effort publish of everything that scraped OK this cycle."""
    if not results:
        return
    try:
        settings = _mqtt_settings()
    except Exception as e:  # noqa: BLE001
        print(f"HA publish: MQTT service lookup failed ({type(e).__name__}: {e}) - skipped", flush=True)
        return
    if not settings:
        print("HA publish: no Supervisor token (checked env and /run/s6/container_environment) "
              "and no MQTT_HOST set - skipped", flush=True)
        return
    import paho.mqtt.client as mqtt  # imported late so scraping still works without it

    host, port, user, password = settings
    msgs = build_messages(results, interval_hours)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="ski-mcp-scraper")
    if user:
        client.username_pw_set(user, password)
    try:
        client.connect(host, port, keepalive=30)
        client.loop_start()
        for topic, payload in msgs:
            client.publish(topic, payload, qos=1, retain=True).wait_for_publish(timeout=10)
        time.sleep(0.5)
        print(f"HA publish: {len(msgs)} messages for {', '.join(results)} via {host}:{port}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"HA publish: FAILED ({type(e).__name__}: {e})", flush=True)
    finally:
        client.loop_stop()
        client.disconnect()
