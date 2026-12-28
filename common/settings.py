"""
Settings and data locations shared by the tools.

All tools read and write one settings.json. Each tool subclasses CommonSettings
with its own fields; saving keeps the keys that belong to other tools.
"""
import json
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def exe_dir() -> Path:
    """
    Directory containing the executable (frozen) or the repo root (source).
    Everything portable — settings, data — lives relative to this path.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    # Running from source: this file is common/settings.py
    return Path(__file__).parents[1]


@dataclass
class CommonSettings:
    data_dir: str | None = None          # None → default (exe_dir/data)
    email: str = ""                      # cached after first successful auth

    # ── derived paths ─────────────────────────────────────────────────────────

    def data_root(self) -> Path:
        if self.data_dir:
            return Path(self.data_dir)
        return exe_dir() / "data"

    def config_dir(self) -> Path:
        return self.data_root() / "config"

    def db_path(self) -> Path:
        return self.data_root() / "db" / "gmail.sqlite"

    def raw_dir(self) -> Path:
        return self.data_root() / "raw"

    def log_dir(self) -> Path:
        return self.data_root() / "logs"

    # ── persistence ───────────────────────────────────────────────────────────

    @classmethod
    def settings_path(cls) -> Path:
        return exe_dir() / "settings.json"

    @classmethod
    def _read_file(cls) -> dict:
        try:
            data = json.loads(cls.settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @classmethod
    def load(cls):
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in cls._read_file().items() if k in known})

    def save(self) -> None:
        merged = {**self._read_file(), **asdict(self)}
        self.settings_path().write_text(json.dumps(merged, indent=2), encoding="utf-8")
