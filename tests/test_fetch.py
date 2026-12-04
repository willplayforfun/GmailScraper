"""Unit tests for gmail_scraper.fetch rate-limit handling."""
import base64
import json
import threading
from unittest.mock import MagicMock

import pytest
from googleapiclient.errors import HttpError

import gmail_scraper.fetch as fetch
from gmail_scraper.db import open_db
from gmail_scraper.ratelimit import RateLimitGate


def _rate_limit_error() -> HttpError:
    msg = "User-rate limit exceeded."
    body = {"error": {"code": 403, "message": msg,
                      "errors": [{"reason": "userRateLimitExceeded", "message": msg}]}}
    resp = MagicMock()
    resp.status = 403
    resp.get = lambda k, default=None: None
    return HttpError(resp=resp, content=json.dumps(body).encode())


def _not_found_error() -> HttpError:
    resp = MagicMock()
    resp.status = 404
    resp.reason = "Not Found"
    resp.get = lambda k, default=None: None
    return HttpError(resp=resp, content=b"not found")


class _FakeBatch:
    """Stands in for BatchHttpRequest: calls each callback with a canned result."""

    def __init__(self, outcomes):
        self._outcomes = outcomes
        self._calls = []

    def add(self, request, callback):
        self._calls.append((request, callback))

    def execute(self):
        for request, callback in self._calls:
            outcome = self._outcomes[request]
            if isinstance(outcome, Exception):
                callback(None, None, outcome)
            else:
                callback(None, outcome, None)


def _fake_service(outcomes):
    service = MagicMock()
    service.users().messages().get.side_effect = lambda userId, id, format: id
    service.new_batch_http_request.side_effect = lambda: _FakeBatch(outcomes)
    return service


def _ok_response(mid: str) -> dict:
    raw = b"From: a@example.com\r\nSubject: hi\r\n\r\nbody\r\n"
    return {"id": mid, "threadId": "t1", "labelIds": [],
            "snippet": "body", "sizeEstimate": len(raw), "internalDate": "0",
            "raw": base64.urlsafe_b64encode(raw).decode()}


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "test.db")
    conn = open_db(path)
    conn.executemany("INSERT INTO fetch_queue(id) VALUES (?)",
                     [("ok1",), ("limited1",), ("gone1",)])
    conn.commit()
    conn.close()
    return path


def _queue(db_path):
    conn = open_db(db_path)
    try:
        return {r["id"]: (r["status"], r["attempts"])
                for r in conn.execute("SELECT id, status, attempts FROM fetch_queue")}
    finally:
        conn.close()


def test_rate_limited_message_stays_pending_without_using_an_attempt(db, tmp_path):
    service = _fake_service({
        "ok1": _ok_response("ok1"),
        "limited1": _rate_limit_error(),
        "gone1": _not_found_error(),
    })
    gate = RateLimitGate()

    s, e, rl = fetch._process_batch(service, db, str(tmp_path / "raw"),
                                    ["ok1", "limited1", "gone1"], gate)

    assert (s, e, rl) == (1, 1, 1)
    assert gate.is_tripped()
    q = _queue(db)
    assert q["ok1"] == ("done", 0)
    assert q["limited1"] == ("pending", 0)   # untouched
    assert q["gone1"] == ("pending", 1)      # ordinary error still counts


def test_tripped_gate_skips_batch_without_requests(db, tmp_path):
    service = MagicMock()
    gate = RateLimitGate()
    gate.trip()

    assert fetch._process_batch(service, db, str(tmp_path), ["ok1"], gate) == (0, 0, 0)
    service.new_batch_http_request.assert_not_called()


def test_batch_level_rate_limit_trips_gate(db, tmp_path):
    batch = MagicMock()
    batch.execute.side_effect = _rate_limit_error()
    service = MagicMock()
    service.new_batch_http_request.return_value = batch
    gate = RateLimitGate()

    assert fetch._process_batch(service, db, str(tmp_path), ["ok1", "gone1"], gate) == (0, 0, 2)
    assert gate.is_tripped()
    batch.execute.assert_called_once()
    assert _queue(db)["ok1"] == ("pending", 0)


def test_pause_backs_off_then_caps():
    assert [fetch._pause_seconds(None, n) for n in (1, 2, 3, 4, 5, 6)] == \
        [60, 120, 240, 480, 900, 900]


def test_pause_honours_retry_at(monkeypatch):
    monkeypatch.setattr(fetch.time, "time", lambda: 1000.0)
    assert fetch._pause_seconds(1300.0, 1) == 300 + fetch._PAUSE_MARGIN_S
    assert fetch._pause_seconds(900.0, 1) == fetch._PAUSE_MARGIN_S


def test_run_fetch_pauses_everything_then_resumes(db, tmp_path, monkeypatch):
    """First round is rate-limited: no further batches are sent until after the pause."""
    events = []
    rounds = {"n": 0}

    def fake_process(service, db_path, raw_dir, chunk, gate):
        if gate.is_tripped():
            events.append(("skipped", tuple(chunk)))
            return 0, 0, 0
        events.append(("sent", tuple(chunk)))
        rounds["n"] += 1
        conn = open_db(db_path)
        if rounds["n"] == 1:
            gate.trip(None)
            conn.close()
            return 0, 0, len(chunk)
        for mid in chunk:
            fetch._mark_done(conn, mid)
        conn.commit()
        conn.close()
        return len(chunk), 0, 0

    pauses = []
    monkeypatch.setattr(fetch, "load_credentials", lambda d: None)
    monkeypatch.setattr(fetch, "build", lambda *a, **k: None)
    monkeypatch.setattr(fetch, "_process_batch", fake_process)
    monkeypatch.setattr(fetch, "_wait", lambda stop, s: (pauses.append(s), events.append(("pause", s))))
    monkeypatch.setattr(fetch, "_SHUTDOWN", False)

    fetch.run_fetch(str(tmp_path), db, str(tmp_path / "raw"),
                    batch_size=1, max_concurrency=1, stop_event=threading.Event())

    assert pauses == [60.0]
    pause_at = events.index(("pause", 60.0))
    assert all(kind != "sent" for kind, _ in events[1:pause_at])
    assert all(status == "done" for status, _ in _queue(db).values())


def _patch_run(monkeypatch, fake_process):
    waits = []
    monkeypatch.setattr(fetch, "load_credentials", lambda d: None)
    monkeypatch.setattr(fetch, "build", lambda *a, **k: None)
    monkeypatch.setattr(fetch, "_process_batch", fake_process)
    monkeypatch.setattr(fetch, "_wait", lambda stop, s: waits.append(s))
    monkeypatch.setattr(fetch, "_SHUTDOWN", False)
    return waits


def test_run_fetch_backs_off_then_gives_up_when_batches_keep_failing(db, tmp_path, monkeypatch):
    calls = {"n": 0}

    def failing(service, db_path, raw_dir, chunk, gate):
        calls["n"] += 1
        raise OSError("network is unreachable")

    waits = _patch_run(monkeypatch, failing)
    with pytest.raises(RuntimeError, match="network is unreachable"):
        fetch.run_fetch(str(tmp_path), db, str(tmp_path / "raw"),
                        batch_size=3, max_concurrency=1, stop_event=threading.Event())

    assert waits == [5, 10, 20, 40]
    assert calls["n"] == 5
    assert all(v == ("pending", 0) for v in _queue(db).values())


def test_run_fetch_failure_count_resets_after_success(db, tmp_path, monkeypatch):
    """A round that fails, then one that partly succeeds, then one that fails:
    the second failed round waits 5s again rather than 10s."""
    state = {"mode": "fail"}

    def flaky(service, db_path, raw_dir, chunk, gate):
        if state["mode"] in ("fail", "fail_again"):
            raise OSError("blip")
        conn = open_db(db_path)
        fetch._mark_done(conn, chunk[0])
        conn.commit()
        conn.close()
        if state["mode"] == "ok_once":
            state["mode"] = "fail_again"   # rest of this round and next round fail
        return 1, 0, 0

    waits = _patch_run(monkeypatch, flaky)
    next_mode = {"fail": "ok_once", "fail_again": "ok"}
    monkeypatch.setattr(fetch, "_wait", lambda stop, s: (
        waits.append(s), state.update(mode=next_mode[state["mode"]])))

    fetch.run_fetch(str(tmp_path), db, str(tmp_path / "raw"),
                    batch_size=1, max_concurrency=1, stop_event=threading.Event())
    assert waits == [5, 5]
    assert all(status == "done" for status, _ in _queue(db).values())


def test_run_fetch_logs_progress_after_rate_limit_pause(db, tmp_path, monkeypatch, caplog):
    rounds = {"n": 0}

    def limited_once(service, db_path, raw_dir, chunk, gate):
        if gate.is_tripped():
            return 0, 0, 0
        rounds["n"] += 1
        if rounds["n"] == 1:
            gate.trip(None)
            return 0, 0, len(chunk)
        conn = open_db(db_path)
        for mid in chunk:
            fetch._mark_done(conn, mid)
        conn.commit()
        conn.close()
        return len(chunk), 0, 0

    _patch_run(monkeypatch, limited_once)
    with caplog.at_level("INFO", logger="gmail_scraper.fetch"):
        fetch.run_fetch(str(tmp_path), db, str(tmp_path / "raw"),
                        batch_size=1, max_concurrency=1, progress_every=10_000,
                        stop_event=threading.Event())

    msgs = [r.getMessage() for r in caplog.records]
    resumed = msgs.index("Rate limit pause over — resuming downloads")
    assert msgs[resumed + 1].startswith("Downloaded ")
    assert hasattr(caplog.records[resumed + 1], "pending")
