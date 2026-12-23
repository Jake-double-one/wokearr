"""
The three stages - score update, Plex comparison with rendering, push - and
the autopilot that runs them on a schedule and reports the outcome.
"""

import datetime
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from croniter import croniter
from logsetup import get_logger
import build_score_cache as bsc
import notify
import config
import runlog
import scores
import plexlib
import posters
from config import t, t_log

log_score = get_logger("score-sync")
log_plex = get_logger("plex-sync")
log_push = get_logger("push")
log_autopilot = get_logger("autopilot")
log_notify = get_logger("notify")


_rebuild_lock = threading.Lock()
_last_rebuild_started = 0.0  # epoch seconds - protects isitwokeornot.com from too-frequent fetches
_previous_rebuild_started = 0.0  # restored by _release_rebuild_slot when a sitemap fetch fails


# One job at a time - manual buttons and the autopilot alike. Two runs at
# once would render and upload the same titles twice and race on the state
# files; a flood of clicks would turn into a flood of Plex uploads.
_job_lock = threading.Lock()


def score_sync(log=None, full: bool = False, progress=None, slot_reserved: bool = False) -> dict:
    """Stage 1: score sync against isitwokeornot.com - incremental, or with
    full=True every title again. Triggered via the "Update Score Database"/
    "Full Rebuild" buttons or as part of the autopilot. Returns stats for the
    run protocol (see _record_run).

    If the sitemap fetch itself fails, the cooldown slot is handed back (see
    _release_rebuild_slot): no review page was requested, so there's nothing
    to protect isitwokeornot.com from, and the next attempt shouldn't have to
    wait out the cooldown."""
    if not slot_reserved:
        wait = _reserve_rebuild_slot()
        if wait:
            runlog._emit(log, log_score, "score_sync.cooldown", seconds=int(wait))
            return {"skipped_cooldown": True}
    cache = scores.load_cache()
    changes = []

    def on_progress(done, total):
        if progress:
            progress(done, total)
        if done and done % 200 == 0:
            scores._save_cache(cache)

    log_score.info("%s score sync, %d titles in the local database.", "Full" if full else "Incremental", len(cache))
    try:
        cache, processed = bsc.build_cache(cache, on_progress=on_progress, skip_existing=not full, changes=changes)
    except bsc.SitemapError:
        _release_rebuild_slot()
        raise
    scores._save_cache(cache)
    runlog._emit(log, log_score, "score_sync.done", processed=processed, total=len(cache))
    return {"scores_updated": processed, "scores_total": len(cache), "score_changes": scores._report_score_changes(changes)}


def sync_library(log=None) -> dict:
    """
    Stage 2 - Plex comparison, without uploading anything to Plex:
      - fetch missing original posters for titles with a known score (ORIGINALS_DIR)
      - render the branded version from them, unless already done with the
        current score (BRANDED_DIR, see render_branded_image)
      - delete local original/branded files for titles no longer in the
        (already fetched here anyway) Plex library ("orphans")

    Returns stats for the run protocol, including "missing_originals": the
    titles for which no TMDb original was found. That list is evaluated
    independent of language, so the frontend popup isn't reliant on
    translated log text.
    """
    if config.demo_mode():
        runlog._emit(log, log_plex, "sync.demo_mode")
        return {"missing_originals": []}

    cache = scores.load_cache()
    plex = plexlib.get_plex()
    skipped_sections = []
    library = plexlib._current_library_items(plex, skipped_sections)
    valid_keys = set(library.keys())

    # Shows only carry one score for the whole series, but each season has
    # its own distinct poster in Plex - badge every season with its show's
    # score too, so browsing into a show doesn't hit unbadged season tiles.
    # Seasons have no TMDb ID of their own, so they piggyback on their
    # show's match instead of being looked up independently.
    titled_entries = []
    matched_titles = 0  # movies/shows only - seasons inherit and would inflate this
    library_index = set()  # every title in Plex as its possible cache keys, scored or not
    by_imdb = scores._imdb_index(cache)
    for rk, (item, prefix) in library.items():
        title_keys = scores._plex_title_keys(prefix, item)
        if not title_keys:
            log_plex.debug("%s: neither a TMDb nor an IMDb ID in Plex, can't be matched.", item.title)
            continue
        library_index.update(title_keys)
        _, entry = scores.find_score(cache, by_imdb, prefix, item)
        if not entry:
            continue
        titled_entries.append((rk, item, entry))
        matched_titles += 1
        if prefix == "tv":
            for season in plexlib._seasons_for_show(item):
                season_rk = str(season.ratingKey)
                valid_keys.add(season_rk)
                titled_entries.append((season_rk, season, entry))
    if library:
        scores._save_library_index(library_index)
    log_plex.info("Plex library: %d titles, %d with a score (%d posters incl. seasons).",
                  len(library), matched_titles, len(titled_entries))

    # Fetch original posters where none is cached yet
    to_warm = [(item, entry) for rk, item, entry in titled_entries if not (config.ORIGINALS_DIR / f"{rk}.jpg").exists()]
    warnings, unusable = [], []
    fetched = 0
    if to_warm:
        with ThreadPoolExecutor(max_workers=config.POSTER_WORKERS) as pool:
            futures = {pool.submit(plexlib.fetch_original_poster_bytes, plex, item): item for item, _ in to_warm}
            for f in as_completed(futures):
                item = futures[f]
                try:
                    data, found = f.result()
                    if data is None:
                        unusable.append(plexlib._display_title(item))
                        continue
                    fetched += 1
                    if not found:
                        warnings.append(plexlib._display_title(item))
                    else:
                        log_plex.debug("Fetched original poster: %s", plexlib._display_title(item))
                except Exception as e:
                    runlog._emit(log, log_plex, "sync.poster_fetch_error", level=logging.WARNING,
                          title=plexlib._display_title(item), error=runlog._describe(e))
        if fetched:
            runlog._emit(log, log_plex, "sync.posters_fetched", count=fetched)
    if warnings:
        runlog._emit(log, log_plex, "sync.missing_originals_warning", level=logging.WARNING, titles=", ".join(warnings))
    if unusable:
        runlog._emit(log, log_plex, "sync.no_clean_poster", level=logging.WARNING, titles=", ".join(unusable))

    # Render the branded version for new/changed titles
    rendered_state = posters._load_state_file(config.RENDERED_STATE_FILE)
    to_render = [
        (item, entry) for rk, item, entry in titled_entries
        if (config.ORIGINALS_DIR / f"{rk}.jpg").exists()
        and (
            rendered_state.get(rk) != posters._state_value(entry["score"])
            or not (config.BRANDED_DIR / f"{rk}.jpg").exists()
        )
    ]
    rendered = 0
    for item, entry in to_render:
        try:
            posters.render_branded_image(item, entry)
            rendered += 1
            log_plex.debug("Rendered: %s (%s%%)", plexlib._display_title(item), entry["score"])
        except Exception as e:
            runlog._emit(log, log_plex, "sync.render_error", level=logging.WARNING, title=plexlib._display_title(item), error=runlog._describe(e))
    if rendered:
        runlog._emit(log, log_plex, "sync.rendered_count", count=rendered)

    # Remove orphans (titles no longer in Plex) - in both local folders. Not
    # when Plex returned no titles at all: that's far more likely a problem
    # (every library name wrong, an empty response) than a library that was
    # really emptied, and would otherwise wipe every cached poster. Nor when
    # a library was skipped: its titles would all look like orphans.
    removed = 0
    if library and skipped_sections:
        log_plex.warning("Skipping the orphan cleanup: library %s could not be read this run.",
                         ", ".join(repr(name) for name in skipped_sections))
    elif library:
        for folder in (config.ORIGINALS_DIR, config.BRANDED_DIR):
            for f in folder.glob("*.jpg"):
                if f.stem not in valid_keys:
                    try:
                        f.unlink()
                        removed += 1
                        log_plex.debug("Removed orphan: %s/%s", folder.name, f.name)
                    except OSError as e:
                        log_plex.warning("Could not remove orphan %s/%s: %s", folder.name, f.name, e)
        # Thumbnails go with their original - not counted, they aren't posters of their own
        for f in config.THUMBS_DIR.glob("*.jpg"):
            if not (config.ORIGINALS_DIR / f.name).exists():
                try:
                    f.unlink()
                except OSError as e:
                    log_plex.debug("Could not remove thumbnail %s: %s", f.name, e)
        if removed:
            runlog._emit(log, log_plex, "sync.orphans_removed", count=removed)
    else:
        log_plex.warning("Plex returned no titles - skipping the orphan cleanup as a precaution.")

    if not to_warm and not to_render and not removed:
        runlog._emit(log, log_plex, "sync.nothing_new")

    return {
        "matched": matched_titles,
        "originals_fetched": fetched,
        "rendered": rendered,
        "orphans_removed": removed,
        "missing_originals": warnings,
    }


def push_pending_to_plex(log=None, progress=None, force: bool = False, rating_keys=None) -> dict:
    """
    Stage 3 - uploads posters to Plex. Without rating_keys: the whole
    library, but by default (force=False) only titles that are new or whose
    score has changed since the last push (PUSHED_STATE_FILE) - so the
    autopilot does nothing when the state is unchanged. With rating_keys:
    only these titles; force=True (e.g. clicking "Push to Plex") uploads
    them again regardless, independent of the last pushed score - e.g. to
    force everything to re-upload after changing a badge setting.
    progress(done, total) is an optional callback for a progress indicator in the UI.

    Besides the counts, returns "new_titles" (movies/shows that got their
    very first badge in Plex, for the protocol and notifications) and, if any
    upload failed, "push_error": the first failure as an error record, so
    the protocol can say why instead of just how many.
    """
    if config.demo_mode():
        runlog._emit(log, log_push, "push.demo_mode")
        return {"pushed": 0, "push_failed": 0}

    cache = scores.load_cache()
    plex = plexlib.get_plex()
    library = plexlib._current_library_items(plex)

    if rating_keys is not None:
        selection = {rk: library[rk] for rk in rating_keys if rk in library}
    else:
        selection = library

    pushed_state = posters._load_state_file(config.PUSHED_STATE_FILE)
    to_push = []
    by_imdb = scores._imdb_index(cache)
    for rk, (item, prefix) in selection.items():
        _, entry = scores.find_score(cache, by_imdb, prefix, item)
        if not entry:
            continue
        if force or pushed_state.get(rk) != posters._state_value(entry["score"]):
            to_push.append((item, entry))
        # Push the show's seasons along with it - same score, own poster
        # (see _seasons_for_show). Applies whether pushing the whole library
        # or just this one show via rating_keys.
        if prefix == "tv":
            for season in plexlib._seasons_for_show(item):
                season_rk = str(season.ratingKey)
                if force or pushed_state.get(season_rk) != posters._state_value(entry["score"]):
                    to_push.append((season, entry))

    if not to_push:
        runlog._emit(log, log_push, "push.nothing_to_push")
        if progress:
            progress(0, 0)
        return {"pushed": 0, "push_failed": 0}

    log_push.info("Uploading %d poster(s) to Plex%s.", len(to_push), " (forced)" if force else "")
    progress_lock = threading.Lock()
    done = 0
    pushed = 0
    failed = 0
    first_error = None
    new_titles = []

    def process(item, entry):
        nonlocal done, pushed, failed, first_error
        rk = str(item.ratingKey)
        try:
            posters.push_to_plex(plex, item, entry, force)
        except plexlib.NoOriginalPoster:
            # Not a failure of the run: there is nothing clean to badge until
            # someone picks another poster for the title in Plex
            runlog._emit(log, log_push, "push.no_original", level=logging.WARNING, title=plexlib._display_title(item))
        except Exception as e:
            runlog._emit(log, log_push, "push.error", level=logging.WARNING, title=plexlib._display_title(item), error=runlog._describe(e))
            log_push.debug("Traceback for %s:", plexlib._display_title(item), exc_info=True)
            with progress_lock:
                failed += 1
                if first_error is None:
                    first_error = runlog._error_record("push", e)
        else:
            runlog._emit(log, log_push, "push.ok", title=plexlib._display_title(item))
            with progress_lock:
                pushed += 1
                # Movies/shows only (seasons aren't in library), and only if
                # this title had never been uploaded before
                if rk in library and rk not in pushed_state:
                    new_titles.append(plexlib._display_title(item))
        finally:
            if progress:
                with progress_lock:
                    done += 1
                    progress(done, len(to_push))

    with ThreadPoolExecutor(max_workers=config.POSTER_WORKERS) as pool:
        futures = [pool.submit(process, item, entry) for item, entry in to_push]
        for f in as_completed(futures):
            pass

    return {
        "pushed": pushed,
        "push_failed": failed,
        "new_titles": sorted(new_titles, key=str.lower),
        "push_error": first_error,
    }


def refresh_titles(log=None, progress=None, rating_keys=()) -> dict:
    """All three stages for a handful of titles - the button on a tile. The
    title's review page is fetched again (just that page, never the sitemap),
    the original poster is cached if it isn't yet, and the badge is rendered
    with the current score and pushed to Plex, forced, seasons included.
    Returns stats for the run protocol."""
    if config.demo_mode():
        runlog._emit(log, log_push, "push.demo_mode")
        return {"pushed": 0, "push_failed": 0}

    cache = scores.load_cache()
    plex = plexlib.get_plex()
    library = plexlib._current_library_items(plex)
    selection = {rk: library[rk] for rk in rating_keys if rk in library}
    changes = []
    refreshed = 0
    for rk, (item, prefix) in selection.items():
        key, entry = scores.find_score(cache, scores._imdb_index(cache), prefix, item)
        url = (entry or {}).get("url") or ""
        if not entry or not bsc.is_review_url(url):
            runlog._emit(log, log_score, "refresh.no_review", level=logging.WARNING, title=plexlib._display_title(item))
            continue
        result, status = bsc.extract_one(url, entry.get("lastmod"))
        if result is not None and result["key"] != key:
            # Filed under its other ID now (the page's TMDb link appeared or
            # went) - still this title if the IMDb ID is the same and nobody
            # else holds that key
            same_title = bool(result.get("imdb_id")) and result["imdb_id"] == entry.get("imdb_id")
            taken = cache.get(result["key"], {}).get("url") not in (None, url)
            if not same_title or taken:
                result, status = None, "id_changed"
        if result is None:
            runlog._emit(log, log_score, "refresh.fetch_failed", level=logging.WARNING, title=plexlib._display_title(item),
                  status=status)
            continue
        if result["score"] != entry.get("score"):
            changes.append({"key": result["key"], "title": result.get("title") or entry.get("title"),
                            "imdb_id": result.get("imdb_id"),
                            "old": entry.get("score"), "new": result["score"]})
        if result["key"] != key:
            cache.pop(key, None)
            key = result["key"]
        cache[key] = {k: v for k, v in result.items() if k != "key"}
        refreshed += 1
        log_score.info("Refreshed: %s (%s) %s%%", result.get("title") or "?", key, result["score"])
    if refreshed:
        scores._save_cache(cache)

    # The push renders from the cached original - make sure there is one,
    # for a show's seasons too (a title never synced has none yet)
    missing, unusable = [], []
    for rk, (item, prefix) in selection.items():
        for target in [item] + (plexlib._seasons_for_show(item) if prefix == "tv" else []):
            if (config.ORIGINALS_DIR / f"{target.ratingKey}.jpg").exists():
                continue
            try:
                data, found = plexlib.fetch_original_poster_bytes(plex, target)
                if data is None:
                    unusable.append(plexlib._display_title(target))
                elif not found:
                    missing.append(plexlib._display_title(target))
            except Exception as e:
                runlog._emit(log, log_plex, "sync.poster_fetch_error", level=logging.WARNING,
                      title=plexlib._display_title(target), error=runlog._describe(e))
    if missing:
        runlog._emit(log, log_plex, "sync.missing_originals_warning", level=logging.WARNING, titles=", ".join(missing))
    if unusable:
        runlog._emit(log, log_plex, "sync.no_clean_poster", level=logging.WARNING, titles=", ".join(unusable))

    stats = push_pending_to_plex(log=log, progress=progress, force=True, rating_keys=list(selection))
    stats["scores_updated"] = refreshed
    stats["score_changes"] = scores._report_score_changes(changes)
    return stats


def _run_all_stages(log=None, progress=None) -> tuple[dict, list]:
    """All three stages in sequence: score sync, Plex comparison incl.
    rendering, push - only new or changed titles. The autopilot and the
    "Update all" button share this. Returns (stats, errors) for the run
    protocol, one error record per failed stage.

    The stages fail independently: if isitwokeornot.com is unreachable, the
    run carries on with the scores already in the local database, so new
    Plex titles still get their badge. Only a failed Plex comparison skips
    the push - it needs the same Plex connection that just failed."""
    def _progress(step):
        if progress:
            progress(step, 3)

    stats, errors = {}, []

    def run_stage(stage, fn) -> bool:
        try:
            stats.update(fn())
            return True
        except Exception as e:
            record = runlog._error_record(stage, e)
            errors.append(record)
            log_autopilot.exception("%s", runlog._error_summary(record, t_log))
            return False

    if not run_stage("score_sync", lambda: score_sync(log=log)):
        log_autopilot.warning("Continuing with the scores already in the local database.")
    _progress(1)
    if run_stage("sync", lambda: sync_library(log=log)):
        _progress(2)
        run_stage("push", lambda: push_pending_to_plex(log=log))
    else:
        log_autopilot.warning("Skipping the push to Plex - the Plex comparison didn't complete.")
    _progress(3)
    push_error = stats.pop("push_error", None)
    if push_error:
        errors.append(push_error)
    return stats, errors


def autonomous_sync(log=None, progress=None) -> dict:
    """Autopilot: the three stages (see _run_all_stages), recorded as one
    entry in the run protocol and reported by notification."""
    with _job_lock:
        started = runlog._run_started("autopilot")
        stats, errors = {}, []
        try:
            stats, errors = _run_all_stages(log, progress)
        finally:
            runlog._record_run("autopilot", started, stats, errors)
            _invalidate_library_cache()
            _notify_run(stats, errors)
        return stats


def _reserve_rebuild_slot() -> float:
    """
    Reserves a cache-rebuild run if the cooldown since the last run has
    elapsed. Returns 0 (and reserves) if a run may start, otherwise the
    remaining wait time in seconds.
    """
    global _last_rebuild_started, _previous_rebuild_started
    with _rebuild_lock:
        elapsed = time.time() - _last_rebuild_started
        if elapsed < config.CACHE_REBUILD_COOLDOWN_SECONDS:
            return config.CACHE_REBUILD_COOLDOWN_SECONDS - elapsed
        _previous_rebuild_started = _last_rebuild_started
        _last_rebuild_started = time.time()
        return 0.0


def _release_rebuild_slot(sitemap_failed: bool = True) -> None:
    """Undoes the last reservation - for a run that never got to request a
    single review page (see score_sync), or one that never started."""
    global _last_rebuild_started
    with _rebuild_lock:
        _last_rebuild_started = _previous_rebuild_started
    if sitemap_failed:
        log_score.info("Cooldown released - the sitemap fetch failed, so the next attempt may start right away.")


def _notify_run(stats: dict, errors: list) -> None:
    """Sends one notification for an autopilot run, if NOTIFY_URL is set and
    the run has something NOTIFY_ON asks for. Best-effort: never raises."""
    if not config.NOTIFY_TARGET:
        return
    try:
        changes = stats.get("score_changes") or []
        new_titles = stats.get("new_titles") or []
        report_errors = bool(errors) and "error" in config.NOTIFY_ON
        report_changes = bool(changes or new_titles) and "changes" in config.NOTIFY_ON
        if not (report_errors or report_changes):
            return

        blocks = []
        if report_errors:
            blocks.append("\n".join(f"{runlog._error_summary(e)}\n{e['message']}" for e in errors))
        if report_changes:
            lines = []
            if new_titles:
                lines.append(t("notify.new_titles", titles=_join_capped(new_titles)))
            if changes:
                lines.append(t("notify.score_changes", changes=_join_capped(
                    [f"{c['title']} {c['old']} → {c['new']}" for c in changes])))
            blocks.append("\n".join(lines))

        notify.send(
            config.NOTIFY_TARGET,
            title=t("notify.title_error") if report_errors else t("notify.title_changes"),
            message="\n\n".join(blocks),
            high_priority=report_errors,
        )
    except Exception:
        log_notify.exception("Could not send notification")


def _join_capped(items: list, limit: int = 10) -> str:
    shown = ", ".join(items[:limit])
    if len(items) > limit:
        shown += " " + t("notify.more", count=len(items) - limit)
    return shown


# The time the autopilot loop is currently waiting for (local, tz-aware) -
# shown in the footer. Taken from the loop itself rather than recomputed, so
# the footer can never disagree with what actually happens.
_next_auto_run = None


def _auto_sync_loop():
    global _next_auto_run
    while True:
        now = datetime.datetime.now()
        next_run = croniter(config.AUTO_SYNC_CRON, now).get_next(datetime.datetime)
        _next_auto_run = next_run.astimezone()
        log_autopilot.debug("Next run: %s", _next_auto_run.isoformat(timespec="minutes"))
        sleep_seconds = (next_run - datetime.datetime.now()).total_seconds()
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)
        try:
            autonomous_sync()
        except Exception:
            # Stage failures are handled inside autonomous_sync - this only
            # catches the unforeseen, so the loop itself never dies
            log_autopilot.exception("Unexpected error outside of the sync stages")


# /api/library walks the whole Plex library on every call, synchronously in
# the request thread. Kept for a short while, so a burst of requests can't
# tie up every worker thread; any finished job drops it (see _start_job).
LIBRARY_CACHE_SECONDS = 30
_library_cache = {"at": 0.0, "items": None}
_library_cache_lock = threading.Lock()


def _invalidate_library_cache() -> None:
    with _library_cache_lock:
        _library_cache["items"] = None
