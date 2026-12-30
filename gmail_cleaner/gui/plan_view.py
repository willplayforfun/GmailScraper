"""Review the planned changes, rule by rule, and hold messages back."""
import tkinter as tk
import tkinter.messagebox as mb
from typing import TYPE_CHECKING

import customtkinter as ctk

from common import theme
from gmail_cleaner import formats
from gmail_cleaner.cmd import mail
from gmail_cleaner.cmd.rules import uses_sender

from .rule_menu import RuleMenu
from .tag_entry import TagEntry
from .widgets import Table, TextPane, mark_rules, popup_menu, style_menu

if TYPE_CHECKING:
    from .app import App

_PAGE = 500
_ALL, _EXCLUDED = "all", "excluded"


class PlanView(ctk.CTkFrame):
    def __init__(self, parent, app: "App") -> None:
        super().__init__(parent, fg_color="transparent")
        self.app = app
        self.grid_columnconfigure(0, weight=2, uniform="plan")
        self.grid_columnconfigure(1, weight=5, uniform="plan")
        self.grid_rowconfigure(1, weight=1)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.filter = TagEntry(top, width=240, placeholder="Filter by sender or domain",
                               on_change=self._filter_changed, paste_list=True)
        ctk.CTkButton(top, text="Clear", width=70, command=lambda: self.filter.set_values([]),
                      **theme.QUIET).pack(side="right", anchor="n", padx=(6, 0))
        self.filter.pack(side="left", fill="x", expand=True)
        self.filter.follow_width()

        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self.rules = Table(left, [("rule", "Rule", 170, "w"), ("changes", "Changes", 75, "e")],
                           on_select=self._rule_selected, sortable=False, selectmode="extended",
                           striped=True)
        self.rules.pack(fill="both", expand=True)
        # for the top row, which sums up the rules rather than being one
        self.rules.tree.tag_configure("summary", font=app._table_italic)
        self.rule_info = TextPane(left, height=190)
        self.rule_info.pack(fill="x", pady=6)
        self.rule_menu = RuleMenu(self, app, self._selected_results, self._show_all)
        buttons = ctk.CTkFrame(left, fg_color="transparent")
        buttons.pack(fill="x")
        self.edit_button = ctk.CTkButton(buttons, text="Edit rule…", width=100, state="disabled",
                                         command=self.rule_menu.edit)
        self.edit_button.pack(side="left", padx=(0, 6))
        self.delete_button = ctk.CTkButton(buttons, text="Delete rule", width=100, state="disabled",
                                           command=self.delete_selected_rules)
        self.delete_button.pack(side="left")
        self.rules.tree.bind("<Double-1>", self._double_clicked)
        for key in ("<Control-a>", "<Control-A>"):
            self.rules.tree.bind(key, lambda _e: self._select_all_rules())
        self.rules.tree.bind("<Return>", lambda _e: self.rule_menu.edit())
        self.rules.tree.bind(theme.RIGHT_CLICK, self._show_menu)

        right = ctk.CTkFrame(self, fg_color="transparent")
        right.grid(row=1, column=1, sticky="nsew")
        self.messages = Table(right, [
            ("date", "Date", 90, "w"), ("from", "From", 180, "w"),
            ("subject", "Subject", 260, "w"), ("action", "Action", 110, "w"),
        ], on_select=self._message_selected, on_bottom=self._load_more,
           striped=True,
           on_sort=lambda column, desc: app.save_sort("messages", column, desc))
        self.messages.restore_sort(app.settings.table_sorts.get("messages"))
        self.messages.pack(fill="both", expand=True)
        bar = ctk.CTkFrame(right, fg_color="transparent")
        bar.pack(fill="x", pady=6)
        self.shown = ctk.CTkLabel(bar, text="")
        self.shown.pack(side="left")
        self.preview = TextPane(right, height=150)
        self.preview.pack(fill="x")
        self.messages.tree.bind(theme.RIGHT_CLICK, self._show_message_menu)
        self.message_menu = tk.Menu(self, tearoff=False)

        self._current: tuple[str, ...] = (_ALL,)   # selected rows of the rules list
        self._limit = _PAGE

    @property
    def plan(self):
        return self.app.snapshot.plan if self.app.snapshot else None

    def set_loading(self, loading: bool) -> None:
        self.rules.set_loading(loading)
        self.messages.set_loading(loading)

    def mark_updating(self) -> None:
        names = self.app.updating_rules
        if self.filter.values:   # don't add rows the filter may be hiding
            present = set(self.rules.iids())
            names = {n for n in names if "r:" + n in present}
        mark_rules(self.rules, names)

    def set_filter(self, terms) -> None:
        """List only the rules for these senders or domains."""
        self.filter.set_values(terms)

    def _filter_changed(self) -> None:
        self._current, self._limit = (_ALL,) if not self.filter.values else self._current, _PAGE
        self.refresh()

    def _suggestions(self) -> list[str]:
        """Every sender address, then every domain they are at."""
        senders = self.app.snapshot.senders if self.app.snapshot else []
        addresses = sorted({r["from_addr"].casefold() for r in senders if r["from_addr"]})
        return addresses + sorted({a.rpartition("@")[2] for a in addresses if "@" in a})

    def _listed_results(self) -> list:
        """The plan's results for the rules the filter lets through."""
        terms = self.filter.values
        return [r for r in self.plan.results
                if not terms or any(uses_sender(r.rule, t) for t in terms)]

    def _listed_changes(self):
        """What the top row of the rules list stands for."""
        if not self.filter.values:
            return self.plan.changes
        return set().union(*(r.changes for r in self._listed_results()))

    def refresh(self) -> None:
        self.filter.suggestions = self._suggestions()
        plan = self.plan
        if plan is None:
            self.rules.set_rows([])
        else:
            filtered = bool(self.filter.values)
            title = "All listed rules" if filtered else "All changes"
            rows = [(_ALL, (title, f"{len(self._listed_changes()):,}"), ())]
            rows += [("r:" + r.rule.name, (r.rule.name, f"{len(r.changes):,}"), ())
                     for r in self._listed_results()]
            if not filtered:
                rows.append((_EXCLUDED, ("Excluded by you", f"{len(plan.excluded):,}"), ()))
            self.rules.set_rows(rows)
            self.rules.tree.item(_ALL, tags=("summary",))
            self.mark_updating()
            present = set(self.rules.iids())
            self._current = tuple(i for i in self._current if i in present) or (_ALL,)
            self.rules.tree.selection_set(self._current)
        self._fill()

    def _double_clicked(self, event) -> None:
        if self.rules.tree.identify_row(event.y):
            self._rule_selected()   # the selection event may not have run yet
            self.rule_menu.edit()

    def _show_menu(self, event) -> None:
        row = self.rules.tree.identify_row(event.y)
        if not row.startswith("r:"):
            return
        if row not in self.rules.selected():
            self.rules.tree.selection_set(row)
        self._rule_selected()
        self.rule_menu.popup(event)

    def _selected_results(self) -> list:
        if not self.plan:
            return []
        return [r for r in self.plan.results if "r:" + r.rule.name in self._current]

    def _rule_selected(self) -> None:
        chosen = tuple(self.rules.selected())
        if chosen and chosen != self._current:
            self._current, self._limit = chosen, _PAGE
            self._fill()

    def _ids(self) -> list[str]:
        plan = self.plan
        if plan is None:
            return []
        results = self._selected_results()
        if _ALL in self._current:
            ids = self._listed_changes()
        elif results:
            # trashed is only filled in when the setting to show it is on
            ids = set().union(*(r.changes + r.trashed for r in results))
        elif _EXCLUDED in self._current:
            ids = plan.excluded
        else:
            ids = []   # a rule still being worked out
        order = self.app.snapshot.order
        return sorted((i for i in ids if i in order), key=order.__getitem__)

    def _fill(self) -> None:
        self._describe_rule()
        ids = self._ids()
        page = ids[: self._limit]
        self.messages.set_rows(self._rows(page))
        self._count(len(page), len(ids))
        self._message_selected()

    def _count(self, shown: int, total: int) -> None:
        self.shown.configure(text=f"{shown:,} of {total:,} shown")

    def _rows(self, message_ids: list[str]) -> list:
        if not message_ids:
            return []
        conn = self.app.open_mail()
        try:
            found = mail.message_rows(conn, message_ids)
        finally:
            conn.close()
        rows = []
        for mid in message_ids:
            if mid not in found:
                continue
            r = found[mid]
            change = self.plan.changes.get(mid)
            if change:
                action = ", ".join(change.actions)
            else:
                action = "in Trash" if self.plan.states[mid].trashed else "excluded"
            values = (formats.date(r["internal_date"]), r["from_addr"] or "",
                      formats.one_line(r["subject"]), action)
            rows.append((mid, values, (r["internal_date"] or 0, values[1],
                                       values[2].casefold(), action)))
        return rows

    def _load_more(self) -> None:
        ids = self._ids()
        if len(ids) <= self._limit:
            return
        more = ids[self._limit : self._limit + _PAGE]
        self._limit += _PAGE
        self.messages.append_rows(self._rows(more))
        self._count(min(self._limit, len(ids)), len(ids))

    def _describe_rule(self) -> None:
        results = self._selected_results()
        self.delete_button.configure(state="normal" if results else "disabled",
                                     text="Delete rules" if len(results) > 1 else "Delete rule")
        self.edit_button.configure(state="normal" if len(results) == 1 else "disabled")
        if len(results) != 1:
            warnings = self.plan.warnings if self.plan else []
            picked = [f"{len(results)} rules selected"] if results else []
            self.rule_info.show("\n".join(picked + warnings))
            return
        result = results[0]
        rule = result.rule
        lines = [f"Actions: {', '.join(rule.actions)}", f"Match: {_describe(rule.match)}"]
        lines += [f"Unless: {_describe(u)}" for u in rule.unless]
        lines.append("")
        lines.append(f"Matched: {len(result.matched):,}")
        for label, value in (("Already in Trash", len(result.trashed)),
                             ("Protected", result.protected), ("Excluded", result.excluded),
                             ("Kept by a keep rule", result.kept),
                             ("Trashed by another rule", result.overridden),
                             ("Already done", result.unchanged)):
            if value:
                lines.append(f"{label}: {value:,}")
        lines.append(f"File: {rule.source.name}")
        self.rule_info.show("\n".join(lines))

    def _message_selected(self) -> None:
        chosen = self.messages.selected()
        if len(chosen) != 1:
            self.preview.show(f"{len(chosen):,} selected" if chosen
                              else "Select a message to read it.")
            return
        conn = self.app.open_mail()
        try:
            m = mail.message_detail(conn, chosen[0])
        finally:
            conn.close()
        change = self.plan.changes.get(chosen[0])
        head = f"{m['from_name'] or ''} <{m['from_addr']}>\n{m['subject']}\n{m['date_header']}\n"
        if change:
            head += f"Rules: {', '.join(change.rules)}\n"
        self.preview.show(head + "\n" + (m["body_text"] or m["snippet"] or "")[:4000])

    def _select_all_rules(self) -> str:
        """Every rule listed, without the rows that aren't rules."""
        if rows := [i for i in self.rules.iids() if i.startswith("r:")]:
            self.rules.tree.selection_set(rows)
        return "break"

    def select_all(self) -> None:
        self.messages.tree.selection_set(self.messages.tree.get_children())

    def _show_message_menu(self, event) -> None:
        row = self.messages.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.messages.selected():   # keep a multi-selection that was clicked on
            self.messages.tree.selection_set(row)
        self.message_menu.delete(0, "end")
        self.message_menu.add_command(
            label="Include again" if self._current == (_EXCLUDED,) else "Exclude",
            command=self._toggle_excluded)
        style_menu(self.message_menu, self.winfo_toplevel())
        popup_menu(self.message_menu, event.x_root, event.y_root)

    def _toggle_excluded(self) -> None:
        chosen = self.messages.selected()
        if not chosen:
            return
        senders = {self.plan.states[m].from_addr for m in chosen if m in self.plan.states}
        try:
            self.app.store.set_excluded(chosen, self._current != (_EXCLUDED,))
        except (ValueError, OSError) as exc:
            mb.showerror("Couldn't save", str(exc), parent=self)
            return
        self.app.reload(senders=senders)

    def delete_selected_rules(self) -> None:
        self.rule_menu.delete()

    def _show_all(self) -> None:
        self._current = (_ALL,)


def _describe(match: dict) -> str:
    parts = []
    for key, value in match.items():
        if isinstance(value, list):
            shown = ", ".join(value[:4]) + (f" +{len(value) - 4} more" if len(value) > 4 else "")
        else:
            shown = str(value).lower()
        parts.append(f"{key.replace('_', ' ')} {shown}")
    return "; ".join(parts)
