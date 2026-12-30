"""Planning against a small made-up mailbox."""
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from common.db import open_db
from gmail_cleaner.cmd import mail
from gmail_cleaner.cmd.plan import build_plan
from gmail_cleaner.cmd.rule_form import (Condition, RuleForm, from_form, sender_form,
                                         suggested_name, to_form)
from gmail_cleaner.cmd.rules import RuleError, parse_rule, rule_counts, uses_sender
from gmail_cleaner.cmd.store import CleanerStore
from gmail_cleaner.gui.session import Loader, load_snapshot
from gmail_cleaner.gui.tag_entry import split_pasted

NOW = 1_800_000_000.0
DAY_MS = 86_400_000


def add(conn, mid, sender, subject="Hello", age_days=400, thread=None, labels=(),
        starred=0, inbox=1, unread=0, body="text"):
    conn.execute(
        "INSERT INTO messages(id, thread_id, from_addr, subject, body_text, internal_date, "
        "size_estimate, is_unread, is_starred, is_inbox, raw_path, fetched_at) "
        "VALUES (?,?,?,?,?,?,1000,?,?,?,'x',0)",
        (mid, thread or mid, sender, subject, body,
         int(NOW * 1000) - age_days * DAY_MS, unread, starred, inbox))
    for label in labels:
        conn.execute("INSERT OR IGNORE INTO labels VALUES (?,?,?)",
                     (label, label, "user" if label.islower() else "system"))
        conn.execute("INSERT INTO message_labels VALUES (?,?)", (mid, label))


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "gmail.sqlite"
    conn = open_db(str(path))
    add(conn, "old", "deals@shop.com", "Big SALE")
    add(conn, "new", "deals@shop.com", age_days=3)
    add(conn, "order", "deals@shop.com", "Your Order shipped")
    add(conn, "starred", "deals@shop.com", starred=1)
    add(conn, "thread", "deals@shop.com", thread="t")
    add(conn, "reply", "me@example.com", thread="t", labels=["SENT"])
    add(conn, "trashed", "deals@shop.com", labels=["TRASH"])
    add(conn, "sub", "a@mail.shop.com", inbox=0)
    add(conn, "lookalike", "a@notshop.com")
    conn.commit()
    conn.close()
    return path


def rule(name="r", actions=("trash",), unless=(), **match):
    return parse_rule({"name": name, "match": match, "unless": list(unless),
                       "actions": list(actions)}, Path("t.json"), "t")


def plan_for(db_path, *rules, excluded=(), protect_sent=True, protect_chat=True):
    conn = mail.open_mail(db_path, db_path.parent / "index.sqlite")
    try:
        return build_plan(conn, list(rules), set(excluded), now=NOW,
                          protect_sent=protect_sent, protect_chat=protect_chat)
    finally:
        conn.close()


def test_protections_and_domain_matching(db_path):
    plan = plan_for(db_path, rule(from_domain="shop.com", older_than_days=30))
    assert set(plan.changes) == {"old", "order", "starred", "sub"}
    assert plan.results[0].protected == 1  # thread I replied in


def test_sent_mail_and_its_threads_can_be_unprotected(db_path):
    rules = (rule(from_domain="shop.com"), rule(name="mine", **{"from": "me@example.com"}))
    assert not {"thread", "reply"} & set(plan_for(db_path, *rules).changes)
    plan = plan_for(db_path, *rules, protect_sent=False)
    assert {"thread", "reply"} <= set(plan.changes)
    assert [r.protected for r in plan.results] == [0, 0]


def test_chats_can_be_unprotected(db_path):
    conn = open_db(str(db_path))
    add(conn, "chat", "friend@example.com", labels=["CHAT"])
    conn.commit()
    conn.close()
    chats = rule(**{"from": "friend@example.com"})
    assert not plan_for(db_path, chats).changes
    assert set(plan_for(db_path, chats, protect_chat=False).changes) == {"chat"}


def test_unless_keep_and_exclusions(db_path):
    plan = plan_for(
        db_path,
        rule(from_domain="shop.com", unless=[{"subject_contains": "order"}]),
        rule("keep new", actions=["keep"], newer_than_days=30),
        excluded=["sub"])
    assert set(plan.changes) == {"old", "starred"}
    assert (plan.results[0].kept, plan.results[0].excluded) == (1, 1)


def test_trash_replaces_other_actions_and_no_ops_drop(db_path):
    plan = plan_for(
        db_path,
        rule("tidy", actions=["archive", "label:shopping"], from_domain="shop.com"),
        rule("bin", subject_contains="sale"))
    assert plan.changes["old"].actions == ("trash",)
    assert plan.changes["sub"].actions == ("label:shopping",)  # already archived
    assert plan.results[0].overridden == 1
    assert plan.totals()["trash"] == 1


def test_like_wildcards_are_literal(db_path):
    assert not plan_for(db_path, rule(from_domain="sho_.com")).changes
    assert not plan_for(db_path, rule(from_domain="%")).changes


@pytest.mark.parametrize("data", [
    {"name": "r", "match": {}, "actions": ["trash"]},
    {"name": "r", "match": {"older_than_day": 3}, "actions": ["trash"]},
    {"name": "r", "match": {"from": [""]}, "actions": ["trash"]},
    {"name": "r", "match": {"older_than_days": True}, "actions": ["trash"]},
    {"name": "r", "match": {"from": "a@b.c"}, "actions": ["delete"]},
    {"name": "r", "match": {"from": "a@b.c"}, "actions": ["trash", "archive"]},
    {"name": "r", "match": {"from": "a@b.c"}, "actions": ["trash"], "unles": []},
])
def test_bad_rules_are_rejected(tmp_path, data):
    with pytest.raises(RuleError):
        parse_rule(data, tmp_path / "x.json", "x")


def test_store_round_trip(tmp_path):
    store = CleanerStore(tmp_path)
    data = {"name": "n", "match": {"from": "a@b.c"}, "actions": ["archive"]}
    assert [store.add_rule(data), store.add_rule(data)] == ["n", "n (2)"]
    store.delete_rule("n")
    assert [r.name for r in store.load_rules()] == ["n (2)"]
    store.set_excluded(["1", "2"], True)
    store.set_excluded(["1"], False)
    assert store.load_exclusions() == {"2"}


@pytest.mark.parametrize("text", [
    "{", json.dumps([]), '{"rules": [{"name":"a","match":{"from":"a","from":"b"},"actions":["trash"]}]}'])
def test_one_bad_file_fails_the_load(tmp_path, text):
    store = CleanerStore(tmp_path)
    store.add_rule({"name": "good", "match": {"from": "a@b.c"}, "actions": ["keep"]})
    (store.rules_dir / "bad.json").write_text(text)
    with pytest.raises(RuleError):
        store.load_rules()


def test_index_follows_the_scraper_database(db_path):
    assert "extra" not in plan_for(db_path, rule(from_domain="shop.com")).changes
    conn = open_db(str(db_path))
    add(conn, "extra", "x@shop.com", body="Unsubscribe here")
    conn.commit()
    conn.close()
    assert "extra" in plan_for(db_path, rule(body_contains="unsubscribe")).changes


def test_chosen_rules_dir(tmp_path):
    chosen = tmp_path / "mine"
    store = CleanerStore(tmp_path, str(chosen))
    with pytest.raises(RuleError):   # missing is an error, not "no rules"
        store.load_rules()
    chosen.mkdir()
    store.add_rule({"name": "n", "match": {"from": "a@b.c"}, "actions": ["keep"]})
    assert (chosen / "default.json").exists()


FULL_RULE = {
    "name": "Everything", "match": {
        "from": ["a@b.c"], "from_domain": ["b.c"], "subject_contains": ["Sale, now", "Deal"],
        "body_contains": ["x"], "label": ["My Label"], "category": ["social", "promotions"],
        "older_than_days": 0, "newer_than_days": 9, "larger_than_kb": 5,
        "unread": False, "in_inbox": True},
    "unless": [{"subject_contains": ["keep", "save"]}, {"from": ["d@e.f"]}, {"larger_than_kb": 99},
               {"unread": True}, {"from": ["g@h.i"], "subject_contains": ["both"]}],
    "actions": ["label:One", "label:Two", "archive", "mark_read"]}


def test_editing_a_rule_loses_nothing():
    again = from_form(to_form(FULL_RULE))
    assert again["match"] == FULL_RULE["match"]
    assert again["actions"] == FULL_RULE["actions"]

    def by_text(entries):
        return sorted(json.dumps(e, sort_keys=True) for e in entries)
    assert by_text(again["unless"]) == by_text(FULL_RULE["unless"])


@pytest.mark.parametrize("conditions", [
    [],
    [Condition("from", "is not", ["a@b.c"])],               # only a "not"
    [Condition("from", "is", ["a@b.c"]), Condition("subject", "contains", "")],   # unfilled
    [Condition("age", "older than", "a week")],
    [Condition("age", "older than", "1"), Condition("age", "older than", "2")],
])
def test_incomplete_filters_are_refused(conditions):
    with pytest.raises(RuleError):
        from_form(RuleForm(conditions=conditions))


def test_organize_needs_something_to_do():
    with pytest.raises(RuleError):
        from_form(sender_form(["a@b.c"], "organize"))


def test_suggested_names():
    assert suggested_name(RuleForm()) == "Trash mail"
    assert suggested_name(sender_form(["a@b.c"])) == "Trash a@b.c"
    assert suggested_name(sender_form(["a@b.c"], "organize", add_labels=True, labels=["News"])) == "Label a@b.c as News"


def test_replace_rule_keeps_file_and_position(tmp_path):
    store = CleanerStore(tmp_path)
    for name in ("a", "b", "c"):
        store.add_rule({"name": name, "match": {"from": "x@y.z"}, "actions": ["trash"]})
    changed = {**store.rule_data("b"), "name": "B2", "actions": ["keep"]}
    store.replace_rule("b", changed)
    assert [r.name for r in store.load_rules()] == ["a", "B2", "c"]
    with pytest.raises(RuleError):
        store.replace_rule("a", {**changed, "name": "c"})


def test_labels_count_only_when_ticked():
    unticked = sender_form(["a@b.c"], "organize", archive=True, labels=["News"])
    assert from_form(unticked)["actions"] == ["archive"]
    with pytest.raises(RuleError) as error:   # ticked but empty, even with another action
        from_form(sender_form(["a@b.c"], "organize", archive=True, add_labels=True))
    assert error.value.where == "labels"


@pytest.mark.parametrize("text", ["{", "{}", "[]", '{"message_ids": "abc"}'])
def test_damaged_exclusions_are_reported(tmp_path, text):
    store = CleanerStore(tmp_path)
    store.root.mkdir()
    store.exclusions_path.write_text(text)
    with pytest.raises(RuleError):
        store.load_exclusions()


def test_opening_without_refresh_never_builds_the_index(db_path):
    index = db_path.parent / "index.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        mail.open_mail(db_path, index, refresh=False)
    assert not index.exists()


def test_editor_reads_padded_text():
    form = to_form({"name": "n", "match": {"category": " social "}, "actions": [" archive "]})
    assert form.archive
    assert form.conditions[0].value == ["social"]


def test_changing_a_missing_rule_is_reported(tmp_path):
    with pytest.raises(RuleError):
        CleanerStore(tmp_path).delete_rule("gone")


def test_snapshot(db_path, tmp_path):
    store = CleanerStore(tmp_path)
    store.add_rule({"name": "n", "match": {"from": "deals@shop.com"}, "actions": ["label:New"]})
    snapshot = load_snapshot(db_path, store)
    assert not snapshot.error
    assert snapshot.planned_by_sender == {"deals@shop.com": 4}
    assert "New" in snapshot.labels and "New" not in snapshot.gmail_labels
    assert next(iter(snapshot.order)) == "new"   # newest first


def test_snapshot_without_a_plan_still_lists_senders(db_path, tmp_path):
    store = CleanerStore(tmp_path)
    store.rules_dir.mkdir(parents=True)
    (store.rules_dir / "bad.json").write_text("{")
    snapshot = load_snapshot(db_path, store)
    assert snapshot.plan is None and "bad.json" in snapshot.error
    assert snapshot.senders


def test_starred_filter_on_new_rules(db_path):
    form = sender_form(["deals@shop.com"], skip_starred=True)
    data = {**from_form(form), "name": "n"}
    assert data["match"] == {"from": ["deals@shop.com"], "starred": False}
    assert to_form(data).conditions == form.conditions
    assert "starred" not in plan_for(db_path, parse_rule(data, Path("t.json"), "t")).changes
    with pytest.raises(RuleError):
        from_form(RuleForm(conditions=[Condition("starred", "is", False)]))


def test_sender_matching_ignores_case_through_the_index(db_path):
    conn = open_db(str(db_path))
    add(conn, "caps", "News@Caps.COM")
    conn.commit()
    conn.close()
    plan = plan_for(db_path, rule(**{"from": "news@caps.com"}),
                    rule("domain", from_domain="CAPS.com"))
    assert [r.matched for r in plan.results] == [["caps"], ["caps"]]


def test_senders_are_handed_over_before_the_plan(db_path, tmp_path):
    early = []
    snapshot = load_snapshot(db_path, CleanerStore(tmp_path), on_senders=early.append)
    assert early[0].partial and early[0].plan is None
    assert early[0].senders and not snapshot.partial


def test_loader_runs_one_at_a_time_and_keeps_only_the_newest():
    loader, release, ran, got = Loader(), threading.Event(), [], []

    def job(name):
        def work(emit):
            ran.append(name)
            release.wait(5)
            return name
        return work

    loader.request(job("first"))
    while not ran:
        time.sleep(0.001)
    loader.request(job("second"))
    loader.request(job("third"))
    assert ran == ["first"]          # nothing runs beside the first
    release.set()
    deadline = time.time() + 5
    while not got and time.time() < deadline:
        got += loader.results()
    assert got == ["third"] and ran == ["first", "third"]


def test_duplicating_a_rule_copies_it_in_place(tmp_path):
    store = CleanerStore(tmp_path)
    for name in ("first", "last"):
        store.add_rule({"name": name, "match": {"from": ["a@b.com"]},
                        "unless": [{"starred": True}], "actions": ["trash"]})
    assert store.duplicate_rule("first") == "first (copy)"
    assert store.duplicate_rule("first") == "first (copy) (2)"
    assert [r.name for r in store.load_rules()] == [
        "first", "first (copy) (2)", "first (copy)", "last"]
    assert store.rule_data("first (copy)") == {**store.rule_data("first"), "name": "first (copy)"}


def test_pasted_senders_are_split_into_addresses():
    text = "a@b.com\nc@d.com, e@f.com; Name <g@h.com>\r\n\n"
    assert split_pasted(text) == ["a@b.com", "c@d.com", "e@f.com", "g@h.com"]


def test_trashed_mail_is_left_out_unless_asked_for(db_path, tmp_path):
    store = CleanerStore(tmp_path)
    store.add_rule({"name": "n", "match": {"from": "deals@shop.com"}, "actions": ["trash"]})
    store.set_excluded(["trashed", "new"], True)

    def listed(snapshot):
        conn = mail.open_mail(db_path, store.index_path, refresh=False)
        try:
            return mail.sender_ids(conn, "deals@shop.com", 20, skip=snapshot.hidden)
        finally:
            conn.close()

    def count(snapshot):
        return next(r["messages"] for r in snapshot.senders
                    if r["from_addr"] == "deals@shop.com")

    hidden = load_snapshot(db_path, store)
    result = hidden.plan.results[0]
    assert "trashed" not in result.matched and not result.trashed
    assert hidden.plan.excluded == {"new"}
    assert "trashed" not in listed(hidden)

    shown = load_snapshot(db_path, store, show_trashed=True)
    result = shown.plan.results[0]
    assert result.trashed == ["trashed"] and "trashed" in result.matched
    assert "trashed" not in shown.plan.changes
    assert shown.plan.excluded == {"new", "trashed"}
    assert "trashed" in listed(shown)
    assert count(shown) == count(hidden) + 1


def test_rules_counted_by_sender(db_path, tmp_path):
    store = CleanerStore(tmp_path / "data")
    for match, unless in (
            ({"from": ["Deals@Shop.com", "deals@shop.com"]}, []),
            ({"subject_contains": "sale"}, [{"from": "deals@shop.com"}]),
            ({"from_domain": "shop.com", "from": "deals@shop.com"}, [])):
        store.add_rule({"name": "r", "match": match, "unless": unless, "actions": ["trash"]})
    snapshot = load_snapshot(db_path, store)
    assert snapshot.rules_by_sender == {"deals@shop.com": 3, "a@mail.shop.com": 1}


@pytest.mark.parametrize("term, expected", [
    ("Deals@Shop.com", ["address", "domain"]),
    ("a@mail.shop.com", ["domain", "subdomain"]),
    ("shop.com", ["address", "domain", "subdomain"]),
    ("@mail.shop.com", ["domain", "subdomain"]),
    ("a@notshop.com", []),
    ("hop.com", []),
])
def test_rules_for_a_sender_or_domain(term, expected):
    rules = [rule("address", **{"from": "deals@shop.com"}),
             rule("domain", from_domain="shop.com"),
             rule("subdomain", subject_contains="x", unless=[{"from_domain": "mail.shop.com"}]),
             rule("other", subject_contains="shop.com")]
    assert [r.name for r in rules if uses_sender(r, term)] == expected
    if "@" in term.lstrip("@"):   # the Rules column and the filter must agree
        assert rule_counts(rules, [term]).get(term.casefold(), 0) == len(expected)
