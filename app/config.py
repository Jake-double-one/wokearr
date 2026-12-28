"""
Wokearr's settings: everything read from the environment (see .env.example and
docker-compose.yaml), the files and folders in /data, and the texts of the
UI language. Imported first - it also sets up logging.
"""

import datetime
import json
import re
import os
import threading
from pathlib import Path
from croniter import CroniterBadDateError, croniter
from badge import COLOR_SCHEMES, DEFAULT_COLOR_SCHEME
from logsetup import setup_logging, get_logger, register_secret
import notify

setup_logging()
log_config = get_logger("config")
log_i18n = get_logger("i18n")


# ---------------------------------------------------------------------------
# CONFIG - comes from environment variables (see .env.example / docker-compose.yaml)
# ---------------------------------------------------------------------------
PLEX_URL = os.environ.get("PLEX_URL", "").rstrip("/")
PLEX_TOKEN = os.environ.get("PLEX_TOKEN", "")
register_secret(PLEX_TOKEN)
LIBRARY_SECTIONS = [s.strip() for s in os.environ.get("LIBRARY_SECTIONS", "Filme,Serien").split(",") if s.strip()]
BADGE_POSITION = os.environ.get("BADGE_POSITION", "top-right")
BADGE_LABEL_STYLE = os.environ.get("BADGE_LABEL_STYLE", "percent")
if BADGE_LABEL_STYLE not in ("percent", "woke"):
    BADGE_LABEL_STYLE = "percent"

# Badge width relative to poster width, in percent. Hard-floored at 20%,
# otherwise the badge quickly becomes unreadable on smaller posters.
BADGE_WIDTH_MIN_PERCENT = 20.0
try:
    BADGE_WIDTH_PERCENT = float(os.environ.get("BADGE_WIDTH_PERCENT", "20"))
except ValueError:
    BADGE_WIDTH_PERCENT = BADGE_WIDTH_MIN_PERCENT
BADGE_WIDTH_PERCENT = max(BADGE_WIDTH_PERCENT, BADGE_WIDTH_MIN_PERCENT)

# Color palette for the five score bands: "standard" mirrors the colors
# isitwokeornot.com uses themselves, "modified" is the alternative
# green -> yellow -> orange -> red -> violet ramp (see badge.COLOR_SCHEMES).
BADGE_COLOR_SCHEME = os.environ.get("BADGE_COLOR_SCHEME", DEFAULT_COLOR_SCHEME).strip().lower()
if BADGE_COLOR_SCHEME not in COLOR_SCHEMES:
    log_config.warning("Unknown BADGE_COLOR_SCHEME=%r, falling back to %r. Available: %s.",
                       BADGE_COLOR_SCHEME, DEFAULT_COLOR_SCHEME, ", ".join(sorted(COLOR_SCHEMES)))
    BADGE_COLOR_SCHEME = DEFAULT_COLOR_SCHEME

# Version/build info, injected as build args by the GitHub Action (see
# Dockerfile). Outside of Docker these stay unset - shown as "dev" then.
APP_VERSION = os.environ.get("APP_VERSION", "").strip() or "dev"
BUILD_DATE = os.environ.get("BUILD_DATE", "").strip()

# Project home, linked from the version in the footer. A released version
# points at its release notes, anything else (latest/dev) at the repository.
# The image of a release carries its version without the "v" of the tag.
REPO_URL = "https://github.com/Jake-double-one/wokearr"
_released = re.fullmatch(r"v?(\d+(?:\.\d+)+)", APP_VERSION)
VERSION_URL = f"{REPO_URL}/releases/tag/v{_released.group(1)}" if _released else REPO_URL

# How long run-protocol entries are kept: "<number><unit>" with d(ays),
# w(eeks) or m(onths, 30 days). "0" keeps everything (up to the hard cap).
RUN_HISTORY_RETENTION_DEFAULT = "4w"
_RETENTION_UNIT_DAYS = {"d": 1, "w": 7, "m": 30}


def _parse_retention_days(raw: str) -> int:
    """'3d'/'2w'/'6m' -> number of days. 0 means "keep everything"; anything
    unparseable falls back to the default instead of dropping the protocol."""
    value = (raw or "").strip().lower()
    if value in ("", "0"):
        return 0
    match = re.fullmatch(r"(\d+)\s*([dwm])", value)
    if not match:
        log_config.warning("Unparseable RUN_HISTORY_RETENTION=%r, using %r. Expected e.g. 3d, 2w, 6m.",
                           raw, RUN_HISTORY_RETENTION_DEFAULT)
        return _parse_retention_days(RUN_HISTORY_RETENTION_DEFAULT)
    return int(match.group(1)) * _RETENTION_UNIT_DAYS[match.group(2)]


RUN_HISTORY_RETENTION_DAYS = _parse_retention_days(
    os.environ.get("RUN_HISTORY_RETENTION", RUN_HISTORY_RETENTION_DEFAULT)
)

# UI language (template, JS toasts, job logs/error messages in the browser).
# en-US is the default AND the fallback for individual missing keys in other
# languages (e.g. an incomplete third language contributed later).
DEFAULT_LANGUAGE = "en-US"
LOCALES_DIR = Path(__file__).parent / "locales"
LANGUAGE = os.environ.get("LANGUAGE", DEFAULT_LANGUAGE)


def _load_locale(lang: str) -> dict:
    path = LOCALES_DIR / f"{lang}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


_FALLBACK_TRANSLATIONS = _load_locale(DEFAULT_LANGUAGE)
if LANGUAGE != DEFAULT_LANGUAGE and not (LOCALES_DIR / f"{LANGUAGE}.json").exists():
    log_i18n.warning("No locale file found for LANGUAGE=%r, falling back to %s.", LANGUAGE, DEFAULT_LANGUAGE)
    # Fall LANGUAGE itself back too (not just individual keys) - otherwise
    # e.g. <html lang="fr"> would show on text that's actually all English.
    LANGUAGE = DEFAULT_LANGUAGE
# Per key: active language, else en-US - so every key is guaranteed to
# exist, without frontend/backend having to rebuild their own fallback logic.
TRANSLATIONS = {**_FALLBACK_TRANSLATIONS, **_load_locale(LANGUAGE)}


def _format(translations: dict, key: str, **kwargs) -> str:
    template = translations.get(key, key)
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError):
        # A broken/inconsistent translation template must never crash a
        # request - show it unformatted rather than fail.
        return template


def t(key: str, **kwargs) -> str:
    return _format(TRANSLATIONS, key, **kwargs)


def t_log(key: str, **kwargs) -> str:
    """Same text in English, for the container log: one language there no
    matter what the UI is set to, so logs stay greppable and can be shared
    in an issue as-is."""
    return _format(_FALLBACK_TRANSLATIONS, key, **kwargs)

# Plex keeps the previous version of every uploaded poster as poster history
# and never deletes it on its own - otherwise the Plex server just keeps
# growing. So after every push, older self-uploaded versions are removed by
# default (original/agent posters like TMDb are left untouched).
CLEANUP_OLD_POSTERS = os.environ.get("CLEANUP_OLD_POSTERS", "true").strip().lower() not in ("false", "0", "no")

# Push/cleanup download several poster candidates from Plex per title (to
# check our badge marker) - I/O-heavy, hence parallelized like the cache
# build instead of processing one title after another.
POSTER_WORKERS = 4

# Autopilot schedule as a standard 5-field cron expression: score sync,
# maintain the original-poster cache, clean up removed titles, AND
# automatically badge and upload new/changed titles to Plex - all in one
# cadence, at whatever times the expression fires. Empty or "0" = disabled
# (default), then only via the buttons in the UI. E.g. "0 * * * *" for
# hourly, "0 3 * * *" for daily at 3 AM. Replaces the earlier
# AUTO_SYNC_INTERVAL_MINUTES (fixed-minute interval since container start).
def _resolve_cron(expression: str) -> str | None:
    """The schedule the autopilot actually runs on. A day that never exists
    in the given months - "0 0 30 2 *", the 30th of February - is a valid
    expression that never fires; it is read as the last day of the month
    ("L") instead, which is what was meant. Schedules that do fire are left
    exactly as written: "0 0 31 * *" keeps skipping the shorter months, as
    cron defines it. None if there is no run at all."""
    def fires(candidate: str) -> bool:
        try:
            croniter(candidate, datetime.datetime.now()).get_next(datetime.datetime)
            return True
        except CroniterBadDateError:
            return False

    if fires(expression):
        return expression
    fields = expression.split()
    if len(fields) >= 5 and fields[2] != "L":
        fields[2] = "L"  # day of month
        last_day = " ".join(fields)
        if croniter.is_valid(last_day) and fires(last_day):
            return last_day
    return None


AUTO_SYNC_CRON = os.environ.get("AUTO_SYNC_CRON", "").strip()
if AUTO_SYNC_CRON in ("", "0"):
    AUTO_SYNC_CRON = None
elif not croniter.is_valid(AUTO_SYNC_CRON):
    log_config.error("Invalid AUTO_SYNC_CRON=%r (not a valid 5-field cron expression) - autopilot disabled.",
                     AUTO_SYNC_CRON)
    AUTO_SYNC_CRON = None
else:
    _configured_cron = AUTO_SYNC_CRON
    AUTO_SYNC_CRON = _resolve_cron(_configured_cron)
    if AUTO_SYNC_CRON is None:
        log_config.error("AUTO_SYNC_CRON=%r never runs - autopilot disabled.", _configured_cron)
    elif AUTO_SYNC_CRON != _configured_cron:
        log_config.warning("AUTO_SYNC_CRON=%r names a day that doesn't exist in those months and would never "
                           "run - using the last day of the month instead: %r.", _configured_cron, AUTO_SYNC_CRON)
# Minimum gap between two sitemap fetches (manual or automatic), so
# isitwokeornot.com isn't overloaded by spam clicks or a too-tight cron
# schedule.
CACHE_REBUILD_COOLDOWN_SECONDS = int(os.environ.get("CACHE_REBUILD_COOLDOWN_MINUTES", "5") or "5") * 60

# Notifications for autopilot runs (see notify.py for the URL formats):
# NOTIFY_URL is where to, NOTIFY_ON what for - "error" (a stage failed)
# and/or "changes" (new titles badged, scores of your titles changed).
NOTIFY_TARGET = None
_notify_url = os.environ.get("NOTIFY_URL", "").strip()
if _notify_url:
    try:
        NOTIFY_TARGET = notify.parse_url(_notify_url)
        # Not the ntfy topic: it's often an ordinary word and never part of a URL
        # in an error message (it travels in the JSON body)
        for _secret in (*NOTIFY_TARGET.headers.values(), *(NOTIFY_TARGET.auth or ())):
            register_secret(_secret)
            register_secret((_secret or "").split(" ")[-1])  # "Bearer <token>" -> the token alone
        register_secret(_notify_url)
    except ValueError as e:
        log_config.error("Invalid NOTIFY_URL - notifications disabled: %s", e)
NOTIFY_ON_CHOICES = {"error", "changes"}
NOTIFY_ON = {v.strip().lower() for v in os.environ.get("NOTIFY_ON", "error,changes").split(",") if v.strip()}
if NOTIFY_ON - NOTIFY_ON_CHOICES:
    log_config.warning("Unknown NOTIFY_ON value(s) %s ignored. Available: error, changes.",
                       ", ".join(sorted(NOTIFY_ON - NOTIFY_ON_CHOICES)))
    NOTIFY_ON &= NOTIFY_ON_CHOICES

DATA_DIR = Path(os.environ.get("DATA_DIR", str(Path(__file__).parent / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CACHE_FILE = DATA_DIR / "score_cache.json"
# Original-poster cache: unbadged, fetched directly from Plex's agent
# candidates. Keyed by Plex's ratingKey, kept warm for the whole library by
# the autopilot and cleaned up for removed titles.
ORIGINALS_DIR = DATA_DIR / "originals"
ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
# Branded posters: score already burned in, but not yet uploaded to Plex -
# its own step, so the result can be checked locally before the push (see
# render_branded_image/push_to_plex).
BRANDED_DIR = DATA_DIR / "branded"
BRANDED_DIR.mkdir(parents=True, exist_ok=True)
# Small versions of the originals for the grid in the web UI: an original is
# 100 KB - 2 MB, a tile is a few hundred pixels wide. Made on first request,
# renewed when the original changes, removed with it. Purely a cache - the
# folder can be deleted at any time. (After changing the width or quality,
# delete it: an existing thumbnail is only compared against its original.)
THUMBS_DIR = DATA_DIR / "thumbs"
POSTER_THUMB_WIDTH = 400   # px - sharp on a phone's three-column grid at 3x
POSTER_THUMB_QUALITY = 80
try:
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass  # read-only /data: thumbnails are then made per request, see _poster_thumbnail
# Tracks, per ratingKey, which score was last rendered/uploaded to Plex - so
# the autopilot recognizes new/changed titles without re-rendering/
# re-uploading everything every time. Stored as [score, badge fingerprint]
# (see _badge_fingerprint), so a changed badge setting also takes effect.
RENDERED_STATE_FILE = DATA_DIR / "rendered_state.json"
PUSHED_STATE_FILE = DATA_DIR / "pushed_state.json"
# Every title in the Plex library as a cache key ("movie:123"), scored or not -
# written by the Plex comparison, read by the score sync to tell which score
# changes concern your own library (see _report_score_changes).
LIBRARY_INDEX_FILE = DATA_DIR / "library_index.json"
# Protocol of the last runs, shown in the footer (see _record_run).
RUN_HISTORY_FILE = DATA_DIR / "run_history.json"
# Hard cap, independent of RUN_HISTORY_RETENTION - a safety net so a very
# long retention combined with a very tight cron can't grow without bound.
RUN_HISTORY_MAX_ENTRIES = 500

# Set by entrypoint.sh when it could not drop root and kept running as root
# instead - the one case where the user has something to do, so the web UI
# says what (see README "Running without root").
RUN_AS_NOTICES = {"chown_failed", "not_writable", "invalid_ids"}
RUN_AS_NOTICE = os.environ.get("WOKEARR_RUN_AS_NOTICE", "").strip()
if RUN_AS_NOTICE not in RUN_AS_NOTICES:
    RUN_AS_NOTICE = ""


_state_lock = threading.Lock()


# Posters and pages are read fully into memory - a cap keeps one oversized
# response from taking the container down. Posters are 100 KB - 2 MB.
MAX_IMAGE_BYTES = 30 * 1024 * 1024

PLEX_TYPE_TO_CACHE_PREFIX = {"movie": "movie", "show": "tv"}

DEMO_ITEMS = [
    {"ratingKey": "demo-1", "title": "Wasteman", "year": 2023, "score": 7, "type": "movie",
     "poster": "https://image.tmdb.org/t/p/w500/zWnh25eaz68JEfHim07dmgb2IJL.jpg", "sourceUrl": None},
    {"ratingKey": "demo-2", "title": "Zootopia 2", "year": 2025, "score": 86, "type": "movie",
     "poster": "https://image.tmdb.org/t/p/w500/oJ7g2CifqpStmoYQyaLQgEU32qO.jpg", "sourceUrl": None},
    {"ratingKey": "demo-3", "title": "Star Trek: Starfleet Academy", "year": 2026, "score": 87, "type": "show",
     "poster": "https://image.tmdb.org/t/p/w500/m4JnADIJkF5ck6jq7GUEcPBKxd0.jpg", "sourceUrl": None},
]


def demo_mode() -> bool:
    return not (PLEX_URL and PLEX_TOKEN)
