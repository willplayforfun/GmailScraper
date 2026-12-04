"""Read failed downloads from the fetch queue and summarize why they failed."""
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

# str(HttpError) looks like:
#   <HttpError 403 when requesting https://... returned "Quota exceeded ...". Details: "[{... 'reason': 'rateLimitExceeded'}]">
#   <HttpError 404 "Not Found">
_HTTP_ERROR_RE = re.compile(
    r'<HttpError (?P<status>\d+)(?: when requesting \S+ returned)? "(?P<message>.*?)"(?:\. Details: |>)',
    re.DOTALL,
)
_REASON_CODE_RE = re.compile(r"'reason': '(\w+)'")
_MAX_REASON_LEN = 300


@dataclass
class FailedMessage:
    msg_id: str
    attempts: int
    updated_at: int | None
    reason: str       # short, groupable summary
    error: str        # full stored error text


def summarize_error(error: str | None) -> str:
    """Turn a stored error string into a short reason that groups well."""
    if not error or not error.strip():
        return "(no error recorded)"
    match = _HTTP_ERROR_RE.search(error)
    if match:
        status = match.group("status")
        message = match.group("message").strip().rstrip(".")
        code = _REASON_CODE_RE.search(error)
        prefix = f"HTTP {status}" + (f" {code.group(1)}" if code else "")
        summary = f"{prefix}: {message}" if message else prefix
    else:
        summary = error.strip().splitlines()[0]
    if len(summary) > _MAX_REASON_LEN:
        summary = summary[: _MAX_REASON_LEN - 1] + "…"
    return summary


def open_readonly(db_path: str) -> sqlite3.Connection:
    """
    Open the database read-only. as_uri() percent-encodes characters such as
    #, ? and % that would otherwise break a file: URI, and handles Windows
    drive paths.
    """
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def load_failed(conn: sqlite3.Connection) -> list[FailedMessage]:
    """Every message that has given up ('error'), most recently tried first."""
    rows = conn.execute(
        "SELECT id, attempts, updated_at, error FROM fetch_queue "
        "WHERE status='error' ORDER BY updated_at DESC, id"
    ).fetchall()
    return [
        FailedMessage(
            msg_id=r[0], attempts=r[1], updated_at=r[2],
            reason=summarize_error(r[3]), error=r[3] or "",
        )
        for r in rows
    ]


def group_by_reason(failed: list[FailedMessage]) -> list[tuple[str, int]]:
    """[(reason, count)], most common first."""
    counts: dict[str, int] = {}
    for f in failed:
        counts[f.reason] = counts.get(f.reason, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
