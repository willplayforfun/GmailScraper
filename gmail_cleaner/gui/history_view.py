"""The History tab: past applies, with undo and resume."""
import tkinter.messagebox as mb
from typing import TYPE_CHECKING

import customtkinter as ctk

from common import theme
from gmail_cleaner import formats
from gmail_cleaner.cmd.journal import Journal

from .run_panel import resume_apply, undo_apply
from .widgets import TABLE_BACK, Table

if TYPE_CHECKING:
    from .app import App


class HistoryView(ctk.CTkFrame):
    def __init__(self, parent, app: "App") -> None:
        super().__init__(parent, fg_color="transparent")
        self.app = app
        self.summaries: dict = {}
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(side="bottom", fill="x", pady=(6, 0))
        self.table = Table(self, [
            ("when", "When", 150, "w"),
            ("what", "Applied", 300, "w"), ("status", "Status", 420, "w"),
        ], on_select=self._selected, sortable=False, selectmode="browse")
        self.table.pack(fill="both", expand=True)
        self.empty = ctk.CTkLabel(self.table, text="No rules have been applied.",
                                  font=ctk.CTkFont(size=16), fg_color=TABLE_BACK,
                                  text_color=("gray40", "gray65"))
        quiet = {"fg_color": "transparent", "border_width": 1,
                 "text_color": theme.TEXT, "hover_color": theme.HOVER}
        self.undo_button = ctk.CTkButton(bar, text="Undo", state="disabled", command=self._undo,
                                         **quiet)
        self.undo_button.pack(side="right")
        self.resume_button = ctk.CTkButton(bar, text="Resume", state="disabled",
                                           command=self._resume, **quiet)
        self.resume_button.pack(side="right", padx=8)

    def refresh(self) -> None:
        try:
            found = Journal(self.app.store.journal_path).summaries()
        except Exception as exc:   # a damaged journal must not stop the app
            found = []
            mb.showerror("Couldn't read past applies", str(exc), parent=self)
        self.summaries = {str(s.id): s for s in found}
        self.table.set_rows([
            (key, (formats.date_time(s.created), s.description, s.status()), ())
            for key, s in self.summaries.items()])
        if self.summaries:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
        self._selected()

    def _chosen(self):
        chosen = self.table.selected()
        return self.summaries.get(chosen[0]) if chosen else None

    def _selected(self) -> None:
        summary = self._chosen()
        self.undo_button.configure(state="normal" if summary and summary.can_undo else "disabled")
        self.resume_button.configure(
            state="normal" if summary and summary.can_resume else "disabled")

    def _undo(self) -> None:
        if summary := self._chosen():
            undo_apply(self.app, summary)

    def _resume(self) -> None:
        if summary := self._chosen():
            resume_apply(self.app, summary)
