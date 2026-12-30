"""Small shared widgets: a sortable table, a read-only text box, a spinner and the plan summary."""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import customtkinter as ctk

from common import theme
from common.tooltip import Tooltip
from gmail_cleaner import formats


# Grey rather than blue for drop-downs
NEUTRAL_MENU = {"fg_color": ("gray80", "gray30"), "button_color": ("gray70", "gray35"),
                "button_hover_color": ("gray60", "gray45"), "text_color": theme.TEXT}


TABLE_BACK = ("#ffffff", "#2b2b2b")   # light, dark
STRIPE_BACK = ("#eef1f5", "#333333")  # every other row of a striped table


class Spinner(tk.Canvas):
    """A turning arc, centred over whatever it is started on."""

    def __init__(self, parent, background: tuple[str, str], size: int = 36) -> None:
        dark = ctk.get_appearance_mode() == "Dark"
        scale = ctk.ScalingTracker.get_widget_scaling(parent)
        side, line = round(size * scale), max(2, round(size * scale / 9))
        super().__init__(parent, width=side, height=side, bg=background[dark],
                         highlightthickness=0, borderwidth=0)
        self._arc = self.create_arc(line, line, side - line, side - line, start=90, extent=100,
                                    style="arc", width=line,
                                    outline="#3b8ed0" if not dark else "#4a9fe0")
        self._angle, self._job = 90, None

    def start(self) -> None:
        self.place(relx=0.5, rely=0.5, anchor="center")
        if self._job is None:
            self._turn()

    def stop(self) -> None:
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self.place_forget()

    def _turn(self) -> None:
        self._angle = (self._angle - 10) % 360
        self.itemconfigure(self._arc, start=self._angle)
        self._job = self.after(25, self._turn)


def style_tables(root) -> None:
    """Make ttk tables follow the light/dark appearance and the UI scale."""
    dark = ctk.get_appearance_mode() == "Dark"
    back = TABLE_BACK[dark]
    fore, head = ("#e6e6e6", "#1f1f1f") if dark else ("#1a1a1a", "#e8e8e8")
    family = tkfont.nametofont("TkDefaultFont").actual("family")
    body = tkfont.Font(root=root, family=family, size=10)
    root._table_font = body  # Tk drops fonts that aren't referenced
    root._table_italic = tkfont.Font(root=root, family=family, size=10, slant="italic")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Treeview", background=back, fieldbackground=back, foreground=fore,
                    borderwidth=0, font=body, rowheight=body.metrics("linespace") + 8)
    style.configure("Treeview.Heading", background=head, foreground=fore, font=body, relief="flat")
    style.map("Treeview", background=[("selected", theme.SELECTED)],
              foreground=[("selected", "#ffffff")])


def style_menu(menu, root) -> None:
    """Match a right-click menu to the tables. Needs style_tables(root) first."""
    dark = ctk.get_appearance_mode() == "Dark"
    menu.configure(background="#2b2b2b" if dark else "#ffffff",
                   foreground="#e6e6e6" if dark else "#1a1a1a",
                   activebackground=theme.SELECTED, activeforeground="#ffffff",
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
    on_bottom is called when the user scrolls to the end. striped shades every
    other row. on_sort(column, descending) is called when a heading is clicked.
    """

    def __init__(self, parent, columns, on_select=None, sortable=True, selectmode="extended",
                 page_size: int | None = None, on_page=None, on_bottom=None,
                 striped=False, on_sort=None):
        super().__init__(parent, fg_color="transparent")
        self.columns = [c[0] for c in columns]
        self.tree = ttk.Treeview(self, columns=self.columns, show="headings", selectmode=selectmode)
        scale = self._get_widget_scaling()
        self._widths = {c[0]: int(c[2] * scale) for c in columns}
        self._text_columns = {c[0] for c in columns if c[3] == "w"}
        for index, (key, heading, width, anchor) in enumerate(columns):
            command = (lambda i=index: self._sort(i)) if sortable else ""
            self.tree.heading(key, text=heading, anchor=anchor, command=command)
            self.tree.column(key, width=self._widths[key], anchor=anchor, stretch=anchor == "w")
        bar = ctk.CTkScrollbar(self, command=self.tree.yview)
        self._bar, self.on_bottom, self._bottom_pending = bar, on_bottom, False
        self.tree.configure(yscrollcommand=self._scrolled)
        bar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        if on_select:
            self.tree.bind("<<TreeviewSelect>>", lambda _e: on_select())
        self.striped = striped
        if striped:
            self.tree.tag_configure("stripe",
                                    background=STRIPE_BACK[ctk.get_appearance_mode() == "Dark"])
        if selectmode == "extended":
            self._bind_range_selection()
        self._spinner = Spinner(self, TABLE_BACK)
        self.page_size, self.on_page = page_size, on_page
        self.page = 0
        self._values: dict[str, tuple] = {}
        self._sort_keys: dict[str, tuple] = {}
        self._order: list[str] = []
        self._sorted: tuple[int, bool] | None = None
        self._column_menu: tk.Menu | None = None
        self.on_sort = on_sort

    @property
    def page_count(self) -> int:
        if not self.page_size:
            return 1
        return max(1, -(-len(self._order) // self.page_size))

    def _bind_range_selection(self) -> None:
        """
        Shift+arrows or Shift+click select from where the selection started;
        Ctrl+arrows add rows to it. Tk itself only does Ctrl+click.
        """
        self._anchor: str | None = None   # None: the focused row
        for key, step in (("Up", -1), ("Down", 1)):
            self.tree.bind(f"<{key}>", lambda _e: setattr(self, "_anchor", None))
            self.tree.bind(f"<Shift-{key}>", lambda _e, s=step: self._key_select(s, extend=True))
            self.tree.bind(f"<Control-{key}>", lambda _e, s=step: self._key_select(s, extend=False))
        for key in ("<Control-a>", "<Control-A>"):
            self.tree.bind(key, lambda _e: self._select_all())
        self.tree.bind("<Button-1>", self._clicked)
        self.tree.bind("<Control-Button-1>", self._clicked)
        self.tree.bind("<Shift-Button-1>", self._shift_clicked)

    def _select_all(self) -> str:
        """Every row on screen: just this page, if the table is paged."""
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def _clicked(self, event) -> None:
        self._anchor = self.tree.identify_row(event.y) or None

    def _shift_clicked(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return None   # a heading: leave it to Tk
        self.tree.focus_set()
        self._select_to(row)
        return "break"

    def _key_select(self, step: int, extend: bool) -> str:
        rows = self.tree.get_children()
        focused = self.tree.focus()
        if focused in rows:
            index = rows.index(focused) + step
            if 0 <= index < len(rows):
                if extend:
                    self._select_to(rows[index])
                else:
                    # the row being left too, if the focus got there without selecting it
                    self.tree.selection_add(focused, rows[index])
                    self.tree.focus(rows[index])
                    self._anchor = None
                self.tree.see(rows[index])
        return "break"

    def _select_to(self, row: str) -> None:
        rows = self.tree.get_children()
        if self._anchor not in rows:
            focused = self.tree.focus()
            self._anchor = focused if focused in rows else row
        start, end = sorted((rows.index(self._anchor), rows.index(row)))
        self.tree.selection_set(rows[start:end + 1])
        self.tree.focus(row)

    def set_loading(self, loading: bool) -> None:
        self._spinner.start() if loading else self._spinner.stop()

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
        self._stripe()

    def set_cell(self, iid: str, column: str, value: str) -> None:
        """Change one cell where it is, without moving anything."""
        values = list(self._values[iid])
        values[self.columns.index(column)] = value
        self._values[iid] = tuple(values)
        if self.tree.exists(iid):
            self.tree.set(iid, column, value)

    def hide_columns(self, hidden) -> None:
        """Hide these columns. Ignored if that would leave none."""
        shown = [c for c in self.columns if c not in hidden] or self.columns
        self.tree.configure(displaycolumns=shown)
        # Tk leaves the widths as they were, so share the room out again here: to the
        # text columns, or to all of them if those are hidden
        stretchy = [c for c in shown if c in self._text_columns] or shown
        spare = self.tree.winfo_width() - 2 - sum(self._widths[c] for c in shown)
        share = max(0, spare) // len(stretchy) if self.tree.winfo_ismapped() else 0
        for c in self.columns:
            self.tree.column(c, stretch=c in stretchy,
                             width=self._widths[c] + (share if c in stretchy else 0))

    def popup_column_menu(self, x: int, y: int, on_change) -> None:
        """A tick box per column; on_change(hidden) is called when one is toggled."""
        shown = self.tree.cget("displaycolumns")
        shown = set(self.columns if str(shown[0]) == "#all" else map(str, shown))
        ticks = {c: tk.BooleanVar(self, c in shown) for c in self.columns}

        def toggled() -> None:
            hidden = [c for c, tick in ticks.items() if not tick.get()]
            self.hide_columns(hidden)
            on_change(hidden)

        if self._column_menu:
            self._column_menu.destroy()
        menu = self._column_menu = tk.Menu(self, tearoff=False)
        for column, tick in ticks.items():
            last = shown == {column}      # one column has to stay
            menu.add_checkbutton(label=self.tree.heading(column, "text"), variable=tick,
                                 command=toggled, state="disabled" if last else "normal")
        menu.ticks = ticks      # Tk doesn't keep the variables alive itself
        style_menu(menu, self.winfo_toplevel())
        menu.configure(selectcolor=menu.cget("foreground"))   # else the tick can't be seen
        popup_menu(menu, x, y)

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
        selected, focused = set(self.tree.selection()), self.tree.focus()
        self.tree.delete(*self.tree.get_children())
        for iid in shown:
            self.tree.insert("", tk.END, iid=iid, values=self._values[iid])
        self._stripe()
        keep = [i for i in shown if i in selected]
        if keep:
            self.tree.selection_set(keep)
        if focused in shown:   # the arrow keys move from this row
            self.tree.focus(focused)
        if self.on_page:
            self.on_page()

    def _stripe(self) -> None:
        if not self.striped:
            return
        for position, iid in enumerate(self.tree.get_children()):
            tags = [t for t in self.tree.item(iid, "tags") or () if t != "stripe"]
            self.tree.item(iid, tags=tags + ["stripe"] if position % 2 else tags)

    def _sort(self, column: int) -> None:
        was = self._sorted
        # numbers start biggest-first, text A–Z
        first = next(iter(self._sort_keys.values()), None)
        descending = not was[1] if was and was[0] == column else bool(
            first) and not isinstance(first[column], str)
        self._sorted = (column, descending)
        self._apply_sort()
        self.show_page(0)
        if self.on_sort:
            self.on_sort(self.columns[column], descending)

    def restore_sort(self, saved) -> None:
        """Sort rows from now on by a saved (column, descending). Ignored if it doesn't fit."""
        if isinstance(saved, (list, tuple)) and len(saved) == 2 and saved[0] in self.columns:
            self._sorted = (self.columns.index(saved[0]), bool(saved[1]))

    def _apply_sort(self) -> None:
        if self._sorted:
            column, descending = self._sorted
            self._order.sort(key=lambda i: self._sort_keys[i][column], reverse=descending)


    def iids(self) -> list[str]:
        return list(self._order)


def mark_rules(table: Table, names) -> None:
    """In a rule list, show "…" for these rules' changes, adding any not there yet."""
    present = set(table.iids())
    new = []
    for name in sorted(names):
        iid = "r:" + name
        if iid in present:
            table.set_cell(iid, "changes", "…")
        else:
            new.append((iid, (name, "…"), ()))
    table.append_rows(new)


class Pager(ctk.CTkFrame):
    """Rows-per-page choice and page-turning buttons for a paged Table."""

    SIZES = (50, 100, 250, 500, 1000)

    def __init__(self, parent, page_size: int, on_size, on_turn):
        super().__init__(parent, fg_color="transparent")
        self._page, self._pages = 0, 1
        ctk.CTkLabel(self, text="Rows per page").pack(side="left", padx=(0, 6))
        size = ctk.CTkOptionMenu(
            self, width=80, values=[str(n) for n in self.SIZES],
            command=lambda value: on_size(int(value)), **NEUTRAL_MENU)
        size.set(str(page_size))
        size.pack(side="left", padx=(0, 12))

        def button(text, target, tooltip):
            made = ctk.CTkButton(self, text=text, width=30, command=lambda: on_turn(target()), **theme.QUIET)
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


class PlanSummary(ctk.CTkFrame):
    """A titled box of the plan's totals, one column per action."""

    ACTIONS = (("trash", "Trash"), ("archive", "Archive"), ("label", "Label"),
               ("mark_read", "Mark read"))
    _LINE = ("gray75", "gray30")

    def __init__(self, parent) -> None:
        super().__init__(parent, border_width=1, border_color=self._LINE, corner_radius=8)
        ctk.CTkLabel(self, text="Plan Summary", height=18, anchor="w",
                     font=ctk.CTkFont(size=12, weight="bold")).pack(fill="x", padx=12, pady=(5, 3))
        # too thin for CustomTkinter to draw, so the lines also get their colour as bg_color
        ctk.CTkFrame(self, height=1, fg_color=self._LINE, bg_color=self._LINE,
                     corner_radius=0).pack(fill="x", padx=1)

        # the totals and the message take turns in the same cell
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="x", padx=12, pady=(5, 7))
        self._stats = ctk.CTkFrame(body, fg_color="transparent")
        self._stats.grid(row=0, column=0, sticky="nsew")
        self._message = ctk.CTkLabel(body, text="", height=40, anchor="w", text_color=theme.MUTED)

        self._counts, self._captions = {}, {}
        for index, (key, name) in enumerate(self.ACTIONS):
            if index:
                ctk.CTkFrame(self._stats, width=1, height=1, fg_color=self._LINE,
                             bg_color=self._LINE, corner_radius=0).grid(row=0, column=2 * index - 1, rowspan=2,
                                                   sticky="ns", padx=14, pady=3)
            column = 2 * index
            self._stats.grid_columnconfigure(column, minsize=round(80 * self._get_widget_scaling()))
            self._counts[key] = ctk.CTkLabel(self._stats, text="–", height=24, anchor="w",
                                             font=ctk.CTkFont(size=18, weight="bold"))
            self._counts[key].grid(row=0, column=column, sticky="w")
            self._captions[key] = ctk.CTkLabel(self._stats, text=name, height=16, anchor="w",
                                               font=ctk.CTkFont(size=12), text_color=theme.MUTED)
            self._captions[key].grid(row=1, column=column, sticky="w")

        # covers the totals while loading, so the box is already its full size
        self._cover = ctk.CTkFrame(body, fg_color=self.cget("fg_color"), corner_radius=0)
        self._spinner = Spinner(self._cover, self.cget("fg_color"), size=28)

    def show_loading(self) -> None:
        self._message.grid_remove()
        self._stats.grid()
        self._cover.place(x=0, y=0, relwidth=1, relheight=1)
        self._cover.lift()
        self._spinner.start()

    def _loaded(self) -> None:
        self._spinner.stop()
        self._cover.place_forget()

    def show_totals(self, totals: dict[str, int]) -> None:
        self._loaded()
        self._message.grid_remove()
        self._stats.grid()
        for key, name in self.ACTIONS:
            self._counts[key].configure(text=f"{totals[key]:,}")
            if key == "trash" and totals[key]:
                name = f"{name} · {formats.size(totals['trash_bytes'])}"
            self._captions[key].configure(text=name)

    def show_message(self, text: str) -> None:
        """Shown instead of the totals when there are none."""
        self._loaded()
        self._stats.grid_remove()
        self._message.configure(text=text)
        self._message.grid(row=0, column=0, sticky="w")
