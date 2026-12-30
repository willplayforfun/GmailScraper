"""The cleaner's settings window."""
from pathlib import Path
from typing import TYPE_CHECKING

import customtkinter as ctk

from common.settings_dialog import SettingsDialog
from gmail_cleaner.cmd.store import default_rules_dir

if TYPE_CHECKING:
    from .app import App


class CleanerSettingsDialog(SettingsDialog):
    def __init__(self, app: "App") -> None:
        self.app = app
        self._rules_changed = False
        self._trashed_changed = False
        self._protection_changed = False
        super().__init__(app, app.settings)
        self.transient(app)

    def build_fields(self) -> None:
        self._rules_var = self.track(ctk.StringVar(value=self.settings.rules_dir or ""))
        self.directory_row("Rules directory", self._rules_var,
                           default=self._default_rules_dir,
                           hint="Leave blank to use cleaner/rules/ in the data directory.")
        self.separator(pady=4)
        self._starred_var = self.track(ctk.BooleanVar(value=self.settings.add_starred_filter))
        ctk.CTkCheckBox(self, text="Always add Starred filter to new rules",
                        variable=self._starred_var, checkbox_width=18,
                        checkbox_height=18).pack(anchor="w", padx=20, pady=(6, 0))
        self._trashed_var = self.track(ctk.BooleanVar(value=self.settings.ignore_trashed))
        ctk.CTkCheckBox(self, text="Ignore trashed emails",
                        variable=self._trashed_var, checkbox_width=18,
                        checkbox_height=18).pack(anchor="w", padx=20, pady=(10, 0))
        self._sent_var = self.track(ctk.BooleanVar(value=self.settings.protect_sent))
        ctk.CTkCheckBox(self, text="Protect sent emails and threads you wrote in",
                        variable=self._sent_var, checkbox_width=18,
                        checkbox_height=18).pack(anchor="w", padx=20, pady=(10, 0))
        self._chat_var = self.track(ctk.BooleanVar(value=self.settings.protect_chat))
        ctk.CTkCheckBox(self, text="Protect chats",
                        variable=self._chat_var, checkbox_width=18,
                        checkbox_height=18).pack(anchor="w", padx=20, pady=(10, 0))

    def _default_rules_dir(self) -> Path:
        """Follows the data directory as typed, not only as saved."""
        typed = self._dir_var.get().strip()
        data_root = Path(typed) if typed else type(self.settings)().data_root()
        return default_rules_dir(data_root)

    def validate(self, data_dir: str | None) -> str | None:
        if data_dir and data_dir != self.settings.data_dir:
            if not (Path(data_dir) / "db" / "gmail.sqlite").exists():
                return "That folder has no db/gmail.sqlite. Choose the scraper's data folder."
        rules_dir = self._rules_var.get().strip()
        if rules_dir and rules_dir != self.settings.rules_dir and not Path(rules_dir).is_dir():
            return "The rules directory doesn't exist."
        return None

    def apply(self) -> None:
        rules_dir = self._rules_var.get().strip() or None
        self._rules_changed = rules_dir != self.settings.rules_dir
        self.settings.rules_dir = rules_dir
        self.settings.add_starred_filter = self._starred_var.get()
        self._trashed_changed = self._trashed_var.get() != self.settings.ignore_trashed
        self.settings.ignore_trashed = self._trashed_var.get()
        protection = (self._sent_var.get(), self._chat_var.get())
        self._protection_changed = protection != (self.settings.protect_sent,
                                                  self.settings.protect_chat)
        self.settings.protect_sent, self.settings.protect_chat = protection

    def saved(self, data_dir_changed: bool) -> None:
        if data_dir_changed or self._rules_changed:
            self.app.directories_changed()
        elif self._trashed_changed or self._protection_changed:
            self.app.reload()
