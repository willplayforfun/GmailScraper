"""
Load cleanup rules from JSON. The format is documented in ../RULES.md.

Loading is strict: anything unrecognised is an error, and one bad file fails the
whole load. A silently skipped condition or "keep" rule would widen a delete.
"""
import json
from dataclasses import dataclass
from pathlib import Path

CATEGORIES = ("personal", "social", "promotions", "updates", "forums")
SIMPLE_ACTIONS = ("trash", "archive", "mark_read", "keep")

_TEXT_LIST_KEYS = ("from", "from_domain", "subject_contains", "body_contains")
_COUNT_KEYS = ("older_than_days", "newer_than_days", "larger_than_kb")
_FLAG_KEYS = ("unread", "in_inbox", "starred")
MATCH_KEYS = (*_TEXT_LIST_KEYS, "category", "label", *_COUNT_KEYS, *_FLAG_KEYS)


class RuleError(ValueError):
    """
    A rule is invalid. `where` names the part of the editor at fault: a filter's
    position, or "filters", "labels" or "name"; None if it isn't one of those.
    """

    def __init__(self, message: str, where: int | str | None = None) -> None:
        super().__init__(message)
        self.where = where


@dataclass(frozen=True)
class Rule:
    name: str
    match: dict
    unless: tuple[dict, ...]   # a message matching any of these is left alone
    actions: tuple[str, ...]   # SIMPLE_ACTIONS or "label:<name>"
    source: Path


def label_of(action: str) -> str | None:
    """The label a "label:<name>" action adds; None for any other action."""
    return action.removeprefix("label:") if action.startswith("label:") else None


def _named_senders(rule: Rule) -> tuple[set[str], set[str]]:
    """The addresses and domains in a rule's "from" filters, "is not" ones included."""
    matches = (rule.match, *rule.unless)
    return ({a for m in matches for a in m.get("from", ())},
            {d for m in matches for d in m.get("from_domain", ())})


def _domains_of(value: str) -> set[str]:
    """Every domain an address or domain falls under, as a from_domain filter sees it."""
    return {value[i + 1:] for i, char in enumerate(value) if char in "@."}


def uses_sender(rule: Rule, term: str) -> bool:
    """
    Whether a rule's "from" filters concern an address or a domain. An address
    is also covered by its domains. A domain takes in the addresses and domains
    under it, and the domains it is under.
    """
    term = term.strip().casefold()
    addresses, domains = _named_senders(rule)
    if "@" in term.lstrip("@"):
        return term in addresses or bool(domains & _domains_of(term))
    term = term.lstrip("@")
    return (term in addresses or term in domains or bool(domains & _domains_of(term))
            or any(term in _domains_of(v) for v in addresses | domains))


def rule_counts(rules, senders) -> dict[str, int]:
    """
    For each sender address, casefolded, how many rules it uses_sender; those
    with none are left out. Indexed, as there can be thousands of senders.
    """
    by_address: dict[str, set[int]] = {}
    by_domain: dict[str, set[int]] = {}
    for number, rule in enumerate(rules):
        for index, values in zip((by_address, by_domain), _named_senders(rule)):
            for value in values:
                index.setdefault(value, set()).add(number)
    counts = {}
    for sender in senders:
        address = sender.casefold()
        found = set(by_address.get(address, ()))
        for domain in _domains_of(address):
            found |= by_domain.get(domain, set())
        if found:
            counts[address] = len(found)
    return counts


def _text_list(value, where: str) -> list[str]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items:
        raise RuleError(f"{where}: expected text or a non-empty list of text")
    if not all(isinstance(i, str) and i.strip() for i in items):
        raise RuleError(f"{where}: every entry must be non-blank text")
    return [i.strip() for i in items]


def parse_match(data, where: str) -> dict:
    if not isinstance(data, dict) or not data:
        raise RuleError(f"{where}: needs at least one condition")
    unknown = sorted(set(data) - set(MATCH_KEYS))
    if unknown:
        raise RuleError(f"{where}: unknown condition(s) {', '.join(unknown)}. "
                        f"Allowed: {', '.join(MATCH_KEYS)}")
    match = {}
    for key, value in data.items():
        at = f"{where}.{key}"
        if key in _TEXT_LIST_KEYS:
            values = [v.casefold() for v in _text_list(value, at)]
            if key == "from_domain":
                values = [v.lstrip("@") for v in values]
                if not all(values):
                    raise RuleError(f"{at}: not a domain")
            match[key] = values
        elif key == "category":
            values = [v.lower() for v in _text_list(value, at)]
            bad = sorted(set(values) - set(CATEGORIES))
            if bad:
                raise RuleError(f"{at}: unknown category {', '.join(bad)}. "
                                f"Allowed: {', '.join(CATEGORIES)}")
            match[key] = values
        elif key == "label":
            match[key] = _text_list(value, at)
        elif key in _COUNT_KEYS:
            if type(value) is not int or value < 0:
                raise RuleError(f"{at}: expected a whole number, 0 or more")
            match[key] = value
        else:
            if type(value) is not bool:
                raise RuleError(f"{at}: expected true or false")
            match[key] = value
    return match


def _parse_actions(value, where: str) -> tuple[str, ...]:
    actions = _text_list(value, where)
    for action in actions:
        is_label = (label_of(action) or "").strip()
        if action not in SIMPLE_ACTIONS and not is_label:
            raise RuleError(f"{where}: unknown action '{action}'. "
                            f"Allowed: {', '.join(SIMPLE_ACTIONS)}, label:<name>")
    if "keep" in actions and len(actions) > 1:
        raise RuleError(f"{where}: 'keep' can't be combined with other actions")
    if "trash" in actions and len(actions) > 1:
        raise RuleError(f"{where}: 'trash' can't be combined with other actions")
    return tuple(dict.fromkeys(actions))


def parse_rule(data, source: Path, where: str) -> Rule:
    if not isinstance(data, dict):
        raise RuleError(f"{where}: a rule must be an object")
    unknown = sorted(set(data) - {"name", "match", "unless", "actions"})
    if unknown:
        raise RuleError(f"{where}: unknown key(s) {', '.join(unknown)}")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise RuleError(f"{where}: needs a name")
    where = f"{source.name} '{name.strip()}'"
    unless = data.get("unless", [])
    if not isinstance(unless, list):
        raise RuleError(f"{where}.unless: expected a list of conditions")
    return Rule(
        name=name.strip(),
        match=parse_match(data.get("match"), f"{where}.match"),
        unless=tuple(parse_match(u, f"{where}.unless[{i}]") for i, u in enumerate(unless)),
        actions=_parse_actions(data.get("actions"), f"{where}.actions"),
        source=source,
    )


def read_rule_file(path: Path) -> list[dict]:
    """The raw rule objects in one file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_repeats)
    except (OSError, ValueError) as exc:
        raise RuleError(f"{path.name}: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {"rules"} or not isinstance(data["rules"], list):
        raise RuleError(f'{path.name}: expected {{"rules": [...]}}')
    return data["rules"]


def _no_repeats(pairs):
    keys = [k for k, _ in pairs]
    repeated = sorted({k for k in keys if keys.count(k) > 1})
    if repeated:
        raise ValueError(f"repeated key(s): {', '.join(repeated)}")
    return dict(pairs)


def load_rules(rules_dir: Path) -> list[Rule]:
    """Every rule from every *.json file in rules_dir, in file name order."""
    rules: list[Rule] = []
    names: set[str] = set()
    for path in sorted(rules_dir.glob("*.json")):
        for index, data in enumerate(read_rule_file(path)):
            rule = parse_rule(data, path, f"{path.name} rule {index + 1}")
            if rule.name in names:
                raise RuleError(f"{path.name}: rule name '{rule.name}' is used twice")
            names.add(rule.name)
            rules.append(rule)
    return rules
