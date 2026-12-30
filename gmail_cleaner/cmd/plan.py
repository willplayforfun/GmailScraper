"""
Work out what the rules would do. Nothing here talks to Gmail (see apply.py).

Per message, in order: protected and excluded messages are left alone; a "keep"
rule beats every other rule; "trash" replaces all other actions; otherwise the
actions of all matching rules are combined. Actions that wouldn't change
anything (archiving a message already out of the inbox) are dropped.

Mail already in Trash is never changed. With show_trashed, rules still report it
as matched.
"""
import time
from collections import defaultdict
from dataclasses import dataclass, field

from . import mail
from .rules import Rule, label_of


@dataclass(slots=True)
class Change:
    actions: tuple[str, ...]
    rules: tuple[str, ...]     # names of every rule that matched


@dataclass
class RuleResult:
    rule: Rule
    matched: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)  # ids this rule's actions reach
    protected: int = 0
    excluded: int = 0
    kept: int = 0              # saved by a "keep" rule
    overridden: int = 0        # trashed by another rule instead
    unchanged: int = 0         # already in the wanted state
    trashed: list[str] = field(default_factory=list)  # matched, already in Trash


@dataclass
class Plan:
    changes: dict[str, Change]
    results: list[RuleResult]
    states: dict[str, mail.MessageState]
    excluded: set[str]
    warnings: list[str]

    def totals(self) -> dict[str, int]:
        return totals(self.changes, self.states)


def totals(changes: dict[str, Change], states: dict[str, mail.MessageState]) -> dict[str, int]:
    """How many messages each kind of action reaches, and the size of those trashed."""
    found = {"messages": len(changes), "trash": 0, "archive": 0,
             "label": 0, "mark_read": 0, "trash_bytes": 0}
    for mid, change in changes.items():
        for kind in {a.split(":", 1)[0] for a in change.actions}:
            found[kind] += 1
        if "trash" in change.actions:
            found["trash_bytes"] += states[mid].size
    return found


def _needed(action: str, state: mail.MessageState) -> bool:
    if action == "archive":
        return state.in_inbox
    if action == "mark_read":
        return state.unread
    label = label_of(action)
    # Gmail label names don't differ by case alone
    return label is None or label.casefold() not in {n.casefold() for n in state.labels}


def build_plan(conn, rules: list[Rule], excluded: set[str], now: float | None = None,
               show_trashed: bool = False, protect_sent: bool = True,
               protect_chat: bool = True) -> Plan:
    now = time.time() if now is None else now
    states = mail.load_states(conn, protect_sent, protect_chat)
    results = [RuleResult(rule, matched=mail.matching_ids(conn, rule, now, show_trashed))
               for rule in rules]

    matched_by: dict[str, list[RuleResult]] = defaultdict(list)
    for result in results:
        for mid in result.matched:
            matched_by[mid].append(result)

    changes = {}
    for mid, hits in matched_by.items():
        state = states[mid]
        if state.trashed:
            for r in hits:
                r.trashed.append(mid)
            continue
        if state.protected:
            for r in hits:
                r.protected += 1
            continue
        if mid in excluded:
            for r in hits:
                r.excluded += 1
            continue
        if any("keep" in r.rule.actions for r in hits):
            for r in hits:
                if "keep" not in r.rule.actions:
                    r.kept += 1
            continue
        wanted = dict.fromkeys(a for r in hits for a in r.rule.actions)
        if "trash" in wanted:
            wanted = {"trash": None}
        actions = tuple(a for a in wanted if _needed(a, state))
        for r in hits:
            if set(r.rule.actions) & set(actions):
                r.changes.append(mid)
            elif "trash" in actions:
                r.overridden += 1
            else:
                r.unchanged += 1
        if actions:
            changes[mid] = Change(actions, tuple(r.rule.name for r in hits))

    if not show_trashed:
        excluded = {m for m in excluded if not (m in states and states[m].trashed)}

    known = mail.user_label_names(conn)
    warnings = []
    for rule in rules:
        for condition in (rule.match, *rule.unless):
            for name in condition.get("label", []):
                if name not in known:
                    warnings.append(f"'{rule.name}': there is no label '{name}'")
    return Plan(changes, results, states, excluded, warnings)
