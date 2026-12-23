"""Files in /data survive a crash mid-write, and an unreadable score
database doesn't stop Wokearr for good."""
import json
import os
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

import storage

PLEX = {"PLEX_URL": "http://plex.local:32400", "PLEX_TOKEN": "t" * 20, "LIBRARY_SECTIONS": "Filme"}
SITE = "https://isitwokeornot.com"


def test_write_replaces_the_whole_file(tmp_path):
    path = tmp_path / "state.json"
    storage.write_json(path, {"a": 1})
    storage.write_json(path, {"b": "ä"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"b": "ä"}
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


@pytest.mark.parametrize("failing", ["os.replace", "os.fsync"])
def test_failed_write_leaves_the_previous_version_and_no_leftovers(tmp_path, failing):
    path = tmp_path / "score_cache.json"
    storage.write_json(path, {"movie:1": {"score": 10}})
    with patch(failing, side_effect=OSError("disk full")), pytest.raises(OSError):
        storage.write_json(path, {"movie:1": {"score": 99}, "movie:2": {"score": 5}})
    assert json.loads(path.read_text()) == {"movie:1": {"score": 10}}
    assert [p.name for p in tmp_path.iterdir()] == ["score_cache.json"]


def test_write_can_carry_a_modification_time(tmp_path):
    path = tmp_path / "thumb.jpg"
    storage.write_atomic(path, b"jpg", mtime_ns=1_700_000_000_123_456_789)
    assert path.read_bytes() == b"jpg" and path.stat().st_mtime_ns == 1_700_000_000_123_456_789


def test_concurrent_writers_never_leave_a_mixed_file(tmp_path):
    path = tmp_path / "state.json"
    payloads = [{"writer": n, "data": [n] * 5000} for n in range(8)]
    threads = [threading.Thread(target=lambda p=p: [storage.write_json(path, p) for _ in range(20)]) for p in payloads]
    seen = []

    def reader():
        for _ in range(300):
            value = storage.read_json(path, None)
            if value is not None:
                seen.append(value)

    watcher = threading.Thread(target=reader)
    for thread in threads + [watcher]:
        thread.start()
    for thread in threads + [watcher]:
        thread.join()
    assert storage.read_json(path, None) in payloads
    assert seen and all(value in payloads for value in seen), "a reader never sees half a file"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


@pytest.mark.parametrize("content, kind, expected", [
    ('{"a": 1}', dict, {"a": 1}), ("[1, 2]", list, [1, 2]),
    ('{"a": 1', dict, "default"), ("", dict, "default"), ("[]", dict, "default"), ("null", dict, "default"),
    ('{"a": 1}', list, "default"), (b"\xff\xfe\x00", dict, "default"),
])
def test_read_json_falls_back_for_anything_unusable(tmp_path, content, kind, expected):
    path = tmp_path / "f.json"
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    assert storage.read_json(path, "default", kind=kind) == expected
    assert storage.read_json(tmp_path / "missing.json", "default") == "default"


# ------------------------------------------------- the score database itself

def _plex():
    movie = MagicMock(ratingKey=1, guids=[MagicMock(id="tmdb://1")], year=2020, titleSort="x", parentTitle=None)
    movie.title = "Example Movie"
    section = MagicMock(type="movie")
    section.all.return_value = [movie]
    plex = MagicMock()
    plex.library.section.return_value = section
    return plex


@pytest.mark.parametrize("content", ['{"movie:1": {"title": "Example Movie", "sco', "", "[]", "null", "\x00\x00\x00"])
def test_unreadable_score_database_is_set_aside_and_everything_keeps_running(make_app, content, caplog):
    wa = make_app(**PLEX)
    wa.config.CACHE_FILE.write_text(content, encoding="utf-8")
    with patch.object(wa.plexlib, "get_plex", return_value=_plex()), patch.object(wa.plexlib, "_release_date", return_value=None), \
            patch.object(wa.plexlib, "fetch_original_poster_bytes", return_value=(None, False)):
        client = wa.app.test_client()
        assert client.get("/").status_code == 200
        grid = client.get("/api/library")
        assert grid.status_code == 200 and grid.get_json()["items"] == []
        assert wa.pipeline.sync_library()["matched"] == 0
    assert not wa.config.CACHE_FILE.exists()
    assert (wa.config.DATA_DIR / "score_cache.json.unreadable").read_text(encoding="utf-8") == content
    said = [r.getMessage() for r in caplog.records if "unreadable" in r.getMessage()]
    assert len(said) == 1, "reported once, not on every request"


def test_intact_score_database_is_left_alone(make_app):
    wa = make_app(**PLEX)
    wa.config.CACHE_FILE.write_text('{"movie:1": {"title": "Example Movie", "score": 10}}', encoding="utf-8")
    assert wa.scores.load_cache() == {"movie:1": {"title": "Example Movie", "score": 10}}
    assert wa.config.CACHE_FILE.exists() and not (wa.config.DATA_DIR / "score_cache.json.unreadable").exists()
    wa.config.CACHE_FILE.unlink()
    assert wa.scores.load_cache() == {}


def test_score_update_refills_a_lost_database_on_its_own(make_app):
    """Every page is marked as fetched and unchanged - but the database is
    gone. The next ordinary update has to fetch them again, without anyone
    asking for a full rebuild."""
    wa = make_app(**PLEX)
    bsc = wa.bsc
    bsc.SLEEP_SECONDS = 0
    urls = [f"{SITE}/movie/example-{n}" for n in range(5)]
    now = time.time()
    bsc.URL_STATE_FILE.write_text(json.dumps({u: {"lastmod": "1", "status": "ok", "checked": now} for u in urls}))
    wa.config.CACHE_FILE.write_text('{"movie:1": {"title": "Exam', encoding="utf-8")
    fetched = []

    def extract(url, lastmod):
        fetched.append(url)
        n = url.rsplit("-", 1)[1]
        return {"key": f"movie:{n}", "title": "Example Movie", "score": 50, "imdb_id": None, "slug": "x",
                "media_type": "movie", "url": url, "lastmod": lastmod}, "ok"

    with patch.object(bsc, "get_title_urls", return_value=[(u, "1") for u in urls]), patch.object(bsc, "extract_one", side_effect=extract):
        stats = wa.pipeline.score_sync(slot_reserved=True)
        assert sorted(fetched) == urls and stats["scores_updated"] == 5
        assert len(wa.scores.load_cache()) == 5
        fetched.clear()
        wa.pipeline.score_sync(slot_reserved=True)
        assert fetched == [], "and then it is quiet again"


def test_partly_filled_database_is_completed_but_legacy_entries_cause_no_refetch(make_app):
    wa = make_app(**PLEX)
    bsc = wa.bsc
    bsc.SLEEP_SECONDS = 0
    a, b = f"{SITE}/movie/example-a", f"{SITE}/movie/example-b"
    state = {u: {"lastmod": "1", "status": "ok", "checked": time.time()} for u in (a, b)}
    entry = {"key": "movie:2", "title": "Example Movie", "score": 50, "imdb_id": None, "slug": "x", "media_type": "movie"}

    def run(cache):
        fetched = []
        bsc.URL_STATE_FILE.write_text(json.dumps(state))
        with patch.object(bsc, "get_title_urls", return_value=[(a, "1"), (b, "1")]), \
                patch.object(bsc, "extract_one", side_effect=lambda u, lm: (fetched.append(u), (dict(entry, url=u, lastmod=lm), "ok"))[1]):
            bsc.build_cache(cache)
        return fetched

    assert run({"movie:1": {"score": 1, "url": a, "lastmod": "1"}}) == [b]
    # an entry from a very early version doesn't say which page it came from:
    # then a missing page proves nothing, and nothing is fetched on suspicion
    assert run({"movie:1": {"score": 1}}) == []


def test_state_files_are_written_in_one_step(make_app):
    wa = make_app(**PLEX)
    wa.posters._record_state(wa.config.PUSHED_STATE_FILE, 7, [10, "x"])
    with patch.object(os, "replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            wa.posters._record_state(wa.config.PUSHED_STATE_FILE, 8, [20, "x"])
        with pytest.raises(OSError):
            wa.scores._save_cache({"movie:1": {"score": 1}})
    assert wa.posters._load_state_file(wa.config.PUSHED_STATE_FILE) == {"7": [10, "x"]}
    assert not wa.config.CACHE_FILE.exists() and not [p for p in wa.config.DATA_DIR.iterdir() if p.name.endswith(".tmp")]
