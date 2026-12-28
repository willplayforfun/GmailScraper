"""Everything the screens show, loaded off the Tk thread."""
import time
from dataclasses import dataclass, field
from pathlib import Path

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


def load_snapshot(db_path: Path, store: CleanerStore, at: float | None = None) -> Snapshot:
    at = time.time() if at is None else at
    conn = mail.open_mail(db_path, store.index_path, state_path=store.state_path)
    try:
        senders = mail.sender_stats(conn)
        gmail_labels = sorted(mail.user_label_names(conn), key=str.casefold)
        order = {mid: i for i, mid in enumerate(mail.newest_ids(conn))}
        try:
            plan = build_plan(conn, store.load_rules(), store.load_exclusions(), now=at)
        except (RuleError, OSError) as exc:
            # A bad rules or exclusions file: keep senders browsable, show no plan
            return Snapshot(senders, {}, None, order, f"No plan: {exc}",
                            gmail_labels, gmail_labels)
        planned: dict[str, int] = {}
        for mid in plan.changes:
            sender = plan.states[mid].from_addr
            planned[sender] = planned.get(sender, 0) + 1
        planned_labels = {label for r in plan.results for a in r.rule.actions
                          if (label := label_of(a)) is not None}
        labels = sorted(planned_labels | set(gmail_labels), key=str.casefold)
        return Snapshot(senders, planned, plan, order,
                        gmail_labels=gmail_labels, labels=labels, at=at)
    finally:
        conn.close()
