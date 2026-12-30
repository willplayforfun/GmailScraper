"""
Read-only queries over the scraper database.

Its `messages` rows hold whole email bodies, so scanning them for the small
columns takes most of a minute on a large mailbox. Those columns are copied into
`mail`, a table in the cleaner's own index file, rebuilt when the scraper's
database changes. The scraper database is attached read-only beside it.
"""
import os
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from . import state

def _labelled(*labels: str) -> str:
    """Whether message `m` has any of these system labels."""
    names = ",".join(f"'{label}'" for label in labels)
    return ("EXISTS (SELECT 1 FROM message_labels g WHERE g.message_id = m.id "
            f"AND g.label_id IN ({names}))")


def _hidden(show_trashed: bool) -> str:
    """Mail left out of lists and counts. Spam always is."""
    return _labelled("SPAM") if show_trashed else _labelled("TRASH", "SPAM")
_DAY_MS = 86_400_000


def _casefold(value):
    return "" if value is None else str(value).casefold()


_INDEX_VERSION = 2
_INDEX_COLUMNS = ("id, thread_id, from_addr, from_name, subject, internal_date, "
                  "size_estimate, is_unread, is_starred, is_inbox")


def _uri(path: Path) -> str:
    return Path(path).resolve().as_uri() + "?mode=ro"


def _stamp(db_path: Path) -> str:
    """Changes whenever the scraper writes to its database."""
    parts = [str(_INDEX_VERSION), str(Path(db_path).resolve())]
    for path in (Path(db_path), Path(f"{Path(db_path).resolve()}-wal")):
        stat = path.stat() if path.exists() else None
        if stat and stat.st_size:
            parts.append(f"{stat.st_size}:{stat.st_mtime_ns}")
    return "|".join(parts)


def _index_stamp(index_path: Path) -> str | None:
    if not index_path.exists():
        return None
    try:
        conn = sqlite3.connect(_uri(index_path), uri=True)
        try:
            return conn.execute("SELECT stamp FROM stamp").fetchone()[0]
        finally:
            conn.close()
    except (sqlite3.DatabaseError, TypeError):
        return None   # damaged or half-made: rebuild it


def _build_index(db_path: Path, index_path: Path, stamp: str) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=index_path.parent, suffix=".tmp")
    os.close(handle)
    try:
        conn = sqlite3.connect(Path(temporary).resolve().as_uri(), uri=True)
        try:
            conn.execute("ATTACH ? AS scraper", (_uri(db_path),))
            conn.create_function("casefold", 1, _casefold, deterministic=True)
            with conn:
                # from_fold: sender rules compare against it, so matching needs no
                # Python call per message and can use an index
                conn.execute(f"CREATE TABLE mail AS SELECT {_INDEX_COLUMNS}, "
                             "casefold(from_addr) AS from_fold FROM scraper.messages")
                conn.execute("CREATE INDEX mail_from_fold ON mail(from_fold)")
                conn.execute("CREATE UNIQUE INDEX mail_id ON mail(id)")
                conn.execute("CREATE INDEX mail_sender ON mail(from_addr, internal_date)")
                conn.execute("CREATE TABLE stamp (stamp TEXT)")
                conn.execute("INSERT INTO stamp VALUES (?)", (stamp,))
        finally:
            conn.close()
        os.replace(temporary, index_path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _overlay(conn: sqlite3.Connection, state_path: Path | None) -> None:
    """
    Make queries see the cleaner's own changes on top of the scraped labels.
    Temporary tables shadow the scraper's (and the index's) under the same names,
    for this connection only.
    """
    if state_path is None or not Path(state_path).exists():
        return
    state.recover(Path(state_path))
    conn.execute("ATTACH ? AS live", (_uri(state_path),))
    conn.executescript("""
        CREATE TEMP TABLE labels AS
            SELECT id, name, type FROM live.labels
            UNION ALL
            SELECT id, name, type FROM scraper.labels
            WHERE id NOT IN (SELECT id FROM live.labels);

        CREATE TEMP TABLE message_labels (message_id TEXT, label_id TEXT,
                                          PRIMARY KEY (message_id, label_id));
        INSERT OR IGNORE INTO temp.message_labels
            SELECT message_id, label_id FROM scraper.message_labels
            WHERE message_id NOT IN (SELECT id FROM live.touched);
        INSERT OR IGNORE INTO temp.message_labels
            SELECT message_id, label_id FROM live.message_labels;
        CREATE INDEX temp.message_labels_label ON message_labels(label_id);

        CREATE TEMP TABLE mail AS SELECT * FROM main.mail;
        CREATE UNIQUE INDEX temp.live_mail_id ON mail(id);
        CREATE INDEX temp.live_mail_sender ON mail(from_addr, internal_date);
        CREATE INDEX temp.live_mail_from_fold ON mail(from_fold);
        UPDATE temp.mail SET
            is_unread = EXISTS (SELECT 1 FROM temp.message_labels l
                                WHERE l.message_id = mail.id AND l.label_id = 'UNREAD'),
            is_inbox = EXISTS (SELECT 1 FROM temp.message_labels l
                               WHERE l.message_id = mail.id AND l.label_id = 'INBOX')
        WHERE id IN (SELECT id FROM live.touched);
    """)
    conn.commit()


def open_mail(db_path: Path, index_path: Path, refresh: bool = True,
              state_path: Path | None = None) -> sqlite3.Connection:
    """
    state_path: the cleaner's record of its own changes, to plan with them.
    refresh=False opens the existing index, even if the scraper has written since,
    and never builds one: that is too slow for the UI thread.
    """
    if not Path(db_path).exists():
        raise FileNotFoundError(f"No mail database at {db_path}. Choose the scraper's data folder.")
    if refresh:
        stamp = _stamp(db_path)
        if _index_stamp(index_path) != stamp:
            _build_index(db_path, index_path, stamp)
    conn = sqlite3.connect(_uri(index_path), uri=True)
    conn.execute("ATTACH ? AS scraper", (_uri(db_path),))
    conn.row_factory = sqlite3.Row
    conn.create_function("casefold", 1, _casefold, deterministic=True)
    try:
        _overlay(conn, state_path)
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise OSError(f"Couldn't read the record of applied changes at {state_path} ({exc}). "
                      "Deleting it would make plans forget what has been applied.") from exc
    except BaseException:
        conn.close()
        raise
    return conn


def _marks(values) -> str:
    return ",".join("?" * len(values))


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def match_sql(match: dict, now: float) -> tuple[str, list]:
    """A WHERE expression over `messages m`. Conditions are ANDed; list entries ORed."""
    clauses, params = [], []
    for key, value in match.items():
        if key == "from":
            clauses.append(f"m.from_fold IN ({_marks(value)})")
            params += value
        elif key == "from_domain":
            either = []
            for domain in value:
                either.append("m.from_fold LIKE ? ESCAPE '\\' OR m.from_fold LIKE ? ESCAPE '\\'")
                escaped = _like_escape(domain)
                params += [f"%@{escaped}", f"%.{escaped}"]
            clauses.append(" OR ".join(either))
        elif key == "subject_contains":
            clauses.append(" OR ".join("instr(casefold(m.subject), ?) > 0" for _ in value))
            params += value
        elif key == "body_contains":
            body = "casefold(COALESCE(NULLIF(b.body_text,''), b.body_html))"
            either = " OR ".join(f"instr({body}, ?) > 0" for _ in value)
            clauses.append(f"EXISTS (SELECT 1 FROM messages b WHERE b.id = m.id AND ({either}))")
            params += value
        elif key in ("category", "label"):
            if key == "category":
                test = f"x.label_id IN ({_marks(value)})"
                params += [f"CATEGORY_{c.upper()}" for c in value]
            else:
                test = f"x.label_id IN (SELECT id FROM labels WHERE name IN ({_marks(value)}))"
                params += value
            clauses.append(f"EXISTS (SELECT 1 FROM message_labels x WHERE x.message_id = m.id AND {test})")
        elif key in ("older_than_days", "newer_than_days"):
            op = "<" if key == "older_than_days" else ">="
            clauses.append(f"m.internal_date {op} ?")
            params.append(int(now * 1000) - value * _DAY_MS)
        elif key == "larger_than_kb":
            clauses.append("m.size_estimate > ?")
            params.append(value * 1024)
        else:
            column = {"unread": "m.is_unread", "in_inbox": "m.is_inbox",
                      "starred": "m.is_starred"}[key]
            clauses.append(f"{column} = ?")
            params.append(int(value))
    return " AND ".join(f"({c})" for c in clauses), params


def matching_ids(conn, rule, now: float | None = None,
                 show_trashed: bool = False) -> list[str]:
    now = time.time() if now is None else now
    where, params = match_sql(rule.match, now)
    for unless in rule.unless:
        sql, extra = match_sql(unless, now)
        # COALESCE: a NULL column makes the exception unknown; treat that as "doesn't apply"
        where += f" AND NOT COALESCE(({sql}), 0)"
        params += extra
    rows = conn.execute(f"SELECT m.id FROM mail m WHERE ({where}) AND NOT {_hidden(show_trashed)}", params)
    return [r[0] for r in rows]


@dataclass(slots=True)
class MessageState:
    """What planning needs to know about one message."""
    from_addr: str
    size: int
    in_inbox: bool
    unread: bool
    labels: frozenset[str]        # user label names
    protected: str | None = None  # why no rule may touch it
    trashed: bool = False


def load_states(conn, protect_sent: bool = True,
                protect_chat: bool = True) -> dict[str, MessageState]:
    states = {
        r["id"]: MessageState(r["from_addr"] or "", r["size_estimate"] or 0,
                              bool(r["is_inbox"]), bool(r["is_unread"]), frozenset())
        for r in conn.execute(
            "SELECT id, from_addr, size_estimate, is_inbox, is_unread FROM mail")
    }
    for mid, name in conn.execute(
        "SELECT ml.message_id, l.name FROM message_labels ml JOIN labels l ON l.id = ml.label_id "
        "WHERE l.type = 'user'"
    ):
        if mid in states:
            states[mid].labels |= {name}

    for (mid,) in conn.execute("SELECT message_id FROM message_labels WHERE label_id = 'TRASH'"):
        if mid in states:
            states[mid].trashed = True

    def protect(reason: str, sql: str) -> None:
        for (mid,) in conn.execute(sql):
            if mid in states and states[mid].protected is None:
                states[mid].protected = reason

    protect("draft", "SELECT message_id FROM message_labels WHERE label_id = 'DRAFT'")
    if protect_chat:
        protect("chat", "SELECT message_id FROM message_labels WHERE label_id = 'CHAT'")
    if protect_sent:
        protect("sent by you", "SELECT message_id FROM message_labels WHERE label_id = 'SENT'")
        protect("in a thread you wrote in",
                "SELECT id FROM mail WHERE thread_id IN ("
                "SELECT t.thread_id FROM mail t JOIN message_labels s ON s.message_id = t.id "
                "WHERE s.label_id = 'SENT')")
    return states


def user_label_names(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM labels WHERE type = 'user'")}


def message_rows(conn, message_ids: list[str]) -> dict[str, sqlite3.Row]:
    """Display columns for the given messages."""
    rows = {}
    for start in range(0, len(message_ids), 500):
        chunk = message_ids[start:start + 500]
        for r in conn.execute(
            "SELECT id, from_addr, from_name, subject, internal_date, size_estimate, is_unread, "
            f"is_inbox FROM mail WHERE id IN ({_marks(chunk)})", chunk
        ):
            rows[r["id"]] = r
    return rows


def message_detail(conn, message_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT from_name, from_addr, subject, date_header, snippet, body_text "
        "FROM messages WHERE id = ?", (message_id,)
    ).fetchone()


def newest_ids(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT id FROM mail ORDER BY internal_date DESC")]


def sender_ids(conn, from_addr: str, limit: int, skip: set[str] = frozenset()) -> list[str]:
    """The sender's newest messages, leaving out those in skip."""
    found = conn.execute("SELECT id FROM mail WHERE from_addr IS ? ORDER BY internal_date DESC",
                         (from_addr or None,))
    return list(islice((r[0] for r in found if r[0] not in skip), limit))


def hidden_ids(conn, show_trashed: bool = False) -> set[str]:
    return {r[0] for r in conn.execute(f"SELECT m.id FROM mail m WHERE {_hidden(show_trashed)}")}


def sender_stats(conn, show_trashed: bool = False) -> list[sqlite3.Row]:
    """
    One row per sender, biggest first. Spam is left out, and so is Trash unless
    show_trashed.
    """
    return conn.execute(
        "SELECT COALESCE(m.from_addr,'') AS from_addr, MAX(m.from_name) AS from_name, "
        "COUNT(*) AS messages, COALESCE(SUM(m.size_estimate),0) AS size, "
        "SUM(m.is_unread) AS unread, SUM(m.is_inbox) AS inbox, "
        "MIN(m.internal_date) AS oldest, MAX(m.internal_date) AS newest "
        f"FROM mail m WHERE NOT {_hidden(show_trashed)} GROUP BY 1 ORDER BY messages DESC, 1"
    ).fetchall()
