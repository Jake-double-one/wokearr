#!/usr/bin/env python3
"""
Builds a local cache of title ID -> woke score by fetching all title URLs from
isitwokeornot.com's sitemap and reading their JSON-LD "Review" block. A
title is filed under its TMDb ID ("movie:1084242") or, for a page that
doesn't name one, under its IMDb ID ("movie:tt26443597").

Result: score_cache.json in the same folder, format:
{
  "movie:1084242": {"title": "Zootopia 2", "score": 86, "imdb_id": "tt26443597", "slug": "zootopia-2"},
  "tv:223530":     {"title": "Star Trek: Starfleet Academy", "score": 87, ...},
  ...
}

Note: isitwokeornot.com's robots.txt allows crawling normal pages (only
/api/ and /admin are blocked). Still: don't set SLEEP_SECONDS to 0, that's
about 5,500 title requests - stay slow and fair.

Normal (non-full) runs use the sitemap's <lastmod> to only re-fetch
new/changed reviews (see build_cache) - agreed with the operator, to keep
repeated runs lean.
"""
import datetime
import json
import re
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlsplit

import requests

import os

import storage
from logsetup import get_logger, setup_logging

log = get_logger("score-sync")

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ScoreCacheBuilder/0.1)"}
DATA_DIR = Path(os.environ.get("DATA_DIR", str(Path(__file__).parent / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CACHE_FILE = DATA_DIR / "score_cache.json"
URL_STATE_FILE = DATA_DIR / "url_state.json"
FAILED_RETRY_DAYS = 7     # how long a URL that yielded no score is left alone at most
FAILED_RETRY_MIN_SECONDS = 3600  # ... and at least; the pause doubles from here, see _retry_pause
# Counts up whenever extract_one learns to read something it couldn't before.
# A URL that yielded no score under an older number is fetched once more
# right away instead of waiting out its pause - the reason it failed may be
# gone (see needs_fetch in build_cache).
PARSER_VERSION = 2
# If a run fetches at least this many pages and not one of them has a
# readable review, the site has most likely changed its pages (see
# ReviewFormatError) - that must not pass as a quiet run.
FORMAT_ALARM_MIN_PAGES = 20
SLEEP_SECONDS = 0.3       # pause between requests per worker
MAX_WORKERS = 4           # parallel requests - higher = faster, but less polite
SITEMAP_URL = "https://isitwokeornot.com/sitemaps/titles-1.xml"
# The site's sitemap index names every title sitemap. There is one so far,
# but the site grows fast, and the people sitemaps were already split
# (people-1, -2, -3): titles-2.xml must not go unnoticed when it comes.
SITEMAP_INDEX_URL = "https://isitwokeornot.com/sitemap.xml"
MAX_TITLE_SITEMAPS = 20       # far more than the site needs - a broken index must not start a crawl
SITEMAP_TIMEOUT = 30          # seconds per attempt
SITEMAP_ATTEMPTS = 2          # one retry - a single slow response shouldn't cost the whole run
SITEMAP_RETRY_PAUSE = 15      # seconds between attempts
# Responses are read in full into memory - a cap keeps one oversized (or
# hostile) answer from taking the whole container down. Review pages are
# ~100 KB, the sitemap ~1 MB.
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_SITEMAP_BYTES = 50 * 1024 * 1024
MAX_TITLE_LENGTH = 200


# Only review pages on the site itself are ever requested. The sitemap is
# external input: an entry (or a redirect) pointing at another host - a
# router, a NAS, a cloud metadata address - must not turn Wokearr into a tool
# that makes requests inside the user's network.
ALLOWED_HOST = urlsplit(SITEMAP_URL).hostname
MAX_REDIRECTS = 3


def is_review_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.hostname == ALLOWED_HOST and not parts.username and not parts.password


class ResponseTooLarge(requests.RequestException):
    """The response body exceeded the cap - treated like any other request failure."""


def read_capped(response: requests.Response, limit: int) -> bytes:
    """Body of a streamed response, or ResponseTooLarge once it passes limit."""
    chunks, size = [], 0
    for chunk in response.iter_content(chunk_size=64 * 1024):
        size += len(chunk)
        if size > limit:
            response.close()
            raise ResponseTooLarge(f"response larger than {limit} bytes", response=response)
        chunks.append(chunk)
    return b"".join(chunks)


def _text(response: requests.Response, limit: int) -> str:
    body = read_capped(response, limit)
    return body.decode(response.encoding or response.apparent_encoding or "utf-8", errors="replace")


def _get_review_page(url: str) -> requests.Response:
    """GET that follows redirects only while they stay on isitwokeornot.com.
    The body is left unread (stream=True) - see extract_one for the cap."""
    for _ in range(MAX_REDIRECTS + 1):
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=False, stream=True)
        if not r.is_redirect:
            return r
        r.close()
        target = urljoin(url, r.headers.get("Location", ""))
        if not is_review_url(target):
            log.warning("Not following redirect to another host: %s -> %s", url, target)
            return r
        url = target
    return r


class ReviewFormatError(Exception):
    """A whole batch of review pages was fetched and none could be read: the
    site's pages no longer look the way extract_one expects. Raised after
    the attempt is recorded, so the pages aren't fetched again right away."""


class SitemapError(Exception):
    """The sitemap couldn't be fetched at all - raised before any review page
    is requested. The original requests exception is the __cause__."""


def _is_retryable(exc: requests.RequestException) -> bool:
    """Timeouts, connection errors and server-side trouble (5xx, 429) may be
    gone a few seconds later; a 404 or 403 won't be."""
    if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        return True
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status is not None and (status >= 500 or status == 429)


def _title_sitemaps() -> list[str]:
    """The title sitemaps the site's index lists, in order. Just SITEMAP_URL
    if the index can't be fetched or names none - then everything is as it
    was before the index was read at all."""
    try:
        resp = requests.get(SITEMAP_INDEX_URL, headers=HEADERS, timeout=SITEMAP_TIMEOUT, stream=True)
        resp.raise_for_status()
        text = _text(resp, MAX_PAGE_BYTES)
    except requests.RequestException as e:
        log.debug("Sitemap index not available (%s: %s) - using %s.", type(e).__name__, e, SITEMAP_URL)
        return [SITEMAP_URL]
    numbered = {}
    for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text):
        # Only title sitemaps on the site itself - the index is external input
        match = re.fullmatch(r"/sitemaps/titles-(\d{1,4})\.xml", urlsplit(loc).path) if is_review_url(loc) else None
        if match and not urlsplit(loc).query:
            numbered.setdefault(int(match.group(1)), loc)
    found = [numbered[n] for n in sorted(numbered)]
    if not found:
        return [SITEMAP_URL]
    if len(found) > MAX_TITLE_SITEMAPS:
        log.warning("The sitemap index lists %d title sitemaps - reading the first %d only.", len(found), MAX_TITLE_SITEMAPS)
        found = found[:MAX_TITLE_SITEMAPS]
    return found


def _fetch_sitemap(url: str = SITEMAP_URL) -> str:
    for attempt in range(1, SITEMAP_ATTEMPTS + 1):
        started = time.monotonic()
        try:
            resp = requests.get(url, headers=HEADERS, timeout=SITEMAP_TIMEOUT, stream=True)
            resp.raise_for_status()
            text = _text(resp, MAX_SITEMAP_BYTES)
            log.debug("Sitemap fetched in %.1fs (%d KB).", time.monotonic() - started, len(text) // 1024)
            return text
        except requests.RequestException as e:
            elapsed = time.monotonic() - started
            if attempt < SITEMAP_ATTEMPTS and _is_retryable(e):
                log.warning("Sitemap fetch failed after %.1fs (attempt %d/%d): %s: %s - retrying in %ds.",
                            elapsed, attempt, SITEMAP_ATTEMPTS, type(e).__name__, e, SITEMAP_RETRY_PAUSE)
                time.sleep(SITEMAP_RETRY_PAUSE)
                continue
            raise SitemapError(
                f"Sitemap fetch failed after {elapsed:.1f}s (attempt {attempt}/{SITEMAP_ATTEMPTS}): {url}"
            ) from e
    raise AssertionError("unreachable")


def get_title_urls() -> list[tuple[str, str | None]]:
    """Returns (url, lastmod) per sitemap entry, over all title sitemaps the
    site's index lists (see _title_sitemaps). lastmod is None if the sitemap
    doesn't give one for that URL. Raises SitemapError if a title sitemap
    can't be fetched, after one retry for transient errors."""
    sitemaps = _title_sitemaps()
    if len(sitemaps) > 1:
        log.debug("Reading %d title sitemaps.", len(sitemaps))
    entries, seen = [], set()
    for sitemap in sitemaps:
        text = _fetch_sitemap(sitemap)
        for block in re.findall(r"<url>(.*?)</url>", text, re.S):
            loc_match = re.search(r"<loc>([^<]+)</loc>", block)
            if not loc_match or loc_match.group(1) in seen:
                continue
            seen.add(loc_match.group(1))
            lastmod_match = re.search(r"<lastmod>([^<]+)</lastmod>", block)
            entries.append((loc_match.group(1), lastmod_match.group(1) if lastmod_match else None))
    return entries


def parse_score(value) -> int | None:
    """The review's ratingValue as an int 0-100, or None for anything else.
    The page is external input: a string, a float, HTML or a number out of
    range must never land in the score database - a bad value there would
    stop every later render (score_band compares numbers)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r"\d{1,3}", value):
            return None
        value = int(value)
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    if not isinstance(value, int) or not 0 <= value <= 100:
        return None
    return value


def _meta_description(html: str) -> str:
    """The page's <meta name="description"> text, "" without one."""
    for tag in re.findall(r"<meta\b[^>]*>", html):
        if re.search(r"""\bname\s*=\s*["']description["']""", tag):
            content = re.search(r"""\bcontent\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag)
            if content:
                return content.group(1) or content.group(2) or ""
    return ""


def review_score(review: dict, html: str) -> int | None:
    """The score a review page states, None if it states none - or two
    different ones.

    Until December 2026 it stood in the review's structured data
    (reviewRating.ratingValue). Since the site dropped that field, it is
    read from the two places the page still puts it into words: the
    review text ("... has a woke score of 60%, ...") and the page
    description ("See the 60% woke score, ..."). One of them is enough;
    if both are there they have to agree - a score is never guessed."""
    rating = review.get("reviewRating")
    if rating is not None:
        return parse_score(rating.get("ratingValue")) if isinstance(rating, dict) else None
    body = review.get("reviewBody")
    found = set()
    for text, pattern in ((body if isinstance(body, str) else "", r"\bwoke score of (\d{1,3})\s?%"),
                          (_meta_description(html), r"\b(\d{1,3})\s?% woke score\b")):
        stated = {int(value) for value in re.findall(pattern, text)}
        if len(stated) > 1:
            return None
        found |= stated
    return parse_score(found.pop()) if len(found) == 1 else None


def clean_title(value) -> str | None:
    """One line of plain text, or None - the title goes into the log, the
    run protocol and notifications."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:MAX_TITLE_LENGTH] or None


def media_type_from_url(url: str) -> str | None:
    """"movie" or "tv" from a review page's address (/movie/<slug>, /tv/<slug>)."""
    parts = urlsplit(url).path.strip("/").split("/")
    return parts[0] if len(parts) == 2 and parts[0] in ("movie", "tv") else None


def extract_one(url: str, lastmod: str | None) -> tuple[dict | None, str]:
    """Fetches one review page. Returns (entry, status); entry is None unless
    status is "ok". The status is kept per URL (see URL_STATE_FILE) so a page
    that yields no usable score isn't re-fetched on every single run."""
    try:
        r = _get_review_page(url)
        if r.is_redirect:
            return None, "foreign_redirect"
        if r.status_code >= 400:
            r.close()
            return None, f"http_{r.status_code}"
        html = _text(r, MAX_PAGE_BYTES)
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        review = None
        for b in blocks:
            try:
                data = json.loads(b)
            except json.JSONDecodeError:
                continue
            # JSON-LD may also be a list or a bare value - only an object can be the review
            if isinstance(data, dict) and data.get("@type") == "Review":
                review = data
        if review is None:
            return None, "no_review"

        # Which title this is. The page links its TMDb entry only through
        # its "where to watch" link, so a title without streaming offers has
        # no TMDb ID here - but every page links its IMDb entry. Two
        # different IMDb IDs on one page would be a guess: then none counts.
        tmdb_match = re.search(r"themoviedb\.org/(movie|tv)/(\d+)", html)
        imdb_ids = set(re.findall(r"imdb\.com/title/(tt\d{5,10})\b", html))
        imdb_id = imdb_ids.pop() if len(imdb_ids) == 1 else None
        if tmdb_match:
            media_type, title_id = tmdb_match.group(1), tmdb_match.group(2)
        else:
            media_type, title_id = media_type_from_url(url), imdb_id
            if not media_type or not title_id:
                return None, "no_id"
        score = review_score(review, html)
        if score is None:
            return None, "bad_review"
        item = review.get("itemReviewed")

        slug = url.rstrip("/").rsplit("/", 1)[-1]
        return {
            "key": f"{media_type}:{title_id}",
            "title": clean_title(item.get("name")) if isinstance(item, dict) else None,
            "score": score,
            "imdb_id": imdb_id,
            "slug": slug,
            "media_type": media_type,
            "url": url,
            "lastmod": lastmod,
        }, "ok"
    except requests.RequestException:
        return None, "request_error"
    except (KeyError, TypeError, ValueError, AttributeError):
        # Review block present, but not in the shape we expect
        return None, "bad_review"
    finally:
        time.sleep(SLEEP_SECONDS)


def _lastmod_timestamp(lastmod) -> float | None:
    """The sitemap's <lastmod> ("2026-01-31T12:00:00.000Z" or just a date) as
    a Unix timestamp, None if it can't be read."""
    if not isinstance(lastmod, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(lastmod.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.timestamp()


def _is_transient(status) -> bool:
    """A failure that says nothing about the page itself: the request didn't
    get through, or the server was busy."""
    return status == "request_error" or status in ("http_408", "http_429") or str(status).startswith("http_5")


def _failing_since(record: dict) -> float | None:
    """When the trouble with this URL began. Records written before
    "failed_since" existed don't say: for a page-related status it can't be
    earlier than the page's last change, and a transient failure is treated
    as fresh - a glitch during one run shouldn't cost a week."""
    since = record.get("failed_since")
    if isinstance(since, (int, float)):
        return since
    if _is_transient(record.get("status")):
        return record.get("checked") or 0
    return _lastmod_timestamp(record.get("lastmod"))


def _retry_pause(record: dict) -> float:
    """Seconds to leave a URL alone after a fetch without a usable score.

    As long as the trouble is recent, the next attempt comes soon and the
    pause doubles from there: a review page fetched in its first minutes -
    published, but its TMDb link not there yet - is picked up an hour later
    instead of a week later. What has been failing for long is only looked
    at every FAILED_RETRY_DAYS days, as before."""
    longest = FAILED_RETRY_DAYS * 86400
    since = _failing_since(record)
    if since is None:
        return longest
    failing_for = (record.get("checked") or 0) - since
    return min(longest, max(FAILED_RETRY_MIN_SECONDS, failing_for))


def load_url_state() -> dict:
    """Per-URL record of the last fetch attempt: {url: {lastmod, status,
    checked}}, plus failed_since while the URL yields no usable score."""
    return storage.read_json(URL_STATE_FILE, {})


def save_url_state(state: dict) -> None:
    try:
        storage.write_json(URL_STATE_FILE, state)
    except OSError as e:
        log.warning("Could not write %s: %s", URL_STATE_FILE.name, e)


def build_cache(cache: dict, on_progress=None, skip_existing: bool = True,
                changes: list | None = None) -> tuple[dict, int]:
    """
    Extends cache (in-place) with new/changed titles from the sitemap - in
    parallel with MAX_WORKERS workers.

    With skip_existing=True, each sitemap entry's <lastmod> is compared
    against the lastmod of the last fetch attempt for that URL (at the
    isitwokeornot.com operator's request, to avoid re-fetching all ~5,500
    reviews on every run): if both match, the URL is skipped - only new
    titles and titles with a changed lastmod are actually re-fetched. If the
    sitemap has no lastmod for a URL, or we have none stored for it (older
    entries from before this field existed), the title is still considered
    done once it's known - this matches the previous behavior and avoids a
    one-off full refetch just because of missing lastmod history.

    The attempt is tracked per URL in URL_STATE_FILE, not just via the cache
    entries: a page that yields no usable score (no Review block, neither a
    TMDb nor an IMDb ID, an HTTP error, or a second review page for an ID we
    already have)
    never lands in the cache, and would otherwise count as "new" and be
    re-fetched on every single run, forever. Such URLs are retried with a
    growing pause - an hour at first, doubling up to FAILED_RETRY_DAYS days
    (see _retry_pause) - so a temporary glitch or a page that wasn't
    complete yet heals itself quickly, while a page that never yields a
    score costs one request a week.

    on_progress(done, total) is called after each processed title (total
    only counts the URLs actually being fetched, not the skipped ones).

    If a list is passed as changes, every title whose score differs from the
    one already cached is appended to it as {key, title, old, new} - new
    titles aren't changes and aren't included.

    Returns (cache, number_of_urls_processed). Raises SitemapError if the
    sitemap can't be fetched - nothing has been requested from the review
    pages at that point.
    """
    entries = get_title_urls()
    foreign = [u for u, _ in entries if not is_review_url(u)]
    if foreign:
        log.warning("Ignoring %d sitemap entries that don't point to %s, e.g. %s",
                    len(foreign), ALLOWED_HOST, foreign[0][:120])
        entries = [(u, lm) for u, lm in entries if is_review_url(u)]
    sitemap_total = len(entries)
    url_state = load_url_state()
    now = time.time()

    if skip_existing:
        # Fall back to the cache entries for installs that don't have a
        # url_state.json yet - otherwise updating would trigger one full
        # refetch of everything already known.
        entries_in_cache = [e for e in cache.values() if isinstance(e, dict)]
        known_lastmod_by_url = {e["url"]: e.get("lastmod") for e in entries_in_cache if e.get("url")}
        # Every entry names its page (entries from very early versions
        # didn't): then a page marked as fetched whose entry is gone is one
        # to fetch again - the database was lost or started over, see
        # app.load_cache
        entries_name_their_page = all(e.get("url") for e in entries_in_cache)

        def needs_fetch(url: str, lastmod: str | None) -> bool:
            record = url_state.get(url)
            if record is None:
                if url not in known_lastmod_by_url:
                    return True
                known_lastmod = known_lastmod_by_url[url]
            elif record.get("status") == "ok" and entries_name_their_page and url not in known_lastmod_by_url:
                return True
            else:
                if record.get("status") != "ok" and record.get("parser", 1) < PARSER_VERSION:
                    # Given up on by a version that could read less than
                    # this one (no IMDb IDs, no score outside the structured
                    # data): the page may well have a score for us now.
                    # Fetched once; the new record carries this version.
                    return True
                if record.get("status") != "ok":
                    checked = record.get("checked") or 0
                    if now - checked >= _retry_pause(record):
                        return True
                known_lastmod = record.get("lastmod")
            if lastmod is None or known_lastmod is None:
                return False
            return lastmod != known_lastmod

        entries = [(u, lm) for u, lm in entries if needs_fetch(u, lm)]
    log.info("Sitemap: %d review pages, %d to fetch.", sitemap_total, len(entries))

    total = len(entries)
    done = 0
    unresolved = {}
    if on_progress:
        on_progress(done, total)

    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(extract_one, u, lm): (u, lm) for u, lm in entries}
        for fut in as_completed(futures):
            url, lastmod = futures[fut]
            results.append((url, lastmod, *fut.result()))
            done += 1
            if on_progress:
                on_progress(done, total)

    # Which entry belongs to which page so far - a page keeps exactly one
    # entry, also when it is filed under another ID than last time
    key_by_url = {}
    for known_key, entry in cache.items():
        if isinstance(entry, dict) and entry.get("url"):
            key_by_url.setdefault(entry["url"], known_key)

    # Applied in URL order, not in the order the threads happened to finish, so
    # that an ID claimed by two review pages always resolves the same way.
    for url, lastmod, result, status in sorted(results, key=lambda r: r[0]):
        if result:
            key = result["key"]
            if cache.get(key, {}).get("url") not in (None, url):
                # Two review pages share one ID - only one of them can own
                # the cache entry, so note the other as a known duplicate
                # instead of re-fetching it on every run.
                status = "duplicate_id"
            else:
                previous_key = key_by_url.get(url)
                old = cache.get(key) or cache.get(previous_key)
                if old is None:
                    log.debug("New review: %s (%s) %s%%", result.get("title") or "?", key, result["score"])
                elif old.get("score") != result["score"] and changes is not None:
                    changes.append({"key": key, "title": result.get("title") or old.get("title"),
                                    "imdb_id": result.get("imdb_id"),
                                    "old": old.get("score"), "new": result["score"]})
                if previous_key not in (None, key):
                    # The page's TMDb link appeared (or went): same title,
                    # filed under its other ID from now on
                    log.debug("Review moved: %s -> %s (%s)", previous_key, key, url)
                    cache.pop(previous_key, None)
                cache[key] = {k: v for k, v in result.items() if k != "key"}
                key_by_url[url] = key
        if status != "ok":
            unresolved[status] = unresolved.get(status, 0) + 1
            log.debug("No usable score (%s): %s", status, url)
        record = {"lastmod": lastmod, "status": status, "checked": now}
        if status != "ok":
            record["parser"] = PARSER_VERSION
            # Still the same trouble as last time? Then it began back then
            previous = url_state.get(url) or {}
            began = None
            if previous.get("status") not in (None, "ok") and previous.get("lastmod") == lastmod:
                began = _failing_since(previous)
            record["failed_since"] = now if began is None else min(began, now)
        url_state[url] = record

    if entries:
        save_url_state(url_state)
    if unresolved:
        summary = ", ".join(f"{count}x {status}" for status, count in sorted(unresolved.items()))
        log.info("%d URLs without a usable score (%s) - retried with a growing pause, every %d days at most.",
                 sum(unresolved.values()), summary, FAILED_RETRY_DAYS)
        # Pages that were delivered but couldn't be read - as opposed to
        # pages that didn't arrive (a network problem, reported elsewhere)
        unreadable = sum(count for status, count in unresolved.items() if status in ("bad_review", "no_review", "no_id"))
        if total >= FORMAT_ALARM_MIN_PAGES and unreadable == total:
            raise ReviewFormatError(
                f"None of the {total} review pages fetched could be read ({summary}) - isitwokeornot.com has "
                "probably changed its pages. The scores already stored stay as they are; new and changed "
                "ones are missing until Wokearr is updated.")

    return cache, done


def main():
    setup_logging()
    cache = {}
    cache = storage.read_json(CACHE_FILE, {})
    if cache:
        log.info("Loaded existing cache (%d entries) - extending it.", len(cache))

    def on_progress(done, total):
        if done and done % 200 == 0:
            log.info("%d/%d processed, %d in cache", done, total, len(cache))
            storage.write_json(CACHE_FILE, cache)

    cache, done = build_cache(cache, on_progress=on_progress)
    storage.write_json(CACHE_FILE, cache)
    log.info("Done. %d titles newly processed, %d total in cache -> %s", done, len(cache), CACHE_FILE)


if __name__ == "__main__":
    main()
