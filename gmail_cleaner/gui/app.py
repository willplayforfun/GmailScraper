"""Main window of the cleaner. Gmail is only touched from the Apply tab."""
import argparse
import queue
import sys
import threading
import tkinter as tk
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
from .session import Snapshot, load_snapshot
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

        self.settings = CleanerSettings.load()
        if data_dir:
            self.settings.data_dir = data_dir   # for this run only
        self.store = CleanerStore(self.settings.data_root(), self.settings.rules_dir)
        self.snapshot: Snapshot | None = None
        self._results: queue.Queue = queue.Queue()
        self._generation = 0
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

    def _delete_pressed(self, _event) -> None:
        if self.tabs.get() == "Rules":
            self.plan_view.delete_selected_rules()

    def db_path(self) -> Path:
        return self.settings.db_path()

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

    def reload(self, at: float | None = None) -> None:
        """Re-read rules and mail in the background."""
        self.loading = True
        self._generation += 1
        generation, db_path, store = self._generation, self.db_path(), self.store
        self._say("Working out the plan…")
        if self.snapshot is None:   # nothing to show meanwhile; later reloads keep the old data
            self.summary.show_loading()
            self.senders.set_loading(True)
            self.plan_view.set_loading(True)
            self.apply_view.set_loading(True)

        def work() -> None:
            try:
                result = load_snapshot(db_path, store, at)
            except Exception as exc:  # anything else must still reach the screen
                result = exc
            self._results.put((generation, result))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self) -> None:
        try:
            while True:
                generation, result = self._results.get_nowait()
                if generation == self._generation:
                    self._show(result)
        except queue.Empty:
            pass
        finally:
            self.after(100, self._poll)

    def _show(self, result) -> None:
        self.loading = False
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
        colour = theme.ERROR if error else ("gray40", "gray65")
        self.status.configure(text=text, text_color=colour)
        if text:   # takes no room when there's nothing to say
            self.status.pack(fill="x", padx=12, before=self.tabs)
        else:
            self.status.pack_forget()

    def directories_changed(self) -> None:
        self.store = CleanerStore(self.settings.data_root(), self.settings.rules_dir)
        self.snapshot = None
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
