"""Everything the screens show, loaded off the Tk thread."""
import queue
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from gmail_cleaner.cmd import mail
from gmail_cleaner.cmd.plan import Plan, build_plan
from gmail_cleaner.cmd.rules import RuleError, label_of
from gmail_cleaner.cmd.store import CleanerStore


@dataclass
class Snapshot:
    senders: list                      # sqlite rows from mail.sender_stats
    planned_by_sender: dict[str, int]
    plan: Plan | None                  # None when the rules couldn't be loaded
    order: dict[str, int]              # message id → position, newest first
    error: str = ""
    gmail_labels: list[str] = field(default_factory=list)   # labels that exist
    labels: list[str] = field(default_factory=list)         # plus ones rules would create
    at: float = 0.0                    # the time ages in the plan are measured from
    partial: bool = False              # senders only; the plan is still being worked out
    hidden: set[str] = field(default_factory=set)           # message ids never listed
    rules_by_sender: dict[str, int] = field(default_factory=dict)   # casefolded address


class Loader:
    """
    Runs loads off the Tk thread, one at a time. A request made while one is
    running waits for it, replacing any already waiting, and only the results of
    the newest request are handed back.
    """

    def __init__(self) -> None:
        self._results: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._waiting = None
        self._running = False
        self._newest = 0

    def request(self, work: Callable[[Callable], object]) -> None:
        """work(emit) returns the result; it can emit earlier ones on the way."""
        with self._lock:
            self._newest += 1
            self._waiting = (self._newest, work)
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._run, daemon=True).start()

    def results(self):
        """What has arrived for the newest request."""
        while True:
            try:
                number, result = self._results.get_nowait()
            except queue.Empty:
                return
            if number == self._newest:
                yield result

    def _run(self) -> None:
        while True:
            with self._lock:
                if self._waiting is None:
                    self._running = False
                    return
                (number, work), self._waiting = self._waiting, None

            def emit(result, number=number) -> None:
                self._results.put((number, result))

            try:
                emit(work(emit))
            except Exception as exc:  # anything must still reach the screen
                emit(exc)


def _rules_by_sender(rules) -> dict[str, int]:
    """
    How many rules name each address in a "from" filter, "is not" ones included.
    Domain filters don't count.
    """
    return Counter(address for rule in rules
                   for address in {a for match in (rule.match, *rule.unless)
                                   for a in match.get("from", ())})


def load_snapshot(db_path: Path, store: CleanerStore, at: float | None = None,
                  on_senders: Callable[[Snapshot], None] | None = None,
                  show_trashed: bool = False) -> Snapshot:
    """on_senders is given a partial snapshot as soon as the senders are known."""
    at = time.time() if at is None else at
    conn = mail.open_mail(db_path, store.index_path, state_path=store.state_path)
    try:
        senders = mail.sender_stats(conn, show_trashed)
        hidden = mail.hidden_ids(conn, show_trashed)
        gmail_labels = sorted(mail.user_label_names(conn), key=str.casefold)
        if on_senders:
            on_senders(Snapshot(senders, {}, None, {}, gmail_labels=gmail_labels,
                                labels=gmail_labels, at=at, partial=True,
                                hidden=hidden))
        order = {mid: i for i, mid in enumerate(mail.newest_ids(conn))}
        try:
            plan = build_plan(conn, store.load_rules(), store.load_exclusions(), now=at,
                              show_trashed=show_trashed)
        except (RuleError, OSError) as exc:
            # A bad rules or exclusions file: keep senders browsable, show no plan
            return Snapshot(senders, {}, None, order, f"No plan: {exc}",
                            gmail_labels, gmail_labels, hidden=hidden)
        planned: dict[str, int] = {}
        for mid in plan.changes:
            sender = plan.states[mid].from_addr
            planned[sender] = planned.get(sender, 0) + 1
        planned_labels = {label for r in plan.results for a in r.rule.actions
                          if (label := label_of(a)) is not None}
        labels = sorted(planned_labels | set(gmail_labels), key=str.casefold)
        return Snapshot(senders, planned, plan, order,
                        gmail_labels=gmail_labels, labels=labels, at=at,
                        hidden=hidden,
                        rules_by_sender=_rules_by_sender(r.rule for r in plan.results))
    finally:
        conn.close()
