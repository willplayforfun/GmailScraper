"""The settings window both GUIs open from their gear button."""
import os
import subprocess
import sys
import tkinter.filedialog as fd
import tkinter.font as tkfont
import tkinter.messagebox as mb
from pathlib import Path

import customtkinter as ctk

from .settings import exe_dir
from .tooltip import Tooltip


def open_folder(folder: Path) -> None:
    """Show a folder in the system's file manager, creating it if needed."""
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(folder))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])


class SettingsDialog(ctk.CTkToplevel):
    """
    Data directory and an unsaved-changes banner. A tool adds its own parts by
    overriding the hooks below.
    """

    # ── hooks ─────────────────────────────────────────────────────────────────

    def build_fields(self) -> None:
        """Pack the tool's own inputs, registering each variable with track()."""

    def build_actions(self) -> None:
        """Pack the tool's own buttons, at the bottom."""

    def validate(self, data_dir: str | None) -> str | None:
        """Why the current input can't be saved, or None if it can."""
        return None

    def apply(self) -> None:
        """Copy the tool's own inputs into self.settings before it is saved."""

    def saved(self, data_dir_changed: bool) -> None:
        """Called after a successful save, before the window closes."""

    # ── window ────────────────────────────────────────────────────────────────

    def __init__(self, parent, settings) -> None:
        super().__init__(parent)
        self.title("Settings")
        self.resizable(False, False)
        self.grab_set()

        self.settings = settings
        self._dirty = False
        self._tracked: list = []
        self._saved_values: list = []
        self._hint_updaters: list = []   # refresh the automatic paths shown in blank fields

        self._build_ui()
        self._saved_values = self._values()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.update_idletasks()
        scale = ctk.ScalingTracker.get_window_scaling(self)
        self.geometry(f"480x{round(self.winfo_reqheight() / scale)}")

    def track(self, variable):
        """Changes to this variable count as unsaved changes."""
        variable.trace_add("write", self._check_dirty)
        self._tracked.append(variable)
        return variable

    def directory_row(self, title: str, variable, default, hint: str) -> None:
        """
        A directory setting: entry, Browse and an "open" button. Blank means
        default(), which the blank entry shows in grey.
        """
        ctk.CTkLabel(self, text=title, font=ctk.CTkFont(weight="bold"),
                     anchor="w").pack(fill="x", padx=20, pady=6)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(0, 6))
        entry = ctk.CTkEntry(row, textvariable=variable)
        entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._show_default(entry, variable, default)
        ctk.CTkButton(row, text="Browse…", width=90,
                      command=lambda: self._browse_dir(variable, title)).pack(side="left")
        open_button = ctk.CTkButton(
            row, text="🗁", width=28, height=28, fg_color="transparent", border_width=1,
            text_color=("gray10", "gray90"), hover_color=("gray80", "gray25"),
            font=ctk.CTkFont(size=15), command=lambda: self._open_dir(variable, default))
        open_button.pack(side="left", padx=(6, 0))
        Tooltip(open_button, "Open directory")
        ctk.CTkLabel(self, text=hint, font=ctk.CTkFont(size=11), text_color=("gray45", "gray55"),
                     anchor="w").pack(fill="x", padx=20, pady=(0, 12))

    def _show_default(self, entry, variable, default) -> None:
        """
        Grey text over a blank, unfocused entry. CTkEntry's own placeholder
        doesn't work together with a textvariable.
        """
        font = ctk.CTkFont()
        label = ctk.CTkLabel(entry, text="", anchor="w", height=20, font=font,
                             fg_color=entry.cget("fg_color"),
                             text_color=entry.cget("placeholder_text_color"))
        label.bind("<Button-1>", lambda _e: entry.focus_set())
        focused = False

        def update() -> None:
            if focused or variable.get():
                label.place_forget()
                return
            scale = ctk.ScalingTracker.get_widget_scaling(entry)
            room = entry.winfo_width() - 16 * scale
            measure = tkfont.Font(font=label._apply_font_scaling(font)).measure
            text = str(default())
            if measure(text) > room:   # keep the end of a long path, which tells it apart
                while text and measure("…" + text) > room:
                    text = text[1:]
                text = "…" + text
            label.configure(text=text)
            label.place(x=8, rely=0.5, anchor="w")

        def focus(now: bool) -> None:
            nonlocal focused
            focused = now
            update()

        entry.bind("<FocusIn>", lambda _e: focus(True))
        entry.bind("<FocusOut>", lambda _e: focus(False))
        entry.bind("<Configure>", lambda _e: update())   # fit the path to the entry's width
        self._hint_updaters.append(update)

    def _update_hints(self) -> None:
        for update in self._hint_updaters:
            update()

    def separator(self, pady: int = 8) -> None:
        ctk.CTkFrame(self, height=1, fg_color=("gray80", "gray25")).pack(
            fill="x", padx=20, pady=pady)

    def action_button(self, text: str, command, pady=(0, 6), danger: bool = False) -> None:
        red = ("red", "#ff453a")
        colours = {"text_color": red, "border_color": red} if danger else {
            "text_color": ("gray10", "gray90")}
        ctk.CTkButton(self, text=text, fg_color="transparent", border_width=1,
                      command=command, **colours).pack(fill="x", padx=20, pady=pady)

    def _build_ui(self) -> None:
        # Save banner: always reserves 44px; content shown only when dirty
        banner_slot = ctk.CTkFrame(self, height=44, corner_radius=0, fg_color="transparent")
        banner_slot.pack(fill="x")
        banner_slot.pack_propagate(False)
        self._banner_inner = ctk.CTkFrame(banner_slot, corner_radius=0,
                                          fg_color=("#dbeafe", "#1e3a5f"))
        ctk.CTkLabel(
            self._banner_inner, text="You have unsaved changes",
            font=ctk.CTkFont(size=12), text_color=("gray25", "gray80"),
        ).pack(side="left", padx=16)
        ctk.CTkButton(self._banner_inner, text="Save", width=80,
                      command=self._save).pack(side="right", padx=10, pady=6)

        self._dir_var = self.track(ctk.StringVar(value=self.settings.data_dir or ""))
        self.directory_row("Data directory", self._dir_var,
                           default=lambda: exe_dir() / "data",
                           hint="Leave blank to use the default location (data/ next to the exe).")
        self.separator(pady=4)

        self.build_fields()
        self.build_actions()
        ctk.CTkFrame(self, height=14, fg_color="transparent").pack()

    # ── actions ───────────────────────────────────────────────────────────────

    def _open_dir(self, variable, default) -> None:
        """Open what the entry shows. Only the default directory is created if missing."""
        typed = variable.get().strip()
        folder = Path(typed) if typed else default()
        try:
            if typed and not folder.is_dir():
                raise NotADirectoryError("There is no such directory.")
            open_folder(folder)
        except OSError as exc:
            mb.showerror("Couldn't open directory", f"{folder}\n{exc}", parent=self)

    def _values(self) -> list:
        return [v.get() for v in self._tracked]

    def _check_dirty(self, *_) -> None:
        if not self._saved_values:     # still building
            return
        self._update_hints()           # one default can depend on another field
        dirty = self._values() != self._saved_values
        if dirty == self._dirty:
            return
        self._dirty = dirty
        if dirty:
            self._banner_inner.place(relx=0, rely=0, relwidth=1, relheight=1)
        else:
            self._banner_inner.place_forget()

    def _browse_dir(self, variable, title: str) -> None:
        path = fd.askdirectory(title=f"Select {title.lower()}", parent=self)
        if path:
            variable.set(path)

    def _on_close(self) -> None:
        if not self._dirty:
            self.destroy()
            return
        answer = mb.askyesnocancel(
            "Unsaved changes",
            "You have unsaved changes. Save before closing?",
            parent=self,
        )
        if answer is None:   # Cancel — stay open
            return
        if answer:
            self._save()
        else:
            self.destroy()

    def _save(self) -> None:
        data_dir = self._dir_var.get().strip() or None
        error = self.validate(data_dir)
        if error:
            mb.showerror("Invalid value", error, parent=self)
            return
        changed = data_dir != self.settings.data_dir
        self.apply()
        self.settings.data_dir = data_dir
        self.settings.save()
        self.saved(changed)
        self.destroy()
