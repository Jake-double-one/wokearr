"""Titles are found by their TMDb ID or, where the review page names none,
by their IMDb ID - isitwokeornot.com links TMDb only for titles with a
streaming offer, IMDb on every page."""
import json
import time
from unittest.mock import MagicMock, patch

import pytest

PLEX = {"PLEX_URL": "http://plex.local:32400", "PLEX_TOKEN": "t" * 20, "LIBRARY_SECTIONS": "Filme,Serien"}
SITE = "https://isitwokeornot.com"


# ---------------------------------------------------------------- the page

def _html(score=50, name="Example Movie", tmdb=None, imdb=("tt0000001",), escaped=False):
    review = {"@type": "Review", "reviewRating": {"ratingValue": score}, "itemReviewed": {"name": name}}
    parts = ['<script type="application/ld+json">' + json.dumps(review) + "</script>"]
    if tmdb:
        parts.append(f'<a href="https://www.themoviedb.org/{tmdb}-example/watch?locale=US">Where to watch</a>')
    for ident in imdb:
        link = f'"href":"https://www.imdb.com/title/{ident}/","target":"_blank"'
        # the site also ships its markup once more inside a script, quotes escaped
        parts.append(link.replace('"', '\\"') if escaped else f'<a href="https://www.imdb.com/title/{ident}/">IMDb</a>')
    return "\n".join(parts)


def _response(body: str):
    raw = body.encode("utf-8")
    resp = MagicMock(status_code=200, is_redirect=False, encoding="utf-8")
    resp.iter_content = lambda chunk_size: (raw[i:i + chunk_size] for i in range(0, len(raw), chunk_size))
    return resp


@pytest.fixture
def bsc(make_app):
    make_app()
    import build_score_cache as module
    module.SLEEP_SECONDS = 0
    return module


def _extract(bsc, body, url=f"{SITE}/movie/example-movie"):
    with patch.object(bsc.requests, "get", return_value=_response(body)):
        return bsc.extract_one(url, "2026-01-01")


def test_page_with_both_ids_is_filed_under_tmdb_and_remembers_imdb(bsc):
    entry, status = _extract(bsc, _html(score=86, tmdb="movie/123", imdb=("tt0000123",)))
    assert status == "ok"
    assert (entry["key"], entry["imdb_id"], entry["media_type"], entry["score"]) == ("movie:123", "tt0000123", "movie", 86)


@pytest.mark.parametrize("url, key", [
    (f"{SITE}/movie/example-movie", "movie:tt0000123"),
    (f"{SITE}/tv/example-show", "tv:tt0000123"),
])
def test_page_without_tmdb_link_is_filed_under_its_imdb_id(bsc, url, key):
    entry, status = _extract(bsc, _html(score=12, imdb=("tt0000123",)), url)
    assert status == "ok"
    assert (entry["key"], entry["imdb_id"], entry["media_type"], entry["score"]) == (key, "tt0000123", key.split(":")[0], 12)
    assert entry["url"] == url


def test_imdb_link_inside_escaped_script_markup_is_read(bsc):
    entry, status = _extract(bsc, _html(imdb=("tt0000123", "tt0000123"), escaped=True))
    assert status == "ok" and entry["key"] == "movie:tt0000123"


def test_page_without_any_id_yields_no_score(bsc):
    assert _extract(bsc, _html(imdb=())) == (None, "no_id")


def test_two_different_imdb_ids_are_not_guessed_between(bsc):
    assert _extract(bsc, _html(imdb=("tt0000001", "tt0000002"))) == (None, "no_id")
    entry, status = _extract(bsc, _html(tmdb="movie/5", imdb=("tt0000001", "tt0000002")))
    assert status == "ok" and entry["key"] == "movie:5" and entry["imdb_id"] is None


def test_the_same_imdb_id_twice_is_one_id(bsc):
    entry, _ = _extract(bsc, _html(imdb=("tt0000009", "tt0000009", "tt0000009")))
    assert entry["key"] == "movie:tt0000009"


def test_imdb_only_page_still_needs_a_valid_score(bsc):
    assert _extract(bsc, _html(score=150, imdb=("tt0000001",))) == (None, "bad_review")


@pytest.mark.parametrize("url, expected", [
    (f"{SITE}/movie/x", "movie"), (f"{SITE}/tv/x", "tv"), (f"{SITE}/tv/x/", "tv"),
    (f"{SITE}/person/x", None), (f"{SITE}/movie", None), (f"{SITE}/movie/x/y", None), (f"{SITE}/", None),
])
def test_media_type_comes_from_the_address(bsc, url, expected):
    assert bsc.media_type_from_url(url) == expected


def test_page_of_unknown_kind_without_tmdb_link_is_not_filed(bsc):
    assert _extract(bsc, _html(imdb=("tt0000001",)), f"{SITE}/person/someone") == (None, "no_id")


# ------------------------------------------------------- the score database

def _result(url, lastmod, key, score, imdb_id, title="Example Movie"):
    return {"key": key, "title": title, "score": score, "imdb_id": imdb_id, "slug": url.rsplit("/", 1)[-1],
            "media_type": key.split(":")[0], "url": url, "lastmod": lastmod}, "ok"


def _run(bsc, sitemap, outcome, cache, changes=None):
    calls = []

    def extract(url, lastmod):
        calls.append(url)
        return outcome(url, lastmod)

    with patch.object(bsc, "get_title_urls", return_value=sitemap), patch.object(bsc, "extract_one", side_effect=extract):
        bsc.build_cache(cache, changes=changes)
    return calls


def test_pages_given_up_on_for_lacking_a_tmdb_id_are_fetched_again_right_away(bsc):
    """State from before this version: thousands of pages marked no_tmdb_id,
    checked a minute ago, unchanged since - all of them get their chance now."""
    url, other = f"{SITE}/movie/example-movie", f"{SITE}/movie/example-other"
    now = time.time()
    bsc.URL_STATE_FILE.write_text(json.dumps({
        url: {"lastmod": "2026-01-01", "status": "no_tmdb_id", "checked": now - 60, "failed_since": now - 90 * 86400},
        # ... while one this version has already looked at keeps its pause
        other: {"lastmod": "2026-01-01", "status": "no_review", "checked": now - 60, "failed_since": now - 90 * 86400,
                "parser": bsc.PARSER_VERSION},
    }))
    cache = {}
    sitemap = [(url, "2026-01-01"), (other, "2026-01-01")]
    assert _run(bsc, sitemap, lambda u, lm: _result(u, lm, "movie:tt0000123", 40, "tt0000123"), cache) == [url]
    assert cache["movie:tt0000123"]["score"] == 40
    state = json.loads(bsc.URL_STATE_FILE.read_text())
    assert state[url]["status"] == "ok" and state[other]["status"] == "no_review"
    assert _run(bsc, sitemap, lambda u, lm: _result(u, lm, "movie:tt0000123", 40, "tt0000123"), cache) == []


def test_page_without_any_id_is_not_fetched_on_every_run(bsc):
    url = f"{SITE}/movie/example-movie"
    now = time.time()
    bsc.URL_STATE_FILE.write_text(json.dumps({url: {"lastmod": "2026-01-01", "status": "no_tmdb_id", "checked": now - 60}}))
    cache = {}
    assert _run(bsc, [(url, "2026-01-01")], lambda u, lm: (None, "no_id"), cache) == [url]
    assert _run(bsc, [(url, "2026-01-01")], lambda u, lm: (None, "no_id"), cache) == []
    assert cache == {}


@pytest.mark.parametrize("first, second", [
    ("movie:tt0000123", "movie:123"),   # the TMDb link appeared
    ("movie:123", "movie:tt0000123"),   # ... or went
])
def test_page_filed_under_its_other_id_keeps_one_entry(bsc, first, second):
    url = f"{SITE}/movie/example-movie"
    cache, changes = {}, []
    _run(bsc, [(url, "1")], lambda u, lm: _result(u, lm, first, 40, "tt0000123"), cache, changes)
    _run(bsc, [(url, "2")], lambda u, lm: _result(u, lm, second, 40, "tt0000123"), cache, changes)
    assert list(cache) == [second] and cache[second]["url"] == url
    assert changes == [], "same score under another ID is no change"
    _run(bsc, [(url, "3")], lambda u, lm: _result(u, lm, first, 55, "tt0000123"), cache, changes)
    assert list(cache) == [first]
    assert changes == [{"key": first, "title": "Example Movie", "imdb_id": "tt0000123", "old": 40, "new": 55}]


def test_two_pages_claiming_one_imdb_id_do_not_overwrite_each_other(bsc):
    a, b = f"{SITE}/movie/example-a", f"{SITE}/movie/example-b"
    cache = {}
    _run(bsc, [(a, "1"), (b, "1")],
         lambda u, lm: _result(u, lm, "movie:tt0000123", 10 if u == a else 90, "tt0000123"), cache)
    assert cache["movie:tt0000123"]["url"] == a and cache["movie:tt0000123"]["score"] == 10
    state = json.loads(bsc.URL_STATE_FILE.read_text())
    assert state[a]["status"] == "ok" and state[b]["status"] == "duplicate_id"


def test_page_moving_onto_an_id_held_by_another_page_keeps_its_old_entry(bsc):
    a, b = f"{SITE}/movie/example-a", f"{SITE}/movie/example-b"
    cache = {}
    _run(bsc, [(a, "1"), (b, "1")],
         lambda u, lm: _result(u, lm, "movie:5" if u == a else "movie:tt0000002", 10 if u == a else 90, None), cache)
    _run(bsc, [(a, "1"), (b, "2")], lambda u, lm: _result(u, lm, "movie:5", 90, None), cache)
    assert cache["movie:5"]["url"] == a and cache["movie:tt0000002"]["url"] == b


def test_cache_built_by_an_earlier_version_keeps_working(bsc):
    """Entries without url or imdb_id, as old versions wrote them."""
    url = f"{SITE}/movie/example-movie"
    cache = {"movie:1": {"title": "Example Movie", "score": 5}, "tv:2": {"title": "Example Show", "score": 6, "imdb_id": None}}
    _run(bsc, [(url, "1")], lambda u, lm: _result(u, lm, "movie:tt0000123", 40, "tt0000123"), cache)
    assert set(cache) == {"movie:1", "tv:2", "movie:tt0000123"}


# ------------------------------------------------------------- the matching

def _item(rating_key=1, tmdb=None, imdb=None, tvdb=None, title="Example Movie"):
    guids = [MagicMock(id=f"{scheme}://{value}") for scheme, value in (("imdb", imdb), ("tmdb", tmdb), ("tvdb", tvdb)) if value]
    item = MagicMock(ratingKey=rating_key, guids=guids, year=2024, titleSort=title, parentTitle=None)
    item.title = title
    return item


CACHE = {
    "movie:100": {"title": "Example Movie", "score": 10, "imdb_id": "tt0000100", "url": f"{SITE}/movie/a"},
    "movie:tt0000200": {"title": "Example Movie 2", "score": 20, "imdb_id": "tt0000200", "url": f"{SITE}/movie/b"},
    "tv:300": {"title": "Example Show", "score": 30, "imdb_id": "tt0000300", "url": f"{SITE}/tv/c"},
    "tv:tt0000400": {"title": "Example Show 2", "score": 40, "imdb_id": "tt0000400", "url": f"{SITE}/tv/d"},
    "movie:500": {"title": "Example Movie 3", "score": 50, "imdb_id": None, "url": f"{SITE}/movie/e"},
}


@pytest.fixture
def wa(make_app):
    return make_app(**PLEX)


@pytest.mark.parametrize("prefix, ids, expected", [
    ("movie", {"tmdb": 100, "imdb": "tt0000100"}, "movie:100"),          # as before
    ("movie", {"tmdb": 100}, "movie:100"),                               # Plex without IMDb ID
    ("movie", {"tmdb": 500}, "movie:500"),                               # review without IMDb ID
    ("movie", {"tmdb": 222, "imdb": "tt0000200"}, "movie:tt0000200"),    # review without TMDb link
    ("movie", {"imdb": "tt0000200"}, "movie:tt0000200"),
    ("movie", {"imdb": "tt0000100"}, "movie:100"),                       # Plex without TMDb ID
    ("movie", {"tmdb": 999, "imdb": "tt0000100"}, "movie:100"),          # the two disagree about TMDb
    ("tv", {"tmdb": 300, "imdb": "tt0000300", "tvdb": 7}, "tv:300"),
    ("tv", {"tmdb": 444, "imdb": "tt0000400"}, "tv:tt0000400"),
    ("tv", {"tvdb": 7}, None),                                           # only an ID nobody else uses
    ("movie", {}, None),
    ("movie", {"tmdb": 999, "imdb": "tt0000999"}, None),                 # no review
    ("tv", {"tmdb": 100, "imdb": "tt0000100"}, None),                    # a movie's score is not a show's
    ("movie", {"tmdb": 300, "imdb": "tt0000400"}, None),
    ("movie", {"tmdb": "tt0000200"}, None),                              # an ID in the wrong field
])
def test_which_review_a_plex_title_gets(wa, prefix, ids, expected):
    key, entry = wa.scores.find_score(CACHE, wa.scores._imdb_index(CACHE), prefix, _item(**ids))
    assert key == expected
    assert entry is (CACHE[expected] if expected else None)


def test_entry_under_its_tmdb_id_wins_when_two_name_the_same_imdb_id(wa):
    for order in (("movie:tt0000007", "movie:7"), ("movie:7", "movie:tt0000007")):
        cache = {key: {"score": 1 if key == "movie:7" else 2, "imdb_id": "tt0000007"} for key in order}
        assert wa.scores.find_score(cache, wa.scores._imdb_index(cache), "movie", _item(imdb="tt0000007"))[0] == "movie:7"


def test_odd_guids_and_odd_cache_entries_do_not_break_the_matching(wa):
    item = MagicMock(ratingKey=1, guids=[MagicMock(id=None), MagicMock(id="imdb://"), MagicMock(id=5), MagicMock(id="imdb://tt0000100")])
    cache = dict(CACHE, **{"broken": "not a dict", "movie:1": None, "noprefix": {"imdb_id": "tt0000100"}})
    assert wa.scores.find_score(cache, wa.scores._imdb_index(cache), "movie", item)[0] == "movie:100"
    assert wa.scores.find_score(cache, wa.scores._imdb_index(cache), "movie", MagicMock(ratingKey=2, guids=None)) == (None, None)
    assert wa.scores.find_score({}, {}, "movie", _item(tmdb=1, imdb="tt0000001")) == (None, None)


def _plex(movies, shows):
    sections = {"Filme": MagicMock(type="movie"), "Serien": MagicMock(type="show")}
    sections["Filme"].all.return_value = movies
    sections["Serien"].all.return_value = shows
    plex = MagicMock()
    plex.library.section.side_effect = lambda name: sections[name]
    return plex


LIBRARY = dict(
    movies=[_item(1, tmdb=100, imdb="tt0000100"), _item(2, tmdb=222, imdb="tt0000200"), _item(3, tmdb=999, imdb="tt0000999"),
            _item(4)],
    shows=[_item(5, tmdb=300, imdb="tt0000300"), _item(6, tmdb=444, imdb="tt0000400"), _item(7, tvdb=7)],
)


def test_grid_lists_titles_found_by_either_id(wa):
    wa.config.CACHE_FILE.write_text(json.dumps(CACHE), encoding="utf-8")
    with patch.object(wa.plexlib, "get_plex", return_value=_plex(**LIBRARY)), patch.object(wa.plexlib, "_release_date", return_value=None):
        items = wa.app.test_client().get("/api/library").get_json()["items"]
    assert {i["ratingKey"]: i["score"] for i in items} == {1: 10, 2: 20, 5: 30, 6: 40}
    assert {i["ratingKey"]: i["type"] for i in items} == {1: "movie", 2: "movie", 5: "show", 6: "show"}


def test_plex_comparison_counts_titles_found_by_either_id_and_indexes_both_ids(wa):
    wa.config.CACHE_FILE.write_text(json.dumps(CACHE), encoding="utf-8")
    with patch.object(wa.plexlib, "get_plex", return_value=_plex(**LIBRARY)), patch.object(wa.plexlib, "_seasons_for_show", return_value=[]), \
            patch.object(wa.plexlib, "fetch_original_poster_bytes", return_value=(None, False)):
        stats = wa.pipeline.sync_library()
    assert stats["matched"] == 4
    assert wa.scores._load_library_index() == {
        "movie:100", "movie:tt0000100", "movie:222", "movie:tt0000200", "movie:999", "movie:tt0000999",
        "tv:300", "tv:tt0000300", "tv:444", "tv:tt0000400"}


def test_push_selects_titles_found_by_their_imdb_id(wa):
    wa.config.CACHE_FILE.write_text(json.dumps(CACHE), encoding="utf-8")
    pushed = []
    with patch.object(wa.plexlib, "get_plex", return_value=_plex(**LIBRARY)), patch.object(wa.plexlib, "_seasons_for_show", return_value=[]), \
            patch.object(wa.posters, "push_to_plex", side_effect=lambda plex, item, entry, *a, **k: pushed.append((item.ratingKey, entry["score"]))):
        wa.pipeline.push_pending_to_plex(force=True)
    assert sorted(pushed) == [(1, 10), (2, 20), (5, 30), (6, 40)]


@pytest.mark.parametrize("change, mine", [
    ({"key": "movie:100", "imdb_id": "tt0000100"}, True),
    ({"key": "movie:tt0000200", "imdb_id": "tt0000200"}, True),
    ({"key": "movie:777", "imdb_id": "tt0000200"}, True),      # filed under a TMDb ID Plex doesn't use
    ({"key": "movie:100"}, True),                              # as written by the previous version
    ({"key": "tv:777", "imdb_id": "tt0000200"}, False),        # a show, the library has the movie
    ({"key": "movie:888", "imdb_id": "tt0000888"}, False),
    ({"key": "movie:888", "imdb_id": None}, False),
])
def test_score_change_counts_as_yours_by_either_id(wa, change, mine):
    wa.scores._save_library_index({"movie:100", "movie:tt0000100", "movie:222", "movie:tt0000200"})
    relevant = wa.scores._report_score_changes([dict(change, title="Example Movie", old=1, new=2)])
    assert bool(relevant) is mine


def _refresh(wa, cache, item, result):
    wa.config.CACHE_FILE.write_text(json.dumps(cache), encoding="utf-8")
    (wa.config.ORIGINALS_DIR / f"{item.ratingKey}.jpg").write_bytes(b"jpg")
    messages = []
    with patch.object(wa.plexlib, "get_plex", return_value=_plex([item], [])), \
            patch.object(wa.bsc, "extract_one", return_value=result), \
            patch.object(wa.pipeline, "push_pending_to_plex", return_value={"pushed": 1, "push_failed": 0}):
        stats = wa.pipeline.refresh_titles(log=messages.append, rating_keys=[str(item.ratingKey)])
    return stats, messages


def test_refresh_of_a_title_found_by_its_imdb_id(wa):
    url = f"{SITE}/movie/b"
    stats, _ = _refresh(wa, CACHE, _item(2, tmdb=222, imdb="tt0000200"),
                        _result(url, None, "movie:tt0000200", 77, "tt0000200"))
    assert wa.scores.load_cache()["movie:tt0000200"]["score"] == 77 and stats["scores_updated"] == 1


def test_refresh_follows_a_page_that_gained_its_tmdb_link(wa):
    url = f"{SITE}/movie/b"
    stats, _ = _refresh(wa, CACHE, _item(2, tmdb=222, imdb="tt0000200"), _result(url, None, "movie:222", 77, "tt0000200"))
    cache = wa.scores.load_cache()
    assert "movie:tt0000200" not in cache and cache["movie:222"]["score"] == 77
    assert len(cache) == len(CACHE) and stats["scores_updated"] == 1


def test_refresh_refuses_a_page_that_suddenly_names_another_title(wa):
    url = f"{SITE}/movie/b"
    stats, messages = _refresh(wa, CACHE, _item(2, tmdb=222, imdb="tt0000200"), _result(url, None, "movie:888", 77, "tt0000888"))
    assert wa.scores.load_cache() == CACHE and stats["scores_updated"] == 0
    assert any("id_changed" in m for m in messages)


def test_refresh_does_not_take_over_another_pages_entry(wa):
    url = f"{SITE}/movie/b"
    stats, messages = _refresh(wa, CACHE, _item(2, tmdb=222, imdb="tt0000200"), _result(url, None, "movie:100", 77, "tt0000200"))
    assert wa.scores.load_cache() == CACHE and any("id_changed" in m for m in messages)
