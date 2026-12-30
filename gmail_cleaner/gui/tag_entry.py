"""A tag box: chips for chosen values, and a list of suggestions as you type."""
import re
import tkinter as tk

import customtkinter as ctk

from common import theme
from gmail_cleaner.cmd.rules import RuleError

from .widgets import popup_menu, style_menu

_ROWS = 8          # suggestions shown at once; the list scrolls to the rest


def split_pasted(text: str) -> list[str]:
    """
    Values copied one per line, or separated by commas or semicolons. Of
    "Name <address>" only the address is kept.
    """
    parts = (re.sub(r".*<([^<>]*)>.*", r"\1", part).strip() for part in re.split(r"[\n\r,;]+", text))
    return [part for part in parts if part]


class TagEntry(ctk.CTkFrame):
    """
    allow_new: whether a value that isn't among the suggestions can be entered.
    paste_list: pasting adds a chip for each value, and right-clicking offers Paste.
    """

    def __init__(self, parent, values=(), suggestions=(), allow_new=True, width=280,
                 placeholder="", on_change=None, paste_list=False) -> None:
        entry_colours = ctk.ThemeManager.theme["CTkEntry"]
        super().__init__(parent, fg_color=entry_colours["fg_color"], border_width=2,
                         border_color=entry_colours["border_color"], corner_radius=6)
        self.values = list(values)
        self.suggestions = list(suggestions)
        self.allow_new, self.on_change, self._width = allow_new, on_change, width
        self._enabled = True
        self._all_selected = False   # by Ctrl+A: every chip
        self._placeholder = placeholder
        # chips and the borderless entry share rows inside the bordered box
        self.entry = ctk.CTkEntry(self, border_width=0, height=22, fg_color="transparent")
        self._chips: list = []
        self._rows: list = []
        self._list: tk.Listbox | None = None
        self._popup: tk.Frame | None = None   # holds the list and its scrollbar
        self._menu: tk.Menu | None = None
        if paste_list:
            self._menu = tk.Menu(self, tearoff=False)
            self._menu.add_command(label="Paste", command=self.paste)
            self.entry.bind("<<Paste>>", lambda _e: (self.paste(), "break")[1])
            for widget in (self, self.entry):
                widget.bind(theme.RIGHT_CLICK, self._show_menu)

        self.entry.bind("<KeyRelease>", self._typed)
        self.entry.bind("<Button-1>", lambda _e: (self._select_chips(False),
                                                  self.after(10, self._suggest))[0])
        self.entry.bind("<KeyPress>", self._pressed)
        for key in ("<Control-a>", "<Control-A>"):
            self.entry.bind(key, self._select_all)
        for key in ("<Control-c>", "<Control-C>"):
            self.entry.bind(key, self._copy_all)
        self.entry.bind("<Delete>", self._delete)
        self.entry.bind("<Return>", lambda _e: (self._accept(), "break")[1])
        self.entry.bind("<Down>", lambda _e: self._move(1))
        self.entry.bind("<Up>", lambda _e: self._move(-1))
        self.entry.bind("<Escape>", self._escape)
        self.entry.bind("<BackSpace>", self._backspace)
        # late enough for a click on the list to land first
        self.entry.bind("<FocusOut>", lambda _e: self.after(150, self.close_list))
        self.entry.bind("<FocusOut>", lambda _e: self._select_chips(False), add="+")
        self.bind("<Destroy>", lambda _e: self.close_list())
        self._draw_chips()

    def follow_width(self) -> None:
        """Wrap the chips at whatever width the box is given, not a fixed one."""
        def resized(event) -> None:
            width = int(event.width / self._get_widget_scaling())
            if width != self._width:
                self._width = width
                self._draw_chips()

        self.bind("<Configure>", resized, add="+")

    # ── values ────────────────────────────────────────────────────────────────

    def get(self) -> list[str]:
        """The chips, plus anything typed and not yet entered (never silently dropped)."""
        pending = self.entry.get().strip().rstrip(",")
        if not pending or not self._enabled:
            return list(self.values)
        known = self._known(pending)
        if not known and not self.allow_new:
            raise RuleError(f"'{pending}' isn't in the list.")
        return list(dict.fromkeys([*self.values, known or pending]))

    @property
    def pending(self) -> str:
        """Text typed and not yet entered."""
        return self.entry.get()

    def set_values(self, values) -> None:
        """Replace the chips, dropping anything half typed."""
        self.values = list(dict.fromkeys(values))
        self.entry.delete(0, "end")
        self.close_list()
        self._changed()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.entry.configure(state="normal" if enabled else "disabled")
        theme = ctk.ThemeManager.theme["CTkEntry"]
        self.configure(fg_color=theme["fg_color"] if enabled else ("gray88", "gray19"),
                       border_color=theme["border_color"] if enabled else ("gray80", "gray26"))
        if not enabled:
            self.close_list()
        self._draw_chips()

    def focus(self) -> None:
        self.entry.focus_set()

    def paste(self) -> None:
        """Add a chip for each value on the clipboard."""
        if not self._enabled:
            return
        try:
            found = split_pasted(self.clipboard_get())
        except tk.TclError:   # nothing on it, or not text
            return
        if not found:
            return
        have = {v.casefold() for v in self.values}
        for value in found:
            if value.casefold() not in have:
                have.add(value.casefold())
                self.values.append(self._known(value) or value)
        self.entry.delete(0, "end")
        self.close_list()
        self._changed()

    def _show_menu(self, event) -> None:
        self.close_list()
        style_menu(self._menu, self._root())
        popup_menu(self._menu, event.x_root, event.y_root)

    def _known(self, text: str) -> str | None:
        return next((s for s in self.suggestions if s.casefold() == text.casefold()), None)

    def _add(self, value: str) -> None:
        self.entry.delete(0, "end")
        if value not in self.values:
            self.values.append(value)
        self.close_list()
        self._changed()

    def _remove(self, value: str) -> None:
        self.values.remove(value)
        self._changed()

    def _changed(self) -> None:
        self._all_selected = False
        self._draw_chips()
        if self.on_change:
            self.on_change()

    def _draw_chips(self) -> None:
        """Lay out the chips left to right, wrapping, with the entry after the last one."""
        self.entry.pack_forget()
        for widget in (*self._chips, *self._rows):
            widget.destroy()
        self._chips, self._rows = [], []
        font = ctk.CTkFont(size=12)
        room = self._width - 12
        longest = max(8, room // 8 - 5)    # characters that surely fit on one row

        def new_row() -> ctk.CTkFrame:
            row = ctk.CTkFrame(self, fg_color="transparent", width=room, height=24)
            row.pack(anchor="w", padx=6, pady=(3, 0))
            if self._menu:
                row.bind(theme.RIGHT_CLICK, self._show_menu)
            self._rows.append(row)
            return row

        row, used = new_row(), 0
        for value in self.values:
            text = value if len(value) <= longest else value[:longest - 1] + "…"
            needed = font.measure(text) + 40
            if used and used + needed > room:
                row, used = new_row(), 0
            used += needed
            chip = ctk.CTkButton(
                self, text=f"{text}  ×", font=font, width=20, height=22, corner_radius=11,
                fg_color=theme.SELECTED if self._all_selected else ("gray80", "gray30"),
                hover_color=("gray70", "gray40"),
                text_color="#ffffff" if self._all_selected else theme.TEXT, state="normal" if self._enabled else "disabled",
                command=lambda v=value: self._remove(v))
            chip.pack(in_=row, side="left", padx=(0, 4))
            chip.lift()
            self._chips.append(chip)
        if room - used < 90:
            row, used = new_row(), 0
        self.entry.configure(width=room - used,
                             placeholder_text="" if self.values else self._placeholder)
        self.entry.pack(in_=row, side="left")
        self.entry.lift()
        self._rows[-1].pack_configure(pady=(3, 3))

    # ── suggestions ───────────────────────────────────────────────────────────

    def _matches(self) -> list[str]:
        wanted = self.entry.get().strip().casefold()
        return [s for s in self.suggestions if wanted in s.casefold() and s not in self.values]

    def _typed(self, event) -> None:
        if event.keysym in ("Return", "Escape", "Up", "Down", "Tab", "Shift_L", "Shift_R",
                            "Control_L", "Control_R") or self._all_selected:
            return
        if self.entry.get().endswith(","):
            self._accept()
        else:
            self._suggest()

    def _suggest(self) -> None:
        matches = self._matches()
        if not matches or not self._enabled or not self.winfo_exists():
            self.close_list()
            return
        window = self.winfo_toplevel()
        if self._list is None:
            self._make_list(window)
        self._list.delete(0, "end")
        self._list.insert("end", *matches)
        self._list.configure(height=min(len(matches), _ROWS))
        if len(matches) > _ROWS:
            self._scrollbar.pack(side="right", fill="y", before=self._list)
        else:
            self._scrollbar.pack_forget()
        window.update_idletasks()
        x = self.winfo_rootx() - window.winfo_rootx()
        y = self.winfo_rooty() - window.winfo_rooty() + self.winfo_height()
        height = self._popup.winfo_reqheight()
        if y + height > window.winfo_height():   # no room below: open upwards
            y -= height + self.winfo_height()
        self._popup.place(x=x, y=y, width=self.winfo_width())
        self._popup.lift()

    def _make_list(self, window) -> None:
        dark = ctk.get_appearance_mode() == "Dark"
        self._popup = tk.Frame(window, borderwidth=1, relief="solid")
        self._list = tk.Listbox(
            self._popup, takefocus=0, activestyle="none", exportselection=False,
            background="#343638" if dark else "#ffffff",
            foreground="#e6e6e6" if dark else "#1a1a1a",
            selectbackground=theme.SELECTED, selectforeground="#ffffff",
            borderwidth=0, highlightthickness=0, font=("TkDefaultFont", 10))
        self._scrollbar = tk.Scrollbar(self._popup, takefocus=0, command=self._list.yview)
        self._list.configure(yscrollcommand=self._scrollbar.set)
        self._list.pack(side="left", fill="both", expand=True)
        self._list.bind("<ButtonRelease-1>",
                        lambda e: self._add(self._list.get(self._list.nearest(e.y))))
        # "break": the wheel scrolls only this list, not the window behind it
        for event, step in (("<Button-4>", -3), ("<Button-5>", 3)):
            self._list.bind(event, lambda _e, s=step: (self._list.yview_scroll(s, "units"), "break")[1])
        self._list.bind("<MouseWheel>",
                        lambda e: (self._list.yview_scroll(-3 if e.delta > 0 else 3, "units"),
                                   "break")[1])

    def close_list(self) -> None:
        if self._list is not None:
            if self._popup.winfo_exists():
                self._popup.destroy()
            self._list = self._popup = None

    def _move(self, step: int) -> str:
        if self._list is None:
            self._suggest()
        if self._list is not None:
            chosen = self._list.curselection()
            index = (chosen[0] + step if chosen else 0) % self._list.size()
            self._list.selection_clear(0, "end")
            self._list.selection_set(index)
            self._list.see(index)
        return "break"

    def _accept(self) -> None:
        """Enter: the highlighted suggestion, else what was typed."""
        typed = self.entry.get().strip().rstrip(",").strip()
        if self._list is not None and self._list.curselection():
            self._add(self._list.get(self._list.curselection()[0]))
        elif typed and self._known(typed):
            self._add(self._known(typed))
        elif typed and self.allow_new:
            self._add(typed)
        elif typed and self._matches():
            self._add(self._matches()[0])

    # ── selecting every chip ──────────────────────────────────────────────────

    def _select_chips(self, selected: bool) -> None:
        if selected != self._all_selected and self.winfo_exists():
            self._all_selected = selected
            self._draw_chips()

    def _select_all(self, _event):
        """Ctrl+A: the typed text if there is any, else every chip."""
        if not self._enabled:
            return None
        if self.entry.get():
            self.entry.select_range(0, "end")
            self.entry.icursor("end")
        elif self.values:
            self.close_list()
            self._select_chips(True)
        return "break"

    def _copy_all(self, _event):
        if not self._all_selected:
            return None          # copy the selected text as usual
        self.clipboard_clear()
        self.clipboard_append("\n".join(self.values))
        return "break"

    def _pressed(self, event) -> None:
        """Typing drops the selection of the chips."""
        if not event.keysym.startswith(("Control", "Shift", "Alt", "Super", "Meta")):
            self._select_chips(False)

    def _delete(self, _event):
        if not self._all_selected:
            return None
        self.set_values([])
        return "break"

    def _escape(self, _event):
        if self._all_selected:
            self._select_chips(False)
            return "break"
        if self._list is None:
            return None          # let the window have it
        self.close_list()
        return "break"

    def _backspace(self, _event) -> None:
        if self._all_selected:
            self.set_values([])
            return
        if not self.entry.get() and self.values and self._enabled:
            self._remove(self.values[-1])
