"""Window listing emails that failed to download, grouped by reason."""
import sqlite3
import time
import tkinter as tk
from typing import Callable

import customtkinter as ctk

from common.db import open_readonly
from gmail_scraper.cmd.errors import group_by_reason, load_failed


class ErrorsDialog(ctk.CTkToplevel):
    def __init__(self, parent, db_path: str,
                 on_retry: Callable[[tk.Misc], bool], log_colors: dict) -> None:
        super().__init__(parent)
        self.title("Download errors")
        self.geometry("760x540")
        self.minsize(520, 380)
        self.transient(parent.winfo_toplevel())

        self._on_retry = on_retry
        self._colors = log_colors

        try:
            conn = open_readonly(db_path)
            try:
                failed = load_failed(conn)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            failed = []
            load_error = str(exc)
        else:
            load_error = None

        self._build_ui(failed, load_error)
        self.after(50, self.focus_force)

    def _build_ui(self, failed, load_error: str | None) -> None:
        n = len(failed)

        # Footer is packed first so it keeps its space when the window is short
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(side="bottom", fill="x", padx=20, pady=(0, 16))
        ctk.CTkButton(footer, text="Close", width=90,
                      fg_color="transparent", border_width=1,
                      text_color=("gray10", "gray90"),
                      command=self.destroy).pack(side="right")
        if n:
            ctk.CTkButton(footer, text=f"Retry all {n:,}", width=130,
                          command=self._retry).pack(side="right", padx=(0, 8))
            ctk.CTkLabel(footer, text="Select text in the list to copy it.",
                         font=ctk.CTkFont(size=11),
                         text_color=("gray45", "gray55")).pack(side="left")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=(16, 8))

        if load_error:
            title = f"Couldn't read the database: {load_error}"
        elif n:
            title = f"{n:,} email{'s' if n != 1 else ''} failed to download"
        else:
            title = "No failed downloads"
        ctk.CTkLabel(body, text=title, font=ctk.CTkFont(size=16, weight="bold"),
                     anchor="w").pack(fill="x")

        if n:
            self._build_reasons(body, group_by_reason(failed))
            self._build_list(body, failed)

    def _build_reasons(self, parent, groups: list[tuple[str, int]]) -> None:
        ctk.CTkLabel(parent, text="Reasons", font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=("gray40", "gray60"), anchor="w").pack(fill="x", pady=(12, 4))
        # A few reasons fit as-is; more get a scrolling box so the list stays visible
        if len(groups) <= 3:
            frame = ctk.CTkFrame(parent, fg_color=("gray92", "gray14"))
        else:
            frame = ctk.CTkScrollableFrame(parent, height=150,
                                           fg_color=("gray92", "gray14"))
        frame.pack(fill="x")
        frame.columnconfigure(1, weight=1)
        for row, (reason, count) in enumerate(groups):
            ctk.CTkLabel(frame, text=f"{count:,}", width=60, anchor="e",
                         font=ctk.CTkFont(size=13, weight="bold"),
                         text_color=("red", "#ff453a")).grid(
                row=row, column=0, sticky="ne", padx=(4, 10), pady=4)
            ctk.CTkLabel(frame, text=reason, anchor="w", justify="left",
                         wraplength=560, font=ctk.CTkFont(size=12)).grid(
                row=row, column=1, sticky="w", pady=4)

    def _build_list(self, parent, failed) -> None:
        ctk.CTkLabel(parent, text="Emails", font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=("gray40", "gray60"), anchor="w").pack(fill="x", pady=(12, 4))
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.pack(fill="both", expand=True)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        text = tk.Text(frame, wrap="none", font=("Courier New", 10), height=8,
                       relief="flat", borderwidth=0, highlightthickness=0,
                       bg=self._colors["bg"], fg=self._colors["fg"],
                       insertbackground=self._colors["fg"])
        text.grid(row=0, column=0, sticky="nsew")
        ysb = ctk.CTkScrollbar(frame, command=text.yview)
        ysb.grid(row=0, column=1, sticky="ns")
        xsb = ctk.CTkScrollbar(frame, orientation="horizontal", command=text.xview)
        xsb.grid(row=1, column=0, sticky="ew")
        text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)

        lines = [f"{'Message ID':<18}  {'Tries':>5}  {'Last tried':<16}  Reason"]
        for f in failed:
            when = (time.strftime("%Y-%m-%d %H:%M", time.localtime(f.updated_at))
                    if f.updated_at else "—")
            lines.append(f"{f.msg_id:<18}  {f.attempts:>5}  {when:<16}  {f.reason}")
        text.insert("1.0", "\n".join(lines))
        text.tag_add("header", "1.0", "1.end")
        text.tag_configure("header", foreground=self._colors.get("DEBUG", "gray"))
        text.configure(state="disabled")  # read-only; still selectable and copyable

    def _retry(self) -> None:
        # on_retry may already have closed this window
        if self._on_retry(self) and self.winfo_exists():
            self.destroy()
