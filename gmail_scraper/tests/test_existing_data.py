"""Syncing into a data folder that already holds mail must only add to it."""
import base64
import queue
from unittest.mock import MagicMock

import gmail_scraper.cmd.enumerate as enumerate_phase
import gmail_scraper.cmd.fetch as fetch
from common.db import open_db
from gmail_scraper.gui.settings import Settings
from gmail_scraper.gui.worker import Worker

RAW = b"From: a@example.com\r\nSubject: new\r\n\r\nbody\r\n"


class _Batch:
    def __init__(self):
        self.calls = []

    def add(self, request, callback):
        self.calls.append((request, callback))

    def execute(self):
        for mid, callback in self.calls:
            callback(None, {"id": mid, "threadId": mid, "raw": base64.urlsafe_b64encode(RAW).decode()}, None)


def _fake_gmail(listed_ids):
    service = MagicMock()
    users = service.users.return_value
    users.getProfile.return_value.execute.return_value = {"messagesTotal": len(listed_ids)}
    users.labels.return_value.list.return_value.execute.return_value = {"labels": []}
    users.messages.return_value.list.return_value.execute.return_value = {
        "messages": [{"id": i} for i in listed_ids]}
    users.messages.return_value.get.side_effect = lambda userId, id, format: id
    service.new_batch_http_request.side_effect = _Batch
    return service


def _files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_sync_keeps_what_the_folder_already_holds(tmp_path, monkeypatch):
    settings = Settings(data_dir=str(tmp_path))
    for name, content in (("raw/ol/d1/old1.eml", b"old mail"), ("raw/ol/d2/old2.eml", b"older mail"),
                          ("config/token.json", b"{}"), ("cleaner/rules/mine.json", b"{}")):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    conn = open_db(str(settings.db_path()))
    for mid in ("old1", "old2"):
        conn.execute("INSERT INTO messages(id, thread_id, subject, raw_path, fetched_at) "
                     "VALUES (?, ?, 'kept', 'x', 0)", (mid, mid))
        conn.execute("INSERT INTO fetch_queue(id, status) VALUES (?, 'done')", (mid,))
    conn.commit()
    conn.close()
    before = {path: data for path, data in _files(tmp_path).items() if path.parts[0] != "db"}

    # old2 has since been deleted from Gmail
    service = _fake_gmail(["old1", "new1"])
    for module in (enumerate_phase, fetch):
        monkeypatch.setattr(module, "load_credentials", lambda config_dir: None)
        monkeypatch.setattr(module, "build", lambda *a, **k: service)
    events: queue.Queue = queue.Queue()
    worker = Worker(events, settings)
    worker._run()

    errors = [e["exc"] for e in events.queue if e["type"] == "error"]
    assert not errors
    assert before.items() <= _files(tmp_path).items()
    conn = open_db(str(settings.db_path()))
    rows = dict(conn.execute("SELECT id, subject FROM messages").fetchall())
    conn.close()
    assert rows == {"old1": "kept", "old2": "kept", "new1": "new"}
