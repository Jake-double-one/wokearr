"""NOTIFY_URL parsing - formats as in Apprise, secrets never in the display text."""
import pytest

import notify


def test_gotify_with_port_and_path():
    t = notify.parse_url("gotifys://push.example.com:8443/gotify/TOKEN123")
    assert t.endpoint == "https://push.example.com:8443/gotify/message"
    assert t.headers["X-Gotify-Key"] == "TOKEN123"
    assert "TOKEN123" not in t.display


def test_ntfy_public_topic_keeps_case():
    t = notify.parse_url("ntfy://MyTopic")
    assert t.endpoint == "https://ntfy.sh/" and t.topic == "MyTopic"
    assert "MyTopic" not in t.display


def test_ntfy_own_server_with_auth():
    t = notify.parse_url("ntfys://user:p%40ss@ntfy.example.com/alerts?token=tk_abc")
    assert t.endpoint == "https://ntfy.example.com/" and t.auth == ("user", "p@ss")
    assert t.headers["Authorization"] == "Bearer tk_abc"
    assert "p@ss" not in t.display and "tk_abc" not in t.display


@pytest.mark.parametrize("url", ["gotify://host", "ntfy://", "pushover://x/y", "https://"])
def test_invalid_urls_rejected(url):
    with pytest.raises(ValueError):
        notify.parse_url(url)


# ------------------------------------------------------------- sending

import json  # noqa: E402
from unittest.mock import MagicMock, patch  # noqa: E402

import requests  # noqa: E402

PLEX = {"PLEX_URL": "http://plex.local:32400", "PLEX_TOKEN": "t" * 20}


def _send(url, **kw):
    response = MagicMock(status_code=200)
    with patch.object(notify.requests, "post", return_value=response) as post:
        ok = notify.send(notify.parse_url(url), "Wokearr", "line 1\nline 2 – ä", **kw)
    return ok, post.call_args


def test_gotify_message_goes_out_with_the_token_in_a_header():
    ok, call = _send("gotify://push.example.com/TOKEN123", high_priority=True)
    assert ok and call.args[0] == "http://push.example.com/message"
    assert call.kwargs["headers"] == {"X-Gotify-Key": "TOKEN123"}
    body = call.kwargs["json"]
    assert body["title"] == "Wokearr" and body["message"] == "line 1\nline 2 – ä" and body["priority"] >= 7
    assert "TOKEN123" not in call.args[0] and "TOKEN123" not in json.dumps(body)
    assert _send("gotify://push.example.com/TOKEN123")[1].kwargs["json"]["priority"] < body["priority"]


def test_ntfy_message_names_the_topic_in_the_body():
    ok, call = _send("ntfys://user:secret@ntfy.example.com/alerts")
    assert ok and call.args[0] == "https://ntfy.example.com/"
    assert call.kwargs["json"]["topic"] == "alerts" and call.kwargs["auth"] == ("user", "secret")


def test_webhook_gets_a_plain_json_post():
    ok, call = _send("https://hooks.example.com/in?x=1", high_priority=True)
    assert ok and call.args[0] == "https://hooks.example.com/in?x=1"
    assert call.kwargs["json"] == {"source": "wokearr", "title": "Wokearr", "message": "line 1\nline 2 – ä", "priority": "high"}
    assert call.kwargs["timeout"]


@pytest.mark.parametrize("failure", [
    requests.ConnectionError("refused"), requests.Timeout("slow"), "http_500",
])
def test_a_failed_notification_is_reported_never_raised(failure, caplog):
    target = notify.parse_url("gotify://push.example.com/TOKEN123")
    if failure == "http_500":
        response = MagicMock(status_code=500, text="server error")
        response.raise_for_status.side_effect = requests.HTTPError(response=response)
        with patch.object(notify.requests, "post", return_value=response):
            assert notify.send(target, "t", "m") is False
    else:
        with patch.object(notify.requests, "post", side_effect=failure):
            assert notify.send(target, "t", "m") is False
    assert "TOKEN123" not in caplog.text


def test_test_command_needs_a_target_and_says_what_is_wrong(monkeypatch):
    monkeypatch.setattr(notify.sys, "argv", ["notify.py"])
    monkeypatch.delenv("NOTIFY_URL", raising=False)
    assert notify.main() == 1
    monkeypatch.setenv("NOTIFY_URL", "pushover://nope")
    assert notify.main() == 1
    monkeypatch.setenv("NOTIFY_URL", "gotify://push.example.com/TOKEN123")
    with patch.object(notify.requests, "post", return_value=MagicMock(status_code=200)) as post:
        assert notify.main() == 0
    assert "NOTIFY_URL works" in post.call_args.kwargs["json"]["message"]
    monkeypatch.setattr(notify.sys, "argv", ["notify.py", "hello", "there"])
    with patch.object(notify.requests, "post", return_value=MagicMock(status_code=200)) as post:
        assert notify.main() == 0
    assert post.call_args.kwargs["json"]["message"] == "hello there"


# ------------------------------------------- what the autopilot reports

def _error(wa, stage="score_sync"):
    return wa.runlog._error_record(stage, requests.ConnectionError("isitwokeornot.com unreachable"))


@pytest.mark.parametrize("notify_on, stats, failed, expect_sent, expect_high", [
    ("error,changes", {"new_titles": ["Example Movie"]}, False, True, False),
    ("error,changes", {"score_changes": [{"title": "Example Show", "old": 10, "new": 20}]}, False, True, False),
    ("error,changes", {}, True, True, True),
    ("error,changes", {"new_titles": ["Example Movie"]}, True, True, True),
    ("error,changes", {"scores_updated": 40, "matched": 7}, False, False, None),   # a quiet run
    ("error", {"new_titles": ["Example Movie"]}, False, False, None),
    ("changes", {}, True, False, None),
    ("changes", {"new_titles": ["Example Movie"]}, True, True, False),
])
def test_autopilot_notifies_about_what_was_asked_for(make_app, notify_on, stats, failed, expect_sent, expect_high):
    wa = make_app(NOTIFY_URL="gotify://push.example.com/TOKEN123", NOTIFY_ON=notify_on, **PLEX)
    with patch.object(wa.pipeline.notify, "send", return_value=True) as send:
        wa.pipeline._notify_run(stats, [_error(wa)] if failed else [])
    assert send.called is expect_sent
    if expect_sent:
        assert send.call_args.kwargs["high_priority"] is expect_high
        message = send.call_args.kwargs["message"]
        for title in stats.get("new_titles", []):
            assert title in message
        for change in stats.get("score_changes", []):
            assert f"{change['title']} {change['old']} → {change['new']}" in message
        assert ("unreachable" in message) is (failed and "error" in notify_on)


def test_long_lists_are_capped_in_the_notification(make_app):
    wa = make_app(NOTIFY_URL="gotify://push.example.com/TOKEN123", **PLEX)
    with patch.object(wa.pipeline.notify, "send", return_value=True) as send:
        wa.pipeline._notify_run({"new_titles": [f"Example Movie {n}" for n in range(25)]}, [])
    message = send.call_args.kwargs["message"]
    assert "Example Movie 9" in message and "Example Movie 10" not in message and "15" in message


def test_nothing_is_sent_without_a_target_and_a_broken_send_changes_nothing(make_app):
    wa = make_app(**PLEX)
    with patch.object(wa.pipeline.notify, "send") as send:
        wa.pipeline._notify_run({"new_titles": ["Example Movie"]}, [])
    assert not send.called
    wa = make_app(NOTIFY_URL="gotify://push.example.com/TOKEN123", **PLEX)
    with patch.object(wa.pipeline.notify, "send", side_effect=RuntimeError("boom")):
        wa.pipeline._notify_run({"new_titles": ["Example Movie"]}, [])   # must not raise


# ----------------------------------------------------- the autopilot run

def test_autopilot_run_is_recorded_and_reported(make_app):
    wa = make_app(NOTIFY_URL="gotify://push.example.com/TOKEN123", **PLEX)
    calls = []
    with patch.object(wa.pipeline, "score_sync", side_effect=lambda **kw: calls.append("score") or {"scores_updated": 3}), \
            patch.object(wa.pipeline, "sync_library", side_effect=lambda **kw: calls.append("sync") or {"matched": 5}), \
            patch.object(wa.pipeline, "push_pending_to_plex", side_effect=lambda **kw: calls.append("push") or
                         {"pushed": 2, "push_failed": 0, "new_titles": ["Example Movie"]}), \
            patch.object(wa.pipeline.notify, "send", return_value=True) as send:
        stats = wa.pipeline.autonomous_sync()
    assert calls == ["score", "sync", "push"] and stats["pushed"] == 2
    run = wa.runlog.load_runs()[-1]
    assert run["trigger"] == "autopilot" and run["matched"] == 5 and "error" not in run
    assert send.called and "Example Movie" in send.call_args.kwargs["message"]


def test_autopilot_keeps_going_without_the_site_but_not_without_plex(make_app):
    wa = make_app(NOTIFY_URL="gotify://push.example.com/TOKEN123", **PLEX)
    with patch.object(wa.pipeline, "score_sync", side_effect=requests.ConnectionError("site down")), \
            patch.object(wa.pipeline, "sync_library", return_value={"matched": 5}), \
            patch.object(wa.pipeline, "push_pending_to_plex", return_value={"pushed": 1, "push_failed": 0}) as push, \
            patch.object(wa.pipeline.notify, "send", return_value=True) as send:
        wa.pipeline.autonomous_sync()
    assert push.called, "new Plex titles still get their badge from the scores already known"
    run = wa.runlog.load_runs()[-1]
    assert run["error"] is True and [e["stage"] for e in run["errors"]] == ["score_sync"]
    assert send.call_args.kwargs["high_priority"] is True

    with patch.object(wa.pipeline, "score_sync", return_value={"scores_updated": 0}), \
            patch.object(wa.pipeline, "sync_library", side_effect=requests.ConnectionError("plex down")), \
            patch.object(wa.pipeline, "push_pending_to_plex") as push, patch.object(wa.pipeline.notify, "send", return_value=True):
        wa.pipeline.autonomous_sync()
    assert not push.called, "no push without the Plex comparison"
    assert [e["stage"] for e in wa.runlog.load_runs()[-1]["errors"]] == ["sync"]


def test_autopilot_waits_for_a_running_job_instead_of_overlapping(make_app):
    wa = make_app(**PLEX)
    order = []
    with patch.object(wa.pipeline, "_run_all_stages", side_effect=lambda log, progress: order.append("run") or ({}, [])):
        import threading
        with wa.pipeline._job_lock:
            worker = threading.Thread(target=wa.pipeline.autonomous_sync)
            worker.start()
            worker.join(timeout=0.2)
            assert worker.is_alive() and order == []
            order.append("job done")
        worker.join(timeout=5)
    assert order == ["job done", "run"]
