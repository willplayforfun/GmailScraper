"""
Run apply, resume and undo: the controls, progress and the questions around them.

The work runs on its own thread. While it does, the app is held on the Apply tab
(see App.set_job), so rules can't be edited and nothing else can be started.
"""
import queue
import threading
import time
import tkinter.messagebox as mb
from typing import TYPE_CHECKING, Callable

import customtkinter as ctk

from common import theme
from gmail_cleaner import formats
from gmail_cleaner.cmd import apply, gmail
from gmail_cleaner.cmd.journal import UNDOABLE, Summary

if TYPE_CHECKING:
    from .app import App

_STRIPE = ("gray81", "gray21")   # behind every other summary line


class RunPanel(ctk.CTkFrame):
    """Summary of what is chosen, Apply / Pause / Cancel, and progress."""

    def __init__(self, parent, app: "App", on_apply: Callable[[], None]) -> None:
        super().__init__(parent, fg_color="transparent")
        self.app = app
        ctk.CTkLabel(self, text="Summary", font=ctk.CTkFont(size=20, weight="bold"),
                     anchor="w").pack(fill="x")
        self._font = ctk.CTkFont(size=17)
        # name | number, right-aligned | size of what is trashed
        self.figures = ctk.CTkFrame(self, fg_color="transparent")
        self.figures.pack(anchor="w", pady=(6, 0))
        self.note = ctk.CTkLabel(self, text="", anchor="w", justify="left", font=self._font)

        bar = self._bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=(16, 0))
        quiet = {"fg_color": "transparent", "border_width": 1,
                 "text_color": theme.TEXT, "hover_color": theme.HOVER}
        self.apply_button = ctk.CTkButton(bar, text="Apply", state="disabled", command=on_apply)
        self.apply_button.pack(side="left")
        self.pause_button = ctk.CTkButton(bar, text="Pause", width=100, state="disabled",
                                          command=self.toggle_pause, **quiet)
        self.pause_button.pack(side="left", padx=8)
        self.cancel_button = ctk.CTkButton(bar, text="Cancel", width=100, state="disabled",
                                           command=self.cancel, **quiet)
        self.cancel_button.pack(side="left")

        # under the buttons, each packed only when it has something to show
        self.activity = ctk.CTkFrame(self, fg_color="transparent")
        self.activity.pack(fill="x")
        self.paused = ctk.CTkLabel(self.activity, text="", anchor="w",
                                   text_color=("gray40", "gray60"))
        self.status = ctk.CTkLabel(self.activity, text="", anchor="w", justify="left",
                                   wraplength=600)
        self.progress = ctk.CTkProgressBar(self.activity)
        self.result: ctk.CTkFrame | None = None

        self._events: queue.Queue = queue.Queue()
        self._stop, self._pause = threading.Event(), threading.Event()
        self._held = threading.Event()
        self._eta, self._counted = formats.Eta(), ""   # "Applying: 3 of 40" while counting
        self._can_apply = False

    def show_summary(self, rows: list[tuple[str, str, str]], note: str, can_apply: bool) -> None:
        """rows: (what, how many, detail)."""
        self._can_apply = can_apply
        for cell in self.figures.winfo_children():
            cell.destroy()
        columns = (("w", (10, 0)), ("e", (24, 0)), ("w", (8, 10)))   # side, space around
        for row, values in enumerate(rows):
            colour = "transparent" if row % 2 else _STRIPE
            if not row % 2:   # made first, so the labels lie on top of it
                ctk.CTkFrame(self.figures, width=1, height=32, corner_radius=4,
                             fg_color=colour).grid(row=row, column=0, columnspan=3, sticky="nsew")
            for column, (text, (side, gap)) in enumerate(zip(values, columns)):
                ctk.CTkLabel(self.figures, text=text, font=self._font, height=26,
                             fg_color=colour, bg_color=colour,
                             corner_radius=0).grid(row=row, column=column, sticky=side,
                                                   padx=gap, pady=3)
        if rows:
            self.figures.pack(anchor="w", pady=(6, 0), before=self._bar)
        else:
            self.figures.pack_forget()   # an emptied frame would keep its old size
        self.note.configure(text=note)
        if note:
            self.note.pack(fill="x", pady=(8, 0), before=self._bar)
        else:
            self.note.pack_forget()
        if self.app.job is None:
            self.apply_button.configure(state="normal" if can_apply else "disabled")

    def run(self, title: str, work: Callable, then: Callable) -> None:
        """
        Sign in, run work(service, caller) off the Tk thread, then then(result).
        Errors are shown here and end it.
        """
        self._events, self._stop, self._pause = queue.Queue(), threading.Event(), threading.Event()
        self._held = threading.Event()
        self.clear_result()
        self._eta.start()
        self._counted = ""
        self._then, self._signed_in = then, False
        self.app.tabs.set("Apply")
        self.app.set_job(self)
        self.apply_button.configure(state="disabled")
        self.pause_button.configure(text="Pause", state="disabled")
        self.cancel_button.configure(state="normal")
        self._say(f"{title}: signing in (check your browser if it opens)…")
        self.status.pack(fill="x", pady=(12, 4))
        self.progress.pack(fill="x")
        self.progress.configure(mode="indeterminate")
        self.progress.start()
        events, stop, pause, held = self._events, self._stop, self._pause, self._held
        config_dir = self.app.settings.config_dir()

        def thread() -> None:
            try:
                service = gmail.connect(config_dir)
                events.put(("signed in",))
                call = gmail.Caller(stop, lambda *a: events.put(("progress", *a)), pause, held)
                call.check()
                events.put(("finished", work(service, call), None))
            except Exception as exc:  # anything must still reach the screen
                events.put(("finished", None, exc))

        threading.Thread(target=thread, daemon=True).start()
        self._job = self.after(100, self._poll)

    def _say(self, message: str) -> None:
        self._counted = ""
        self.status.configure(text=message)

    def _show_count(self) -> None:
        """The count and the time left, under way."""
        if not self._counted or self._stop.is_set():
            return
        left = self._eta.left()
        time_left = ("estimating time left…" if left is None
                     else f"about {formats.duration(left)} left")
        self.status.configure(text=f"{self._counted}  ·  {time_left}")

    def _show_pause(self) -> None:
        if not self._pause.is_set():
            self.paused.pack_forget()
            return
        self.paused.configure(text="Paused." if self._held.is_set() else "Pausing...")
        self.paused.pack(fill="x", pady=(12, 0), before=self.status)

    def clear_result(self) -> None:
        if self.result is not None:
            self.result.destroy()
            self.result = None
            self.progress.pack_forget()
            if self.app.job is None:   # an emptied frame would keep its old size
                self.activity.configure(height=1)

    def show_result(self, outcome: apply.Outcome, undo: bool) -> None:
        """A box under the progress bar saying how it went."""
        self.clear_result()
        what = "Undo" if undo else "Apply"
        ended = "cancelled" if outcome.cancelled else "stopped" if outcome.stopped else "finished"
        self.result = box = ctk.CTkFrame(self.activity, border_width=1,
                                         border_color=("gray75", "gray30"), corner_radius=8)
        ctk.CTkLabel(box, text=f"{what} {ended}", font=ctk.CTkFont(size=17, weight="bold"),
                     anchor="w").pack(fill="x", padx=14, pady=(10, 2))
        lines = [f"{'Restored' if undo else 'Changed'}: {outcome.done:,}"]
        lines += [f"{name}: {count:,}" for name, count in (
            ("Failed", outcome.failed), ("Skipped", outcome.skipped),
            ("Not finished", outcome.remaining)) if count]
        if outcome.stopped:
            lines.append(outcome.stopped)
        if outcome.failed or outcome.remaining:
            lines.append(f"To try again, select it on the History tab and press "
                         f"{'Undo' if undo else 'Resume'}.")
        ctk.CTkLabel(box, text="\n".join(lines), anchor="w", justify="left",
                     wraplength=560).pack(fill="x", padx=14, pady=(0, 10))
        self.progress.pack(fill="x", pady=(12, 0))
        box.pack(fill="x", pady=(14, 0))

    def toggle_pause(self) -> None:
        if self._pause.is_set():
            self._pause.clear()
            self.pause_button.configure(text="Pause")
        else:
            self._pause.set()
            self.pause_button.configure(text="Resume")
        self._show_pause()

    def cancel(self) -> None:
        self._stop.set()
        if not self._signed_in:   # the sign-in can't be interrupted: stop waiting for it
            self._end()
            return
        self._pause.clear()
        self._show_pause()
        self.pause_button.configure(state="disabled")
        self.cancel_button.configure(state="disabled")
        self._say("Stopping after the current request…")

    def _end(self) -> None:
        self.after_cancel(self._job)
        self.app.set_job(None)
        self.progress.stop()
        self.progress.pack_forget()
        self.status.pack_forget()
        self.status.configure(text="")
        self.paused.pack_forget()
        self.activity.configure(height=1)
        self.apply_button.configure(state="normal" if self._can_apply else "disabled")
        self.pause_button.configure(text="Pause", state="disabled")
        self.cancel_button.configure(state="disabled")
        self.app.apply_view.refresh_scope()
        self.app.history_view.refresh()   # however it ended

    def _poll(self) -> None:
        self._job = self.after(100, self._poll)
        self._show_pause()
        self._eta.tick(time.monotonic(), self._pause.is_set())
        self._show_count()
        try:
            while True:
                event = self._events.get_nowait()
                if event[0] == "signed in":
                    self._signed_in = True
                    self.pause_button.configure(state="normal")
                    self._say("Contacting Gmail…")
                elif event[0] == "progress":
                    self._show_progress(*event[1:])
                else:
                    self._finished(*event[1:])
                    return
        except queue.Empty:
            pass

    def _show_progress(self, what: str, done: int, total: int) -> None:
        if self._stop.is_set():
            return
        if total:
            self._eta.tick(time.monotonic(), self._pause.is_set())
            self._eta.progress(done, total)
            self._counted = f"{what}: {done:,} of {total:,}"
            if done < total:
                self._show_count()
            else:
                self._say(self._counted)
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress.set(done / total)
        else:
            self._say(f"{what}: {done:,}" if done else what)

    def _finished(self, result, error) -> None:
        self._end()
        if isinstance(error, gmail.Cancelled):
            return
        if error is not None:
            title = "Can't go ahead" if isinstance(error, gmail.ApplyError) else "Something went wrong"
            mb.showerror(title, str(error), parent=self.app)
            return
        self._then(result)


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
                      lambda outcome: _report(app, outcome, undo=False))

    panel.run("Preparing",
              lambda service, call: apply.prepare(service, db_path, store, scope, call, now=at),
              prepared)


def undo_apply(app: "App", summary: Summary) -> None:
    store = app.store
    if app.job is None and confirm(
            app, "Undo Changes?", f"Messages to restore: {summary.count(*UNDOABLE):,}"):
        app.apply_view.panel.run(
            "Undoing", lambda service, call: apply.undo(service, store, summary.id, call),
            lambda outcome: _report(app, outcome, undo=True))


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
            lambda outcome: _report(app, outcome, undo=False))


def _report(app: "App", outcome: apply.Outcome, undo: bool) -> None:
    app.apply_view.panel.show_result(outcome, undo)
    app.reload()


def _apply_message(proposal: apply.Proposal) -> str:
    counts = proposal.counts()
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
                 width=280).pack(fill="x", padx=24, pady=(20, 16))
    bar = ctk.CTkFrame(window, fg_color="transparent")
    bar.pack(padx=24, pady=(0, 18))   # not filled, so the pair sits in the middle

    def yes() -> None:
        answer.append(True)
        window.destroy()

    ctk.CTkButton(bar, text="Confirm", width=110, command=yes).pack(side="left", padx=(0, 8))
    ctk.CTkButton(bar, text="Cancel", width=110, fg_color="transparent", border_width=1,
                  text_color=theme.TEXT, hover_color=theme.HOVER,
                  command=window.destroy).pack(side="left")
    window.bind("<Escape>", lambda _e: window.destroy())

    def grab() -> None:
        if window.winfo_exists():
            window.grab_set()
            window.focus_set()

    window.after(100, grab)   # it must be visible first
    app.wait_window(window)
    return bool(answer)
