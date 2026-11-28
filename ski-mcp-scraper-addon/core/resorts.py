"""Resort slug handling for snow-forecast.com.

snow-forecast.com URLs use the resort name verbatim as it appears on the
site, title-cased with hyphens for spaces (e.g. "Les-Gets", "Val-dIsere").
There's no public directory of every slug, so we accept free-text input,
best-effort normalize it, and let the scrape itself be the source of truth —
if the resulting page isn't a forecast page, that's surfaced as a clear
"resort not found" error rather than guessed around further.
"""
import re

FAVORITES = ["Morzine", "Les-Gets", "Avoriaz"]

VALID_ELEVATIONS = ("top", "mid", "bot")


def normalize_resort_slug(resort: str) -> str:
    """Best-effort conversion of a free-text resort name to a snow-forecast.com slug.

    "les gets" -> "Les-Gets", "morzine" -> "Morzine", "Val d'Isere" -> "Val-dIsere".
    Already-correct slugs (e.g. "Les-Gets") pass through unchanged.
    """
    cleaned = resort.strip().replace("'", "")
    words = re.split(r"[\s-]+", cleaned)
    return "-".join(w[:1].upper() + w[1:] for w in words if w)


def validate_elevation(elevation: str) -> str:
    elevation = (elevation or "mid").strip().lower()
    if elevation not in VALID_ELEVATIONS:
        raise ValueError(f"Invalid elevation {elevation!r} — must be one of {VALID_ELEVATIONS}")
    return elevation
