"""The rule editor, for new rules and existing ones."""
import tkinter.messagebox as mb
from typing import TYPE_CHECKING

import customtkinter as ctk

from common import theme
from gmail_cleaner.cmd.rule_form import (RuleForm, from_form, sender_form, suggested_name,
                                         to_form)
from gmail_cleaner.cmd.rules import RuleError
from gmail_cleaner.cmd.store import unique_name

from .filter_builder import FilterBuilder, error_label, show_error
from .tag_entry import TagEntry

if TYPE_CHECKING:
    from .app import App

_KIND_TITLES = {"trash": "Trash", "organize": "Organize"}


class RuleDialog(ctk.CTkToplevel):
    def __init__(self, app: "App", form: RuleForm, replacing: str | None = None) -> None:
        """replacing: the name of the existing rule being edited."""
        super().__init__(app)
        self.app, self.replacing = app, replacing
        self.title("Edit rule" if replacing else "New rule")
        self.resizable(False, False)
        self.transient(app)
        self._hidden_unless = form.hidden_unless
        self._ready = False

        plan = app.snapshot.plan if app.snapshot else None
        self._taken = {r.rule.name for r in plan.results} if plan else set()
        self._taken.discard(replacing)
        # A name that is just the made-up one keeps following the rule
        typed_name = "" if form.name == unique_name(suggested_name(form), self._taken) else form.name

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=20, pady=(14, 8))
        ctk.CTkLabel(top, text="Name", font=ctk.CTkFont(weight="bold")).pack(side="left", padx=(0, 10))
        self.name = ctk.CTkEntry(top, placeholder_text=suggested_name(form))
        if typed_name:
            self.name.insert(0, typed_name)
        self.name.pack(side="left", fill="x", expand=True)
        self.name.bind("<KeyRelease>", lambda _e: show_error(self.name_error, ""))
        self.name_error = error_label(self, wraplength=900)

        halves = ctk.CTkFrame(self, fg_color="transparent")
        halves.pack(fill="both", padx=12)
        self.halves = halves
        halves.grid_columnconfigure((0, 1), weight=1, uniform="half")
        filters = self._section(halves, "Filter *")
        addresses = [r["from_addr"] for r in app.snapshot.senders if r["from_addr"]] if app.snapshot else []
        self.builder = FilterBuilder(filters, form.conditions, {
            "from": addresses,
            "from_domain": list(dict.fromkeys(a.rpartition("@")[2] for a in addresses)),
            "label": app.snapshot.gmail_labels if app.snapshot else [],
        }, on_change=self._changed)
        self.builder.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        if self._hidden_unless:
            count = len(self._hidden_unless)
            ctk.CTkLabel(
                filters, anchor="w", text_color=("#9a6700", "#ffd60a"),
                text=f"Also has {count} exception{'s' if count > 1 else ''} from its file "
                     "that can't be shown here. Kept as is.").pack(fill="x", padx=12, pady=(0, 6))

        action = self._section(halves, "Action")
        self._keeps = form.kind == "keep"   # only a rules file can say this
        self.kind = ctk.CTkSegmentedButton(action, values=list(_KIND_TITLES.values()),
                                           width=320, command=lambda _v: self._changed())
        if self._keeps:
            ctk.CTkLabel(action, anchor="w", justify="left", wraplength=520,
                         text="Keep: no rule may touch matching mail. Set in the rules file.").pack(
                fill="x", padx=12, pady=(0, 10))
        else:
            self.kind.set(_KIND_TITLES[form.kind])
            self.kind.pack(anchor="w", padx=12, pady=(0, 10))

        self.organize = ctk.CTkFrame(action, fg_color="transparent")   # hidden unless organizing

        def box(text: str, value: bool, command):
            variable = ctk.BooleanVar(value=value)
            made = ctk.CTkCheckBox(self.organize, text=text, variable=variable, command=command,
                                   checkbox_width=18, checkbox_height=18)
            made.pack(anchor="w", pady=(8, 0))
            return made, variable

        self.add_labels_box, self.add_labels = box("Add labels", form.add_labels,
                                                   self._add_labels_clicked)
        self.labels = TagEntry(self.organize, values=form.labels, width=540,
                               suggestions=app.snapshot.labels if app.snapshot else [],
                               placeholder="Type a label, then Enter", on_change=self._changed)
        self.labels.pack(anchor="w", pady=(4, 0))
        self.labels_error = error_label(self.organize, wraplength=520)
        _, self.archive = box("Archive", form.archive, self._changed)
        _, self.mark_read = box("Mark as read", form.mark_read, self._changed)
        self.action_error = error_label(self.organize, wraplength=520)

        self.error = error_label(self, wraplength=900)   # problems no field is to blame for
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=14)
        self.bar = bar
        ctk.CTkButton(bar, text="Save rule" if replacing else "Add rule",
                      command=self._save).pack(side="right")
        ctk.CTkButton(bar, text="Cancel", fg_color="transparent", border_width=1,
                      text_color=theme.TEXT, command=self._close).pack(side="right", padx=8)

        self.bind("<Escape>", lambda _e: self._close())
        self.bind("<Button-4>", lambda _e: self.builder.scroll(-3))   # mouse wheel on Linux
        self.bind("<Button-5>", lambda _e: self.builder.scroll(3))
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._ready = True
        self._changed()
        self._opened_with = self._state()
        self.after(100, self._grab)  # the window must be visible first

    def _section(self, parent, title: str) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=0, column=len(parent.grid_slaves()), sticky="nsew", padx=8)
        ctk.CTkLabel(frame, text=title, font=ctk.CTkFont(size=14, weight="bold"),
                     anchor="w").pack(fill="x", padx=12, pady=(8, 6))
        return frame

    # ── behaviour ─────────────────────────────────────────────────────────────

    def _kind(self) -> str:
        if self._keeps:
            return "keep"
        return next(k for k, title in _KIND_TITLES.items() if title == self.kind.get())

    def _add_labels_clicked(self) -> None:
        self._changed()
        if self.add_labels.get():
            self.labels.focus()

    def _form(self, typed: bool = True) -> RuleForm:
        return RuleForm(
            name=self.name.get(), kind=self._kind(), archive=self.archive.get(),
            mark_read=self.mark_read.get(), add_labels=self.add_labels.get(),
            labels=self.labels.get() if typed else list(self.labels.values),
            conditions=self.builder.conditions(typed), hidden_unless=self._hidden_unless)

    def _state(self):
        """What "unsaved changes" compares, including half-typed tags."""
        return self._form(typed=False), self.labels.pending, self.builder.pending_text()

    def _changed(self) -> None:
        if not self._ready:
            return
        self._clear_errors()
        if self._kind() == "organize":
            self.organize.pack(fill="x", padx=12)
        else:
            self.organize.pack_forget()
        adding = self.add_labels.get()
        self.labels.set_enabled(adding)
        self.add_labels_box.configure(text="Add labels *" if adding else "Add labels")
        form = self._form(typed=False)
        self.name.configure(placeholder_text=unique_name(suggested_name(form), self._taken))

    def _grab(self) -> None:
        self.grab_set()
        if self._kind() == "organize" and self.add_labels.get() and not self.labels.values:
            self.labels.focus()
        else:
            self.focus_set()

    def _close(self) -> None:
        if self._state() != self._opened_with and not mb.askyesno(
                "Discard changes", "Close without saving?", parent=self):
            return
        self.destroy()

    def _clear_errors(self) -> None:
        self.builder.clear_errors()
        for label in (self.name_error, self.labels_error, self.action_error, self.error):
            show_error(label, "")

    def _show_error(self, message: str, where: int | str | None = None) -> None:
        if where == "name":
            show_error(self.name_error, message, before=self.halves, padx=80)
        elif where == "labels":
            show_error(self.labels_error, message, after=self.labels)
        elif where == "action":
            show_error(self.action_error, message)
        elif where == "filters":
            self.builder.show_error(message)
        elif isinstance(where, int):
            self.builder.show_error(message, where)
        else:
            show_error(self.error, message, before=self.bar, padx=20)

    def _save(self) -> None:
        self._clear_errors()
        try:
            try:
                labels = self.labels.get() if self.add_labels.get() else []
            except RuleError as exc:
                exc.where = "labels"
                raise
            form = self._form(typed=False)
            form.labels, form.conditions = labels, self.builder.conditions()
            data = from_form(form)
            data["name"] = data["name"] or unique_name(suggested_name(form), self._taken)
            senders = self.app.rule_senders(data["match"])
            if self.replacing:
                plan = self.app.snapshot.plan if self.app.snapshot else None
                if plan:   # the senders it reached before the edit change too
                    senders |= self.app.result_senders(
                        r for r in plan.results if r.rule.name == self.replacing)
                self.app.store.replace_rule(self.replacing, data)
                name = self.replacing
            else:
                name = self.app.store.add_rule(data)
        except RuleError as exc:
            self._show_error(str(exc), exc.where)
            return
        except (ValueError, OSError) as exc:
            self._show_error(str(exc))
            return
        self.destroy()
        self.app.reload(senders=senders, rules=[name])


def new_rule_dialog(app: "App", addresses: list[str], kind: str = "trash", **action) -> RuleDialog:
    return RuleDialog(app, sender_form(addresses, kind, app.settings.add_starred_filter,
                                       **action))


def edit_rule_dialog(app: "App", name: str) -> RuleDialog:
    return RuleDialog(app, to_form(app.store.rule_data(name)), replacing=name)
