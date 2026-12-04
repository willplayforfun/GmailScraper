"""Unit tests for gmail_scraper.ratelimit."""
import pytest
from unittest.mock import MagicMock, patch

from googleapiclient.errors import HttpError

from gmail_scraper.ratelimit import is_retryable, with_backoff


def _make_http_error(status: int, retry_after: str | None = None) -> HttpError:
    resp = MagicMock()
    resp.status = status
    resp.get = lambda k, default=None: retry_after if k == "retry-after" else default
    return HttpError(resp=resp, content=b"error")


def test_429_is_retryable():
    exc = _make_http_error(429)
    retryable, retry_after = is_retryable(exc)
    assert retryable is True
    assert retry_after is None


def test_retry_after_honored():
    exc = _make_http_error(429, retry_after="5")
    retryable, retry_after = is_retryable(exc)
    assert retryable is True
    assert retry_after == 5.0


def test_404_not_retryable():
    exc = _make_http_error(404)
    retryable, _ = is_retryable(exc)
    assert retryable is False


def test_non_http_error_not_retryable():
    retryable, _ = is_retryable(ValueError("bad"))
    assert retryable is False


def test_with_backoff_succeeds_on_first_try():
    fn = MagicMock(return_value=42)
    result = with_backoff(fn)
    assert result == 42
    fn.assert_called_once()


def test_with_backoff_retries_then_succeeds():
    exc = _make_http_error(429)
    fn = MagicMock(side_effect=[exc, exc, 99])
    with patch("gmail_scraper.ratelimit.time.sleep"):
        result = with_backoff(fn)
    assert result == 99
    assert fn.call_count == 3


def test_with_backoff_raises_after_max_attempts():
    exc = _make_http_error(500)
    fn = MagicMock(side_effect=exc)
    with patch("gmail_scraper.ratelimit.time.sleep"):
        with pytest.raises(HttpError):
            with_backoff(fn)
    assert fn.call_count == 5


# ── rate-limit detection ──────────────────────────────────────────────────────

import json
import time

from gmail_scraper.ratelimit import RateLimitGate, rate_limit_info


def _google_error(status: int, reason: str, message: str,
                  retry_after: str | None = None) -> HttpError:
    body = {"error": {"code": status, "message": message,
                      "errors": [{"reason": reason, "message": message}]}}
    resp = MagicMock()
    resp.status = status
    resp.reason = "Forbidden"
    resp.get = lambda k, default=None: retry_after if k == "retry-after" else default
    return HttpError(resp=resp, content=json.dumps(body).encode())


def test_403_user_rate_limit_detected():
    exc = _google_error(403, "userRateLimitExceeded", "User-rate limit exceeded.")
    info = rate_limit_info(exc)
    assert info is not None
    assert info.retry_at is None


def test_403_rate_limit_exceeded_reason_detected():
    exc = _google_error(403, "rateLimitExceeded", "Rate Limit Exceeded")
    assert rate_limit_info(exc) is not None


def test_403_permission_error_is_not_rate_limit():
    exc = _google_error(403, "insufficientPermissions", "Insufficient Permission")
    assert rate_limit_info(exc) is None


def test_403_without_body_is_not_rate_limit():
    assert rate_limit_info(_make_http_error(403)) is None


def test_429_is_rate_limit():
    assert rate_limit_info(_make_http_error(429)) is not None


def test_non_http_error_is_not_rate_limit():
    assert rate_limit_info(ValueError("x")) is None


def test_retry_after_time_parsed_from_message():
    exc = _google_error(
        403, "userRateLimitExceeded",
        "User-rate limit exceeded.  Retry after 2030-01-02T03:04:05.000Z",
    )
    info = rate_limit_info(exc)
    assert info.retry_at == pytest.approx(1893553445.0)


def test_retry_after_header_seconds():
    exc = _google_error(429, "rateLimitExceeded", "Too many requests", retry_after="30")
    info = rate_limit_info(exc)
    assert info.retry_at == pytest.approx(time.time() + 30, abs=2)


def test_gate_keeps_latest_retry_at_and_resets():
    gate = RateLimitGate()
    assert gate.reset() == (False, None)
    gate.trip(100.0)
    gate.trip(None)
    gate.trip(50.0)
    assert gate.is_tripped()
    assert gate.reset() == (True, 100.0)
    assert not gate.is_tripped()


def test_with_backoff_raises_rate_limit_immediately_when_asked():
    exc = _make_http_error(429)
    fn = MagicMock(side_effect=[exc, 1])
    with patch("gmail_scraper.ratelimit.time.sleep") as sleep:
        with pytest.raises(HttpError):
            with_backoff(fn, retry_rate_limits=False)
    assert fn.call_count == 1
    sleep.assert_not_called()


# ── is_retryable / with_backoff with rate limits ──────────────────────────────

def test_403_rate_limit_is_retryable():
    exc = _google_error(403, "userRateLimitExceeded", "User-rate limit exceeded.")
    assert is_retryable(exc) == (True, None)


def test_403_permission_error_not_retryable():
    exc = _google_error(403, "insufficientPermissions", "Insufficient Permission")
    assert is_retryable(exc) == (False, None)


def test_http_date_retry_after_does_not_crash():
    import email.utils
    when = email.utils.formatdate(time.time() + 120, usegmt=True)
    exc = _make_http_error(503, retry_after=when)
    retryable, retry_after = is_retryable(exc)
    assert retryable is True
    assert retry_after == pytest.approx(120, abs=3)


def test_with_backoff_waits_longer_for_rate_limits():
    exc = _google_error(403, "rateLimitExceeded", "Rate Limit Exceeded")
    fn = MagicMock(side_effect=[exc, exc, exc, exc, "ok"])
    with patch("gmail_scraper.ratelimit.time.sleep") as sleep:
        assert with_backoff(fn) == "ok"
    assert [c.args[0] for c in sleep.call_args_list] == [15, 30, 60, 60]


def test_with_backoff_short_waits_for_server_errors():
    exc = _make_http_error(503)
    fn = MagicMock(side_effect=[exc, exc, "ok"])
    with patch("gmail_scraper.ratelimit.time.sleep") as sleep:
        assert with_backoff(fn) == "ok"
    assert [c.args[0] for c in sleep.call_args_list] == [1, 2]
