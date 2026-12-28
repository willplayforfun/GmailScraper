"""
What apply and undo have changed, in <data>/cleaner/label_state.sqlite.

The scraper records a message's labels once and doesn't update them, so without
this the next plan would offer the same changes again. Only the cleaner's own
changes are recorded; nothing is read back from Gmail. The scraper's database is
only read.
"""
import sqlite3
from pathlib import Path

from common.db import open_readonly

SYSTEM_LABELS = ("INBOX", "UNREAD", "STARRED", "SENT", "DRAFT", "CHAT", "TRASH", "SPAM",
                 "CATEGORY_PERSONAL", "CATEGORY_SOCIAL", "CATEGORY_PROMOTIONS",
                 "CATEGORY_UPDATES", "CATEGORY_FORUMS")


def _open(state_path: Path) -> sqlite3.Connection:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_path, timeout=30)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS labels (id TEXT PRIMARY KEY, name TEXT, type TEXT);
        CREATE TABLE IF NOT EXISTS touched (id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS message_labels (message_id TEXT, label_id TEXT,
                                                   PRIMARY KEY (message_id, label_id));
    """)
    return conn


def recover(state_path: Path) -> None:
    """
    Roll back a write that was cut off. SQLite does this on opening the file
    writable; a read-only connection can only fail.
    """
    _open(state_path).close()


def current_labels(db_path: Path, state_path: Path, message_ids) -> dict[str, set[str]]:
    """Label ids as scraped, with the cleaner's changes. Unknown ids are left out."""
    ids = list(message_ids)
    conn = open_readonly(str(db_path))
    try:
        found: dict[str, set[str]] = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            for (mid,) in conn.execute(f"SELECT id FROM messages WHERE id IN ({marks})", chunk):
                found[mid] = set()
            for mid, label_id in conn.execute(
                    f"SELECT message_id, label_id FROM message_labels WHERE message_id IN ({marks})",
                    chunk):
                found[mid].add(label_id)
    finally:
        conn.close()
    if not state_path.exists():
        return found
    conn = _open(state_path)
    try:
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            changed = {r[0] for r in conn.execute(
                f"SELECT id FROM touched WHERE id IN ({marks})", chunk)} & found.keys()
            for mid in changed:
                found[mid] = set()
            for mid, label_id in conn.execute(
                    f"SELECT message_id, label_id FROM message_labels WHERE message_id IN ({marks})",
                    chunk):
                if mid in changed:
                    found[mid].add(label_id)
    finally:
        conn.close()
    return found


def record_labels(state_path: Path, labels: dict[str, str]) -> None:
    """Note labels the cleaner created (name → id): the scraped data doesn't have them."""
    conn = _open(state_path)
    try:
        with conn:
            conn.executemany("INSERT OR REPLACE INTO labels VALUES (?,?,'user')",
                             [(i, name) for name, i in labels.items()])
    finally:
        conn.close()


def forget_labels(state_path: Path, label_ids: set[str]) -> None:
    """Drop labels deleted in Gmail, so that plans offer to add them again."""
    if not state_path.exists():
        return
    conn = _open(state_path)
    try:
        with conn:
            for table, column in (("labels", "id"), ("message_labels", "label_id")):
                conn.executemany(f"DELETE FROM {table} WHERE {column} = ?",
                                 [(i,) for i in label_ids])
    finally:
        conn.close()


def record(state_path: Path, previous: dict[str, tuple[str, ...]], add: list[str],
           remove: list[str]) -> None:
    """
    Note changes just made. previous: each changed message's labels before apply,
    the starting point for one not recorded yet.
    """
    conn = _open(state_path)
    try:
        with conn:
            for mid, labels in previous.items():
                if conn.execute("INSERT OR IGNORE INTO touched VALUES (?)", (mid,)).rowcount:
                    conn.executemany("INSERT OR IGNORE INTO message_labels VALUES (?,?)",
                                     [(mid, label) for label in labels])
            conn.executemany("INSERT OR IGNORE INTO message_labels VALUES (?,?)",
                             [(m, l) for m in previous for l in add])
            conn.executemany("DELETE FROM message_labels WHERE message_id = ? AND label_id = ?",
                             [(m, l) for m in previous for l in remove])
    finally:
        conn.close()
