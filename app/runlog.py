"""
What happened in a run: the run protocol shown in the footer, and failures put
into a form the UI and a notification can use.
"""

import datetime
import json
import logging
from urllib.parse import urlsplit
import requests
from logsetup import get_logger, redact
import storage
import config
from config import t, t_log

log_run = get_logger("run")
log_history = get_logger("history")


def _prune_runs(runs: list) -> list:
    """Drops entries older than RUN_HISTORY_RETENTION_DAYS, then enforces the
    hard cap. Entries without a usable timestamp are kept - better a stray
    line in the protocol than silently throwing data away."""
    if config.RUN_HISTORY_RETENTION_DAYS:
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
            days=config.RUN_HISTORY_RETENTION_DAYS
        )
        kept = []
        for run in runs:
            try:
                started = datetime.datetime.fromisoformat(run["started_at"])
            except (KeyError, TypeError, ValueError):
                kept.append(run)
                continue
            if started >= cutoff:
                kept.append(run)
        runs = kept
    return runs[-config.RUN_HISTORY_MAX_ENTRIES:]


def load_runs() -> list:
    return storage.read_json(config.RUN_HISTORY_FILE, [], kind=list)


# Stat keys in the order they're summarized in the container log's
# "Finished" line (the UI has its own copy in app.js).
_RUN_SUMMARY_STATS = (
    "matched", "scores_updated", "originals_fetched", "rendered",
    "pushed", "orphans_removed", "plex_posters_removed",
)
# Caps for the per-run detail lists, so one unusual run (e.g. the first sync
# of a big library) can't bloat the protocol file.
RUN_DETAIL_LIST_MAX = 50


def _run_started(trigger: str) -> datetime.datetime:
    log_run.info("Started: %s", t_log(f"status.trigger.{trigger}"))
    return datetime.datetime.now(datetime.timezone.utc)


def _run_summary(entry: dict) -> str:
    parts = [f"{entry[key]} {t_log(f'status.stat.{key}')}" for key in _RUN_SUMMARY_STATS if entry.get(key)]
    if entry.get("score_changes"):
        parts.append(f"{len(entry['score_changes'])} {t_log('status.stat.score_changes')}")
    if entry.get("push_failed"):
        parts.append(f"{entry['push_failed']} {t_log('status.stat.errors')}")
    return ", ".join(parts) or t_log("status.no_changes")


def _record_run(trigger: str, started: datetime.datetime, stats: dict, errors: list | None = None) -> dict:
    """Appends one run to the protocol and writes its "Finished" line to the
    container log. Best-effort: a broken protocol file must never abort the
    actual sync.

    errors holds one record per failed stage (see _error_record). "error":
    True is kept alongside for protocol entries written before errors
    existed - the frontend reads both."""
    finished = datetime.datetime.now(datetime.timezone.utc)
    entry = {
        "trigger": trigger,
        "started_at": started.isoformat(),
        "duration_seconds": round((finished - started).total_seconds(), 1),
        **{k: v for k, v in stats.items() if v is not None},
    }
    for key in ("score_changes", "new_titles", "missing_originals"):
        if isinstance(entry.get(key), list):
            entry[key] = entry[key][:RUN_DETAIL_LIST_MAX]
    if errors:
        entry["errors"] = errors
        entry["error"] = True

    label = t_log(f"status.trigger.{trigger}")
    if errors:
        log_run.warning("Finished with errors: %s in %.1fs - %s; %s", label, entry["duration_seconds"],
                        _run_summary(entry), "; ".join(_error_summary(e, t_log) for e in errors))
    else:
        log_run.info("Finished: %s in %.1fs - %s", label, entry["duration_seconds"], _run_summary(entry))

    try:
        with config._state_lock:
            runs = _prune_runs(load_runs() + [entry])
            storage.write_json(config.RUN_HISTORY_FILE, runs)
    except Exception as e:
        log_history.exception("Could not write run protocol: %s", e)
    return entry


def _describe(exc: BaseException) -> str:
    """'ReadTimeout: ...' - exception type plus message, since the message
    alone is often ambiguous (sometimes just a URL, sometimes empty)."""
    text = f"{type(exc).__name__}: {exc}"
    cause = exc.__cause__
    if cause is not None and cause is not exc:
        text += f" (caused by {type(cause).__name__}: {cause})"
    # The message often contains the failing URL, and Plex URLs carry the token
    return redact(text)


def _root_error(exc: BaseException) -> BaseException:
    """First exception in the cause chain that says what actually went wrong
    on the wire - a requests or plexapi error - else exc itself. Our own
    wrappers (e.g. build_score_cache.SitemapError) sit on top of those."""
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, requests.RequestException) or type(current).__module__.startswith("plexapi"):
            return current
        current = current.__cause__ or current.__context__
    return exc


# Who a stage talks to - the fallback when an error doesn't carry a URL.
_STAGE_DEFAULT_TARGET = {"score_sync": "isitwokeornot.com", "sync": "Plex", "push": "Plex", "cleanup": "Plex",
                         "refresh": "Plex", "manual": "Plex"}


def _error_target(err: BaseException, stage: str) -> str:
    request_obj = getattr(err, "request", None)
    url = getattr(request_obj, "url", None) if request_obj is not None else None
    host = urlsplit(url).hostname if url else None
    plex_host = urlsplit(config.PLEX_URL).hostname if config.PLEX_URL else None
    if host and host == plex_host:
        return "Plex"
    if host:
        return host
    if type(err).__module__.startswith("plexapi"):
        return "Plex"
    return _STAGE_DEFAULT_TARGET.get(stage, "?")


def _error_record(stage: str, exc: BaseException) -> dict:
    """What the protocol and a notification get about a failed stage: a
    coarse kind the UI can put into words in any language, what couldn't be
    reached, and the raw message for whoever needs the details."""
    err = _root_error(exc)
    status = None
    if isinstance(err, requests.Timeout):
        kind = "timeout"
    elif isinstance(err, requests.ConnectionError):
        kind = "connection"
    elif isinstance(err, requests.HTTPError):
        kind = "http"
        status = getattr(getattr(err, "response", None), "status_code", None)
    elif type(err).__module__.startswith("plexapi"):
        kind = "plex_auth" if type(err).__name__ == "Unauthorized" else "plex"
    else:
        kind = "other"
    return {
        "stage": stage,
        "kind": kind,
        "target": _error_target(err, stage),
        "status": status,
        "message": _describe(exc)[:500],
    }


def _error_summary(record: dict, translate=None) -> str:
    """'Score database failed: isitwokeornot.com not responding (timeout)'."""
    translate = translate or t
    reason = translate(f"error.{record.get('kind', 'other')}",
                       target=record.get("target") or "?", status=record.get("status") or "?")
    return translate("status.stage_failed", stage=translate(f"status.trigger.{record.get('stage')}"), reason=reason)


def _emit(log, logger, key: str, level: int = logging.INFO, **kwargs) -> None:
    """One message, two audiences: the job log shown in the browser gets it
    in the UI language, the container log in English (see t_log)."""
    logger.log(level, t_log(key, **kwargs))
    if log:
        log(t(key, **kwargs))


def _scrub_run_history() -> None:
    """Versions up to 0.4.1 could store a failed request's URL - Plex token
    included - in the run protocol (and send it in a notification). Rewrites
    the stored protocol once with secrets removed, and says so."""
    if not config.RUN_HISTORY_FILE.exists():
        return
    try:
        raw = config.RUN_HISTORY_FILE.read_text(encoding="utf-8")
        cleaned = redact(raw)
        if cleaned != raw:
            json.loads(cleaned)  # never write back something that no longer parses
            storage.write_atomic(config.RUN_HISTORY_FILE, cleaned)
            log_history.warning("Removed credentials (e.g. the Plex token) from the stored run protocol. "
                                "If notifications were enabled, they may have contained it as well - "
                                "consider signing out all Plex devices to renew the token.")
    except Exception as e:
        log_history.warning("Could not check the run protocol for stored credentials: %s", e)
