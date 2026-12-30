"""
Carry out a plan in Gmail, and undo it. Independent of the GUI.

prepare() plans from the scraped data and builds the proposal to be shown; run()
sends exactly the changes in that proposal, by message id. Only scraped messages
are ever touched, and the mailbox isn't read first: a message moved or deleted
since it was scraped is not noticed. Rules are never run again.

Trash is done by adding the TRASH label (messages.modify, or batchModify for big
applies) rather than with messages.trash, which costs 20 quota units a message
and whose effect on undo is no better documented. Nothing is ever permanently deleted; Gmail itself empties Trash after 30 days.
"""
import sqlite3
from collections import defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from googleapiclient.errors import HttpError

from .. import formats
from . import mail, state
from .gmail import ApplyError, Caller, Cancelled, account_of, list_labels
from .journal import UNDOABLE, UNFINISHED, Item, Journal
from .plan import Change, Plan, build_plan, totals
from .rules import label_of
from .store import CleanerStore

BATCH_SIZE = 1000          # the most ids batchModify accepts
_REFUSED = (400, 404)      # Gmail rejects the request: narrow it down to the message
# Progress moves once a request, so requests are kept small enough to show it:
_ONE_BY_ONE = 500          # up to this many messages, one each (modify, 5 units)
_STEPS = 100               # beyond it, batches of about 1% (batchModify, 50 units)
_PARALLEL = 5              # requests in flight at once, so each needn't wait out the last
_LABEL_GONE = {            # by what was being sent
    "sent": "A label this apply adds was deleted in Gmail. To recreate it and finish, "
            "start a new apply",
    "undoing": "A label was deleted in Gmail during the undo. Undo again to finish",
}


@dataclass(frozen=True)
class Scope:
    """Which part of the plan to apply. Empty means all of it."""
    rules: tuple[str, ...] = ()
    message_ids: frozenset[str] | None = None
    limit: int | None = None   # the newest N

    def select(self, plan: Plan) -> dict[str, Change]:
        changes = self._by_rule(plan) if self.rules else plan.changes
        chosen = set(changes)
        if self.message_ids is not None:
            chosen &= self.message_ids
        ordered = sorted(chosen, reverse=True)[: self.limit]   # ids rise with time
        return {m: changes[m] for m in ordered}

    def _by_rule(self, plan: Plan) -> dict[str, Change]:
        """The chosen rules' changes, without what other rules would do to the same mail."""
        results = {r.rule.name: r for r in plan.results}
        if missing := [n for n in self.rules if n not in results]:
            raise ApplyError(f"There is no rule called '{missing[0]}'.")
        actions: dict[str, set[str]] = defaultdict(set)
        for name in self.rules:
            for mid in results[name].changes:
                actions[mid].update(results[name].rule.actions)
        return {m: replace(plan.changes[m], actions=tuple(
                    a for a in plan.changes[m].actions if a in wanted))
                for m, wanted in actions.items()}

    def describe(self) -> str:
        parts = []
        if self.rules:
            parts.append("rules: " + ", ".join(self.rules))
        if self.message_ids is not None:
            parts.append("chosen messages")
        if self.limit is not None:
            parts.append(f"newest {self.limit:,}")
        return "; ".join(parts) or "all changes"


@dataclass
class Proposal:
    """Exactly what run() will do."""
    account: str
    description: str
    changes: dict[str, Change]
    items: list[Item]
    new_labels: list[str]
    totals: dict[str, int]     # see plan.totals
    rules: tuple[str, ...]     # names of the rules whose changes these are


@dataclass
class Outcome:
    apply_id: int
    done: int = 0
    failed: int = 0
    skipped: int = 0
    remaining: int = 0
    cancelled: bool = False
    stopped: str = ""          # why it ended early, if not cancelled

    def describe(self, undo: bool = False) -> str:
        text = f"{'Undone' if undo else 'Changed'}: {self.done:,}"
        if self.failed:
            text += f", failed: {self.failed:,}"
        if self.skipped:
            text += f", skipped: {self.skipped:,}"
        if self.remaining:
            text += f", not finished: {self.remaining:,}"
        if self.cancelled:
            text += ". Cancelled"
        if self.stopped:
            text += f". Stopped: {self.stopped}"
        if self.failed or self.remaining:
            text += f". {'Undo' if undo else 'Resume'} apply #{self.apply_id} to try again"
        return text + "."


def different(shown: dict[str, Change], fresh: dict[str, Change]) -> str:
    """How the fresh changes differ from the ones shown; "" if they don't."""
    gone = len(shown.keys() - fresh.keys())
    new = len(fresh.keys() - shown.keys())
    altered = sum(shown[m].actions != fresh[m].actions for m in shown.keys() & fresh.keys())
    parts = [f"{n:,} {what}" for n, what in ((gone, "no longer planned"), (new, "newly planned"),
                                             (altered, "with different actions")) if n]
    return ", ".join(parts)


@contextmanager
def exclusive(store: CleanerStore):
    """One apply or undo at a time, across processes. Released if the process dies."""
    store.root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(store.lock_path, timeout=0)
    try:
        try:
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise ApplyError("Another apply or undo is running.") from exc
        yield
    finally:
        conn.close()


def _plan(db_path: Path, store: CleanerStore, now: float | None = None,
          protect_sent: bool = True, protect_chat: bool = True) -> Plan:
    conn = mail.open_mail(db_path, store.index_path, state_path=store.state_path)
    try:
        return build_plan(conn, store.load_rules(), store.load_exclusions(), now=now,
                          protect_sent=protect_sent, protect_chat=protect_chat)
    finally:
        conn.close()


def confirmation(proposal: Proposal) -> str:
    """What the user is asked to agree to."""
    counts = proposal.totals
    lines = [f"Account: {proposal.account}",
             f"Applying: {proposal.description}",
             f"Messages to change: {counts['messages']:,}", ""]
    if counts["trash"]:
        lines.append(f"Move to Trash: {counts['trash']:,} ({formats.size(counts['trash_bytes'])})")
    for key, name in (("archive", "Archive"), ("label", "Label"), ("mark_read", "Mark read")):
        if counts[key]:
            lines.append(f"{name}: {counts[key]:,}")
    if proposal.new_labels:
        lines.append(f"Labels to be created: {', '.join(proposal.new_labels)}")
    lines += ["", "Nothing is permanently deleted, and this can be undone."]
    if counts["trash"]:
        lines.append("Gmail empties Trash after 30 days; trashed mail can't be undone after that.")
    return "\n".join(lines)


def undo_confirmation(store: CleanerStore, apply_id: int) -> str:
    journal = Journal(store.journal_path)
    summary = _find(journal, apply_id)
    lines = [f"Undo apply #{apply_id} ({summary.description})?",
             f"Account: {summary.account}",
             f"Messages to restore: {summary.count(*UNDOABLE):,}",
             "Only the labels that apply changed are put back. Labels it created are kept."]
    if later := journal.later_overlapping(apply_id):
        lines.append("Warning: later applies changed some of the same messages: "
                     f"{', '.join(f'#{i}' for i in later)}. Undo those first.")
    return "\n".join(lines)


def prepare(service, db_path: Path, store: CleanerStore, scope: Scope, call: Caller,
            now: float | None = None,
            protect_sent: bool = True, protect_chat: bool = True) -> Proposal:
    """Read labels from Gmail, plan with them, and work out each message's change."""
    with exclusive(store):
        account = account_of(service, call)
        plan = _plan(db_path, store, now, protect_sent, protect_chat)
        changes = scope.select(plan)
        existing = {l["name"].casefold(): l["id"] for l in list_labels(service, call)
                    if l["type"].lower() == "user"}
        current = state.current_labels(db_path, store.state_path, changes)
        items, kept, new_labels = [], {}, {}
        for mid, change in changes.items():
            if mid not in current:
                continue
            labels = current[mid]
            add, remove = [], []
            for action in change.actions:
                if action == "trash":
                    add.append("TRASH")
                    remove.append("INBOX")
                elif action == "archive":
                    remove.append("INBOX")
                elif action == "mark_read":
                    remove.append("UNREAD")
                else:
                    name = label_of(action)
                    label_id = existing.get(name.casefold())
                    if label_id is None:
                        if name.upper() in state.SYSTEM_LABELS + ("IMPORTANT",):
                            raise ApplyError(f"'{name}' is one of Gmail's own labels; "
                                             "a rule can't add it.")
                        name = new_labels.setdefault(name.casefold(), name)
                        add.append(f"label:{name}")
                    else:
                        add.append(label_id)
            add = tuple(dict.fromkeys(a for a in add if a not in labels))
            remove = tuple(dict.fromkeys(r for r in remove if r in labels))
            if add or remove:
                items.append(Item(mid, add, remove, tuple(sorted(labels)), "planned"))
                kept[mid] = change
        # a "keep" rule, or one with nothing left to do, isn't being applied
        rules = tuple(r.rule.name for r in plan.results
                      if (not scope.rules or r.rule.name in scope.rules)
                      and not kept.keys().isdisjoint(r.changes))
        return Proposal(account, scope.describe(), kept, items, sorted(new_labels.values()),
                        totals(kept, plan.states), rules)


def run(service, proposal: Proposal, store: CleanerStore, call: Caller) -> Outcome:
    """Make the proposal's changes. The caller has had it confirmed."""
    if not proposal.items:
        raise ApplyError("There is nothing to change.")
    with exclusive(store):
        journal = Journal(store.journal_path)
        _same_account(service, call, proposal.account)
        apply_id = journal.create(proposal.account, proposal.description, proposal.items,
                                  proposal.rules)
        return _send(service, journal, store, apply_id, call)


def resume(service, store: CleanerStore, apply_id: int, call: Caller) -> Outcome:
    """
    Finish an apply that was interrupted or had failures. Messages excluded since
    are left alone; repeating a label change does no harm.
    """
    with exclusive(store):
        journal = Journal(store.journal_path)
        summary = _find(journal, apply_id)
        if not summary.can_resume:
            raise ApplyError(f"Apply #{apply_id} has nothing to resume.")
        _same_account(service, call, summary.account)
        excluded = store.load_exclusions()
        held = [i for i in journal.items(apply_id, *UNFINISHED) if i.message_id in excluded]
        # one that may already have been applied is held, so it can still be undone
        for was_sent, new_state in ((True, "held"), (False, "skipped")):
            journal.mark(apply_id, [i.message_id for i in held if (i.state == "sent") == was_sent],
                         new_state, "excluded")
        return _send(service, journal, store, apply_id, call)


def undo(service, store: CleanerStore, apply_id: int, call: Caller) -> Outcome:
    """Reverse what an apply changed, and only that. Also finishes an interrupted undo."""
    with exclusive(store):
        journal = Journal(store.journal_path)
        summary = _find(journal, apply_id)
        if not summary.can_undo:
            raise ApplyError(f"Apply #{apply_id} has nothing to undo.")
        _same_account(service, call, summary.account)
        journal.start_undo(apply_id)
        items = journal.items(apply_id, *UNDOABLE)
        outcome = Outcome(apply_id)
        # a deleted label is already off every message: leave it out, restore the rest
        gone = _deleted(service, call, (label for i in items for label in i.add))
        state.forget_labels(store.state_path, gone)
        reverse = [replace(i, add=i.remove, remove=tuple(a for a in i.add if a not in gone))
                   for i in items]
        nothing_left = [i.message_id for i in reverse if not (i.add or i.remove)]
        journal.mark(apply_id, nothing_left, "undone")
        outcome.done = len(nothing_left)
        reverse = [i for i in reverse if i.add or i.remove]
        _modify(service, journal, store, reverse, call, outcome,
                sending="undoing", sent_ok="undone", refused="done", prefix="undo: ")
        outcome.remaining = len(journal.items(apply_id, *UNDOABLE)) - outcome.failed
        return outcome


def _find(journal: Journal, apply_id: int):
    summary = journal.summary(apply_id)
    if summary is None:
        raise ApplyError(f"There is no apply #{apply_id}.")
    return summary


def _same_account(service, call: Caller, account: str) -> None:
    signed_in = account_of(service, call)
    if signed_in.casefold() != account.casefold():
        raise ApplyError(f"Signed in as {signed_in}, but this was planned for {account}.")


def _deleted(service, call: Caller, label_ids) -> set[str]:
    """Which of these labels are no longer in Gmail."""
    wanted = set(label_ids) - set(state.SYSTEM_LABELS)
    if not wanted:
        return set()
    return wanted - {l["id"] for l in list_labels(service, call)}


def _ensure_labels(service, call: Caller, names: list[str]) -> dict[str, str]:
    """name → id for each, creating the missing ones. Only ever maps to user labels."""
    def existing() -> dict[str, str]:
        return {l["name"].casefold(): l["id"] for l in list_labels(service, call)
                if l["type"].lower() == "user"}

    have, ids = existing(), {}
    for name in names:
        label_id = have.get(name.casefold())
        if label_id is None:
            body = {"name": name, "labelListVisibility": "labelShow",
                    "messageListVisibility": "show"}
            try:
                label_id = call(lambda: service.users().labels().create(userId="me", body=body),
                                "labels.create")["id"]
            except HttpError as exc:
                label_id = existing().get(name.casefold())   # someone else just made it
                if label_id is None:
                    raise ApplyError(f"Couldn't create the label '{name}': {exc}") from exc
        ids[name] = label_id
    return ids


def _send(service, journal: Journal, store: CleanerStore, apply_id: int,
          call: Caller) -> Outcome:
    outcome = Outcome(apply_id)
    try:
        names = sorted({name for i in journal.items(apply_id, *UNFINISHED) for a in i.add
                        if (name := label_of(a)) is not None})
        created = _ensure_labels(service, call, names) if names else {}
        if created:
            # now, not with the first change: a resume wouldn't know these names
            state.record_labels(store.state_path, created)
            journal.resolve_labels(apply_id, created)
        _modify(service, journal, store, journal.items(apply_id, *UNFINISHED), call, outcome,
                sending="sent", sent_ok="done", refused="failed")
    except Cancelled:
        outcome.cancelled = True
    except ApplyError as exc:
        outcome.stopped = str(exc)
    counts = journal.summary(apply_id).counts
    outcome.failed = counts.get("failed", 0)
    outcome.skipped = counts.get("skipped", 0)
    outcome.remaining = counts.get("planned", 0) + counts.get("sent", 0)
    return outcome


def _drop(journal: Journal, store: CleanerStore, apply_id: int, gone: set[str],
          refused: list[Item], sending: str) -> None:
    """Settle the journal after Gmail refused a change because a label was deleted."""
    state.forget_labels(store.state_path, gone)
    if sending == "undoing":          # still to be undone; the next undo leaves the label out
        journal.mark(apply_id, [i.message_id for i in refused], "done")
        return
    # Don't send these again. One sent before may have been applied, so it stays undoable.
    unsent = [i.message_id for i in journal.items(apply_id, "planned", "failed")
              if gone & set(i.add)]
    journal.mark(apply_id, unsent + [i.message_id for i in refused if i.state != "sent"],
                 "skipped", "label deleted")
    journal.mark(apply_id, [i.message_id for i in refused if i.state == "sent"], "held",
                 "label deleted")


def _batch_size(total: int) -> int:
    return 1 if total <= _ONE_BY_ONE else min(BATCH_SIZE, total // _STEPS)


def _modify(service, journal: Journal, store: CleanerStore, items: list[Item], call: Caller,
            outcome: Outcome, sending: str, sent_ok: str, refused: str,
            prefix: str = "") -> None:
    """
    Send the items in batches of identical changes, several requests at a time.
    Only this thread writes the journal: `sending` before a request is started and
    `sent_ok` once it returns. batchModify reports one error for the whole batch
    and isn't documented as atomic, so a refused batch is halved until the bad
    messages are found; repeating a label change does no harm.
    """
    groups: dict[tuple, list[str]] = defaultdict(list)
    for item in items:
        groups[(item.add, item.remove)].append(item.message_id)
    size = _batch_size(len(items))
    work = deque((key, ids[n:n + size]) for key, ids in groups.items()
                 for n in range(0, len(ids), size))
    total, finished = len(items), 0
    by_id = {item.message_id: item for item in items}
    what = "Undoing" if sending == "undoing" else "Applying"
    running: dict = {}                    # future → (change, ids)
    ended: Exception | None = None        # why no more requests are being started

    def send(add: tuple, remove: tuple, ids: list[str]) -> None:
        body = {"addLabelIds": list(add), "removeLabelIds": list(remove)}
        messages = service.users().messages
        if len(ids) == 1:
            call(lambda: messages().modify(userId="me", id=ids[0], body=body), "messages.modify")
        else:
            call(lambda: messages().batchModify(userId="me", body={"ids": ids, **body}),
                 "messages.batchModify")

    try:
        call.report(what, 0, total)
        with ThreadPoolExecutor(max_workers=_PARALLEL) as pool:
            while True:
                while (work and len(running) < _PARALLEL and ended is None
                       and not call.stop.is_set() and not call.pause.is_set()):
                    (add, remove), ids = work.popleft()
                    journal.mark(outcome.apply_id, ids, sending)
                    running[pool.submit(send, add, remove, ids)] = ((add, remove), ids)
                if not running:
                    if ended is not None or not work:
                        break
                    call.check()          # paused: hold here; cancelled: leave
                    continue
                returned, _ = wait(running, timeout=0.05, return_when=FIRST_COMPLETED)
                for future in returned:
                    (add, remove), ids = running.pop(future)
                    try:
                        future.result()
                    except HttpError as exc:
                        if exc.resp.status not in _REFUSED:
                            # outcome unknown (server error) or nothing will work (permission)
                            ended = ApplyError(f"Gmail returned an error: {exc}")
                        elif gone := _deleted(service, call, add + remove):
                            # every message with this label would be refused
                            _drop(journal, store, outcome.apply_id, gone,
                                  [by_id[m] for m in ids], sending)
                            ended = ApplyError(_LABEL_GONE[sending])
                        elif len(ids) > 1:
                            middle = len(ids) // 2
                            work.extendleft([((add, remove), ids[middle:]),
                                             ((add, remove), ids[:middle])])
                        else:
                            journal.mark(outcome.apply_id, ids, refused, prefix + str(exc))
                            outcome.failed += 1
                            finished += 1
                    except ApplyError as exc:     # including Cancelled
                        ended = exc
                    else:                         # recorded even if another has failed
                        # the record first: until the journal says otherwise, resume or
                        # undo will send these again and record them then
                        state.record(store.state_path, {m: by_id[m].previous for m in ids}, list(add),
                                     list(remove))
                        journal.mark(outcome.apply_id, ids, sent_ok)
                        outcome.done += len(ids)
                        finished += len(ids)
                        call.report(what, finished, total)
        if ended is not None:
            raise ended
    except Cancelled:
        outcome.cancelled = True
    except ApplyError as exc:
        outcome.stopped = str(exc)
