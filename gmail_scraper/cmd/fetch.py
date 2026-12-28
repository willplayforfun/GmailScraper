"""
Phase 2: fetch pending messages from Gmail, write .eml files, populate DB.

Concurrency model: a ThreadPoolExecutor submits batches of up to BATCH_SIZE
requests. Each worker calls BatchHttpRequest.execute() (one HTTPS round trip
per batch). MAX_CONCURRENCY controls how many batches fly at once.
"""
import base64
import logging
import os
import signal
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from googleapiclient.discovery import build

from common.auth import load_credentials
from common.db import open_db
from common.ratelimit import RateLimitGate, rate_limit_info, with_backoff

from .parse import parse_eml
from .storage import write_eml

logger = logging.getLogger(__name__)

_SHUTDOWN = False


def _handle_signal(signum, frame):
    global _SHUTDOWN
    logger.info("Shutdown signal received — finishing in-flight batch then exiting")
    _SHUTDOWN = True


signal.signal(signal.SIGTERM, _handle_signal)
signal.signal(signal.SIGINT, _handle_signal)


def _fetch_pending_ids(conn: sqlite3.Connection, limit: int = 5000) -> list[str]:
    rows = conn.execute(
        "SELECT id FROM fetch_queue WHERE status = 'pending' AND attempts < 5 LIMIT ?",
        (limit,),
    ).fetchall()
    return [r["id"] for r in rows]


def _mark_done(conn: sqlite3.Connection, msg_id: str) -> None:
    conn.execute(
        "UPDATE fetch_queue SET status='done', updated_at=? WHERE id=?",
        (int(time.time()), msg_id),
    )


def _mark_error(conn: sqlite3.Connection, msg_id: str, error: str, attempts: int) -> None:
    new_status = "error" if attempts >= 5 else "pending"
    conn.execute(
        "UPDATE fetch_queue SET status=?, error=?, attempts=?, updated_at=? WHERE id=?",
        (new_status, error[:2000], attempts, int(time.time()), msg_id),
    )


def _insert_message(conn: sqlite3.Connection, row: dict[str, Any], raw_path: str) -> None:
    label_ids: list[str] = row.pop("label_ids", [])
    row["raw_path"] = raw_path

    cols = ", ".join(row.keys())
    placeholders = ", ".join("?" * len(row))
    conn.execute(
        f"INSERT OR REPLACE INTO messages({cols}) VALUES ({placeholders})",
        list(row.values()),
    )
    if label_ids:
        conn.executemany(
            "INSERT OR IGNORE INTO message_labels(message_id, label_id) VALUES (?, ?)",
            [(row["id"], lid) for lid in label_ids],
        )


def _process_batch(
    service,
    db_path: str,
    raw_dir: str,
    msg_ids: list[str],
    gate: RateLimitGate,
) -> tuple[int, int, int]:
    """
    Issue a BatchHttpRequest for msg_ids, write .eml files, insert rows.
    Returns (success_count, error_count, rate_limited_count).
    Each call opens its own DB connection so threads don't share state.

    Rate-limited messages are left pending without using up an attempt, and
    trip `gate` so the fetch loop pauses. If the gate is already tripped when
    this batch's turn comes, it sends nothing.
    """
    if gate.is_tripped():
        return 0, 0, 0

    results: dict[str, dict | Exception] = {}

    def make_callback(mid: str):
        def callback(request_id, response, exception):
            if exception:
                results[mid] = exception
            else:
                results[mid] = response
        return callback

    batch = service.new_batch_http_request()
    for mid in msg_ids:
        batch.add(
            service.users().messages().get(userId="me", id=mid, format="raw"),
            callback=make_callback(mid),
        )

    try:
        with_backoff(lambda b=batch: b.execute(), label=f"batch({len(msg_ids)})",
                     retry_rate_limits=False)
    except Exception as exc:
        limited = rate_limit_info(exc)
        if limited is None:
            raise
        gate.trip(limited.retry_at)
        return 0, 0, len(msg_ids)

    success = 0
    errors = 0
    rate_limited = 0

    conn = open_db(db_path)
    try:
        placeholders = ",".join("?" * len(msg_ids))
        attempts_map = {
            r["id"]: r["attempts"]
            for r in conn.execute(
                f"SELECT id, attempts FROM fetch_queue WHERE id IN ({placeholders})",
                msg_ids,
            ).fetchall()
        }

        for mid in msg_ids:
            result = results.get(mid)
            attempts = attempts_map.get(mid, 0) + 1

            if isinstance(result, Exception):
                limited = rate_limit_info(result)
                if limited is not None:
                    # Leave it pending, attempts unchanged: not the message's fault
                    gate.trip(limited.retry_at)
                    rate_limited += 1
                    continue
                logger.warning(
                    "Message fetch error [%s] attempt %d: %s",
                    mid, attempts, result,
                    extra={"msg_id": mid, "attempt": attempts, "error": str(result)},
                )
                _mark_error(conn, mid, str(result), attempts)
                errors += 1
                continue

            if result is None:
                _mark_error(conn, mid, "No response in batch", attempts)
                errors += 1
                continue

            try:
                raw_b64 = result.get("raw", "")
                raw_bytes = base64.urlsafe_b64decode(raw_b64 + "==")
                rel_path = write_eml(raw_dir, mid, raw_bytes)
                row = parse_eml(raw_bytes, result)
                _insert_message(conn, row, rel_path)
                _mark_done(conn, mid)
                success += 1
            except Exception as exc:
                logger.error("Parse/store error [%s]: %s: %s",
                             mid, type(exc).__name__, exc,
                             extra={"msg_id": mid})
                _mark_error(conn, mid, str(exc), attempts)
                errors += 1

        conn.commit()
    finally:
        conn.close()
    return success, errors, rate_limited


# messages.get costs 5 quota units; 250 units/s limit → 50 req/s ceiling
_MESSAGES_GET_RPS_LIMIT = 50

# Rate-limit pause when Gmail doesn't say when to retry: 1, 2, 4, 8, then 15 min
_PAUSE_START_S = 60.0
_PAUSE_CAP_S = 15 * 60.0
# Extra wait past Gmail's "Retry after" time, to allow for clock skew
_PAUSE_MARGIN_S = 2.0

# When every batch in a round fails outright (network down, auth broken, ...):
# wait 5, 10, 20, 40 s between rounds, then give up on the 5th failed round
_FAIL_BACKOFF_START_S = 5.0
_FAIL_BACKOFF_CAP_S = 60.0
_MAX_FAILED_ROUNDS = 5


def _pause_seconds(retry_at: float | None, consecutive: int) -> float:
    """How long to pause after the `consecutive`-th rate-limited round in a row."""
    if retry_at is not None:
        return max(retry_at - time.time(), 0.0) + _PAUSE_MARGIN_S
    return min(_PAUSE_START_S * 2 ** (consecutive - 1), _PAUSE_CAP_S)


def _fmt_duration(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h {m}m"
    return f"{m}m {s}s" if m else f"{s}s"


def _wait(stop, seconds: float) -> None:
    """Sleep up to `seconds`, waking early on stop or shutdown."""
    deadline = time.monotonic() + seconds
    while not _SHUTDOWN and not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop.wait(timeout=min(remaining, 1.0))


def run_fetch(
    config_dir: str,
    db_path: str,
    raw_dir: str,
    batch_size: int = 7,
    max_concurrency: int = 3,
    progress_every: int = 500,
    stop_event=None,
) -> None:
    import threading
    _stop = stop_event or threading.Event()

    creds = load_credentials(config_dir)

    conn = open_db(db_path)
    os.makedirs(raw_dir, exist_ok=True)

    total_done = conn.execute(
        "SELECT COUNT(*) FROM fetch_queue WHERE status='done'"
    ).fetchone()[0]
    total_success = 0
    total_errors = 0
    start_time = time.time()
    last_progress = total_done
    gate = RateLimitGate()
    consecutive_pauses = 0
    consecutive_failures = 0

    def log_progress() -> None:
        elapsed = time.time() - start_time
        rate = total_success / elapsed if elapsed > 0 else 0
        pending_count = conn.execute(
            "SELECT COUNT(*) FROM fetch_queue WHERE status='pending'"
        ).fetchone()[0]
        eta = pending_count / rate if rate > 0 else 0
        eta_str = ""
        if rate > 0 and pending_count > 0:
            m, s = divmod(int(eta), 60)
            h, m = divmod(m, 60)
            eta_str = f" · ETA {h}h {m}m" if h else f" · ETA {m}m {s}s"
        rate_str = f" · {rate:.1f} msg/s" if rate else ""
        logger.info(
            "Downloaded %d, %d pending%s%s",
            total_done, pending_count, rate_str, eta_str,
            extra={
                "done": total_done,
                "rate_per_sec": round(rate, 1),
                "pending": pending_count,
                "eta_sec": round(eta),
                "errors": total_errors,
            },
        )

    logger.info("Fetch starting", extra={"already_done": total_done})

    while not _SHUTDOWN and not _stop.is_set():
        pending_ids = _fetch_pending_ids(conn, limit=batch_size * max_concurrency * 4)
        if not pending_ids:
            break

        batches = [
            pending_ids[i : i + batch_size]
            for i in range(0, len(pending_ids), batch_size)
        ]

        # Minimum seconds per batch to stay under the 50 req/s quota ceiling
        _min_batch_s = batch_size / _MESSAGES_GET_RPS_LIMIT

        round_rate_limited = 0
        round_success = 0
        round_failures = 0
        last_failure: Exception | None = None
        with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
            futures = {}
            for chunk in batches:
                if _SHUTDOWN or _stop.is_set() or gate.is_tripped():
                    break
                batch_start = time.time()
                futures[pool.submit(
                    _process_batch,
                    build("gmail", "v1", credentials=creds, cache_discovery=False),
                    db_path,
                    raw_dir,
                    chunk,
                    gate,
                )] = chunk
                # Throttle: ensure we don't exceed quota ceiling across concurrent batches
                elapsed = time.time() - batch_start
                spare = _min_batch_s - elapsed
                if spare > 0 and not _stop.is_set():
                    _stop.wait(timeout=spare)

            for future in as_completed(futures):
                if _SHUTDOWN or _stop.is_set():
                    break
                try:
                    s, e, rl = future.result()
                    total_success += s
                    total_errors += e
                    total_done += s
                    round_success += s
                    round_rate_limited += rl
                except Exception as exc:
                    round_failures += 1
                    last_failure = exc
                    logger.exception("Batch request failed: %s", exc)

                if total_done - last_progress >= progress_every:
                    log_progress()
                    last_progress = total_done

        tripped, retry_at = gate.reset()
        if _SHUTDOWN or _stop.is_set():
            break

        if round_failures and not round_success and not tripped:
            # Nothing got through: don't hammer the same IDs in a tight loop
            consecutive_failures += 1
            if consecutive_failures >= _MAX_FAILED_ROUNDS:
                raise RuntimeError(
                    f"Giving up: batch requests failed {consecutive_failures} times "
                    f"in a row. Last error: {last_failure}"
                ) from last_failure
            wait_s = min(_FAIL_BACKOFF_START_S * 2 ** (consecutive_failures - 1),
                         _FAIL_BACKOFF_CAP_S)
            logger.warning(
                "Batch requests are failing (%s) — waiting %s before trying again "
                "(%d of %d attempts)",
                last_failure, _fmt_duration(wait_s),
                consecutive_failures, _MAX_FAILED_ROUNDS,
            )
            _wait(_stop, wait_s)
            continue
        if round_success:
            consecutive_failures = 0

        if not tripped:
            consecutive_pauses = 0
            continue

        # Rate limited: pause every download until the limit clears
        consecutive_pauses += 1
        pause_s = _pause_seconds(retry_at, consecutive_pauses)
        resume_at = time.time() + pause_s
        source = "as Gmail requested" if retry_at is not None else "backing off"
        logger.warning(
            "Rate limit exceeded (%d message(s) deferred) — pausing all downloads "
            "for %s, until %s (%s)",
            round_rate_limited, _fmt_duration(pause_s),
            time.strftime("%H:%M:%S", time.localtime(resume_at)), source,
            extra={"paused_until": resume_at, "rate_limited": round_rate_limited},
        )
        _wait(_stop, pause_s)
        if not (_SHUTDOWN or _stop.is_set()):
            logger.info("Rate limit pause over — resuming downloads")
            log_progress()  # puts the counts back in the GUI status line

    # Final status
    row = conn.execute(
        "SELECT status, COUNT(*) as n FROM fetch_queue GROUP BY status"
    ).fetchall()
    counts = {r["status"]: r["n"] for r in row}
    logger.info("Fetch complete", extra={"counts": counts})
    print(
        f"Fetch complete: {total_success} fetched, {total_errors} errors this run. "
        f"Queue: {counts}"
    )
