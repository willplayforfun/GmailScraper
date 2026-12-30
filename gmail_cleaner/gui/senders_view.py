"""Browse senders, and turn a selection into a rule."""
import tkinter as tk
import tkinter.messagebox as mb
from typing import TYPE_CHECKING

import customtkinter as ctk

from common import theme
from gmail_cleaner import formats
from gmail_cleaner.cmd import mail
from gmail_cleaner.cmd.rule_form import from_form, sender_form, suggested_name
from gmail_cleaner.cmd.settings import CleanerSettings

from .icons import disabled_colours, icon
from .rule_dialog import new_rule_dialog
from .widgets import Pager, Table, TextPane, popup_menu, style_menu

if TYPE_CHECKING:
    from .app import App

_PAGE_SIZE = 100
_SAMPLES = 40
_UPDATING = "Updating…"


class SendersView(ctk.CTkFrame):
    def __init__(self, parent, app: "App") -> None:
        super().__init__(parent, fg_color="transparent")
        self.app = app

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", pady=(0, 6))
        self.search = ctk.CTkEntry(top, placeholder_text="Search senders", width=280)
        self.search.pack(side="left")
        self.search.bind("<KeyRelease>", lambda _e: self._searched())
        self.count = ctk.CTkLabel(top, text="")
        self.count.pack(side="left", padx=10)
        self.pager = Pager(top, _PAGE_SIZE, on_size=lambda n: self.table.set_page_size(n),
                           on_turn=lambda page: self.table.show_page(page))
        self.pager.pack(side="right")
        self._searching = ""

        self.table = Table(self, [
            ("sender", "Sender", 250, "w"), ("name", "Name", 160, "w"),
            ("messages", "Messages", 85, "e"), ("size", "Size", 80, "e"),
            ("unread", "Unread", 70, "e"), ("inbox", "In inbox", 75, "e"),
            ("newest", "Newest", 95, "e"), ("rules", "Rules", 60, "e"),
            ("planned", "Planned", 75, "e"),
        ], on_select=self._selection_changed, page_size=_PAGE_SIZE,
           on_page=self._page_changed)
        self.table.pack(fill="both", expand=True)
        self.table.hide_columns(app.settings.hidden_sender_columns)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=6)
        ctk.CTkLabel(bar, text="New rule for selected:").pack(side="left", padx=(0, 8))
        self.buttons = []
        self._icons = []   # per button: (enabled, disabled) image, or None
        grey = disabled_colours(self)
        for text, image, command in (
                ("Trash", "trash", self.trash_selected),
                ("Archive", "archive", self.archive_selected),
                ("Label ▾", "label", self._drop_labels)):
            images = (icon(image), icon(image, grey))
            self._icons.append(images)
            button = ctk.CTkButton(bar, text=text, image=images[1],
                                   compound="left", width=100, state="disabled", command=command)
            button.pack(side="left", padx=3)
            self.buttons.append(button)
        self.label_button = self.buttons[2]
        # usable with no selection: the rule's filters can be anything
        ctk.CTkButton(bar, text="Advanced…", width=100,
                      command=self._advanced_rule).pack(side="left", padx=3)

        self.label_menu = tk.Menu(self, tearoff=False)     # under the Label button
        self.menu = tk.Menu(self, tearoff=False)           # right-click
        self.label_submenu = tk.Menu(self.menu, tearoff=False)
        self.menu.add_command(label="Trash", command=self.trash_selected)
        self.menu.add_command(label="Archive", command=self.archive_selected)
        self.menu.add_cascade(label="Label", menu=self.label_submenu)
        self.menu.add_command(label="Advanced…", command=self._advanced_rule)
        self.menu.add_separator()
        self.menu.add_command(label="View corresponding rules", command=self._view_rules)
        self.menu.add_command(label="Copy senders", command=self._copy_senders)
        self.table.tree.bind(theme.RIGHT_CLICK, self._show_menu)

        self.samples = TextPane(self, height=130)
        self.samples.pack(fill="x")
        self._shown: dict[str, str] = {}   # table row id → sender address

    def set_loading(self, loading: bool) -> None:
        self.table.set_loading(loading)

    def mark_updating(self) -> None:
        """Say which senders' plans are about to change."""
        for iid, address in self._shown.items():
            if address.casefold() in self.app.updating_senders:
                self.table.set_cell(iid, "rules", "…")
                self.table.set_cell(iid, "planned", _UPDATING)

    def refresh(self) -> None:
        snapshot = self.app.snapshot
        if snapshot is None:
            self.table.set_rows([])
            return
        wanted = self.search.get().strip().casefold()
        found = [r for r in snapshot.senders
                 if wanted in r["from_addr"].casefold() or wanted in (r["from_name"] or "").casefold()]
        rows, self._shown = [], {}
        for r in found:
            address = r["from_addr"]
            iid = "s:" + address
            self._shown[iid] = address
            planned = snapshot.planned_by_sender.get(address, 0)
            unread = r["unread"] / r["messages"]
            name = formats.one_line(r["from_name"])
            rules = snapshot.rules_by_sender.get(address.casefold(), 0)
            if address.casefold() in self.app.updating_senders:
                shown_rules, shown_planned = "…", _UPDATING
            elif snapshot.partial:
                shown_rules = shown_planned = "…"
            else:
                shown_rules = f"{rules:,}" if rules else ""
                shown_planned = f"{planned:,}" if planned else ""
            rows.append((iid, (
                address or "(no address)", name, f"{r['messages']:,}", formats.size(r["size"]),
                f"{unread:.0%}", f"{r['inbox']:,}", formats.date(r["newest"]),
                shown_rules, shown_planned,
            ), (address, name.casefold(), r["messages"], r["size"], unread, r["inbox"],
                r["newest"] or 0, rules, planned)))
        self.table.set_rows(rows)
        self.count.configure(text=f"{len(found):,} senders")
        self._selection_changed()

    def _searched(self) -> None:
        wanted = self.search.get().strip().casefold()
        if wanted != self._searching:   # not for arrow keys, Shift and the like
            self._searching = wanted
            self.table.page = 0
            self.refresh()

    def _page_changed(self) -> None:
        self.pager.update_pages(self.table.page, self.table.page_count)

    def _addresses(self) -> list[str]:
        return [self._shown[i] for i in self.table.selected() if i in self._shown]

    def _selection_changed(self) -> None:
        addresses = self._addresses()
        usable = any(addresses)
        for button, images in zip(self.buttons, self._icons):
            button.configure(state="normal" if usable else "disabled")
            # CustomTkinter greys the text but not the image
            button.configure(image=images[0 if usable else 1])
        if len(addresses) != 1:
            self.samples.show(f"{len(addresses)} senders selected" if addresses
                              else "Select a sender to see recent subjects.")
            return
        conn = self.app.open_mail()
        try:
            hidden = self.app.snapshot.hidden if self.app.snapshot else set()
            ids = mail.sender_ids(conn, addresses[0], _SAMPLES, skip=hidden)
            rows = mail.message_rows(conn, ids)
        finally:
            conn.close()
        self.samples.show("\n".join(
            f"{formats.date(rows[i]['internal_date'])}  {formats.one_line(rows[i]['subject'])}"
            for i in ids))

    def _fill_labels(self, menu: tk.Menu) -> None:
        """Existing labels and ones rules would create, then "New label…"."""
        menu.delete(0, "end")
        labels = self.app.snapshot.labels if self.app.snapshot else []
        for name in labels:
            menu.add_command(label=name, command=lambda n=name: self._label_rule(n))
        if labels:
            menu.add_separator()
        menu.add_command(label="New label…", command=self._new_label)
        style_menu(menu, self.winfo_toplevel())

    def _drop_labels(self) -> None:
        self._fill_labels(self.label_menu)
        button = self.label_button
        popup_menu(self.label_menu, button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _save_columns(self, hidden: list[str]) -> None:
        self.app.settings.hidden_sender_columns = hidden
        # from the file, so a --data-dir given for this run isn't saved along with it
        saved = CleanerSettings.load()
        saved.hidden_sender_columns = hidden
        try:
            saved.save()
        except OSError as exc:
            mb.showerror("Couldn't save", str(exc), parent=self)

    def _show_menu(self, event) -> None:
        if self.table.tree.identify_region(event.x, event.y) == "heading":
            self.table.popup_column_menu(event.x_root, event.y_root, self._save_columns)
            return
        row = self.table.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.table.selected():   # keep a multi-selection that was clicked on
            self.table.tree.selection_set(row)
        if not self._chosen():
            return
        self._fill_labels(self.label_submenu)
        style_menu(self.menu, self.winfo_toplevel())
        popup_menu(self.menu, event.x_root, event.y_root)

    def _view_rules(self) -> None:
        if addresses := self._chosen():
            self.app.show_rules(addresses)

    def _copy_senders(self) -> None:
        """The selected addresses, one per line."""
        if addresses := self._chosen():
            self.clipboard_clear()
            self.clipboard_append("\n".join(addresses))

    def _chosen(self) -> list[str]:
        return [a for a in self._addresses() if a]

    def trash_selected(self) -> None:
        self._quick_rule("trash")

    def archive_selected(self) -> None:
        self._quick_rule("organize", archive=True)

    def _quick_rule(self, kind: str, **action) -> None:
        """A rule with no filters beyond the sender."""
        addresses = self._chosen()
        if not addresses:
            return
        form = sender_form(addresses, kind, self.app.settings.add_starred_filter, **action)
        try:
            name = self.app.store.add_rule({**from_form(form), "name": suggested_name(form)})
        except (ValueError, OSError) as exc:
            mb.showerror("Couldn't add rule", str(exc), parent=self)
            return
        self.app.reload(senders=addresses, rules=[name])

    def _label_rule(self, name: str) -> None:
        self._quick_rule("organize", add_labels=True, labels=[name])

    def _new_label(self) -> None:
        if self._chosen():
            new_rule_dialog(self.app, self._chosen(), "organize", add_labels=True)

    def _advanced_rule(self) -> None:
        new_rule_dialog(self.app, self._chosen())
