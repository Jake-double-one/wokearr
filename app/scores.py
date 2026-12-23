"""
The score database and the way from a Plex title to its review: by TMDb ID
where the review page names one, by IMDb ID otherwise.
"""

import json
import re
import os
from logsetup import get_logger
import storage
import config
import runlog

log_score = get_logger("score-sync")
log_plex = get_logger("plex-sync")


def load_cache() -> dict:
    """The score database. A file that can't be parsed (it is written in one
    step these days, but an older version, a full disk or a manual edit may
    have left one) must not stop every run and the whole grid for good: it
    is set aside and Wokearr starts with an empty database, which the next
    score update fills again (see build_cache: reviews marked as fetched
    but missing from the database are fetched once more)."""
    if not config.CACHE_FILE.exists():
        return {}
    try:
        cache = json.loads(config.CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(cache, dict):
            return cache
        problem = f"holds a {type(cache).__name__} instead of the table of titles"
    except ValueError as e:
        problem = runlog._describe(e)
    aside = config.CACHE_FILE.with_name(config.CACHE_FILE.name + ".unreadable")
    try:
        os.replace(config.CACHE_FILE, aside)
    except FileNotFoundError:
        return load_cache()  # another request was quicker
    except OSError as e:
        raise RuntimeError(f"{config.CACHE_FILE.name} is unreadable ({problem}) and can't be set aside: {e}") from e
    log_score.error("Score database %s is unreadable (%s) - kept as %s. Starting with an empty database; "
                    "the next score update fetches the reviews again.", config.CACHE_FILE.name, problem, aside.name)
    return {}


def _guid_from_item(item, scheme: str, pattern: str) -> str | None:
    """The first of the item's guids with this scheme whose value looks the
    way that ID does - anything else is skipped, never used as a key."""
    for guid in getattr(item, "guids", None) or []:
        value = getattr(guid, "id", None)
        if isinstance(value, str) and value.startswith(scheme) and re.fullmatch(pattern, value[len(scheme):]):
            return value[len(scheme):]
    return None


def tmdb_id_from_item(item):
    return _guid_from_item(item, "tmdb://", r"\d+")


def imdb_id_from_item(item):
    return _guid_from_item(item, "imdb://", r"tt\d+")


def _plex_title_keys(prefix: str, item) -> list[str]:
    """The cache keys a Plex title could be filed under, best first: by its
    TMDb ID, by its IMDb ID. Empty if Plex knows neither."""
    return [f"{prefix}:{ident}" for ident in (tmdb_id_from_item(item), imdb_id_from_item(item)) if ident]


def _imdb_index(cache: dict) -> dict:
    """(media type, IMDb ID) -> cache key, for every review that names its
    IMDb ID. If two entries name the same one, the one filed under a TMDb
    ID stays."""
    index = {}
    for key, entry in cache.items():
        imdb_id = entry.get("imdb_id") if isinstance(entry, dict) else None
        if not imdb_id:
            continue
        prefix, _, title_id = key.partition(":")
        slot = (prefix, imdb_id)
        if slot not in index or (index[slot].partition(":")[2].startswith("tt") and not title_id.startswith("tt")):
            index[slot] = key
    return index


def find_score(cache: dict, by_imdb: dict, prefix: str, item) -> tuple[str | None, dict | None]:
    """(cache key, entry) of a Plex title's review, (None, None) without one.

    By TMDb ID where the review page names one. isitwokeornot.com only does
    that for titles with a streaming offer, though - every page names the
    IMDb ID, and Plex knows both, so that is the second way to the same
    review (by_imdb: see _imdb_index). The media type has to agree either
    way: a movie never gets a show's score."""
    tmdb_id = tmdb_id_from_item(item)
    if tmdb_id:
        key = f"{prefix}:{tmdb_id}"
        if isinstance(cache.get(key), dict):
            return key, cache[key]
    imdb_id = imdb_id_from_item(item)
    if imdb_id:
        key = by_imdb.get((prefix, imdb_id))
        if key and isinstance(cache.get(key), dict):
            return key, cache[key]
    return None, None


def _save_cache(cache: dict) -> None:
    storage.write_json(config.CACHE_FILE, cache)


def _load_library_index() -> set:
    try:
        return set(json.loads(config.LIBRARY_INDEX_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def _save_library_index(keys: set) -> None:
    try:
        storage.write_json(config.LIBRARY_INDEX_FILE, sorted(keys), indent=None)
    except OSError as e:
        log_plex.warning("Could not write %s: %s", config.LIBRARY_INDEX_FILE.name, e)


def _report_score_changes(changes: list) -> list:
    """Logs every score isitwokeornot.com changed, and returns the changes for
    titles in your own Plex library (see LIBRARY_INDEX_FILE, written by the
    Plex comparison) - the ones worth a line in the protocol and a
    notification. Before the first Plex comparison, nothing counts as yours."""
    library = _load_library_index()
    relevant = []
    for change in sorted(changes, key=lambda c: (c.get("title") or "").lower()):
        # The library index holds each Plex title under both of its IDs
        prefix = change["key"].partition(":")[0]
        in_library = change["key"] in library or (
            bool(change.get("imdb_id")) and f"{prefix}:{change['imdb_id']}" in library)
        log_score.info("Score changed: %s (%s) %s -> %s%s", change.get("title") or "?", change["key"],
                       change["old"], change["new"], " [in your library]" if in_library else "")
        if in_library:
            relevant.append({"title": change.get("title") or change["key"],
                             "old": change["old"], "new": change["new"]})
    return relevant
