"""
Everything that talks to Gmail goes through here: the cleaner's own sign-in, and
a request wrapper that waits out rate limits and can be paused or cancelled.

Quota (checked against the API reference, December 2026): 6,000 units a minute
per user. batchModify 50 (up to 1,000 ids), modify 5,
labels.list 1, labels.create 5, getProfile 1.
"""
import threading
import time
from pathlib import Path
from typing import Callable

from googleapiclient.errors import HttpError

from common import auth
from common.ratelimit import rate_limit_info, with_backoff

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
TOKEN_NAME = "cleaner_token.json"

_PAUSE_START_S = 60.0
_PAUSE_CAP_S = 15 * 60.0
_MAX_PAUSES = 8
_NETWORK_WAITS_S = (2.0, 8.0, 30.0)

Report = Callable[[str, int, int], None]   # (what is happening, done, total; 0 = unknown)


class ApplyError(Exception):
    """Apply or undo can't go ahead. The message is for the user."""


class Cancelled(ApplyError):
    def __init__(self) -> None:
        super().__init__("Cancelled.")


def connect(config_dir: Path):
    """A Gmail service using cleaner_token.json, signing in through the browser if needed."""
    import google_auth_httplib2
    from google.auth.exceptions import TransportError
    from googleapiclient.discovery import build
    from googleapiclient.http import HttpRequest, build_http

    try:
        creds = auth.load_credentials(config_dir, SCOPES, TOKEN_NAME)
    except TransportError as exc:   # offline: signing in again wouldn't help
        raise ApplyError(f"Couldn't reach Google: {exc}") from exc
    except Exception as exc:   # no token, or one that has expired or been revoked
        if not (Path(config_dir) / "credentials.json").exists():
            raise ApplyError(f"There is no credentials.json in {config_dir}.") from exc
        creds = auth.authorize(config_dir, timeout_seconds=300, scopes=SCOPES,
                               token_name=TOKEN_NAME)
    # httplib2 isn't thread-safe: each thread that sends requests gets its own connection
    local = threading.local()

    def request(_shared, *args, **kwargs):
        if not hasattr(local, "http"):
            local.http = google_auth_httplib2.AuthorizedHttp(creds, http=build_http())
        return HttpRequest(local.http, *args, **kwargs)

    return build("gmail", "v1", credentials=creds, cache_discovery=False,
                 requestBuilder=request)


class Caller:
    """Sends requests, waiting out rate limits until told to stop. Threads may share one."""

    def __init__(self, stop: threading.Event | None = None, report: Report | None = None,
                 pause: threading.Event | None = None,
                 held: threading.Event | None = None) -> None:
        self.stop = stop or threading.Event()
        self.pause = pause or threading.Event()   # holds before the next request while set
        self.held = held or threading.Event()     # set while paused with nothing in flight
        self.report: Report = report or (lambda *_: None)
        self._lock = threading.Lock()
        self._in_flight = 0

    def _count(self, change: int) -> None:
        with self._lock:
            self._in_flight += change
            if self._in_flight == 0 and self.pause.is_set():
                self.held.set()

    def check(self) -> None:
        while self.pause.is_set() and not self.stop.is_set():
            self._count(0)
            self.stop.wait(timeout=0.05)
        self.held.clear()
        if self.stop.is_set():
            raise Cancelled()

    def wait(self, seconds: float) -> None:
        """Between requests, so a pause asked for meanwhile has already taken hold."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if self.pause.is_set():
                self._count(0)
            if self.stop.wait(timeout=min(left, 0.05)):
                raise Cancelled()

    def __call__(self, request: Callable, label: str):
        """request() builds a fresh request object; returns its executed response."""
        pauses = failures = 0
        while True:
            self.check()
            try:
                self._count(1)
                try:
                    return with_backoff(lambda: request().execute(), label=label,
                                        retry_rate_limits=False)
                finally:
                    self._count(-1)
            except HttpError as exc:
                limited = rate_limit_info(exc)
                if limited is None:
                    raise
                pauses += 1
                if pauses > _MAX_PAUSES:
                    raise ApplyError("Gmail's rate limit hasn't cleared. Try again later.") from exc
                if limited.retry_at is not None:
                    seconds = max(limited.retry_at - time.time(), 0.0) + 2
                else:
                    seconds = min(_PAUSE_START_S * 2 ** (pauses - 1), _PAUSE_CAP_S)
                self.report(f"Rate limited by Gmail: waiting {seconds:.0f} s", 0, 0)
                self.wait(seconds)
            except Exception as exc:   # the network, or signing in
                if failures >= len(_NETWORK_WAITS_S):
                    raise ApplyError(f"Couldn't reach Gmail: {exc}") from exc
                self.wait(_NETWORK_WAITS_S[failures])
                failures += 1


def list_labels(service, call: Caller) -> list[dict]:
    return call(lambda: service.users().labels().list(userId="me"), "labels.list").get("labels", [])


def account_of(service, call: Caller) -> str:
    profile = call(lambda: service.users().getProfile(userId="me"), "getProfile")
    email = profile.get("emailAddress")
    if not email:
        raise ApplyError("Gmail didn't say which account is signed in.")
    return email
