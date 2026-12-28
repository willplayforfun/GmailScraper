"""The rule editor's filters: rows of field, operator and value."""
import customtkinter as ctk

from common import theme
from gmail_cleaner.cmd.rule_form import FIELDS, FLAG_FIELDS, LIST_FIELDS, NEGATIVE, Condition
from gmail_cleaner.cmd.rules import CATEGORIES, RuleError

from .tag_entry import TagEntry
from .widgets import NEUTRAL_MENU

_VALUE_WIDTH = 210
_UNITS = {"age": "days", "size": "KB"}
_YES_NO = {"Yes": True, "No": False}


def error_label(parent, wraplength: int) -> ctk.CTkLabel:
    """A hidden red message; show_error() puts it under what it's about."""
    return ctk.CTkLabel(parent, text="", anchor="w", justify="left", height=18,
                        wraplength=wraplength, text_color=theme.ERROR)


def show_error(label: ctk.CTkLabel, text: str, **pack) -> None:
    if text:
        label.configure(text=text)
        label.pack(anchor="w", **pack)
    else:
        label.pack_forget()


class FilterRow(ctk.CTkFrame):
    def __init__(self, builder, condition: Condition) -> None:
        super().__init__(builder.rows_frame, fg_color="transparent")
        self.builder = builder
        line = ctk.CTkFrame(self, fg_color="transparent")
        line.pack(anchor="w")
        self.error = error_label(self, wraplength=520)   # shown under this filter
        self.joiner = ctk.CTkLabel(line, text="", width=34, anchor="w",
                                   text_color=("gray45", "gray55"))
        self.joiner.pack(side="left", anchor="n")
        self.field_menu = ctk.CTkOptionMenu(
            line, width=130, values=[title for title, _ in FIELDS.values()],
            command=self._field_chosen, **NEUTRAL_MENU)
        self.field_menu.pack(side="left", anchor="n", padx=(0, 6))
        self.operator_menu = ctk.CTkOptionMenu(
            line, width=145, values=[""], command=lambda _v: builder.changed(), **NEUTRAL_MENU)
        self.operator_menu.pack(side="left", anchor="n", padx=(0, 6))
        self.value_frame = ctk.CTkFrame(line, fg_color="transparent", width=_VALUE_WIDTH, height=28)
        self.value_frame.pack(side="left", anchor="n")
        ctk.CTkButton(
            line, text="×", width=28, fg_color="transparent", hover_color=theme.HOVER,
            text_color=theme.TEXT, command=lambda: builder.remove(self),
        ).pack(side="left", anchor="n", padx=(6, 0))
        self.value_widget = None
        self._build(condition.field, condition.operator, condition.value)

    @property
    def field(self) -> str:
        return next(k for k, (title, _) in FIELDS.items() if title == self.field_menu.get())

    def _build(self, field: str, operator: str, value) -> None:
        title, operators = FIELDS[field]
        self.field_menu.set(title)
        self.operator_menu.configure(values=list(operators))
        self.operator_menu.set(operator)
        for child in self.value_frame.winfo_children():
            child.destroy()
        if field in LIST_FIELDS:
            widget = TagEntry(
                self.value_frame, values=value or [], suggestions=self.builder.suggestions[field],
                allow_new=field in ("from", "from_domain"), width=_VALUE_WIDTH,
                on_change=self.builder.changed, paste_list=field == "from")
            widget.pack(anchor="w")
        elif field in FLAG_FIELDS:
            widget = ctk.CTkOptionMenu(self.value_frame, width=90, values=list(_YES_NO),
                                       command=lambda _v: self.builder.changed(), **NEUTRAL_MENU)
            widget.set("No" if value is False else "Yes")
            widget.pack(anchor="w")
        else:
            number = field in _UNITS
            widget = ctk.CTkEntry(self.value_frame, width=90 if number else _VALUE_WIDTH,
                                  justify="right" if number else "left")
            if value:
                widget.insert(0, value)
            if number:   # digits only
                check = self.register(lambda text: text == "" or text.isdecimal())
                widget.configure(validate="key", validatecommand=(check, "%P"))
                widget.pack(side="left")
                ctk.CTkLabel(self.value_frame, text=_UNITS[field]).pack(side="left", padx=6)
            else:
                widget.pack(anchor="w")
            widget.bind("<KeyRelease>", lambda _e: self.builder.changed())
        self.value_widget = widget

    def _field_chosen(self, _title: str) -> None:
        field = self.field
        self._build(field, FIELDS[field][1][0], None)
        self.builder.changed()

    def condition(self, typed: bool) -> Condition:
        """typed=False leaves out text not yet entered into a tag box (for previews)."""
        field, widget = self.field, self.value_widget
        if field in LIST_FIELDS:
            value = widget.get() if typed else list(widget.values)
        elif field in FLAG_FIELDS:
            value = _YES_NO[widget.get()]
        else:
            value = widget.get().strip()
        return Condition(field, self.operator_menu.get(), value)


class FilterBuilder(ctk.CTkFrame):
    def __init__(self, parent, conditions, suggestions: dict, on_change) -> None:
        super().__init__(parent, fg_color="transparent")
        self.suggestions, self.on_change = suggestions, on_change
        self.suggestions["category"] = list(CATEGORIES)
        self.rows: list[FilterRow] = []
        self.rows_frame = ctk.CTkScrollableFrame(self, width=575, height=360,
                                                 fg_color="transparent")
        self.rows_frame.pack(fill="both", expand=True)
        ctk.CTkButton(self, text="+ Add filter", width=110, fg_color="transparent", border_width=1,
                      text_color=theme.TEXT, command=self.add).pack(anchor="w", pady=6)
        self.error = error_label(self, wraplength=520)   # about the filters as a whole
        for condition in conditions:
            self.add(condition)

    def add(self, condition: Condition | None = None) -> None:
        row = FilterRow(self, condition or Condition("subject", "contains", ""))
        row.pack(fill="x", pady=4, anchor="w")
        self.rows.append(row)
        self.changed()

    def remove(self, row: FilterRow) -> None:
        self.rows.remove(row)
        row.destroy()
        self.changed()

    @property
    def _rows_canvas(self):
        """What scrolls the rows; CustomTkinter has no public way to reach it."""
        return self.rows_frame._parent_canvas

    def pending_text(self) -> list[str]:
        """What is typed in the tag boxes and not yet entered."""
        return [row.value_widget.pending for row in self.rows
                if isinstance(row.value_widget, TagEntry)]

    def scroll(self, steps: int) -> None:
        canvas = self._rows_canvas
        if canvas.yview() != (0.0, 1.0):
            canvas.yview_scroll(steps, "units")

    def clear_errors(self) -> None:
        for widget in (self, *self.rows):
            show_error(widget.error, "")

    def show_error(self, message: str, index: int | None = None) -> None:
        """Under filter `index`, or under the list if it's about no single one."""
        if index is None:
            show_error(self.error, message)
            return
        row = self.rows[index]
        show_error(row.error, message, padx=(40, 0))
        self.update_idletasks()   # then bring it into view
        canvas = self._rows_canvas
        top, bottom = canvas.yview()
        start = row.winfo_y() / max(1, self.rows_frame.winfo_height())
        if not top <= start < bottom - (bottom - top) / 6:
            canvas.yview_moveto(start)

    def changed(self) -> None:
        # Rows for the same field are alternatives; every "not" row must hold
        seen = set()
        for index, row in enumerate(self.rows):
            field, negative = row.field, row.operator_menu.get() in NEGATIVE
            alternative = not negative and field in seen
            row.joiner.configure(text="" if index == 0 else "or" if alternative else "and")
            if not negative:
                seen.add(field)
        self.on_change()

    def conditions(self, typed: bool = True) -> list[Condition]:
        found = []
        for index, row in enumerate(self.rows):
            try:
                found.append(row.condition(typed))
            except RuleError as exc:
                exc.where = index
                raise
        return found
