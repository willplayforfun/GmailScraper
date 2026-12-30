"""The steps of apply, undo and resume: the questions asked, then the run."""
import tkinter.messagebox as mb
from typing import TYPE_CHECKING

import customtkinter as ctk

from common import theme
from gmail_cleaner import formats
from gmail_cleaner.cmd import apply, gmail
from gmail_cleaner.cmd.journal import UNDOABLE, Journal, Summary
from gmail_cleaner.cmd.rules import RuleError
from gmail_cleaner.cmd.store import CleanerStore

if TYPE_CHECKING:
    from .app import App


def start_apply(app: "App", scope: apply.Scope) -> None:
    """Make sure the plan on screen still holds, confirm, and apply."""
    if app.job is not None:
        return
    if app.loading or not (app.snapshot and app.snapshot.plan):
        mb.showinfo("Apply", "Wait for the plan to finish loading.", parent=app)
        return
    store, db_path, at = app.store, app.db_path(), app.snapshot.at
    panel = app.apply_view.panel
    try:
        shown = scope.select(app.snapshot.plan)
    except gmail.ApplyError as exc:
        mb.showerror("Can't go ahead", str(exc), parent=app)
        return
    if not shown:
        mb.showinfo("Apply", "There is nothing to change.", parent=app)
        return

    def prepared(proposal) -> None:
        app.reload(at=at)   # show the plan as it was just worked out
        if changed := apply.different(shown, proposal.changes):
            mb.showwarning(
                "The plan changed",
                f"The rules or exclusions have changed since the plan was shown: {changed}.\n\n"
                "Nothing was applied. Review the new plan on the Rules tab, then press Apply "
                "again.", parent=app)
        elif confirm(app, "Apply Rule?", _apply_message(proposal)):
            panel.run("Applying",
                      lambda service, call: apply.run(service, proposal, store, call),
                      lambda outcome: _report(app, outcome, undo=False, rules=proposal.rules))

    protect_sent = app.settings.protect_sent
    protect_chat = app.settings.protect_chat
    panel.run("Preparing",
              lambda service, call: apply.prepare(service, db_path, store, scope, call, now=at,
                                                  protect_sent=protect_sent,
                                                  protect_chat=protect_chat),
              prepared)


def undo_apply(app: "App", summary: Summary) -> None:
    store = app.store
    if app.job is None and confirm(app, "Undo Changes?", _undo_message(store, summary)):
        app.apply_view.panel.run(
            "Undoing", lambda service, call: apply.undo(service, store, summary.id, call),
            lambda outcome: _report(app, outcome, undo=True))


def _undo_message(store: CleanerStore, summary: Summary) -> str:
    lines = [f"Messages to restore: {summary.count(*UNDOABLE):,}"]
    journal = Journal(store.journal_path)
    if later := journal.later_overlapping(summary.id):
        lines += ["", "Warning: later applies changed some of the same messages.",
                  "Undo these first:"]
        for other in map(journal.summary, later):   # History lists them by date, not number
            lines.append(f"{formats.date_time(other.created)} ({other.description})")
    return "\n".join(lines)


def resume_apply(app: "App", summary: Summary) -> None:
    store = app.store
    if app.job is None and mb.askyesno(
            "Resume", f"Resume the apply from {formats.date_time(summary.created)} "
            f"({summary.description}) on "
            f"{summary.account}?\n{summary.status()}\n\n"
            "Messages excluded since will be left alone.", parent=app, default="no"):
        app.apply_view.panel.run(
            "Resuming",
            lambda service, call: apply.resume(service, store, summary.id, call),
            lambda outcome: _report(app, outcome, undo=False, rules=summary.rules))


def _report(app: "App", outcome: apply.Outcome, undo: bool,
            rules: tuple[str, ...] = ()) -> None:
    app.apply_view.panel.show_result(outcome, undo, _still_there(app.store, rules))
    app.reload()


def _still_there(store: CleanerStore, names: tuple[str, ...]) -> tuple[str, ...]:
    """Those of these rules not since archived, deleted or renamed."""
    try:
        present = {r.name for r in store.load_rules()}
    except (RuleError, OSError):
        return names   # archiving will say what is wrong
    return tuple(n for n in names if n in present)


def _apply_message(proposal: apply.Proposal) -> str:
    counts = proposal.totals
    lines = [f"{name}: {counts[key]:,}" for key, name in (
        ("trash", "Move To Trash"), ("archive", "Archive"), ("label", "Add Label"),
        ("mark_read", "Mark Read")) if counts[key]]
    return "\n".join(lines + ["", "This can be undone."])


def confirm(app: "App", title: str, message: str) -> bool:
    """A modal question answered Confirm or Cancel."""
    window = ctk.CTkToplevel(app)
    window.title(title)
    window.resizable(False, False)
    window.transient(app)
    answer = []
    ctk.CTkLabel(window, text=message, justify="left", anchor="w", font=ctk.CTkFont(size=15),
                 width=280, wraplength=420).pack(fill="x", padx=24, pady=(20, 16))
    bar = ctk.CTkFrame(window, fg_color="transparent")
    bar.pack(padx=24, pady=(0, 18))   # not filled, so the pair sits in the middle

    def yes() -> None:
        answer.append(True)
        window.destroy()

    ctk.CTkButton(bar, text="Confirm", width=110, command=yes).pack(side="left", padx=(0, 8))
    ctk.CTkButton(bar, text="Cancel", width=110, command=window.destroy,
                  **theme.QUIET).pack(side="left")
    window.bind("<Escape>", lambda _e: window.destroy())

    def grab() -> None:
        if window.winfo_exists():
            window.grab_set()
            window.focus_set()

    window.after(100, grab)   # it must be visible first
    app.wait_window(window)
    return bool(answer)
