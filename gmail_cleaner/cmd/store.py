"""The cleaner's own files, under <data>/cleaner/. The scraper's data is never written."""
import json
import os
from pathlib import Path

from .rules import Rule, RuleError, load_rules, parse_rule, read_rule_file

APP_RULES_FILE = "default.json"


def default_rules_dir(data_root: Path) -> Path:
    return Path(data_root) / "cleaner" / "rules"


def unique_name(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base} ({n})", n + 1
    return name


class CleanerStore:
    def __init__(self, data_root: Path, rules_dir: str | None = None) -> None:
        self.root = Path(data_root) / "cleaner"
        self.custom_rules_dir = bool(rules_dir)
        self.rules_dir = Path(rules_dir) if rules_dir else default_rules_dir(data_root)
        self.exclusions_path = self.root / "exclusions.json"
        self.archive_path = self.root / "archived.json"   # outside rules_dir: never loaded
        self.index_path = self.root / "mail_index.sqlite"
        self.state_path = self.root / "label_state.sqlite"   # labels the cleaner has changed
        self.journal_path = self.root / "journal.sqlite"
        self.lock_path = self.root / "apply.lock"

    def load_rules(self):
        # A chosen folder that has gone missing must not read as "no rules"
        if self.custom_rules_dir and not self.rules_dir.is_dir():
            raise RuleError(f"There is no rules directory at {self.rules_dir}")
        return load_rules(self.rules_dir)

    def add_rule(self, data: dict) -> str:
        """Append a rule to the app's rules file; returns the (made unique) name."""
        path = self.rules_dir / APP_RULES_FILE
        name = unique_name(data["name"], {r.name for r in self.load_rules()})
        data = {**data, "name": name}
        parse_rule(data, path, APP_RULES_FILE)  # refuse to write a rule we couldn't load
        rules = read_rule_file(path) if path.exists() else []
        _write_json(path, {"rules": [*rules, data]})
        return name

    def rule_data(self, name: str) -> dict:
        """The rule as written in its file."""
        _, rules, index = self._locate(name, self.load_rules())
        return rules[index]

    def replace_rule(self, name: str, data: dict) -> None:
        """Rewrite a rule where it is: same file, same position."""
        loaded = self.load_rules()
        path, rules, index = self._locate(name, loaded)
        new_name = data["name"].strip()
        if new_name != name and any(r.name == new_name for r in loaded):
            raise RuleError(f"There is already a rule called '{new_name}'.", "name")
        parse_rule(data, path, path.name)
        rules[index] = data
        _write_json(path, {"rules": rules})

    def duplicate_rule(self, name: str) -> str:
        """Copy a rule, as written, to just after it; returns the copy's name."""
        loaded = self.load_rules()
        path, rules, index = self._locate(name, loaded)
        new_name = unique_name(f"{name} (copy)", {r.name for r in loaded})
        rules.insert(index + 1, {**rules[index], "name": new_name})
        _write_json(path, {"rules": rules})
        return new_name

    def delete_rule(self, name: str) -> None:
        path, rules, index = self._locate(name, self.load_rules())
        del rules[index]
        _write_json(path, {"rules": rules})

    def archive_rules(self, names) -> None:
        """
        Move these rules, as written, to archived.json. Names no longer among the
        rules are ignored. The archive is written first, so a failure part way can
        leave a rule in both places but never in neither.
        """
        sources = {r.name: r.source for r in self.load_rules() if r.name in set(names)}
        if not sources:
            return
        archived = read_rule_file(self.archive_path) if self.archive_path.exists() else []
        remaining = {}
        for path in dict.fromkeys(sources.values()):
            rules = read_rule_file(path)
            archived += [d for d in rules if d["name"].strip() in sources]
            remaining[path] = [d for d in rules if d["name"].strip() not in sources]
        _write_json(self.archive_path, {"rules": archived})
        for path, rules in remaining.items():
            _write_json(path, {"rules": rules})

    def _locate(self, name: str, loaded: list[Rule]) -> tuple[Path, list[dict], int]:
        """The rule's file, that file's raw rules, and the rule's position among them."""
        for rule in loaded:
            if rule.name == name:
                rules = read_rule_file(rule.source)
                for index, data in enumerate(rules):
                    if data["name"].strip() == name:
                        return rule.source, rules, index
        raise RuleError(f"There is no longer a rule called '{name}'.")

    def load_exclusions(self) -> set[str]:
        """Message IDs no rule may touch. A damaged file raises rather than reading as empty."""
        if not self.exclusions_path.exists():
            return set()
        try:
            ids = json.loads(self.exclusions_path.read_text(encoding="utf-8"))["message_ids"]
            if not isinstance(ids, list):
                raise TypeError
            return set(ids)
        except (ValueError, KeyError, TypeError) as exc:
            raise RuleError(f'{self.exclusions_path}: expected {{"message_ids": [...]}}') from exc

    def set_excluded(self, message_ids, excluded: bool) -> None:
        ids = self.load_exclusions()
        ids = ids | set(message_ids) if excluded else ids - set(message_ids)
        _write_json(self.exclusions_path, {"message_ids": sorted(ids)})


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
