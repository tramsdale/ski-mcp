"""Login + scrape a single (resort, elevation) forecast page from snow-forecast.com.

Ported from the login/parsing approach proven out in the `snowscrape` project
(ensure_login / extract_dynamic_forecast_data), generalized so resort is a
parameter instead of hardcoded, and with the Playwright session persisted to
S3 (core.s3cache) instead of local disk so repeat calls across Lambda
invocations can skip a fresh login.
"""
import os
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

from . import s3cache
from .resorts import normalize_resort_slug, validate_elevation

SNOW_USER = os.environ.get("SNOW_USER")
SNOW_PASS = os.environ.get("SNOW_PASS")
LOGIN_URL = "https://www.snow-forecast.com/login"

SUBMIT_CANDIDATES = [
    "#login-continue",
    "button.sign-in_large--red",
    "button.js-login-submit",
    'form[action="/login"] button[type="submit"]',
    'button[type="submit"]',
]


class ResortNotFoundError(Exception):
    """The (resort, elevation) URL didn't resolve to a real forecast page."""


class LoginError(Exception):
    """Could not authenticate against snow-forecast.com."""


def _resort_url(resort: str, elevation: str) -> str:
    # /12day/ is the premium extended forecast (what the membership pays for) —
    # /6day/ turned out to be free/ungated and never exercises the login flow.
    return f"https://www.snow-forecast.com/resorts/{resort}/12day/{elevation}"


def _dismiss_cookie_consent(page) -> None:
    # The Quantcast CMP2 consent banner overlays the whole page and intercepts
    # clicks on anything underneath it (including the login form) until
    # dismissed. We don't care about the user's cookie choice for scraping,
    # so just remove it outright rather than trying to click through it.
    page.evaluate("document.getElementById('qc-cmp2-container')?.remove()")


def _submit_login(page) -> None:
    _dismiss_cookie_consent(page)

    email_sel = 'input[name="member[user_name]"]'
    pass_sel = 'input[name="member[user_password]"]'
    if not page.query_selector(email_sel) or not page.query_selector(pass_sel):
        raise LoginError("Could not locate login form fields — snow-forecast.com's UI may have changed")
    if not SNOW_USER or not SNOW_PASS:
        raise LoginError("Missing SNOW_USER/SNOW_PASS environment variables")

    page.fill(email_sel, SNOW_USER)
    page.fill(pass_sel, SNOW_PASS)

    for sel in SUBMIT_CANDIDATES:
        el = page.query_selector(sel)
        if el:
            el.click()
            break
    else:
        page.press(pass_sel, "Enter")

    page.wait_for_timeout(2000)


def _extract_dynamic_forecast_data(soup: BeautifulSoup) -> list[dict]:
    """Parse the interactive forecast-table into a list of per-period dicts."""
    forecast_table = soup.find("table", class_="forecast-table__table")
    if not forecast_table:
        return []

    date_headers = []
    date_row = forecast_table.find("tr", {"data-row": "days"})
    if date_row:
        for cell in date_row.find_all("td", class_="forecast-table-days__cell"):
            # The leading partial-day column (today's remaining hours, when the
            # table is expanded) has no day-name/day-number div — only a bare
            # data-date. Skipping it here (as an earlier version did) silently
            # shifted every later period's data by one column, since colspan
            # accounting still has to include it.
            day_name = cell.find("div", class_="forecast-table-days__name")
            day_num = cell.find("div", class_="forecast-table-days__date")
            date_headers.append({
                "date": cell.get("data-date", ""),
                "day_name": day_name.get_text(strip=True) if day_name else "",
                "day_num": day_num.get_text(strip=True) if day_num else "",
                "colspan": int(cell.get("colspan", 1)),
            })

    time_headers = []
    time_row = forecast_table.find("tr", {"data-row": "time"})
    if time_row:
        for cell in time_row.find_all("td"):
            span = cell.find("span", class_="en") or cell.find("span")
            label = span.get_text(strip=True) if span else cell.get_text(strip=True)
            time_headers.append({"label": label, "hour": cell.get("data-hour")})

    weather_rows = {
        name: forecast_table.find("tr", {"data-row": name})
        for name in [
            "weather", "phrases", "wind", "snow", "rain",
            "temperature-max", "temperature-min", "temperature-chill",
            "humidity", "freezing-level",
        ]
    }

    periods = []
    period_idx = 0
    for date_header in date_headers:
        for _ in range(date_header["colspan"]):
            if period_idx >= len(time_headers):
                break
            period = {
                "date": date_header["date"],
                "day_name": date_header["day_name"],
                "day_num": date_header["day_num"],
                "time_period": time_headers[period_idx]["label"],
                "hour": time_headers[period_idx]["hour"],
            }

            for row_name, row in weather_rows.items():
                if not row:
                    continue
                cells = row.find_all("td")
                if period_idx >= len(cells):
                    continue
                cell = cells[period_idx]

                if row_name == "weather":
                    img = cell.find("img", class_="weather-icon")
                    if img:
                        period["weather_icon"] = img.get("alt", "")
                elif row_name == "phrases":
                    phrase = cell.find("span", class_="forecast-table__phrase")
                    if phrase:
                        period["weather_phrase"] = phrase.get_text(strip=True)
                elif row_name == "wind":
                    wind_icon = cell.find("div", class_="wind-icon")
                    if wind_icon:
                        period["wind_speed"] = wind_icon.get("data-speed", "")
                        tooltip = wind_icon.find("div", class_="wind-icon__tooltip")
                        if tooltip:
                            period["wind_direction"] = tooltip.get_text(strip=True)
                elif row_name == "snow":
                    snow_amount = cell.find("div", class_="snow-amount")
                    if snow_amount:
                        value = snow_amount.get("data-value", "")
                        text = snow_amount.find("span", class_="snow-amount__value")
                        period["snow_amount_cm"] = value or (text.get_text(strip=True) if text else snow_amount.get_text(strip=True))
                elif row_name == "rain":
                    rain_amount = cell.find("div", class_="rain-amount")
                    if rain_amount:
                        value = rain_amount.get("data-value", "")
                        text = rain_amount.find("span", class_="rain-amount__value")
                        period["rain_amount_mm"] = value or (text.get_text(strip=True) if text else rain_amount.get_text(strip=True))
                elif row_name in ("temperature-max", "temperature-min", "temperature-chill"):
                    # data-value lives on the inner container div, not the <td> itself.
                    container = cell.find("div", class_="temp-value")
                    value = container.get("data-value", "") if container else cell.get("data-value", "")
                    period[row_name.replace("-", "_") + "_c"] = value or cell.get_text(strip=True)
                elif row_name == "humidity":
                    span = cell.find("span")
                    if span:
                        period["humidity_pct"] = span.get_text(strip=True)
                elif row_name == "freezing-level":
                    level = cell.find("div", class_="level-value")
                    if level:
                        period["freezing_level_m"] = level.get("data-value", "") or level.get_text(strip=True)

            periods.append(period)
            period_idx += 1

    return periods


def scrape_resort(resort: str, elevation: str = "mid") -> dict:
    """Log in (reusing a cached session if available), scrape one (resort, elevation)
    forecast page, cache the result to S3, and return it.

    Raises LoginError if authentication fails, ResortNotFoundError if the
    resort/elevation doesn't resolve to a real forecast page.
    """
    resort = normalize_resort_slug(resort)
    elevation = validate_elevation(elevation)
    url = _resort_url(resort, elevation)

    with sync_playwright() as p:
        # Lambda's container doesn't support the kernel capabilities Chromium's
        # sandbox needs, has a too-small /dev/shm, and can't handle Chromium's
        # normal multi-process/zygote model — without all of these, context
        # creation crashes with a bare "Target crashed" right after launch.
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--single-process",
                "--no-zygote",
                "--disable-gpu",
            ],
        )
        storage_state = s3cache.get_session_state()
        context = browser.new_context(storage_state=storage_state) if storage_state else browser.new_context()
        # We only ever read text/data-attributes out of the DOM, never render
        # anything visually — images/media/fonts cost real CPU/memory/bandwidth
        # for no benefit, which matters on resource-constrained HA hardware.
        context.route(
            re.compile(r".*"),
            lambda route: route.abort() if route.request.resource_type in ("image", "media", "font") else route.continue_(),
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        html = page.content()

        # The site doesn't redirect to /login when logged out — a gated page
        # (e.g. /12day/) just silently serves the free /6day/ equivalent instead,
        # with '"logged_in":false' embedded in the page. That's the real signal.
        if '"logged_in":false' in html:
            page.goto(LOGIN_URL, wait_until="domcontentloaded")
            _submit_login(page)
            if page.query_selector('input[name="member[user_name]"]'):
                browser.close()
                raise LoginError("Login failed — still on the login page after submitting credentials")
            s3cache.put_session_state(context.storage_state())
            page.goto(url, wait_until="domcontentloaded")

        page.wait_for_timeout(1500)
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PWTimeout:
            pass

        # Premium accounts get an hourly breakdown (8 slots/day instead of 3)
        # behind a "View Hourly" toggle. Clicking that button in real Chromium
        # is unreliable — some third-party script on the page keeps re-attaching
        # capture-phase click listeners to it that appear to swallow later
        # listeners, so Playwright's click intermittently never reaches the
        # app's own handler. The toggle itself just calls
        # `document.querySelector('fc-forecast-table').content.expandAll()`
        # (reverse-engineered from the page's own JS bundle) — calling that
        # directly sidesteps the click entirely and reliably expands the table
        # in place (no extra network request; the hourly data is already in
        # the page, just rendered collapsed into 3 slots/day by default).
        try:
            page.evaluate(
                "document.querySelector('fc-forecast-table')?.content?.expandAll()"
            )
            page.wait_for_timeout(1000)
        except Exception:  # noqa: BLE001 — fall back to the 3-period/day view rather than failing the scrape
            pass

        html = page.content()
        page.close()
        context.close()
        browser.close()

    has_forecast = "forecast-table" in html or 'class="forecast-table-days"' in html
    if not has_forecast or len(html) < 100_000:
        logged_in_false = '"logged_in":false' in html
        logged_in_true = '"logged_in":true' in html
        raise ResortNotFoundError(
            f"{resort!r} ({elevation}) doesn't look like a valid resort on snow-forecast.com — "
            f"check the slug matches the site's URL exactly, e.g. https://www.snow-forecast.com/resorts/{resort}/12day/{elevation} "
            f"[debug: html_len={len(html)} logged_in_false={logged_in_false} "
            f"logged_in_true={logged_in_true} snippet={html[:500]!r}]"
        )

    soup = BeautifulSoup(html, "lxml")
    periods = _extract_dynamic_forecast_data(soup)
    if not periods:
        raise ResortNotFoundError(f"No parseable forecast data found for {resort!r} ({elevation})")

    data = {
        "resort": resort,
        "elevation": elevation,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "periods": periods,
    }
    s3cache.put_cached_forecast(resort, elevation, data)
    s3cache.update_history(resort, elevation, periods)
    return data
