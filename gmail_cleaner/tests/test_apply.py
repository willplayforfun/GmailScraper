"""Apply and undo against a fake Gmail. No test talks to the real one."""
import builtins
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from googleapiclient.errors import HttpError

from common.db import open_db, open_readonly
from common.settings import CommonSettings
from gmail_cleaner import formats
from gmail_cleaner.cmd import __main__ as cli
from gmail_cleaner.cmd import apply, gmail, mail
from gmail_cleaner.cmd.journal import Journal
from gmail_cleaner.cmd.plan import build_plan
from gmail_cleaner.cmd.store import CleanerStore
from gmail_cleaner.gui import flows
from gmail_cleaner.gui.session import load_snapshot

ME = "me@example.com"


def http_error(status, reason="", message="nope"):
    content = json.dumps({"error": {"message": message, "errors": [{"reason": reason}]}})
    return HttpError(SimpleNamespace(status=status, reason=message, get=lambda *_: None),
                     content.encode())


class Crash(BaseException):
    """The process being killed: nothing in the app catches it."""


class FakeGmail:
    """The calls the cleaner makes, over an in-memory mailbox."""

    def __init__(self, messages, labels=("shopping",), email=ME):
        self.email = email
        self.mail = {mid: (thread, set(have)) for mid, (thread, have) in messages.items()}
        self.label_names = {n: n for n in ("INBOX", "UNREAD", "STARRED", "SENT", "TRASH")}
        self.types = dict.fromkeys(self.label_names, "system")
        for name in labels:
            self.label_names[name], self.types[name] = name, "user"
        self.calls = []                     # (method, arguments)
        self.faults = []                    # functions (method, args, after) that may raise

    # ── the shape of googleapiclient ──
    def users(self):
        return self

    def messages(self):
        return SimpleNamespace(
            modify=lambda **kw: self._request("modify", kw, self._modify),
            batchModify=lambda **kw: self._request("batchModify", kw, self._batch))

    def labels(self):
        return SimpleNamespace(
            list=lambda **kw: self._request("labels.list", kw, self._labels),
            create=lambda **kw: self._request("labels.create", kw, self._create))

    def getProfile(self, **kw):
        return self._request("getProfile", kw, lambda _: {"emailAddress": self.email})

    def _request(self, method, args, handler):
        def execute():
            self.calls.append((method, args))
            for fault in list(self.faults):
                fault(method, args, False)
            response = handler(args)
            for fault in list(self.faults):
                fault(method, args, True)
            return response
        return SimpleNamespace(execute=execute)

    # ── behaviour ──
    def _change(self, ids, body):
        add, remove = body["addLabelIds"], body["removeLabelIds"]
        if any(label not in self.label_names for label in add + remove):
            raise http_error(400, "invalidArgument")
        if any(mid not in self.mail for mid in ids):
            raise http_error(404, "notFound")
        for mid in ids:
            have = self.mail[mid][1]
            have.update(add)
            have.difference_update(remove)

    def _modify(self, args):
        self._change([args["id"]], args["body"])
        return {}

    def _batch(self, args):
        assert len(args["body"]["ids"]) <= 1000
        self._change(args["body"]["ids"], args["body"])
        return ""

    def _labels(self, _args):
        return {"labels": [{"id": i, "name": n, "type": self.types[i]}
                           for i, n in self.label_names.items()]}

    def _create(self, args):
        name, label_id = args["body"]["name"], f"Label_{len(self.label_names)}"
        if name.casefold() in {n.casefold() for n in self.label_names.values()}:
            raise http_error(409, "duplicate")
        self.label_names[label_id], self.types[label_id] = name, "user"
        return {"id": label_id}

    # ── for assertions ──
    def writes(self):
        return [c for c in self.calls if c[0] in ("modify", "batchModify", "labels.create")]

    def snapshot(self):
        return {mid: frozenset(have) for mid, (_, have) in self.mail.items()}


class Caller(gmail.Caller):
    """Records waits instead of sleeping."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.waits = []

    def wait(self, seconds):
        self.waits.append(seconds)
        self.check()


START = {
    "a": ("a", {"INBOX", "UNREAD"}),
    "b": ("b", {"INBOX"}),
    "c": ("c", set()),                      # already archived
    "d": ("d", {"INBOX", "shopping"}),
    "other": ("other", {"INBOX"}),          # matched by no rule
}
RULES = [
    {"name": "bin", "match": {"from": "shop@x.com"}, "actions": ["trash"]},
    {"name": "file", "match": {"from": "news@x.com"},
     "actions": ["label:News", "archive", "mark_read"]},
]
SENDERS = {"a": "shop@x.com", "b": "shop@x.com", "c": "shop@x.com", "d": "news@x.com",
           "other": "friend@x.com"}


def make_data(root, start=START, senders=SENDERS, rules=RULES):
    db = root / "db" / "gmail.sqlite"
    conn = open_db(str(db))
    for label in ("INBOX", "UNREAD", "STARRED", "SENT", "TRASH", "shopping"):
        conn.execute("INSERT INTO labels VALUES (?,?,?)",
                     (label, label, "user" if label.islower() else "system"))
    for mid, (thread, have) in start.items():
        conn.execute(
            "INSERT INTO messages(id, thread_id, from_addr, subject, internal_date, size_estimate,"
            " is_unread, is_starred, is_inbox, raw_path, fetched_at)"
            " VALUES (?,?,?,'s',0,1000,?,0,?,'x',0)",
            (mid, thread, senders[mid], int("UNREAD" in have), int("INBOX" in have)))
        conn.executemany("INSERT INTO message_labels VALUES (?,?)", [(mid, l) for l in have])
    conn.commit()
    conn.close()
    store = CleanerStore(root)
    store.rules_dir.mkdir(parents=True)
    (store.rules_dir / "default.json").write_text(json.dumps({"rules": rules}))
    return db, store


@pytest.fixture(autouse=True)
def one_at_a_time(monkeypatch):
    """Tests that count requests need them in order; the parallel ones undo this."""
    monkeypatch.setattr(apply, "_PARALLEL", 1)


@pytest.fixture
def box(tmp_path):
    db, store = make_data(tmp_path)
    service = FakeGmail(START)
    return SimpleNamespace(db=db, store=store, service=service, root=tmp_path,
                           journal=Journal(store.journal_path))


def prepare(box, scope=apply.Scope()):
    return apply.prepare(box.service, box.db, box.store, scope, Caller())


def run(box, scope=apply.Scope(), call=None):
    return apply.run(box.service, prepare(box, scope), box.store, call or Caller())


def planned(box):
    return load_snapshot(box.db, box.store).plan.changes


def states(box, apply_id=1):
    return {i.message_id: i.state for i in box.journal.items(
        apply_id, "planned", "sent", "held", "done", "failed", "skipped", "undoing", "undone")}


def test_apply_then_undo_restores_exactly(box):
    before = box.service.snapshot()
    proposal = prepare(box)
    assert proposal.new_labels == ["News"]
    assert proposal.totals == {"messages": 4, "trash": 3, "archive": 1, "label": 1, "mark_read": 0,
                               "trash_bytes": 3000}
    text = apply.confirmation(proposal)
    assert ME in text and "News" in text and "Move to Trash: 3" in text
    assert not box.service.writes()                       # preparing changes nothing

    outcome = apply.run(box.service, proposal, box.store, Caller())
    assert (outcome.done, outcome.failed, outcome.remaining) == (4, 0, 0)
    after = box.service.snapshot()
    news = next(i for i, n in box.service.label_names.items() if n == "News")
    assert after["a"] == {"TRASH", "UNREAD"}
    assert after["c"] == {"TRASH"}
    assert after["d"] == {"shopping", news}
    assert after["other"] == before["other"]
    assert planned(box) == {}                             # not offered again

    assert apply.undo(box.service, box.store, 1, Caller()).done == 4
    assert box.service.snapshot() == before               # "c" did not return to the inbox
    assert box.journal.summaries()[0].status() == "Reverted"
    assert set(planned(box)) == {"a", "b", "c", "d"}


def test_scraper_database_is_not_written(box):
    def rows():
        conn = open_readonly(str(box.db))
        try:
            return conn.execute("SELECT * FROM message_labels ORDER BY 1,2").fetchall()
        finally:
            conn.close()
    before = rows()
    run(box)
    assert rows() == before


def test_only_dump_ids_are_sent_and_the_mailbox_is_not_read(box):
    box.service.mail["unscraped"] = ("unscraped", {"INBOX"})
    run(box)
    assert box.service.mail["unscraped"][1] == {"INBOX"}
    assert {m for m, _ in box.service.calls} == {
        "getProfile", "labels.list", "labels.create", "modify"}


def test_applied_changes_are_remembered_across_index_rebuilds(box):
    run(box, apply.Scope(rules=("bin",)))
    box.store.index_path.unlink()
    assert set(planned(box)) == {"d"}
    assert set(prepare(box).changes) == {"d"}


def test_starred_is_only_left_alone_by_a_filter(box):
    conn = sqlite3.connect(box.db)
    with conn:
        conn.execute("UPDATE messages SET is_starred = 1 WHERE id = 'a'")
    conn.close()
    assert "a" in planned(box)
    (box.store.rules_dir / "default.json").write_text(json.dumps({"rules": [
        {"name": "bin", "match": {"from": "shop@x.com", "starred": False},
         "actions": ["trash"]}]}))
    assert set(planned(box)) == {"b", "c"}


def test_apply_only_touches_the_confirmed_ids(box):
    proposal = prepare(box, apply.Scope(message_ids=frozenset({"a"})))
    (box.store.rules_dir / "default.json").write_text(json.dumps(
        {"rules": [{"name": "all", "match": {"newer_than_days": 100000}, "actions": ["trash"]}]}))
    apply.run(box.service, proposal, box.store, Caller())
    assert [a["id"] for _, a in box.service.writes()] == ["a"]


def test_scopes(box):
    assert set(prepare(box, apply.Scope(rules=("file",))).changes) == {"d"}
    assert list(prepare(box, apply.Scope(limit=2)).changes) == ["d", "c"]
    with pytest.raises(gmail.ApplyError, match="no rule"):
        prepare(box, apply.Scope(rules=("nope",)))


def test_a_different_account_from_the_plan_is_refused(box):
    proposal = prepare(box)
    box.service.email = "other@example.com"
    with pytest.raises(gmail.ApplyError, match="planned for"):
        apply.run(box.service, proposal, box.store, Caller())
    assert not box.service.writes()


def test_journal_is_written_before_each_call(box):
    seen = []

    def check(method, args, after):
        if method in ("modify", "batchModify") and not after:
            ids = args["body"].get("ids") or [args["id"]]
            seen.append({states(box)[i] for i in ids})

    box.service.faults.append(check)
    run(box)
    assert seen and all(s == {"sent"} for s in seen)


@pytest.mark.parametrize("after_server", [False, True])
def test_killed_mid_apply_then_resumed_and_undone(box, after_server):
    before = box.service.snapshot()
    count = 0

    def kill(method, args, after):
        nonlocal count
        if method in ("modify", "batchModify") and after == after_server:
            count += 1
            if count == 2:
                raise Crash()

    box.service.faults.append(kill)
    with pytest.raises(Crash):
        run(box)
    box.service.faults.clear()
    assert "sent" in states(box).values()
    assert box.journal.summaries()[0].can_resume

    box.service.calls.clear()
    outcome = apply.resume(box.service, box.store, 1, Caller())
    assert (outcome.remaining, outcome.failed) == (0, 0)
    assert set(states(box).values()) == {"done"}
    resent = {i for m, a in box.service.writes() if m != "labels.create"
              for i in (a["body"].get("ids") or [a["id"]])}
    assert len(resent) < 4                                # nothing confirmed was sent again
    assert [n for n in box.service.label_names.values() if n == "News"] == ["News"]

    apply.undo(box.service, box.store, 1, Caller())
    assert box.service.snapshot() == before


def test_resume_leaves_what_is_now_excluded(box):
    def fail(method, args, after):
        if method in ("modify", "batchModify"):
            raise http_error(500)

    box.service.faults.append(fail)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(time, "sleep", lambda _s: None)
        outcome = run(box, apply.Scope(rules=("bin",)))
    assert outcome.stopped and outcome.remaining == 3
    box.service.faults.clear()
    # the first group was "sent", the outcome unknown; the second never sent
    unsent = next(m for m, s in states(box).items() if s == "planned")
    box.store.set_excluded([unsent], True)
    apply.resume(box.service, box.store, 1, Caller())
    assert states(box)[unsent] == "skipped"
    assert "TRASH" not in box.service.mail[unsent][1]


def test_one_bad_message_is_reported_and_retryable(box):
    proposal = prepare(box)
    gone = box.service.mail.pop("b")
    outcome = apply.run(box.service, proposal, box.store, Caller())
    assert (outcome.done, outcome.failed) == (3, 1)
    assert box.journal.items(1, "failed")[0].message_id == "b"
    box.service.mail["b"] = gone
    assert apply.resume(box.service, box.store, 1, Caller()).failed == 0
    assert "TRASH" in box.service.mail["b"][1]


def test_batches_and_bisecting(tmp_path):
    start = {f"m{i:05d}": (f"m{i:05d}", {"INBOX"}) for i in range(2500)}
    db, store = make_data(tmp_path, start, dict.fromkeys(start, "shop@x.com"))
    service = FakeGmail(start)
    proposal = apply.prepare(service, db, store, apply.Scope(), Caller())
    del service.mail["m01234"]
    outcome = apply.run(service, proposal, store, Caller())
    assert (outcome.done, outcome.failed) == (2499, 1)
    assert 100 <= len(service.writes()) < 120


def test_rate_limits_pause_and_continue(box):
    hits = 0

    def limit(method, args, after):
        nonlocal hits
        if method == "modify" and not after and hits < 2:
            hits += 1
            raise http_error(403, "userRateLimitExceeded")

    box.service.faults.append(limit)
    call = Caller()
    outcome = run(box, call=call)
    assert outcome.done == 4 and call.waits == [60.0, 120.0]


def test_permission_errors_stop_without_bisecting(box):
    def deny(method, args, after):
        if method in ("modify", "batchModify"):
            raise http_error(403, "insufficientPermissions")

    box.service.faults.append(deny)
    outcome = run(box)
    assert outcome.stopped and outcome.done == 0
    assert len(box.service.writes()) == 2                 # the label, then one attempt


def test_cancel_between_batches(box):
    call = Caller()
    box.service.faults.append(
        lambda method, args, after: after and method in ("modify", "batchModify")
        and call.stop.set())
    outcome = run(box, call=call)
    assert outcome.cancelled and outcome.done and outcome.remaining
    box.service.faults.clear()
    assert apply.resume(box.service, box.store, 1, Caller()).remaining == 0


def test_interrupted_undo_is_finished(box):
    before = box.service.snapshot()
    run(box)

    def kill(method, args, after):
        if method in ("modify", "batchModify") and after:
            raise Crash()

    box.service.faults.append(kill)
    with pytest.raises(Crash):
        apply.undo(box.service, box.store, 1, Caller())
    box.service.faults.clear()
    summary = box.journal.summaries()[0]
    assert summary.can_undo and not summary.can_resume
    assert apply.undo(box.service, box.store, 1, Caller()).remaining == 0
    assert box.service.snapshot() == before
    with pytest.raises(gmail.ApplyError, match="nothing to undo"):
        apply.undo(box.service, box.store, 1, Caller())


def test_only_one_apply_at_a_time(box):
    proposal = prepare(box)
    with apply.exclusive(box.store):
        with pytest.raises(gmail.ApplyError, match="Another"):
            apply.run(box.service, proposal, box.store, Caller())
    assert not box.service.writes()


def test_undo_warns_about_later_applies(box):
    run(box, apply.Scope(rules=("file",)))
    (box.store.rules_dir / "default.json").write_text(json.dumps(
        {"rules": [{"name": "bin", "match": {"from": "news@x.com"}, "actions": ["trash"]}]}))
    run(box)
    assert "#2" in apply.undo_confirmation(box.store, 1)


def test_a_rule_cannot_add_a_system_label(box):
    (box.store.rules_dir / "default.json").write_text(json.dumps(
        {"rules": [{"name": "x", "match": {"from": "shop@x.com"}, "actions": ["label:Spam"]}]}))
    with pytest.raises(gmail.ApplyError, match="own labels"):
        prepare(box)


def test_command_line(box, monkeypatch, capsys):
    settings = box.root / "settings.json"
    monkeypatch.setattr(CommonSettings, "settings_path", classmethod(lambda cls: settings))
    monkeypatch.setattr(gmail, "connect", lambda *_a, **_k: box.service)
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    answers = iter(["no", "yes", "yes"])
    monkeypatch.setattr(builtins, "input", lambda _q: next(answers))
    data = ["--data-dir", str(box.root)]

    cli.main([*data, "apply", "--limit", "1", "--csv", str(box.root / "plan.csv")])
    assert not box.service.writes()
    cli.main([*data, "apply", "--rule", "bin"])
    cli.main([*data, "history"])
    assert "3 done" in capsys.readouterr().out
    cli.main([*data, "undo", "1"])
    assert box.service.snapshot() == {m: frozenset(h) for m, (_, h) in START.items()}


def test_sign_in_uses_its_own_token(tmp_path, monkeypatch):
    from common import auth
    asked = []
    monkeypatch.setattr(auth, "authorize", lambda *a, **kw: asked.append(kw) or None)
    (tmp_path / "credentials.json").write_text("{}")
    (tmp_path / "token.json").write_text("scraper's")
    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **kw: None)
    gmail.connect(tmp_path)
    assert asked[0]["token_name"] == "cleaner_token.json"
    assert asked[0]["scopes"] == ["https://www.googleapis.com/auth/gmail.modify"]
    assert auth.SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]
    assert (tmp_path / "token.json").read_text() == "scraper's"


def test_pause_holds_the_next_request_until_resumed(box):
    call = Caller()
    proposal = prepare(box)
    call.pause.set()
    worker = threading.Thread(target=apply.run, args=(box.service, proposal, box.store, call))
    worker.start()
    worker.join(timeout=0.3)
    assert worker.is_alive() and not box.service.writes()
    call.pause.clear()
    worker.join(timeout=5)
    assert not worker.is_alive() and set(states(box).values()) == {"done"}


@pytest.mark.parametrize("total, size", [(3, 1), (500, 1), (2000, 20), (250_000, 1000)])
def test_progress_moves_in_small_steps(total, size):
    assert apply._batch_size(total) == size


def test_progress_is_reported_for_each_message(box):
    seen = []
    run(box, call=Caller(report=lambda what, done, total: seen.append((done, total))))
    assert [done for done, total in seen if total == 4] == [0, 1, 2, 3, 4]


def test_requests_are_sent_in_parallel(box, monkeypatch):
    monkeypatch.setattr(apply, "_PARALLEL", 5)
    together = threading.Barrier(4, timeout=5)      # passes only if all four overlap
    box.service.faults.append(
        lambda method, args, after: method == "modify" and not after and together.wait())
    assert run(box).done == 4
    assert set(states(box).values()) == {"done"}


def test_paused_once_every_request_has_returned(box, monkeypatch):
    monkeypatch.setattr(apply, "_PARALLEL", 2)
    call, gate, started = Caller(), threading.Event(), threading.Barrier(3, timeout=5)

    def hold(method, args, after):
        if method == "modify" and not after and not gate.is_set():
            started.wait()
            gate.wait(5)

    box.service.faults.append(hold)
    worker = threading.Thread(target=run, args=(box,), kwargs={"call": call})
    worker.start()
    started.wait()                                   # two requests are out
    call.pause.set()
    assert not call.held.wait(0.3)                   # still "Pausing..."
    gate.set()
    assert call.held.wait(5)                         # "Paused."
    assert len(box.service.writes()) == 3            # the label and those two
    call.pause.clear()
    worker.join(timeout=5)
    assert set(states(box).values()) == {"done"}


def test_a_failure_still_records_the_requests_that_were_out(box, monkeypatch):
    monkeypatch.setattr(apply, "_PARALLEL", 5)
    together = threading.Barrier(4, timeout=5)

    def one_fails(method, args, after):
        if method == "modify" and not after:
            together.wait()
            if args["id"] == "a":
                raise http_error(403, "insufficientPermissions")

    box.service.faults.append(one_fails)
    outcome = run(box)
    assert outcome.stopped and outcome.done == 3
    assert states(box) == {"a": "sent", "b": "done", "c": "done", "d": "done"}


def test_eta_ignores_paused_time_and_counts_down():
    eta = formats.Eta()
    eta.tick(0, False)
    eta.progress(0, 100)
    eta.tick(1, False)
    eta.progress(5, 100)
    assert eta.left() is None                        # too little to go on
    eta.tick(10, False)
    eta.progress(20, 100)
    assert eta.left() == 40
    eta.tick(100, True)                              # paused
    assert eta.left() == 40
    eta.tick(105, False)
    assert eta.left() == 35
    assert [formats.duration(s) for s in (0.2, 75, 3700)] == ["1s", "1m 15s", "1h 1m"]


def test_a_cut_off_write_to_the_label_record_is_recovered(box):
    run(box)
    subprocess.run([sys.executable, "-c", f"""
import os, sqlite3
c = sqlite3.connect({str(box.store.state_path)!r}, isolation_level=None)
c.execute('PRAGMA cache_size=1')
c.execute('BEGIN IMMEDIATE')
c.executemany('INSERT INTO message_labels VALUES (?,?)', [(f'm{{i}}', 'x' * 200) for i in range(3000)])
os._exit(9)
"""])
    assert Path(f"{box.store.state_path}-journal").exists()
    assert planned(box) == {}


def test_the_label_record_is_saved_before_the_journal_says_done(box, monkeypatch):
    def killed(*_a, **_k):
        raise Crash()

    with monkeypatch.context() as patch:
        patch.setattr(apply.state, "record", killed)
        with pytest.raises(Crash):
            run(box)
    assert "done" not in states(box).values()
    apply.resume(box.service, box.store, 1, Caller())
    assert planned(box) == {}


def test_an_excluded_unconfirmed_message_is_held_and_can_be_undone(box, monkeypatch):
    def fail(method, args, after):
        if method == "modify" and after:
            raise http_error(500)

    box.service.faults.append(fail)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    run(box, apply.Scope(rules=("bin",)))
    box.service.faults.clear()
    sent = next(m for m, s in states(box).items() if s == "sent")
    box.store.set_excluded([sent], True)
    assert apply.resume(box.service, box.store, 1, Caller()).remaining == 0
    assert states(box)[sent] == "held"
    assert not box.journal.summaries()[0].can_resume
    apply.undo(box.service, box.store, 1, Caller())
    assert box.service.snapshot() == {m: frozenset(h) for m, (_, h) in START.items()}


def test_one_rule_applies_only_its_own_actions(box):
    (box.store.rules_dir / "default.json").write_text(json.dumps({"rules": [
        {"name": "file", "match": {"from": "news@x.com"}, "actions": ["archive"]},
        {"name": "read", "match": {"from": "news@x.com"}, "actions": ["label:News"]}]}))
    assert prepare(box, apply.Scope(rules=("file",))).changes["d"].actions == ("archive",)
    both = prepare(box, apply.Scope(rules=("file", "read"))).changes["d"]
    assert set(both.actions) == {"archive", "label:News"}


def test_being_offline_does_not_start_a_sign_in(tmp_path, monkeypatch):
    from google.auth.exceptions import TransportError

    from common import auth

    def offline(*_a):
        raise TransportError("no network")

    monkeypatch.setattr(auth, "load_credentials", offline)
    monkeypatch.setattr(auth, "authorize", lambda *a, **k: pytest.fail("opened the browser"))
    with pytest.raises(gmail.ApplyError, match="reach Google"):
        gmail.connect(tmp_path)


def _many(tmp_path, count=2000):
    start = {f"m{i:04d}": (f"m{i:04d}", {"INBOX"}) for i in range(count)}
    db, store = make_data(tmp_path, start, dict.fromkeys(start, "news@x.com"))
    service = FakeGmail(start, labels=("shopping", "News"))
    return start, db, store, service


def test_a_deleted_label_stops_the_apply_and_a_new_one_finishes(tmp_path):
    _, db, store, service = _many(tmp_path)
    proposal = apply.prepare(service, db, store, apply.Scope(), Caller())
    del service.label_names["News"]
    outcome = apply.run(service, proposal, store, Caller())
    assert "deleted in Gmail" in outcome.stopped
    assert (outcome.done, outcome.failed, outcome.remaining, outcome.skipped) == (0, 0, 0, 2000)
    assert len(service.writes()) == 1
    again = apply.prepare(service, db, store, apply.Scope(), Caller())
    assert again.new_labels == ["News"] and len(again.changes) == 2000
    assert apply.run(service, again, store, Caller()).done == 2000


def test_a_created_label_deleted_later_is_offered_again_and_undo_still_works(box):
    before = box.service.snapshot()
    run(box)
    news = next(i for i, n in box.service.label_names.items() if n == "News")
    del box.service.label_names[news]
    box.service.mail["d"][1].discard(news)          # Gmail takes it off the messages
    outcome = apply.undo(box.service, box.store, 1, Caller())
    assert (outcome.done, outcome.failed, outcome.remaining) == (4, 0, 0)
    assert box.service.snapshot() == before
    assert "label:News" in planned(box)["d"].actions


def test_undo_message_warns_about_later_applies(box):
    run(box, apply.Scope(rules=("file",)))
    (box.store.rules_dir / "default.json").write_text(json.dumps(
        {"rules": [{"name": "bin", "match": {"from": "news@x.com"}, "actions": ["trash"]}]}))
    run(box)
    later, first = box.journal.summaries()
    assert "Undo these first" in flows._undo_message(box.store, first)
    assert "Warning" not in flows._undo_message(box.store, later)


def test_a_proposal_names_only_the_rules_it_applies(box):
    keep = {"name": "friend", "match": {"from": "friend@x.com"}, "actions": ["keep"]}
    idle = {"name": "idle", "match": {"from": "nobody@x.com"}, "actions": ["trash"]}
    (box.store.rules_dir / "default.json").write_text(json.dumps({"rules": [*RULES, keep, idle]}))
    assert prepare(box).rules == ("bin", "file")
    assert prepare(box, apply.Scope(rules=("file", "idle"))).rules == ("file",)


def test_archiving_moves_rules_out_of_the_plan(box):
    second = box.store.rules_dir / "extra.json"
    other = {"name": "other", "match": {"from": "friend@x.com"}, "actions": ["trash"]}
    second.write_text(json.dumps({"rules": [other]}))

    box.store.archive_rules(("bin", "other", "gone already"))
    assert [r.name for r in box.store.load_rules()] == ["file"]
    assert json.loads(box.store.archive_path.read_text()) == {"rules": [RULES[0], other]}
    assert set(planned(box)) == {"d"}

    box.store.archive_rules(("file",))   # added to what is already there
    assert box.store.load_rules() == []
    assert json.loads(box.store.archive_path.read_text()) == {"rules": [RULES[0], other, RULES[1]]}


def test_the_journal_remembers_the_rules_applied(box):
    run(box, apply.Scope(rules=("bin",)))
    assert box.journal.summary(1).rules == ("bin",)
    assert flows._still_there(box.store, ("bin", "file")) == ("bin", "file")
    box.store.archive_rules(("bin",))
    assert flows._still_there(box.store, ("bin", "file")) == ("file",)


def test_an_older_journal_gains_the_rules_column(box):
    run(box, apply.Scope(rules=("bin",)))
    conn = sqlite3.connect(box.store.journal_path)
    conn.execute("ALTER TABLE applies DROP COLUMN rules")
    conn.close()
    assert box.journal.summary(1).rules == ()
    run(box, apply.Scope(rules=("file",)))
    assert box.journal.summary(2).rules == ("file",)
