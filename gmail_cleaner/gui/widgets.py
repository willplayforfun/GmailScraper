"""Small shared widgets: a sortable table and a read-only text box."""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import customtkinter as ctk

from common.tooltip import Tooltip


# Grey rather than blue for drop-downs
NEUTRAL_MENU = {"fg_color": ("gray80", "gray30"), "button_color": ("gray70", "gray35"),
                "button_hover_color": ("gray60", "gray45"), "text_color": ("gray10", "gray90")}


def style_tables(root) -> None:
    """Make ttk tables follow the light/dark appearance and the UI scale."""
    dark = ctk.get_appearance_mode() == "Dark"
    back, fore, head = ("#2b2b2b", "#e6e6e6", "#1f1f1f") if dark else ("#ffffff", "#1a1a1a", "#e8e8e8")
    family = tkfont.nametofont("TkDefaultFont").actual("family")
    body = tkfont.Font(root=root, family=family, size=10)
    root._table_font = body  # Tk drops fonts that aren't referenced
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Treeview", background=back, fieldbackground=back, foreground=fore,
                    borderwidth=0, font=body, rowheight=body.metrics("linespace") + 8)
    style.configure("Treeview.Heading", background=head, foreground=fore, font=body, relief="flat")
    style.map("Treeview", background=[("selected", "#1f6aa5")], foreground=[("selected", "#ffffff")])


def style_menu(menu, root) -> None:
    """Match a right-click menu to the tables. Needs style_tables(root) first."""
    dark = ctk.get_appearance_mode() == "Dark"
    menu.configure(background="#2b2b2b" if dark else "#ffffff",
                   foreground="#e6e6e6" if dark else "#1a1a1a",
                   activebackground="#1f6aa5", activeforeground="#ffffff",
                   borderwidth=1, activeborderwidth=0, font=root._table_font)


def popup_menu(menu, x: int, y: int) -> None:
    """
    Show a right-click or drop-down menu that closes when you click elsewhere.
    tk_popup's grab is what catches that click, so it must not be released.
    Focus leaving for another program doesn't go through the grab, hence the check.
    """
    def close_if_left() -> None:
        try:
            focused = menu.focus_get()
        except KeyError:          # focus is on a submenu, which Tk can't name
            return
        if not isinstance(focused, tk.Menu):
            menu.unpost()
            menu.grab_release()

    menu.bind("<FocusOut>", lambda _e: menu.after(100, close_if_left))
    menu.tk_popup(x, y)


class Table(ctk.CTkFrame):
    """
    columns: (key, heading, width, anchor). Rows are (id, values, sort_values);
    clicking a heading sorts by sort_values when sortable. With a page_size, only
    that many rows are in the tree at once; sorting still covers all of them.
    on_page is called whenever the page or the number of pages may have changed.
    on_bottom is called when the user scrolls to the end.
    """

    def __init__(self, parent, columns, on_select=None, sortable=True, selectmode="extended",
                 page_size: int | None = None, on_page=None, on_bottom=None):
        super().__init__(parent, fg_color="transparent")
        self.columns = [c[0] for c in columns]
        self.tree = ttk.Treeview(self, columns=self.columns, show="headings", selectmode=selectmode)
        scale = self._get_widget_scaling()
        for index, (key, heading, width, anchor) in enumerate(columns):
            command = (lambda i=index: self._sort(i)) if sortable else ""
            self.tree.heading(key, text=heading, anchor=anchor, command=command)
            self.tree.column(key, width=int(width * scale), anchor=anchor, stretch=anchor == "w")
        bar = ctk.CTkScrollbar(self, command=self.tree.yview)
        self._bar, self.on_bottom, self._bottom_pending = bar, on_bottom, False
        self.tree.configure(yscrollcommand=self._scrolled)
        bar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        if on_select:
            self.tree.bind("<<TreeviewSelect>>", lambda _e: on_select())
        self.page_size, self.on_page = page_size, on_page
        self.page = 0
        self._values: dict[str, tuple] = {}
        self._sort_keys: dict[str, tuple] = {}
        self._order: list[str] = []
        self._sorted: tuple[int, bool] | None = None

    @property
    def page_count(self) -> int:
        if not self.page_size:
            return 1
        return max(1, -(-len(self._order) // self.page_size))

    def set_rows(self, rows) -> None:
        self._values = {iid: values for iid, values, _ in rows}
        self._sort_keys = {iid: sort_values for iid, _, sort_values in rows}
        self._order = list(self._values)
        self._apply_sort()
        self._show_page()

    def append_rows(self, rows) -> None:
        """Add rows to an unpaged table without moving what's on screen."""
        for iid, values, sort_values in rows:
            self._values[iid], self._sort_keys[iid] = values, sort_values
            self._order.append(iid)
            self.tree.insert("", tk.END, iid=iid, values=values)
        if self._sorted:
            self._apply_sort()
            for position, iid in enumerate(self._order):
                self.tree.move(iid, "", position)

    def _scrolled(self, first: str, last: str) -> None:
        self._bar.set(first, last)
        # first > 0: at the end because of scrolling, not because everything fits
        if self.on_bottom and float(last) >= 0.999 and float(first) > 0 and not self._bottom_pending:
            self._bottom_pending = True
            self.after_idle(self._reached_bottom)

    def _reached_bottom(self) -> None:
        self._bottom_pending = False
        self.on_bottom()

    def show_page(self, page: int) -> None:
        self.page = page
        self._show_page()
        self.tree.yview_moveto(0)

    def set_page_size(self, page_size: int) -> None:
        self.page_size = page_size
        self.show_page(0)

    def selected(self) -> list[str]:
        return list(self.tree.selection())

    def _show_page(self) -> None:
        self.page = max(0, min(self.page, self.page_count - 1))
        start = self.page * (self.page_size or 0)
        shown = self._order[start:start + self.page_size] if self.page_size else self._order
        selected = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        for iid in shown:
            self.tree.insert("", tk.END, iid=iid, values=self._values[iid])
        keep = [i for i in shown if i in selected]
        if keep:
            self.tree.selection_set(keep)
        if self.on_page:
            self.on_page()

    def _sort(self, column: int) -> None:
        was = self._sorted
        # numbers start biggest-first, text A–Z
        first = next(iter(self._sort_keys.values()), None)
        descending = not was[1] if was and was[0] == column else bool(
            first) and not isinstance(first[column], str)
        self._sorted = (column, descending)
        self._apply_sort()
        self.show_page(0)

    def _apply_sort(self) -> None:
        if self._sorted:
            column, descending = self._sorted
            self._order.sort(key=lambda i: self._sort_keys[i][column], reverse=descending)


class Pager(ctk.CTkFrame):
    """Rows-per-page choice and page-turning buttons for a paged Table."""

    SIZES = (50, 100, 250, 500, 1000)

    def __init__(self, parent, page_size: int, on_size, on_turn):
        super().__init__(parent, fg_color="transparent")
        self._page, self._pages = 0, 1
        quiet = {"fg_color": "transparent", "border_width": 1,
                 "text_color": ("gray10", "gray90"), "hover_color": ("gray80", "gray25")}
        ctk.CTkLabel(self, text="Rows per page").pack(side="left", padx=(0, 6))
        size = ctk.CTkOptionMenu(
            self, width=80, values=[str(n) for n in self.SIZES],
            command=lambda value: on_size(int(value)), **NEUTRAL_MENU)
        size.set(str(page_size))
        size.pack(side="left", padx=(0, 12))

        def button(text, target, tooltip):
            made = ctk.CTkButton(self, text=text, width=30, command=lambda: on_turn(target()), **quiet)
            made.pack(side="left", padx=2)
            Tooltip(made, tooltip)
            return made

        self._back = [button("«", lambda: 0, "First page"),
                      button("‹", lambda: self._page - 1, "Previous page")]
        self.label = ctk.CTkLabel(self, text="", width=110)
        self.label.pack(side="left", padx=4)
        self._forward = [button("›", lambda: self._page + 1, "Next page"),
                         button("»", lambda: self._pages - 1, "Last page")]
        self.update_pages(0, 1)

    def update_pages(self, page: int, pages: int) -> None:
        self._page, self._pages = page, pages
        self.label.configure(text=f"Page {page + 1:,} of {pages:,}")
        for buttons, usable in ((self._back, page > 0), (self._forward, page < pages - 1)):
            for b in buttons:
                b.configure(state="normal" if usable else "disabled")


class TextPane(ctk.CTkTextbox):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, wrap="word", state="disabled", **kwargs)

    def show(self, text: str) -> None:
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.insert("1.0", text)
        self.configure(state="disabled")
