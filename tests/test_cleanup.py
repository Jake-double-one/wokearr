"""Removing old poster uploads from Plex - the one job that deletes
something there. Only uploads go, never the selected poster, never an
agent's."""
import time
from unittest.mock import MagicMock, patch

import pytest

from conftest import CSRF

PLEX = {"PLEX_URL": "http://plex.local:32400", "PLEX_TOKEN": "t" * 20, "LIBRARY_SECTIONS": "Filme"}


def _poster(key, selected=False, fails=False):
    poster = MagicMock(key=key, selected=selected)
    if fails:
        poster.delete.side_effect = RuntimeError("plex said no")
    return poster


def _item(rating_key, posters, title="Example Movie", kind="movie"):
    item = MagicMock(ratingKey=rating_key, type=kind, parentTitle=None)
    item.title = title
    if isinstance(posters, Exception):
        item.posters.side_effect = posters
    else:
        item.posters.return_value = posters
    return item


@pytest.fixture
def wa(make_app):
    return make_app(**PLEX)


def test_only_unselected_uploads_are_deleted(wa):
    selected_upload = _poster("upload://posters/aaa", selected=True)
    old_upload = _poster("upload://posters/bbb")
    encoded_upload = _poster("/library/metadata/1/file?url=upload%3A%2F%2Fposters%2Fccc")
    agent = _poster("https://image.tmdb.org/t/p/original/x.jpg")
    internal = _poster("metadata://posters/tv.plex.agents.movie_abc")
    selected_agent = _poster("https://image.tmdb.org/t/p/original/y.jpg", selected=True)
    item = _item(1, [selected_upload, old_upload, encoded_upload, agent, internal, selected_agent])
    assert wa.plexlib.cleanup_old_uploaded_posters(MagicMock(), item) == 2
    assert old_upload.delete.called and encoded_upload.delete.called
    for kept in (selected_upload, agent, internal, selected_agent):
        assert not kept.delete.called


def test_a_poster_without_a_key_is_never_deleted(wa):
    odd = [MagicMock(key=None, selected=False), MagicMock(key="", selected=False), MagicMock(spec=[])]
    assert wa.plexlib.cleanup_old_uploaded_posters(MagicMock(), _item(1, odd)) == 0
    assert not odd[0].delete.called and not odd[1].delete.called


def test_one_failed_deletion_does_not_stop_the_others(wa):
    failing, fine = _poster("upload://posters/a", fails=True), _poster("upload://posters/b")
    assert wa.plexlib.cleanup_old_uploaded_posters(MagicMock(), _item(1, [failing, fine])) == 1
    assert fine.delete.called


def test_posters_that_cannot_be_listed_mean_nothing_is_deleted(wa):
    assert wa.plexlib.cleanup_old_uploaded_posters(MagicMock(), _item(1, RuntimeError("timeout"))) == 0


def _wait(wa, job_id):
    for _ in range(300):
        if wa.JOBS[job_id]["state"] != "running":
            return wa.JOBS[job_id]
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_cleanup_job_walks_every_title_and_every_season(wa):
    movie = _item(1, [_poster("upload://posters/m1"), _poster("upload://posters/m2", selected=True)])
    show = _item(2, [_poster("upload://posters/s1")], title="Example Show", kind="show")
    season = _item(3, [_poster("upload://posters/x1"), _poster("upload://posters/x2"), _poster("https://image.tmdb.org/a.jpg")],
                   title="Season 1", kind="season")
    broken = _item(4, RuntimeError("gone"))
    library = {"1": (movie, "movie"), "2": (show, "tv"), "4": (broken, "movie")}
    with patch.object(wa.plexlib, "get_plex", return_value=MagicMock()), patch.object(wa.plexlib, "_current_library_items", return_value=library), \
            patch.object(wa.plexlib, "_seasons_for_show", side_effect=lambda it: [season] if it is show else []):
        response = wa.app.test_client().post("/api/cleanup-posters", headers=CSRF)
        assert response.status_code == 200
        job = _wait(wa, response.get_json()["job_id"])
    assert job["state"] == "done" and job["progress"] == [4, 4]
    run = wa.runlog.load_runs()[-1]
    assert run["trigger"] == "cleanup" and run["plex_posters_removed"] == 4


def test_cleanup_job_needs_plex_and_the_request_header(make_app):
    assert make_app().app.test_client().post("/api/cleanup-posters", headers=CSRF).status_code == 400
    assert make_app(**PLEX).app.test_client().post("/api/cleanup-posters").status_code == 403


def test_push_cleans_up_after_itself_only_when_enabled(make_app):
    for setting, expected in (("true", True), ("false", False)):
        wa = make_app(CLEANUP_OLD_POSTERS=setting, **PLEX)
        item = _item(1, [])
        (wa.config.ORIGINALS_DIR / "1.jpg").write_bytes(b"x")
        with patch.object(wa.posters, "render_branded_image", return_value=wa.config.BRANDED_DIR / "1.jpg"), \
                patch.object(wa.plexlib, "cleanup_old_uploaded_posters") as cleanup:
            wa.posters.push_to_plex(MagicMock(), item, {"score": 50})
        assert item.uploadPoster.called and cleanup.called is expected
        assert wa.posters._load_state_file(wa.config.PUSHED_STATE_FILE)["1"][0] == 50
