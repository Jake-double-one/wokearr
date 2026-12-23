"""Reading the score off a review page. The site dropped the structured
rating in December 2026; the score is still stated in the review text and
in the page description."""
import json
import time
from unittest.mock import MagicMock, patch

import pytest

SITE = "https://isitwokeornot.com"
URL = f"{SITE}/movie/example-movie"
IDS = '<a href="https://www.themoviedb.org/movie/123-example/watch">x</a><a href="https://www.imdb.com/title/tt0000123/">y</a>'


def _page(body=None, description=None, rating="absent", name="Example Movie", extra=""):
    review = {"@type": "Review", "name": f"Is {name} woke?", "itemReviewed": {"@type": "Movie", "name": name}}
    if body is not None:
        review["reviewBody"] = body
    if rating != "absent":
        review["reviewRating"] = rating
    meta = f'<meta name="description" content="{description}"/>' if description is not None else ""
    return f'<head>{meta}{extra}</head><script type="application/ld+json">{json.dumps(review)}</script>{IDS}'


def _response(html: str):
    raw = html.encode("utf-8")
    resp = MagicMock(status_code=200, is_redirect=False, encoding="utf-8")
    resp.iter_content = lambda chunk_size: (raw[i:i + chunk_size] for i in range(0, len(raw), chunk_size))
    return resp


@pytest.fixture
def bsc(make_app):
    make_app()
    import build_score_cache as module
    module.SLEEP_SECONDS = 0
    return module


def _extract(bsc, html):
    with patch.object(bsc.requests, "get", return_value=_response(html)):
        return bsc.extract_one(URL, "2026-12-20")


BODY = "Example Movie has a woke score of 60%, which means it is very woke. A story about someone."
DESCRIPTION = "Is Example Movie woke? See the 60% woke score, themes, cast and streaming info for the 2019 movie."


def test_score_is_read_from_the_review_text_and_the_description(bsc):
    entry, status = _extract(bsc, _page(BODY, DESCRIPTION))
    assert status == "ok" and entry["score"] == 60 and entry["title"] == "Example Movie" and entry["key"] == "movie:123"


@pytest.mark.parametrize("body, description", [(BODY, None), (None, DESCRIPTION), (BODY, "Something without a number")])
def test_one_place_that_states_the_score_is_enough(bsc, body, description):
    entry, status = _extract(bsc, _page(body, description))
    assert status == "ok" and entry["score"] == 60


@pytest.mark.parametrize("body, description", [
    (BODY, DESCRIPTION.replace("60%", "45%")),                      # the two disagree
    (BODY + " Its sequel has a woke score of 20%.", None),          # the text names two
    ("A film about someone.", "Read our review."),                  # nobody states one
    (None, None),
    ("Example Movie has a woke score of 150%, which is a lot.", None),
    ("Example Movie has a woke score of sixty percent.", None),
    (60, None),                                                      # not even text
])
def test_a_score_is_never_guessed(bsc, body, description):
    assert _extract(bsc, _page(body, description)) == (None, "bad_review")


@pytest.mark.parametrize("text, expected", [
    ("has a woke score of 0%, which", 0), ("has a woke score of 100%, which", 100), ("has a woke score of 7 %, which", 7),
])
def test_boundaries_and_spacing(bsc, text, expected):
    entry, _ = _extract(bsc, _page(f"Example Movie {text} means something."))
    assert entry["score"] == expected


@pytest.mark.parametrize("meta", [
    '<meta content="See the 60% woke score, and more." name="description">',
    "<meta name='description' content='See the 60% woke score, and more.'>",
    '<META NAME="description" CONTENT="See the 60% woke score">'.lower(),
    '<meta property="og:title" content="99% woke score"><meta data-x="1" name="description" content="See the 60% woke score now">',
])
def test_description_is_found_however_the_tag_is_written(bsc, meta):
    entry, status = _extract(bsc, _page(extra=meta))
    assert status == "ok" and entry["score"] == 60


def test_other_meta_tags_are_not_mistaken_for_the_description(bsc):
    extra = '<meta property="og:description" content="See the 99% woke score"><meta name="keywords" content="12% woke score">'
    assert _extract(bsc, _page(extra=extra)) == (None, "bad_review")


def test_structured_rating_is_still_read_where_a_page_has_one(bsc):
    entry, _ = _extract(bsc, _page(BODY, DESCRIPTION, rating={"ratingValue": 86}))
    assert entry["score"] == 86, "the structured value wins over the text"


@pytest.mark.parametrize("rating", [{"ratingValue": "86<b>"}, {"ratingValue": 150}, {}, "86", [86]])
def test_broken_structured_rating_is_not_papered_over_with_the_text(bsc, rating):
    assert _extract(bsc, _page(BODY, DESCRIPTION, rating=rating)) == (None, "bad_review")


# ------------------------------------------ pages an older version gave up on

def _result(url, lastmod, score=60):
    return {"key": "movie:" + url.rsplit("-", 1)[1], "title": "Example Movie", "score": score, "imdb_id": None,
            "slug": "x", "media_type": "movie", "url": url, "lastmod": lastmod}, "ok"


def _run(bsc, sitemap, outcome, cache, changes=None):
    calls = []

    def extract(url, lastmod):
        calls.append(url)
        return outcome(url, lastmod)

    with patch.object(bsc, "get_title_urls", return_value=sitemap), patch.object(bsc, "extract_one", side_effect=extract):
        bsc.build_cache(cache, changes=changes)
    return sorted(calls)


def test_pages_an_older_version_could_not_read_get_their_chance_right_away(bsc):
    """The situation after the site's change: pages fetched, marked
    bad_review an hour ago, the stale score still in the database."""
    now = time.time()
    urls = [f"{SITE}/movie/example-{n}" for n in range(1, 5)]
    state = {
        urls[0]: {"lastmod": "2", "status": "bad_review", "checked": now - 3600, "failed_since": now - 4 * 86400},
        urls[1]: {"lastmod": "2", "status": "no_review", "checked": now - 3600, "failed_since": now - 90 * 86400},
        urls[2]: {"lastmod": "2", "status": "bad_review", "checked": now - 3600, "failed_since": now - 4 * 86400,
                  "parser": bsc.PARSER_VERSION},                  # this version already looked
        urls[3]: {"lastmod": "2", "status": "ok", "checked": now - 3600},
    }
    bsc.URL_STATE_FILE.write_text(json.dumps(state))
    cache = {"movie:1": {"title": "Example Movie", "score": 48, "url": urls[0], "lastmod": "1"},
             "movie:4": {"title": "Example Movie", "score": 10, "url": urls[3], "lastmod": "2"}}
    changes = []
    assert _run(bsc, [(u, "2") for u in urls], _result, cache, changes) == urls[:2]
    assert cache["movie:1"]["score"] == 60 and cache["movie:2"]["score"] == 60
    assert changes == [{"key": "movie:1", "title": "Example Movie", "imdb_id": None, "old": 48, "new": 60}]
    assert _run(bsc, [(u, "2") for u in urls], _result, cache) == [], "once - then it is quiet"


def test_a_page_that_still_cannot_be_read_goes_back_to_its_pause(bsc):
    now = time.time()
    url = f"{SITE}/movie/example-1"
    bsc.URL_STATE_FILE.write_text(json.dumps({url: {"lastmod": "2", "status": "bad_review", "checked": now - 60}}))
    assert _run(bsc, [(url, "2")], lambda u, lm: (None, "bad_review"), {}) == [url]
    record = json.loads(bsc.URL_STATE_FILE.read_text())[url]
    assert record["parser"] == bsc.PARSER_VERSION and record["status"] == "bad_review"
    assert _run(bsc, [(url, "2")], lambda u, lm: (None, "bad_review"), {}) == []


# --------------------------------------------------- when nothing can be read

def test_a_whole_batch_of_unreadable_pages_is_an_error_not_a_quiet_run(bsc):
    urls = [(f"{SITE}/movie/example-{n}", "1") for n in range(bsc.FORMAT_ALARM_MIN_PAGES)]
    cache = {"movie:900": {"title": "Example Movie", "score": 10, "url": f"{SITE}/movie/kept", "lastmod": "1"}}
    with patch.object(bsc, "get_title_urls", return_value=urls), patch.object(bsc, "extract_one", return_value=(None, "bad_review")), \
            pytest.raises(bsc.ReviewFormatError) as error:
        bsc.build_cache(cache)
    assert "changed its pages" in str(error.value) and str(len(urls)) in str(error.value)
    assert cache["movie:900"]["score"] == 10, "what is stored stays"
    state = json.loads(bsc.URL_STATE_FILE.read_text())
    assert len(state) == len(urls), "the attempt is recorded - no fetching it all again next run"
    with patch.object(bsc, "get_title_urls", return_value=urls), patch.object(bsc, "extract_one") as again:
        bsc.build_cache(cache)
    assert not again.called


@pytest.mark.parametrize("outcomes, alarm", [
    (["bad_review"] * 19, False),                              # too few to tell
    (["bad_review"] * 19 + ["ok"], False),                     # one readable page: the format is fine
    (["no_review"] * 10 + ["no_id"] * 10, True),
    (["request_error"] * 20, False),                           # didn't arrive - a network problem, not a format change
    (["bad_review"] * 19 + ["http_503"], False),
])
def test_alarm_only_when_every_delivered_page_is_unreadable(bsc, outcomes, alarm):
    urls = [(f"{SITE}/movie/example-{n}", "1") for n in range(len(outcomes))]
    by_url = {u: status for (u, _), status in zip(urls, outcomes, strict=True)}

    def extract(url, lastmod):
        return _result(url, lastmod) if by_url[url] == "ok" else (None, by_url[url])

    with patch.object(bsc, "get_title_urls", return_value=urls), patch.object(bsc, "extract_one", side_effect=extract):
        if alarm:
            with pytest.raises(bsc.ReviewFormatError):
                bsc.build_cache({})
        else:
            bsc.build_cache({})


def test_the_run_reports_unreadable_pages_as_a_failed_score_update(make_app):
    wa = make_app(PLEX_URL="http://plex.local:32400", PLEX_TOKEN="t" * 20, NOTIFY_URL="gotify://push.example.com/TOKEN123")
    bsc = wa.bsc
    bsc.SLEEP_SECONDS = 0
    urls = [(f"{SITE}/movie/example-{n}", "1") for n in range(25)]
    with patch.object(bsc, "get_title_urls", return_value=urls), patch.object(bsc, "extract_one", return_value=(None, "bad_review")), \
            patch.object(wa.pipeline, "sync_library", return_value={"matched": 3}), \
            patch.object(wa.pipeline, "push_pending_to_plex", return_value={"pushed": 0, "push_failed": 0}) as push, \
            patch.object(wa.pipeline.notify, "send", return_value=True) as send:
        wa.pipeline.autonomous_sync()
    assert push.called, "the Plex stages still run with the scores already known"
    run = wa.runlog.load_runs()[-1]
    assert run["error"] is True and run["errors"][0]["stage"] == "score_sync"
    assert "changed its pages" in run["errors"][0]["message"]
    assert send.called and send.call_args.kwargs["high_priority"] is True
    assert "changed its pages" in send.call_args.kwargs["message"]
