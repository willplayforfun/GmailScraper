"""
The rule editor's model: an action plus a list of filters, and conversion to
and from a rule's JSON.

A positive filter ("is", "contains") goes in the rule's `match`; a negative one
("is not", "does not contain") in `unless`. Exceptions the editor can't show
(several conditions in one `unless` entry, say) are carried through unchanged.
"""
from dataclasses import dataclass, field

from .rules import RuleError, label_of

# field → (title, operators; the first is the default)
FIELDS = {
    "from": ("From address", ("is", "is not")),
    "from_domain": ("From domain", ("is", "is not")),
    "subject": ("Subject", ("contains", "does not contain")),
    "body": ("Body (slow)", ("contains", "does not contain")),
    "category": ("Gmail category", ("is", "is not")),
    "label": ("Gmail label", ("is", "is not")),
    "age": ("Age", ("older than", "newer than")),
    "size": ("Size", ("larger than", "no larger than")),
    "unread": ("Unread", ("is",)),
    "in_inbox": ("In inbox", ("is",)),
    "starred": ("Starred", ("is",)),
}
FLAG_FIELDS = ("unread", "in_inbox", "starred")   # yes or no
NEGATIVE = ("is not", "does not contain", "no larger than")
LIST_FIELDS = ("from", "from_domain", "category", "label")
_TEXT_KEYS = {"subject": "subject_contains", "body": "body_contains"}
_NUMBER_KEYS = {("age", "older than"): "older_than_days", ("age", "newer than"): "newer_than_days",
                ("size", "larger than"): "larger_than_kb", ("size", "no larger than"): "larger_than_kb"}
# The editor offers trash and organize. "keep" rules come from rules files; the
# editor can change their filters but not their action.


@dataclass
class Condition:
    field: str
    operator: str
    value: object    # list for LIST_FIELDS, bool for flags, otherwise text


@dataclass
class RuleForm:
    name: str = ""
    kind: str = "trash"
    archive: bool = False
    mark_read: bool = False
    add_labels: bool = False                                 # labels count only if set
    labels: list[str] = field(default_factory=list)          # labels to add
    conditions: list[Condition] = field(default_factory=list)
    hidden_unless: list[dict] = field(default_factory=list)  # kept as written


def sender_form(addresses: list[str], kind: str = "trash", skip_starred: bool = False,
                **action) -> RuleForm:
    """A new rule for these senders; skip_starred adds the "Starred is No" filter."""
    conditions = [Condition("from", "is", list(addresses))]
    if skip_starred:
        conditions.append(Condition("starred", "is", False))
    return RuleForm(kind=kind, conditions=conditions, **action)


def _as_list(value) -> list:
    return [v.strip() for v in ([value] if isinstance(value, str) else value)]


def to_form(data: dict) -> RuleForm:
    """data must be a rule that loads."""
    actions = _as_list(data["actions"])
    form = RuleForm(
        name=data["name"].strip(),
        kind=next((k for k in ("trash", "keep") if k in actions), "organize"),
        archive="archive" in actions,
        mark_read="mark_read" in actions,
        labels=[label for a in actions if (label := label_of(a)) is not None],
    )
    form.add_labels = bool(form.labels)
    for key, value in data["match"].items():
        if key in LIST_FIELDS:
            values = _as_list(value)
            if key == "category":
                values = [v.lower() for v in values]
            form.conditions.append(Condition(key, "is", values))
        elif key in _TEXT_KEYS.values():
            name = key.removesuffix("_contains")
            form.conditions += [Condition(name, "contains", v) for v in _as_list(value)]
        elif key in FLAG_FIELDS:
            form.conditions.append(Condition(key, "is", value))
        else:
            name, operator = next(k for k, v in _NUMBER_KEYS.items() if v == key)
            form.conditions.append(Condition(name, operator, str(value)))
    for entry in data.get("unless", []):
        key, value = next(iter(entry.items()))
        if len(entry) == 1 and key in LIST_FIELDS:
            form.conditions.append(Condition(key, "is not", _as_list(value)))
        elif len(entry) == 1 and key in _TEXT_KEYS.values():
            name = key.removesuffix("_contains")
            form.conditions += [Condition(name, "does not contain", v) for v in _as_list(value)]
        elif len(entry) == 1 and key == "larger_than_kb":
            form.conditions.append(Condition("size", "no larger than", str(value)))
        else:
            form.hidden_unless.append(entry)
    return form


def actions_of(form: RuleForm) -> list[str]:
    if form.kind != "organize":
        return [form.kind]
    actions = [f"label:{name}" for name in form.labels] if form.add_labels else []
    return actions + [a for a, on in (("archive", form.archive), ("mark_read", form.mark_read)) if on]


def from_form(form: RuleForm) -> dict:
    """The rule's JSON. An unfilled filter is an error: dropping it would widen the rule."""
    match: dict = {}
    negative: dict = {}
    for index, condition in enumerate(form.conditions):
        name, operator, value = condition.field, condition.operator, condition.value
        title = FIELDS[name][0]
        target = negative if operator in NEGATIVE else match
        if value is None or (not isinstance(value, bool) and not value):
            raise RuleError(f"Fill in a value for '{title} {operator}'.", index)
        if name in LIST_FIELDS or name in _TEXT_KEYS:
            key = _TEXT_KEYS.get(name, name)
            values = value if name in LIST_FIELDS else [value.strip()]
            target[key] = list(dict.fromkeys([*target.get(key, []), *values]))
            continue
        key = name if name in FLAG_FIELDS else _NUMBER_KEYS[name, operator]
        if key in target:
            raise RuleError(f"'{title} {operator}' is used twice.", index)
        if not isinstance(value, bool):
            if not value.strip().isdecimal():
                raise RuleError(f"'{title} {operator}' needs a whole number.", index)
            value = int(value)
        target[key] = value
    if not match or match == {"starred": False}:   # that alone is nearly all mail
        raise RuleError("Add at least one filter that isn't a 'not'.", "filters")
    if form.kind == "organize" and form.add_labels and not form.labels:
        raise RuleError("Enter a label, or untick Add labels.", "labels")
    actions = actions_of(form)
    if not actions:
        raise RuleError("Tick at least one of these.", "action")

    data = {"name": form.name.strip(), "match": match, "actions": actions}
    # each negative filter is its own exception: any one of them leaves a message alone
    unless = [{key: value} for key, value in negative.items()] + form.hidden_unless
    if unless:
        data["unless"] = unless
    return data


def suggested_name(form: RuleForm) -> str:
    """The name a rule gets when the user gives none. Works on a half-filled form."""
    added = form.labels if form.kind == "organize" and form.add_labels else []
    verbs = {"trash": "Trash", "keep": "Keep"}
    verb = verbs.get(form.kind) or ("Label" if added else
                                    "Archive" if form.archive else
                                    "Mark read" if form.mark_read else "Organize")
    filled = [c for c in form.conditions if c.operator not in NEGATIVE and c.value not in (None, "", [])]
    what = "mail"
    for name in ("from", "from_domain", "subject", "category", "label", "body"):
        found = next((c for c in filled if c.field == name), None)
        if not found:
            continue
        values = found.value if isinstance(found.value, list) else [found.value]
        what = values[0] if len(values) == 1 else f"{len(values)} {'senders' if name == 'from' else 'values'}"
        if name in ("subject", "body"):
            what = f"{name} '{what}'"
        elif name == "category":
            what = f"{what} mail"
        break
    age = next((f" {c.operator} {c.value} days" for c in filled if c.field == "age"), "")
    labels = f" as {', '.join(added)}" if added else ""
    return f"{verb} {what}{age}{labels}"
