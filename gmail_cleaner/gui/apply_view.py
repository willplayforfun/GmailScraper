"""The Apply tab: choose which rules to apply, and run it."""
from typing import TYPE_CHECKING

import customtkinter as ctk

from gmail_cleaner import formats
from gmail_cleaner.cmd import apply

from .run_panel import RunPanel, start_apply
from .widgets import Table

if TYPE_CHECKING:
    from .app import App

_ALL = "all"


class ApplyView(ctk.CTkFrame):
    def __init__(self, parent, app: "App") -> None:
        super().__init__(parent, fg_color="transparent")
        self.app = app
        self.grid_columnconfigure(0, weight=2, uniform="apply")
        self.grid_columnconfigure(1, weight=5, uniform="apply")
        self.grid_rowconfigure(0, weight=1)

        self.rules = Table(self, [("rule", "Rule", 170, "w"), ("changes", "Changes", 75, "e")],
                           on_select=self.refresh_scope, sortable=False, selectmode="extended")
        self.rules.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.panel = RunPanel(self, app, on_apply=self._apply)
        self.panel.grid(row=0, column=1, sticky="new", padx=8)

    @property
    def plan(self):
        return self.app.snapshot.plan if self.app.snapshot else None

    def set_loading(self, loading: bool) -> None:
        self.rules.set_loading(loading)

    def refresh(self) -> None:
        plan = self.plan
        if plan is None:
            self.rules.set_rows([])
        else:
            rows = [(_ALL, ("All changes", f"{len(plan.changes):,}"), ())]
            rows += [("r:" + r.rule.name, (r.rule.name, f"{len(r.changes):,}"), ())
                     for r in plan.results]
            self.rules.set_rows(rows)
            if not self.rules.selected():
                self.rules.tree.selection_set(_ALL)
        self.refresh_scope()

    def scope(self) -> apply.Scope | None:
        """What the selected rows ask for; None if nothing is selected."""
        selected = self.rules.selected()
        if not selected:
            return None
        rules = () if _ALL in selected else tuple(i.removeprefix("r:") for i in selected)
        return apply.Scope(rules=rules)

    def set_locked(self, locked: bool) -> None:
        """While something runs, the rule list can't be selected from or focused."""
        tree = self.rules.tree
        tree.configure(selectmode="none" if locked else "extended")
        for event in ("<Button-1>", "<Key>"):
            if locked:
                tree.bind(event, lambda _e: "break")
            else:
                tree.unbind(event)

    def refresh_scope(self) -> None:
        """Show what the selection would do. Left as it is while something runs."""
        if self.app.job is not None:
            return
        scope, plan = self.scope(), self.plan
        if plan is None or scope is None:
            self.panel.show_summary([], "" if plan is None else "Select what to apply.", False)
            return
        try:
            changes = scope.select(plan)
        except apply.ApplyError:   # the selected rows are about to be replaced
            changes = {}
        kinds = [{a.split(":", 1)[0] for a in c.actions} for c in changes.values()]
        count = {k: sum(k in found for found in kinds)
                 for k in ("trash", "archive", "label", "mark_read")}
        size = sum(plan.states[m].size for m, c in changes.items() if "trash" in c.actions)
        rows = [("Messages to change", f"{len(changes):,}", ""),
                ("Move to Trash", f"{count['trash']:,}",
                 f"({formats.size(size)})" if size else ""),
                ("Archive", f"{count['archive']:,}", ""),
                ("Add label", f"{count['label']:,}", ""),
                ("Mark read", f"{count['mark_read']:,}", "")]
        self.panel.show_summary(rows, "", bool(changes))

    def _apply(self) -> None:
        if scope := self.scope():
            start_apply(self.app, scope)
