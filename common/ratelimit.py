"""Exponential backoff and rate-limit detection helpers for the Gmail API."""
import email.utils
import json
import logging
import re
import threading
import time
from datetime import datetime
from typing import Callable, TypeVar

from googleapiclient.errors import HttpError

logger = logging.getLogger(__name__)

T = TypeVar("T")

_BACKOFF_START = 1.0
_BACKOFF_CAP = 60.0
_MAX_ATTEMPTS = 5
_RATE_LIMIT_BACKOFF_START = 15.0

# Error reasons Gmail/Google APIs use for rate and quota limits. Gmail reports
# per-user limits as 403 (not 429), e.g. "User-rate limit exceeded".
_RATE_LIMIT_REASONS = {
    "ratelimitexceeded",
    "userratelimitexceeded",
    "quotaexceeded",
    "dailylimitexceeded",
    "rate_limit_exceeded",
    "resource_exhausted",
}
# Gmail sometimes says when the limit clears: "Retry after 2026-12-04T10:15:00.000Z"
_RETRY_AFTER_RE = re.compile(r"retry after (\d{4}-\d{2}-\d{2}T[0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)",
                             re.IGNORECASE)


def _error_reasons(exc: HttpError) -> tuple[set[str], str]:
    """Return (lower-cased reason codes, message) from a Google API error body."""
    reasons: set[str] = set()
    message = getattr(exc, "reason", "")
    if not isinstance(message, str):
        message = ""
    try:
        data = json.loads(exc.content.decode("utf-8"))
    except (ValueError, AttributeError, UnicodeDecodeError):
        return reasons, message
    if isinstance(data, list) and data:
        data = data[0]
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return reasons, message
    if isinstance(err.get("message"), str):
        message = err["message"]
    if isinstance(err.get("status"), str):
        reasons.add(err["status"].lower())
    for key in ("errors", "details"):
        for item in err.get(key) or []:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reasons.add(item["reason"].lower())
    return reasons, message


def _retry_after_seconds(exc: HttpError, message: str = "") -> float | None:
    """
    Seconds the server says to wait, from a Retry-After header (seconds or an
    HTTP date) or Gmail's "Retry after <time>" message. None if not given.
    """
    header = None
    try:
        header = exc.resp.get("retry-after")
    except AttributeError:
        pass
    if header:
        try:
            return max(float(header), 0.0)
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(header).timestamp()
                return max(when - time.time(), 0.0)
            except (TypeError, ValueError):
                pass
    match = _RETRY_AFTER_RE.search(message or "")
    if match:
        try:
            when = datetime.fromisoformat(match.group(1).replace("Z", "+00:00")).timestamp()
            return max(when - time.time(), 0.0)
        except ValueError:
            pass
    return None


def _retry_at(exc: HttpError, message: str) -> float | None:
    """Epoch time the server says to retry at, or None if it didn't say."""
    seconds = _retry_after_seconds(exc, message)
    return None if seconds is None else time.time() + seconds


class RateLimited:
    """Details of a rate-limit error. `retry_at` is epoch seconds, or None if unknown."""

    def __init__(self, retry_at: float | None) -> None:
        self.retry_at = retry_at


def rate_limit_info(exc: BaseException) -> RateLimited | None:
    """Return RateLimited if exc is a 429, or a 403 caused by a rate/quota limit."""
    if not isinstance(exc, HttpError):
        return None
    status = exc.resp.status
    if status not in (403, 429):
        return None
    reasons, message = _error_reasons(exc)
    if status == 403 and not (
        reasons & _RATE_LIMIT_REASONS or "rate limit exceeded" in message.lower()
    ):
        return None  # a real permission error
    return RateLimited(_retry_at(exc, message))


class RateLimitGate:
    """
    Shared by all fetch threads. The first rate-limited request trips it; every
    other thread then stops sending requests until the fetch loop has paused.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tripped = False
        self._retry_at: float | None = None

    def trip(self, retry_at: float | None = None) -> None:
        with self._lock:
            self._tripped = True
            if retry_at is not None:
                self._retry_at = max(self._retry_at or 0.0, retry_at)

    def is_tripped(self) -> bool:
        with self._lock:
            return self._tripped

    def reset(self) -> tuple[bool, float | None]:
        """Clear the gate. Returns (was_tripped, latest retry_at seen)."""
        with self._lock:
            state = (self._tripped, self._retry_at)
            self._tripped = False
            self._retry_at = None
            return state


def is_retryable(exc: Exception) -> tuple[bool, float | None]:
    """Return (should_retry, retry_after_seconds_or_None)."""
    if not isinstance(exc, HttpError):
        return False, None
    if exc.resp.status in (500, 502, 503, 504) or rate_limit_info(exc):
        _, message = _error_reasons(exc)
        return True, _retry_after_seconds(exc, message)
    return False, None


def with_backoff(fn: Callable[[], T], label: str = "",
                 retry_rate_limits: bool = True) -> T:
    """
    Call fn() with exponential backoff on retryable errors.
    Raises on the 5th consecutive failure. With retry_rate_limits=False,
    rate-limit errors are raised at once so the caller can pause instead.
    """
    delay = _BACKOFF_START
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            return fn()
        except Exception as exc:
            if not retry_rate_limits and rate_limit_info(exc):
                raise
            retryable, retry_after = is_retryable(exc)
            if not retryable or attempt == _MAX_ATTEMPTS:
                raise
            if retry_after is not None:
                sleep_for = retry_after
            elif rate_limit_info(exc):
                # Per-minute quotas need longer waits: 15, 30, 60, 60 s
                sleep_for = min(_RATE_LIMIT_BACKOFF_START * 2 ** (attempt - 1), _BACKOFF_CAP)
            else:
                sleep_for = min(delay, _BACKOFF_CAP)
            logger.warning(
                "%s failed (%s) — retrying in %.0fs, attempt %d of %d",
                label or "Request",
                "rate limit exceeded" if rate_limit_info(exc) else f"HTTP {exc.resp.status}",
                sleep_for, attempt + 1, _MAX_ATTEMPTS,
                extra={"label": label, "attempt": attempt, "sleep_s": sleep_for, "error": str(exc)},
            )
            time.sleep(sleep_for)
            delay = min(delay * 2, _BACKOFF_CAP)
    # unreachable
    raise RuntimeError("with_backoff: exhausted retries")
