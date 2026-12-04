"""Tests for re-queueing and summarizing failed downloads."""
import pytest

from gmail_scraper.db import open_db, requeue_errors
from gmail_scraper.errors import group_by_reason, load_failed, summarize_error

RATE_LIMIT = (
    '<HttpError 403 when requesting https://gmail.googleapis.com/gmail/v1/users/me/'
    'messages/MSGID?format=raw&alt=json returned "Quota exceeded for quota metric '
    "'Total Query Cost' and limit 'Units per minute per user'.\". Details: "
    "\"[{'message': 'Quota exceeded', 'domain': 'usageLimits', "
    "'reason': 'rateLimitExceeded'}]\">"
)
NOT_FOUND = '<HttpError 404 "Not Found">'


@pytest.fixture
def conn(tmp_path):
    c = open_db(str(tmp_path / "t.db"))
    c.executemany(
        "INSERT INTO fetch_queue(id, status, error, attempts, updated_at) VALUES (?,?,?,?,?)",
        [
            ("a1", "error", RATE_LIMIT.replace("MSGID", "a1"), 5, 200),
            ("a2", "error", RATE_LIMIT.replace("MSGID", "a2"), 5, 100),
            ("b1", "error", NOT_FOUND, 5, 300),
            ("c1", "pending", NOT_FOUND, 2, 50),
            ("d1", "done", None, 0, 10),
        ],
    )
    c.commit()
    yield c
    c.close()


def test_summarize_http_error_with_details():
    s = summarize_error(RATE_LIMIT.replace("MSGID", "x"))
    assert s.startswith("HTTP 403 rateLimitExceeded: Quota exceeded for quota metric")
    assert "x?format" not in s   # message ID / URL stripped so errors group


def test_summarize_short_http_error():
    assert summarize_error(NOT_FOUND) == "HTTP 404: Not Found"


def test_summarize_plain_error_uses_first_line():
    assert summarize_error("FOREIGN KEY constraint failed\nmore") == "FOREIGN KEY constraint failed"


def test_summarize_empty():
    assert summarize_error(None) == "(no error recorded)"
    assert summarize_error("  ") == "(no error recorded)"


def test_summarize_truncates_long_errors():
    assert len(summarize_error("x" * 1000)) == 300


def test_load_failed_only_error_rows_newest_first(conn):
    failed = load_failed(conn)
    assert [f.msg_id for f in failed] == ["b1", "a1", "a2"]
    assert failed[0].attempts == 5


def test_group_by_reason_counts_most_common_first(conn):
    groups = group_by_reason(load_failed(conn))
    assert [n for _, n in groups] == [2, 1]
    assert groups[0][0].startswith("HTTP 403 rateLimitExceeded")
    assert groups[1][0] == "HTTP 404: Not Found"


def test_requeue_errors_resets_only_error_rows(conn):
    assert requeue_errors(conn) == 3
    rows = {r["id"]: (r["status"], r["attempts"], r["error"])
            for r in conn.execute("SELECT id, status, attempts, error FROM fetch_queue")}
    for mid in ("a1", "a2", "b1"):
        assert rows[mid] == ("pending", 0, None)
    assert rows["c1"] == ("pending", 2, NOT_FOUND)   # untouched
    assert rows["d1"][0] == "done"
    assert requeue_errors(conn) == 0


@pytest.mark.parametrize("folder", ["Mail #2", "what?", "100% done", "plain"])
def test_open_readonly_handles_special_characters(tmp_path, folder):
    from gmail_scraper.errors import open_readonly
    d = tmp_path / folder
    d.mkdir()
    rw = open_db(str(d / "gmail.sqlite"))
    rw.execute("INSERT INTO fetch_queue(id, status, error, attempts) VALUES ('x', 'error', 'boom', 5)")
    rw.commit()
    rw.close()

    ro = open_readonly(str(d / "gmail.sqlite"))
    try:
        assert [f.msg_id for f in load_failed(ro)] == ["x"]
        with pytest.raises(Exception):
            ro.execute("DELETE FROM fetch_queue")
    finally:
        ro.close()
