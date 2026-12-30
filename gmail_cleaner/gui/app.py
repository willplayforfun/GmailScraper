"""Main window of the cleaner. Gmail is only touched from the Apply tab."""
import argparse
import sys
import tkinter as tk
import tkinter.messagebox as mb
from pathlib import Path

import customtkinter as ctk

from common import theme
from common.dpi import apply_scaling_before_root, apply_tk_scaling, scale_arg
from common.tooltip import Tooltip
from gmail_cleaner.cmd import mail
from gmail_cleaner.cmd.settings import CleanerSettings
from gmail_cleaner.cmd.store import CleanerStore

from .apply_view import ApplyView
from .history_view import HistoryView
from .plan_view import PlanView
from .senders_view import SendersView
from .session import Loader, Snapshot, load_snapshot
from .settings_dialog import CleanerSettingsDialog
from .widgets import PlanSummary, style_tables

_RESOURCES = Path(__file__).parents[1] / "resources"
_LOGO_PNG = _RESOURCES / "logo_transparent_120.png"
_ICON_ICO = _RESOURCES / "icon.ico"   # the same logo, for Windows


class App(ctk.CTk):
    def __init__(self, scale_override: float | None = None, data_dir: str | None = None) -> None:
        scale = apply_scaling_before_root(scale_override)
        super().__init__()
        apply_tk_scaling(self, scale)
        self.title("Gmail Cleaner")
        self.geometry("1150x760")
        self.minsize(900, 600)
        self._set_icon()
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        style_tables(self)
        theme.bind_select_all(self)
        theme.bind_paste_over(self)

        self.settings = CleanerSettings.load()
        if data_dir:
            self.settings.data_dir = data_dir   # for this run only
        self.store = CleanerStore(self.settings.data_root(), self.settings.rules_dir)
        self.snapshot: Snapshot | None = None
        self._loader = Loader()
        # What the reload under way will change, shown as such until it arrives
        self.updating_senders: set[str] = set()   # casefolded addresses
        self.updating_rules: set[str] = set()     # names, including ones just added
        self.loading = False   # the plan on screen is about to be replaced
        self.job = None        # the apply or undo in progress
        self.protocol("WM_DELETE_WINDOW", self._close)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(10, 0))
        settings_button = self.settings_button = ctk.CTkButton(
            header, text="⚙", width=36, height=28, fg_color="transparent",
            text_color=theme.TEXT, hover_color=theme.HOVER,
            command=lambda: CleanerSettingsDialog(self))
        settings_button.pack(side="right", anchor="n", padx=3)
        Tooltip(settings_button, "Settings Menu")
        reload_button = self.reload_button = ctk.CTkButton(
            header, text="↻", width=36, height=28, fg_color="transparent",
            text_color=theme.TEXT, hover_color=theme.HOVER,
            font=ctk.CTkFont(size=18), command=self.reload)
        reload_button.pack(side="right", anchor="n", padx=3)
        Tooltip(reload_button, "Reload data and rules from disk")
        self.summary = PlanSummary(header)
        self.summary.pack(side="left")
        self.status = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=1100)

        tabs = self.tabs = ctk.CTkTabview(self)
        tabs.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.senders = SendersView(tabs.add("Senders"), self)
        self.plan_view = PlanView(tabs.add("Rules"), self)
        self.apply_view = ApplyView(tabs.add("Apply"), self)
        self.history_view = HistoryView(tabs.add("History"), self)
        self.senders.pack(fill="both", expand=True)
        self.plan_view.pack(fill="both", expand=True)
        self.apply_view.pack(fill="both", expand=True)
        self.history_view.pack(fill="both", expand=True)
        self.plan_view.messages.tree.bind("<Control-a>", lambda _e: self.plan_view.select_all())

        self.bind("<Delete>", self._delete_pressed)   # dialogs don't pass their keys here
        self.bind("<BackSpace>", self._backspace_pressed)
        self.after(100, self._poll)
        self.reload()

    def _set_icon(self) -> None:
        if sys.platform == "win32":
            # CustomTkinter puts its own icon on the window unless iconbitmap is called
            self.iconbitmap(default=str(_ICON_ICO))
            self.iconbitmap(str(_ICON_ICO))
        else:
            self._icon = tk.PhotoImage(file=str(_LOGO_PNG))
            self.iconphoto(True, self._icon)   # True: dialogs get it too

    def _delete_pressed(self, event) -> None:
        if isinstance(event.widget, (tk.Entry, tk.Text)):   # editing text there
            return
        if self.tabs.get() == "Senders":
            self.senders.trash_selected()
        elif self.tabs.get() == "Rules":
            self.plan_view.delete_selected_rules()

    def _backspace_pressed(self, event) -> None:
        if isinstance(event.widget, (tk.Entry, tk.Text)):
            return
        if self.tabs.get() == "Senders":
            self.senders.archive_selected()

    def db_path(self) -> Path:
        return self.settings.db_path()

    def save_preference(self, name: str, value) -> None:
        """Keep one setting of how the window looks for next time."""
        setattr(self.settings, name, value)
        # from the file, so a --data-dir given for this run isn't saved along with it
        saved = CleanerSettings.load()
        setattr(saved, name, value)
        try:
            saved.save()
        except OSError as exc:
            mb.showerror("Couldn't save", str(exc), parent=self)

    def save_sort(self, table: str, column: str, descending: bool) -> None:
        self.save_preference("table_sorts",
                             {**self.settings.table_sorts, table: [column, descending]})

    def open_mail(self):
        return mail.open_mail(self.db_path(), self.store.index_path, refresh=False)

    def _close(self) -> None:
        if self.job is None:
            self.destroy()
        else:
            self.job.cancel()   # close again once it has stopped

    def set_job(self, job) -> None:
        """
        While an apply or undo runs, stay on the Apply tab with the header buttons
        off, so rules can't be edited and nothing else can be started.
        """
        self.job = job
        state = "normal" if job is None else "disabled"
        self.tabs.configure(state=state)
        self.settings_button.configure(state=state)
        self.reload_button.configure(state=state)
        self.apply_view.set_locked(job is not None)

    def reload(self, at: float | None = None, senders=(), rules=()) -> None:
        """
        Re-read rules and mail in the background. senders and rules: those the
        change just made affects, marked on screen straight away.
        """
        self.loading = True
        db_path, store = self.db_path(), self.store
        self.updating_senders.update(a.casefold() for a in senders)
        self.updating_rules.update(rules)
        self.summary.show_loading()
        if self.snapshot is None:   # nothing to show meanwhile; later reloads keep the old data
            self.senders.set_loading(True)
            self.plan_view.set_loading(True)
            self.apply_view.set_loading(True)
        else:
            self.senders.mark_updating()
            self.plan_view.mark_updating()
            self.apply_view.mark_updating()

        show_trashed = not self.settings.ignore_trashed
        protect_sent = self.settings.protect_sent
        protect_chat = self.settings.protect_chat

        def work(emit):
            return load_snapshot(db_path, store, at, on_senders=emit, show_trashed=show_trashed,
                                 protect_sent=protect_sent, protect_chat=protect_chat)

        self._loader.request(work)

    def show_rules(self, senders) -> None:
        """Switch to the Rules tab, listing only the rules for these senders."""
        self.tabs.set("Rules")
        self.plan_view.set_filter(senders)

    def rule_senders(self, match: dict) -> set[str]:
        """The senders a rule's match names, by address or domain."""
        def listed(key):
            value = match.get(key, [])
            return [v.casefold() for v in ([value] if isinstance(value, str) else value)]

        found = set(listed("from"))
        domains = [d.lstrip("@") for d in listed("from_domain")]
        if domains and self.snapshot:
            suffixes = tuple(mark + d for d in domains for mark in "@.")
            found.update(r["from_addr"] for r in self.snapshot.senders
                         if r["from_addr"].casefold().endswith(suffixes))
        return found

    def result_senders(self, results) -> set[str]:
        """The senders of the messages these rule results matched."""
        plan = self.snapshot.plan if self.snapshot else None
        return {plan.states[m].from_addr for r in results for m in r.matched} if plan else set()

    def _poll(self) -> None:
        try:
            for result in self._loader.results():
                if not isinstance(result, Snapshot) or not result.partial:
                    self._show(result)
                elif self.snapshot is None or self.snapshot.partial:
                    self._show_senders(result)
        finally:
            self.after(100, self._poll)

    def _show_senders(self, snapshot: Snapshot) -> None:
        """The first part of a first load: browse senders while the plan is worked out."""
        self.snapshot = snapshot
        self.senders.set_loading(False)
        self.senders.refresh()
        self.history_view.refresh()

    def _show(self, result) -> None:
        self.loading = False
        self.updating_senders.clear()
        self.updating_rules.clear()
        self.senders.set_loading(False)
        self.plan_view.set_loading(False)
        self.apply_view.set_loading(False)
        if isinstance(result, Exception):
            self.snapshot = None
            self.summary.show_message("No mail loaded")
            self._say(str(result), error=True)
        else:
            self.snapshot = result
            if result.plan:
                self.summary.show_totals(result.plan.totals())
            else:
                self.summary.show_message("No plan")
            self._say(result.error, error=bool(result.error))
        self.senders.refresh()
        self.plan_view.refresh()
        self.apply_view.refresh()
        self.history_view.refresh()

    def _say(self, text: str, error: bool = False) -> None:
        colour = theme.ERROR if error else theme.MUTED
        self.status.configure(text=text, text_color=colour)
        if text:   # takes no room when there's nothing to say
            self.status.pack(fill="x", padx=12, before=self.tabs)
        else:
            self.status.pack_forget()

    def directories_changed(self) -> None:
        self.store = CleanerStore(self.settings.data_root(), self.settings.rules_dir)
        self.snapshot = None
        self.updating_senders.clear()
        self.updating_rules.clear()
        self.senders.refresh()      # empty both screens: their rows are from the old folder
        self.plan_view.refresh()
        self.apply_view.panel.clear_result()
        self.apply_view.refresh()
        self.history_view.refresh()
        self.reload()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gmail-cleaner-gui", description="Gmail Cleaner GUI")
    parser.add_argument("--scale", type=scale_arg, metavar="FACTOR", help="UI scale factor")
    parser.add_argument("--data-dir", help="The scraper's data folder, for this run only")
    args = parser.parse_args(argv)
    App(scale_override=args.scale, data_dir=args.data_dir).mainloop()
