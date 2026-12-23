"""
Talking to Plex: the libraries and their titles, the posters Plex offers for
a title, fetching a clean original and removing old uploads.
"""

import io
import ipaddress
import socket
from urllib.parse import urlsplit
import requests
from PIL import Image
from badge import BADGE_MARKER
from logsetup import get_logger
import build_score_cache as bsc
import storage
import config
import runlog

log_plex = get_logger("plex-sync")
log_cleanup = get_logger("cleanup")


def get_plex():
    from plexapi.server import PlexServer
    return PlexServer(config.PLEX_URL, config.PLEX_TOKEN)


def _is_own_badge(img_bytes: bytes | None) -> bool | None:
    """
    Detects from the burned-in JPEG comment whether this image was produced
    by add_badge() (see badge.BADGE_MARKER) - more reliable than relying on
    Plex/plexapi metadata like "provider" (which turned out not to be).

    True = definitely our marker, False = definitely no marker (clean),
    None = undecidable (e.g. an aborted/broken download). The None case must
    NEVER be treated like False, otherwise a download hiccup on an already-
    badged poster of ours could make it falsely pass as a "clean original"
    and get badged again.
    """
    if img_bytes is None:
        return None
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            return im.info.get("comment") == BADGE_MARKER
    except Exception:
        return None


def _plex_get(plex, key: str, timeout: int = 20) -> bytes:
    """A file from the Plex server. The token travels as a header, never in
    the URL - a URL ends up in Plex's own log, in proxy logs and in error
    messages, a header in none of them."""
    resp = requests.get(plex.url(key), headers={"X-Plex-Token": config.PLEX_TOKEN}, timeout=timeout, stream=True)
    resp.raise_for_status()
    return bsc.read_capped(resp, config.MAX_IMAGE_BYTES)


def _is_public_url(url: str) -> bool:
    """Only http(s) to a public address. Plex hands out absolute URLs for
    agent posters (TMDb, fanart.tv ...); it must not be able to point
    Wokearr at something inside the user's network instead."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return False
        addresses = {info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or 0, proto=socket.IPPROTO_TCP)}
    except (ValueError, OSError):
        return False
    return bool(addresses) and all(ipaddress.ip_address(a).is_global for a in addresses)


def _poster_candidate_bytes(plex, p) -> bytes | None:
    key = getattr(p, "key", "") or ""
    if not key:
        return None
    try:
        if "://" in key:
            # Absolute: an agent URL. Anything but a public http(s) address is
            # not a poster Wokearr can or should fetch
            if not _is_public_url(key):
                log_plex.debug("Ignoring poster candidate on a non-public address: %s", key[:120])
                return None
            resp = requests.get(key, timeout=20, stream=True)
            resp.raise_for_status()
            return bsc.read_capped(resp, config.MAX_IMAGE_BYTES)
        return _plex_get(plex, key)
    except requests.RequestException:
        return None


def _is_upload_poster(p) -> bool:
    """
    True if this Plex poster candidate is a manual upload (ours or someone
    else's/from before, including from before the badge marker existed) -
    detected via Plex's own key scheme ("upload://posters/..."). Anything
    else (direct TMDb/Fanart/TheTVDB/Amazon/Gracenote URLs, Plex's internal
    agent reference "metadata://posters/...") is an agent/original poster.

    More reliable than the badge marker alone: the marker only recognizes
    posters WE generated ourselves since it was introduced, not uploads from
    before that. The key scheme, by contrast, is independent of the upload's age.
    """
    key = getattr(p, "key", "") or ""
    return "upload://posters" in key or "upload%3A%2F%2Fposters" in key


class NoOriginalPoster(Exception):
    """Nothing clean to put a badge on: Plex offers no agent poster for the
    title, and its current poster is already one of Wokearr's own badges (or
    can't be read). The title is left alone until someone picks another
    poster for it in Plex."""


def fetch_original_poster_bytes(plex, item) -> tuple[bytes | None, bool]:
    """
    Returns the unbadged original poster. Reads primarily from the local
    cache (ORIGINALS_DIR) - whatever lands there is what the badge gets
    rendered onto, so a fresh live check against Plex isn't needed.

    Only if nothing is cached yet for this title (e.g. new in Plex) does it
    check live against Plex: go through all poster candidates, always ignore
    uploads (see _is_upload_poster) - including unmarked ones from before the
    badge marker existed, which could otherwise have falsely smuggled
    themselves through as an "original" - and take the first remaining
    (agent) candidate. The badge marker here only serves as an extra safety
    check on the chosen candidate.

    If no usable candidate is found at all (a season the agent has no art
    for, say), the currently selected poster is the last resort: it is
    cached as the original if it verifiably isn't one of Wokearr's own
    badges. Returns (image_bytes, agent_original_found): (bytes, True) for an
    agent poster, (bytes, False) for the last resort, and (None, False) when
    not even that is clean - then there is nothing to badge.
    """
    cached = config.ORIGINALS_DIR / f"{item.ratingKey}.jpg"
    if cached.exists():
        return cached.read_bytes(), True

    try:
        for p in item.posters():
            if _is_upload_poster(p):
                continue
            data = _poster_candidate_bytes(plex, p)
            if data is None or _is_own_badge(data) is True:
                continue
            storage.write_atomic(cached, data)
            return data, True
    except Exception:
        pass

    if not getattr(item, "thumb", None):
        return None, False
    data = _plex_get(plex, item.thumb)
    # False, not "not True": an unreadable poster must not become the original either
    if _is_own_badge(data) is False:
        storage.write_atomic(cached, data)
        return data, False
    return None, False


def cleanup_old_uploaded_posters(plex, item) -> int:
    """
    Deletes (best effort) older, manually uploaded poster versions of this
    Plex item (see _is_upload_poster) - everything except the currently
    selected one. This also catches uploads from before the badge marker
    existed. A deletion attempt on an agent poster (e.g. TMDb) can't happen
    at all thanks to the key check.

    Logs every deletion to the container log; the candidates that are kept
    only at LOG_LEVEL=DEBUG.
    """
    removed = 0
    try:
        candidates = list(item.posters())
    except Exception as e:
        log_cleanup.warning("%s: listing posters failed: %s", _display_title(item), runlog._describe(e))
        return 0

    for p in candidates:
        key = getattr(p, "key", "?")
        if getattr(p, "selected", False):
            log_cleanup.debug("%s: kept (currently selected) - %s", _display_title(item), key)
            continue
        if not _is_upload_poster(p):
            log_cleanup.debug("%s: kept (agent poster) - %s", _display_title(item), key)
            continue
        try:
            p.delete()
            removed += 1
            log_cleanup.info("%s: deleted old upload - %s", _display_title(item), key)
        except Exception as e:
            log_cleanup.warning("%s: deleting old upload failed: %s - %s", _display_title(item), runlog._describe(e), key)
    return removed


def _current_library_items(plex, skipped: list | None = None) -> dict:
    """Returns {ratingKey: (plex_item, cache_prefix)} for all configured
    libraries - the basis for the Plex comparison in the autopilot.

    A library name Plex doesn't know is logged along with the names it does
    know - a typo in LIBRARY_SECTIONS otherwise just looks like an empty
    library. Connection problems are raised instead of skipped: silently
    treating an unreachable Plex as "no titles" would make the orphan cleanup
    delete every cached poster. Libraries that were skipped are appended to
    'skipped' when a list is passed, so callers can hold back anything
    destructive (see sync_library)."""
    items = {}
    for section_name in config.LIBRARY_SECTIONS:
        try:
            section = plex.library.section(section_name)
        except requests.RequestException:
            raise
        except Exception as e:
            log_plex.warning("Library %r not found in Plex (%s) - check LIBRARY_SECTIONS. Libraries in Plex: %s",
                             section_name, runlog._describe(e), _plex_section_names(plex))
            if skipped is not None:
                skipped.append(section_name)
            continue
        prefix = config.PLEX_TYPE_TO_CACHE_PREFIX.get(section.type)
        if not prefix:
            log_plex.warning("Library %r is of type %r - only movie and show libraries are supported, skipping it.",
                             section_name, section.type)
            if skipped is not None:
                skipped.append(section_name)
            continue
        section_items = section.all()
        log_plex.debug("Library %r: %d titles", section_name, len(section_items))
        for it in section_items:
            items[str(it.ratingKey)] = (it, prefix)
    return items


def _plex_section_names(plex) -> str:
    try:
        return ", ".join(repr(s.title) for s in plex.library.sections()) or "none"
    except Exception:
        return "unknown"


def _seasons_for_show(item) -> list:
    """
    Returns all Plex season objects of a show (best-effort - an error here
    must never abort processing of the show itself, just skip its seasons
    for this cycle). Seasons have their own distinct poster in Plex (usually
    agent-provided, e.g. from TheTVDB) but no TMDb ID of their own, so they
    can't be matched against the score cache independently - callers badge
    them with the same score as their parent show instead.
    """
    try:
        return list(item.seasons())
    except Exception as e:
        log_plex.warning("%s: listing seasons failed, skipping them this run: %s", item.title, runlog._describe(e))
        return []


def _display_title(item) -> str:
    """'<Show> – <Season>' for a season (parentTitle is already loaded with
    the season, no extra Plex request), otherwise just the item's own title."""
    parent_title = getattr(item, "parentTitle", None)
    return f"{parent_title} – {item.title}" if parent_title else item.title


def _release_date(item) -> str | None:
    """ISO date for sorting by release in the grid; Plex's exact date when it
    has one, else just the year."""
    released = getattr(item, "originallyAvailableAt", None)
    if released:
        try:
            return released.date().isoformat() if hasattr(released, "date") else str(released)[:10]
        except Exception:
            pass
    year = getattr(item, "year", None)
    return f"{year:04d}-01-01" if isinstance(year, int) else None
