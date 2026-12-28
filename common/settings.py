"""
Settings and data locations shared by the tools.

All tools read and write one settings.json. Each tool subclasses CommonSettings
with its own fields; saving keeps the keys that belong to other tools.
"""
import json
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path


APP_DIR_NAME = "gmail-scraper"   # shared by all the tools


def exe_dir() -> Path:
    """Directory containing the executable (frozen) or the repo root (source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    # Running from source: this file is common/settings.py
    return Path(__file__).parents[1]


def _is_linux_build() -> bool:
    return getattr(sys, "frozen", False) and sys.platform.startswith("linux")


def _xdg_dir(variable: str, fallback: str) -> Path:
    base = Path(os.environ.get(variable, ""))
    if not base.is_absolute():   # unset, empty or relative: the spec says ignore it
        base = Path.home() / fallback
    return base / APP_DIR_NAME


def settings_dir() -> Path:
    """
    Where settings.json lives. The Linux build (AppImage) uses the XDG folders
    in the home directory; Windows and source runs are portable, using exe_dir().
    """
    if _is_linux_build():
        return _xdg_dir("XDG_CONFIG_HOME", ".config")
    return exe_dir()


def default_data_dir() -> Path:
    """The data directory when none is set. Follows the same rule as settings_dir()."""
    if _is_linux_build():
        return _xdg_dir("XDG_DATA_HOME", ".local/share")
    return exe_dir() / "data"


@dataclass
class CommonSettings:
    data_dir: str | None = None          # None → default_data_dir()
    email: str = ""                      # cached after first successful auth

    # ── derived paths ─────────────────────────────────────────────────────────

    def data_root(self) -> Path:
        if self.data_dir:
            return Path(self.data_dir)
        return default_data_dir()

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
        return settings_dir() / "settings.json"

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
        path = self.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
