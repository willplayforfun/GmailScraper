"""
The record of every apply, in <data>/cleaner/journal.sqlite.

An item is one message's change: the labels to add and remove (only ones that
differ from its state beforehand, so reversing them restores exactly that), and
where it has got to:

    planned   not sent
    sent      sent, or about to be: Gmail may or may not have done it
    done      Gmail confirmed it
    failed    Gmail refused it
    held      may have been applied; not to be sent again, but can be undone
    skipped   not needed, or protected, when it came to be sent
    undoing   reversal sent, outcome unknown
    undone    reversed

Every write is committed and synced before the call it covers is made.
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .rules import label_of

UNFINISHED = ("planned", "sent", "failed")   # what resume (re)tries
UNDOABLE = ("sent", "held", "done", "undoing")       # what undo reverses


@dataclass(frozen=True)
class Item:
    message_id: str
    add: tuple[str, ...]      # label ids, or "label:<name>" until the label exists
    remove: tuple[str, ...]
    previous: tuple[str, ...]  # label ids before apply
    state: str
    error: str = ""


@dataclass(frozen=True)
class Summary:
    id: int
    created: float
    account: str
    description: str
    undo_started: bool
    counts: dict[str, int]
    rules: tuple[str, ...] = ()   # names of the rules applied

    def count(self, *states: str) -> int:
        return sum(self.counts.get(s, 0) for s in states)

    @property
    def can_resume(self) -> bool:
        return not self.undo_started and self.count(*UNFINISHED) > 0

    @property
    def can_undo(self) -> bool:
        return self.count(*UNDOABLE) > 0

    def status(self) -> str:
        if self.undo_started and self.count("undone") and not self.can_undo:
            return "Reverted"
        parts = [f"{self.counts[s]:,} {name}" for s, name in (
            ("done", "done"), ("undone", "undone"), ("planned", "not sent"),
            ("sent", "unconfirmed"),
            ("held", "unconfirmed, set aside"), ("undoing", "undo unconfirmed"),
            ("failed", "failed"), ("skipped", "skipped")) if self.counts.get(s)]
        return ", ".join(parts) or "nothing"


class Journal:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS applies (
                    id INTEGER PRIMARY KEY, created REAL, account TEXT, description TEXT,
                    undo_started INTEGER NOT NULL DEFAULT 0, rules TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE IF NOT EXISTS items (
                    apply_id INTEGER, message_id TEXT, adds TEXT, removes TEXT, previous TEXT,
                    state TEXT, error TEXT, PRIMARY KEY (apply_id, message_id));
            """)
            # journals written before rule names were recorded
            if "rules" not in [c[1] for c in conn.execute("PRAGMA table_info(applies)")]:
                conn.execute("ALTER TABLE applies ADD COLUMN rules TEXT NOT NULL DEFAULT '[]'")
            with conn:
                yield conn
        finally:
            conn.close()

    def create(self, account: str, description: str, items: list[Item],
               rules: tuple[str, ...] = ()) -> int:
        with self._db() as conn:
            apply_id = conn.execute(
                "INSERT INTO applies (created, account, description, rules) VALUES (?,?,?,?)",
                (time.time(), account, description, json.dumps(rules))).lastrowid
            conn.executemany(
                "INSERT INTO items VALUES (?,?,?,?,?,?,'')",
                [(apply_id, i.message_id, json.dumps(i.add), json.dumps(i.remove),
                  json.dumps(i.previous), i.state) for i in items])
        return apply_id

    def items(self, apply_id: int, *states: str) -> list[Item]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT message_id, adds, removes, previous, state, error FROM items "
                f"WHERE apply_id = ? AND state IN ({','.join('?' * len(states))}) ORDER BY rowid",
                (apply_id, *states)).fetchall()
        return [Item(r[0], tuple(json.loads(r[1])), tuple(json.loads(r[2])),
                     tuple(json.loads(r[3])), r[4], r[5]) for r in rows]

    def mark(self, apply_id: int, message_ids: list[str], state: str, error: str = "") -> None:
        with self._db() as conn:
            conn.executemany(
                "UPDATE items SET state = ?, error = ? WHERE apply_id = ? AND message_id = ?",
                [(state, error[:500], apply_id, m) for m in message_ids])

    def resolve_labels(self, apply_id: int, ids: dict[str, str]) -> None:
        """Replace "label:<name>" with the label's id, once it exists."""
        with self._db() as conn:
            rows = conn.execute("SELECT DISTINCT adds FROM items WHERE apply_id = ?",
                                (apply_id,)).fetchall()
            for (adds,) in rows:
                new = [ids.get(label_of(a), a) for a in json.loads(adds)]
                conn.execute("UPDATE items SET adds = ? WHERE apply_id = ? AND adds = ?",
                             (json.dumps(new), apply_id, adds))

    def start_undo(self, apply_id: int) -> None:
        with self._db() as conn:
            conn.execute("UPDATE applies SET undo_started = 1 WHERE id = ?", (apply_id,))
            conn.execute("UPDATE items SET state = 'skipped' WHERE apply_id = ? "
                         "AND state IN ('planned','failed')",
                         (apply_id,))

    def summaries(self) -> list[Summary]:
        """Newest first."""
        if not self.path.exists():
            return []
        with self._db() as conn:
            counts: dict[int, dict[str, int]] = {}
            for apply_id, state, n in conn.execute(
                    "SELECT apply_id, state, COUNT(*) FROM items GROUP BY 1, 2"):
                counts.setdefault(apply_id, {})[state] = n
            return [Summary(r[0], r[1], r[2], r[3], bool(r[4]), counts.get(r[0], {}),
                            tuple(json.loads(r[5])))
                    for r in conn.execute(
                        "SELECT id, created, account, description, undo_started, rules "
                        "FROM applies ORDER BY id DESC")]

    def summary(self, apply_id: int) -> Summary | None:
        return next((s for s in self.summaries() if s.id == apply_id), None)

    def later_overlapping(self, apply_id: int) -> list[int]:
        """Later applies, not yet undone, that changed some of the same messages."""
        marks = ",".join("?" * len(UNDOABLE))
        with self._db() as conn:
            return [r[0] for r in conn.execute(
                "SELECT DISTINCT b.apply_id FROM items a JOIN items b ON b.message_id = a.message_id "
                f"WHERE a.apply_id = ? AND b.apply_id > ? AND b.state IN ({marks}) ORDER BY 1",
                (apply_id, apply_id, *UNDOABLE))]
