"""Editing, archiving and deleting rules, from either list of them."""
import tkinter as tk
import tkinter.messagebox as mb
from typing import TYPE_CHECKING, Callable

from .rule_dialog import edit_rule_dialog
from .widgets import popup_menu, style_menu

if TYPE_CHECKING:
    from .app import App


class RuleMenu:
    """
    The right-click menu of a rule list, and what it does. selected() gives the
    plan's results for the selected rules; removed() is called after rules go.
    """

    def __init__(self, parent, app: "App", selected: Callable[[], list],
                 removed: Callable[[], None] = lambda: None) -> None:
        self.parent, self.app, self.selected, self.removed = parent, app, selected, removed
        self.menu = tk.Menu(parent, tearoff=False)
        self.menu.add_command(label="Edit…", command=self.edit)
        self.menu.add_command(label="Duplicate", command=self.duplicate)
        self.menu.add_command(label="Archive", command=self.archive)
        self.menu.add_command(label="Delete", command=self.delete)

    def popup(self, event) -> None:
        """Show the menu for what is selected now."""
        results = self.selected()
        if not results:
            return
        for label in ("Edit…", "Duplicate"):
            self.menu.entryconfigure(label, state="normal" if len(results) == 1 else "disabled")
        # only rules with nothing left to do; the rest are archived after applying them
        self.menu.entryconfigure("Archive",
                                 state="disabled" if any(r.changes for r in results) else "normal")
        style_menu(self.menu, self.parent.winfo_toplevel())
        popup_menu(self.menu, event.x_root, event.y_root)

    def edit(self) -> None:
        results = self.selected()
        if len(results) != 1:
            return
        try:
            edit_rule_dialog(self.app, results[0].rule.name)
        except (ValueError, OSError) as exc:
            mb.showerror("Couldn't open rule", str(exc), parent=self.parent)

    def duplicate(self) -> None:
        results = self.selected()
        if len(results) != 1:
            return
        try:
            name = self.app.store.duplicate_rule(results[0].rule.name)
        except (ValueError, OSError) as exc:
            mb.showerror("Couldn't duplicate", str(exc), parent=self.parent)
            return
        self.app.reload(senders=self.app.result_senders(results), rules=[name])

    def archive(self) -> None:
        results = self.selected()
        names = [r.rule.name for r in results]
        senders = self.app.result_senders(results)
        try:
            self.app.store.archive_rules(names)
        except (ValueError, OSError) as exc:
            mb.showerror("Couldn't archive", str(exc), parent=self.parent)
            return
        self.removed()
        self.app.reload(senders=senders, rules=names)

    def delete(self) -> None:
        results = self.selected()
        names = [r.rule.name for r in results]
        if not names:
            return
        if len(names) == 1:
            question = f"Delete the rule '{names[0]}'?"
        else:
            listed = "\n".join(names[:10]) + (f"\n…and {len(names) - 10} more" if len(names) > 10 else "")
            question = f"Delete these {len(names)} rules?\n\n{listed}"
        if not mb.askyesno("Delete rule" if len(names) == 1 else "Delete rules", question,
                           parent=self.parent):
            return
        senders = self.app.result_senders(results)
        try:
            for name in names:
                self.app.store.delete_rule(name)
        except (ValueError, OSError) as exc:
            mb.showerror("Couldn't delete", str(exc), parent=self.parent)
        self.removed()
        self.app.reload(senders=senders, rules=names)
