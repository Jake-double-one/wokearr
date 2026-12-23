#!/usr/bin/env python3
"""
Wokearr - small local web UI (Radarr/Sonarr style) for traffic-light badges
on Plex posters, score source: isitwokeornot.com

Configuration is done entirely via environment variables (see .env.example),
so the image can be published to GitHub/Docker Hub without any code changes.

This module is the web side: the Flask app, its pages and API, and the
background jobs the buttons start. The rest lives next to it:

    config     settings from the environment, paths in /data, UI texts
    pipeline   the three stages and the autopilot
    scores     the score database, matching a Plex title to its review
    plexlib    libraries, titles and poster candidates in Plex
    posters    rendering, uploading, thumbnails, render/push state
    runlog     the run protocol and error records
    storage    writing files in one step
"""

import datetime
import hashlib
import logging
import os
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
import requests
from croniter import croniter
from flask import Flask, Response, abort, g, jsonify, request, render_template, url_for
from badge import BAND_KEYS, BAND_MAX
from logsetup import get_logger
from auth import Auth
import build_score_cache as bsc
import config
import runlog
import scores
import plexlib
import posters
import pipeline
from config import t, t_log

log_config = get_logger("config")
log_run = get_logger("run")
log_score = get_logger("score-sync")
log_plex = get_logger("plex-sync")
log_push = get_logger("push")
log_cleanup = get_logger("cleanup")


app = Flask(__name__)
app.jinja_env.globals["t"] = t
# The largest request body Wokearr ever expects is a list of rating keys
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024


@app.before_request
def _csp_nonce():
    g.csp_nonce = secrets.token_urlsafe(16)


app.jinja_env.globals["csp_nonce"] = lambda: getattr(g, "csp_nonce", "")

# Static files carry a content hash in their URL. Without it, a browser kept
# the previous app.js and style.css for hours after an update (heuristic
# caching) and ran them against the new page - tiles showing a raw
# translation key, a menu with no styling. Computed once per file.
_STATIC_VERSIONS: dict[str, str] = {}


def static_url(filename: str) -> str:
    version = _STATIC_VERSIONS.get(filename)
    if version is None:
        try:
            version = hashlib.sha256((Path(app.static_folder) / filename).read_bytes()).hexdigest()[:10]
        except OSError:
            version = config.APP_VERSION
        _STATIC_VERSIONS[filename] = version
    return url_for("static", filename=filename, v=version)


app.jinja_env.globals["static_url"] = static_url


@app.after_request
def _security_headers(resp):
    """Defense in depth against XSS and content sniffing. The only inline
    script (the translations and settings in index.html) carries a per-request
    nonce; styles stay allowed inline for the band colours and small style
    attributes. Framing stays allowed, since dashboards like Organizr or
    Homarr embed *arr apps in an iframe."""
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Content-Security-Policy", "; ".join((
        "default-src 'self'",
        f"script-src 'self' 'nonce-{getattr(g, 'csp_nonce', '')}'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: https://isitwokeornot.com",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    )))
    return resp

app.jinja_env.globals["language"] = config.LANGUAGE
# Optional login (AUTH_METHOD none/basic/forms) - see auth.py
auth = Auth(app, config.DATA_DIR, t)
JOBS = {}  # job_id -> {"state": "running"/"done"/"error", "progress": [n, total], "log": [...]}
JOBS_KEEP_FINISHED = 50


_jobs_waiting = 0
_jobs_waiting_lock = threading.Lock()
JOBS_MAX_WAITING = 3  # queued behind the running one; more get "busy"


# UTM parameters on links to review pages on isitwokeornot.com, so the
# operator can see how much traffic Wokearr sends them (at their own
# request).
REVIEW_LINK_UTM = {"utm_source": "wokearr", "utm_medium": "referral", "utm_campaign": "poster_badge"}


def _with_utm(url: str | None) -> str | None:
    """Review link for the grid. Only ever an https link to isitwokeornot.com -
    the URL comes from their sitemap, and anything else (a javascript: URL,
    another host) must not end up as a clickable link in the UI."""
    if not url or not bsc.is_review_url(url):
        return None
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.update(REVIEW_LINK_UTM)
    return urlunsplit(parts._replace(query=urlencode(query)))


def _log_startup() -> None:
    """A short summary of the effective configuration - the first thing to
    look at when something behaves unexpectedly. Never logs secrets."""
    tz_name = os.environ.get("TZ", "").strip()
    offset = datetime.datetime.now().astimezone().strftime("%z")
    offset = f"UTC{offset[:3]}:{offset[3:]}"
    log_config.info("Wokearr %s%s - language %s, log level %s, time zone %s (%s)",
                    config.APP_VERSION, f" (build {config.BUILD_DATE})" if config.BUILD_DATE else "", config.LANGUAGE,
                    logging.getLevelName(get_logger("config").getEffectiveLevel()), tz_name or "UTC", offset)
    if tz_name in ("", "UTC", "Etc/UTC"):
        # Compose passes Etc/UTC when TZ isn't set, so treat that as "unset"
        log_config.info("Log times and AUTO_SYNC_CRON use UTC. Set TZ (e.g. Europe/Berlin) to use your local time.")
    elif not _tz_is_known(tz_name):
        log_config.warning("TZ=%r is not a known time zone - falling back to UTC. Use a name like Europe/Berlin.",
                           tz_name)
    if config.demo_mode():
        log_config.info("Demo mode: PLEX_URL/PLEX_TOKEN not set.")
    else:
        log_config.info("Plex: %s, libraries: %s", urlsplit(config.PLEX_URL).netloc or config.PLEX_URL, ", ".join(config.LIBRARY_SECTIONS))
    if config.AUTO_SYNC_CRON:
        first_run = croniter(config.AUTO_SYNC_CRON, datetime.datetime.now()).get_next(datetime.datetime)
        log_config.info("Autopilot: %r, next run %s", config.AUTO_SYNC_CRON, first_run.strftime("%Y-%m-%d %H:%M"))
    else:
        log_config.info("Autopilot: disabled (AUTO_SYNC_CRON not set)")
    if config.NOTIFY_TARGET:
        log_config.info("Notifications: %s, on: %s", config.NOTIFY_TARGET.display, ", ".join(sorted(config.NOTIFY_ON)))
    else:
        log_config.info("Notifications: disabled (NOTIFY_URL not set)")
    auth.log_startup()


def _tz_is_known(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:
        return False


runlog._scrub_run_history()
_log_startup()
if config.AUTO_SYNC_CRON:
    threading.Thread(target=pipeline._auto_sync_loop, daemon=True).start()


@app.route("/")
def index():
    return render_template(
        "index.html",
        demo=config.demo_mode(),
        badge_label_style=config.BADGE_LABEL_STYLE,
        language=config.LANGUAGE,
        i18n=config.TRANSLATIONS,
        bands=BAND_KEYS,
        band_styles=posters.band_styles(),
        band_max=dict(zip(BAND_KEYS, BAND_MAX)),
        # Only forms has a session to end - basic can't log out, the browser keeps the login
        show_logout=auth.active and auth.method == "forms",
        auth_method=auth.method if auth.active else "none",
        run_as_notice=t(f"notice.run_as.{config.RUN_AS_NOTICE}", data_dir=str(config.DATA_DIR),
                        user=f"{os.environ.get('PUID', '1000')}:{os.environ.get('PGID', '1000')}")
        if config.RUN_AS_NOTICE else "",
    )


@app.route("/favicon.ico")
def favicon():
    """Many clients (bookmarks, dashboards, link previews) ask for the icon at
    the root instead of reading the <link> tags."""
    return app.send_static_file("favicon.ico")


@app.route("/healthz")
def healthz():
    """Always reachable without login (Docker's health check), so it says no
    more than it must: a misconfigured login is reported as unhealthy, so it
    shows up in Portainer instead of only as a locked page. Version and
    settings are in /api/status, behind the login."""
    if auth.error:
        return jsonify({"status": "error", "auth": "misconfigured"}), 503
    return jsonify({"status": "ok"})


@app.route("/api/status")
def api_status():
    """Version/build info, the next autopilot run and the run protocol for
    the footer. Newest run first, so the frontend doesn't have to reverse
    the list."""
    return jsonify({
        "version": config.APP_VERSION,
        "build_date": config.BUILD_DATE or None,
        "version_url": config.VERSION_URL,
        "color_scheme": config.BADGE_COLOR_SCHEME,
        "next_run": pipeline._next_auto_run.isoformat() if config.AUTO_SYNC_CRON and pipeline._next_auto_run else None,
        "runs": list(reversed(runlog.load_runs())),
    })


def _poster_response(data: bytes, version: str | None, max_age: int | None = None) -> Response:
    """A poster for the browser to keep. Requested under its current version
    (?v=, see _poster_version) it never has to be asked for again: when the
    poster changes, so does the URL. Otherwise the browser keeps it but asks
    each time whether it is still current - answered with an empty 304
    unless it changed. "private": behind a login, not for shared caches."""
    resp = Response(data, mimetype="image/jpeg")
    resp.set_etag(version or hashlib.sha256(data).hexdigest()[:32])
    if version and request.args.get("v") == version:
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    elif max_age:
        resp.headers["Cache-Control"] = f"private, max-age={max_age}"
    else:
        resp.headers["Cache-Control"] = "private, no-cache"
    return resp.make_conditional(request)


@app.route("/api/library")
def api_library():
    if config.demo_mode():
        return jsonify({"demo": True, "items": config.DEMO_ITEMS})

    with pipeline._library_cache_lock:
        if pipeline._library_cache["items"] is not None and time.time() - pipeline._library_cache["at"] < pipeline.LIBRARY_CACHE_SECONDS:
            return jsonify({"demo": False, "items": pipeline._library_cache["items"]})

    cache = scores.load_cache()
    by_imdb = scores._imdb_index(cache)
    plex = plexlib.get_plex()
    items = []
    for rk, (it, prefix) in plexlib._current_library_items(plex).items():
        _, entry = scores.find_score(cache, by_imdb, prefix, it)
        if not entry:
            continue
        items.append({
            "ratingKey": it.ratingKey,
            "title": it.title,
            # Plex's own sort title ("Matrix, The") - sorts the way Plex does
            "sortTitle": getattr(it, "titleSort", None) or it.title,
            "year": it.year,
            "released": plexlib._release_date(it),
            "score": entry["score"],
            "type": "movie" if prefix == "movie" else "show",
            "sourceUrl": _with_utm(entry.get("url")),
            "posterVersion": posters._poster_version(it.ratingKey),
        })
    with pipeline._library_cache_lock:
        pipeline._library_cache.update(at=time.time(), items=items)
    return jsonify({"demo": False, "items": items})


@app.route("/api/poster/<rating_key>")
def api_poster(rating_key):
    """
    Poster for the grid view. Comes from the local original cache
    (ORIGINALS_DIR) - so Wokearr always shows its own, clean original (the
    score is a pure CSS overlay on top, see app.js), regardless of what's
    actually selected as the poster in Plex right now. Only falls back to
    Plex's current poster if no original is cached yet for this title (e.g.
    before the first "Sync Now").

    Sent as a small version (see _poster_thumbnail) the browser may keep:
    the grid asks for it under the original's current version, so the file
    can change at any time via sync/autopilot and the grid still never
    shows an old one (see _poster_response).
    """
    demo = next((d for d in config.DEMO_ITEMS if d["ratingKey"] == rating_key), None)
    if demo:
        img = bsc.read_capped(requests.get(demo["poster"], timeout=15, stream=True), config.MAX_IMAGE_BYTES)
        return _poster_response(img, None, max_age=86400)

    cached = config.ORIGINALS_DIR / f"{rating_key}.jpg"
    version = posters._poster_version(rating_key)
    if version:
        try:
            return _poster_response(posters._poster_thumbnail(rating_key, cached), version)
        except OSError:
            pass  # removed in this very moment (orphan cleanup) - as if it had never been cached

    if not rating_key.isdigit():
        abort(404)
    plex = plexlib.get_plex()
    item = plex.fetchItem(int(rating_key))
    img = plexlib._plex_get(plex, item.thumb, timeout=15)
    try:
        img = posters._shrink_poster(img)
    except Exception:
        pass  # not an image Pillow reads - the browser gets what Plex sent
    return _poster_response(img, None)


# Which logger a failed manual job is reported under, by stage
_STAGE_LOGGERS = {"score_sync": log_score, "sync": log_plex, "push": log_push, "cleanup": log_cleanup,
                  "refresh": log_push}


def _start_job(trigger: str, stage: str, work, total: int = 0, initial_log=None) -> str | None:
    """Runs work(job, job_log) -> stats in a background thread, the same way
    for every button: records the run in the protocol, and turns an
    exception into an error record - logged with its traceback in the
    container, summarized in the user's language in the browser.

    Jobs run one after another (_job_lock); a job started while another
    runs waits its turn, which the UI shows as a progress bar at 0. Returns
    None when too many are already waiting - the caller answers "busy"."""
    global _jobs_waiting
    with _jobs_waiting_lock:
        if _jobs_waiting >= JOBS_MAX_WAITING:
            return None
        _jobs_waiting += 1
    job_id = str(uuid.uuid4())
    job = {"state": "running", "progress": [0, total], "log": list(initial_log or [])}
    # Finished jobs are only polled for a few seconds - keep the latest ones
    # instead of every job since the container started
    finished = [k for k, v in JOBS.items() if v.get("state") != "running"]
    for old_id in finished[:max(0, len(finished) - JOBS_KEEP_FINISHED)]:
        JOBS.pop(old_id, None)
    JOBS[job_id] = job

    def job_log(msg):
        job["log"].append(msg)

    def run():
        global _jobs_waiting
        with pipeline._job_lock:
            with _jobs_waiting_lock:
                _jobs_waiting -= 1
            started = runlog._run_started(trigger)
            stats, errors = {}, []
            state = "error"
            try:
                stats = work(job, job_log) or {}
                # A multi-stage job reports its failed stages here (see api_run)
                errors.extend(stats.pop("stage_errors", []))
                if errors:
                    job["error"] = runlog._error_summary(errors[0])
                else:
                    state = "done"
            except Exception as e:
                record = runlog._error_record(stage, e)
                errors.append(record)
                _STAGE_LOGGERS.get(stage, log_run).exception("%s", runlog._error_summary(record, t_log))
                job["error"] = runlog._error_summary(record)
                job_log(job["error"])
            finally:
                push_error = stats.pop("push_error", None)
                if push_error:
                    errors.append(push_error)
                runlog._record_run(trigger, started, stats, errors)
                pipeline._invalidate_library_cache()
                # Last: the browser reloads the protocol the moment it sees this
                job["state"] = state

    threading.Thread(target=run, daemon=True).start()
    return job_id


def _job_response(job_id: str | None):
    if job_id is None:
        return jsonify({"error": t("api.busy")}), 429
    return jsonify({"job_id": job_id})


@app.route("/api/run", methods=["POST"])
def api_run():
    """The "Update all" button: the autopilot's run, started by hand - the
    three stages in sequence, only new or changed titles pushed. Doesn't
    notify: whoever clicked is looking at the UI."""
    if config.demo_mode():
        return jsonify({"error": t("api.run.demo_error")}), 400

    def work(job, job_log):
        stats, errors = pipeline._run_all_stages(log=job_log,
                                        progress=lambda done, total: job.update(progress=[done, total]))
        job["missing_originals"] = stats.get("missing_originals", [])
        stats["stage_errors"] = errors
        return stats

    return _job_response(_start_job("manual", "manual", work, total=3))


@app.route("/api/rebuild-cache", methods=["POST"])
def api_rebuild_cache():
    payload = request.get_json(silent=True) or {}
    full = bool(payload.get("full"))

    # Reserved here rather than in score_sync, so a click during the cooldown
    # gets its answer right away instead of starting a job that does nothing
    wait = pipeline._reserve_rebuild_slot()
    if wait:
        return jsonify({"error": t("rebuild_cache.cooldown_error", seconds=int(wait) + 1)}), 429

    def work(job, job_log):
        return pipeline.score_sync(
            log=job_log,
            full=full,
            progress=lambda done, total: job.update(progress=[done, total]),
            slot_reserved=True,
        )

    job_id = _start_job("score_sync_full" if full else "score_sync", "score_sync", work,
                        initial_log=[t("rebuild_cache.loading")])
    if job_id is None:
        pipeline._release_rebuild_slot(sitemap_failed=False)
    return _job_response(job_id)


@app.route("/api/sync-library", methods=["POST"])
def api_sync_library():
    """Stage 2, manual: Plex comparison - fetch original posters, render
    branded versions, clean up removed titles. No push to Plex (see
    /api/apply for that)."""
    if config.demo_mode():
        return jsonify({"error": t("api.sync_library.demo_error")}), 400

    def work(job, job_log):
        stats = pipeline.sync_library(log=job_log)
        job["missing_originals"] = stats.get("missing_originals", [])
        return stats

    return _job_response(_start_job("sync", "sync", work))


@app.route("/api/apply", methods=["POST"])
def api_apply():
    """Stage 3, manual ("Push to Plex"): uploads the branded posters of the
    given titles to Plex - forced (force=True), regardless of whether the
    score has changed since the last push. Renders on demand automatically
    if needed (see push_to_plex)."""
    if config.demo_mode():
        return jsonify({"error": t("api.apply.demo_error")}), 400

    payload = request.get_json(force=True)
    rating_keys = [str(rk) for rk in payload.get("ratingKeys", [])]

    def work(job, job_log):
        return pipeline.push_pending_to_plex(
            log=job_log,
            progress=lambda done, total: job.update(progress=[done, total]),
            force=True,
            rating_keys=rating_keys,
        )

    return _job_response(_start_job("push", "push", work, total=len(rating_keys)))


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    """The button on a tile: score fetched again, badge rendered and pushed -
    for the given titles only (see refresh_titles)."""
    if config.demo_mode():
        return jsonify({"error": t("api.apply.demo_error")}), 400

    payload = request.get_json(force=True)
    rating_keys = [str(rk) for rk in (payload.get("ratingKeys", []) if isinstance(payload, dict) else [])]

    def work(job, job_log):
        return pipeline.refresh_titles(
            log=job_log,
            progress=lambda done, total: job.update(progress=[done, total]),
            rating_keys=rating_keys,
        )

    return _job_response(_start_job("refresh", "refresh", work, total=len(rating_keys)))


@app.route("/api/cleanup-posters", methods=["POST"])
def api_cleanup_posters():
    """Goes through the whole library once and removes old, self-uploaded
    poster versions from Plex (see cleanup_old_uploaded_posters). Always
    available regardless of CLEANUP_OLD_POSTERS, since it's explicitly triggered."""
    if config.demo_mode():
        return jsonify({"error": t("api.cleanup.demo_error")}), 400

    def work(job, job_log):
        plex = plexlib.get_plex()
        items = []
        for it, _prefix in plexlib._current_library_items(plex).values():
            items.append(it)
            if getattr(it, "type", None) == "show":
                items.extend(plexlib._seasons_for_show(it))
        job["progress"] = [0, len(items)]
        log_cleanup.info("Checking %d items for old poster uploads.", len(items))

        progress_lock = threading.Lock()
        done = 0
        removed_total = 0

        def process(item):
            nonlocal done, removed_total
            try:
                removed = plexlib.cleanup_old_uploaded_posters(plex, item)
            except Exception as e:
                removed = 0
                title = plexlib._display_title(item) if hasattr(item, "title") else "?"
                runlog._emit(job_log, log_cleanup, "cleanup.item_error", level=logging.WARNING, title=title, error=runlog._describe(e))
            with progress_lock:
                done += 1
                removed_total += removed
                job["progress"] = [done, len(items)]

        with ThreadPoolExecutor(max_workers=config.POSTER_WORKERS) as pool:
            futures = [pool.submit(process, item) for item in items]
            for f in as_completed(futures):
                pass

        runlog._emit(job_log, log_cleanup, "cleanup.done", count=removed_total)
        return {"plex_posters_removed": removed_total}

    return _job_response(_start_job("cleanup", "cleanup", work))


@app.route("/api/job/<job_id>")
def api_job(job_id):
    return jsonify(JOBS.get(job_id, {"state": "unknown"}))


if __name__ == "__main__":
    # Only for local development outside of Docker - gunicorn runs in the container (see Dockerfile)
    log_config.info("Demo mode: %s", config.demo_mode())
    # Local only, and Werkzeug's debugger (which runs code from the browser)
    # only when asked for explicitly - never on the network by default
    app.run(host=os.environ.get("WOKEARR_DEV_HOST", "127.0.0.1"), port=5005,
            debug=os.environ.get("FLASK_DEBUG") == "1")
