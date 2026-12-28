"""Hover tooltips."""
import tkinter as tk


class Tooltip:
    """Simple hover tooltip for any tkinter widget."""

    def __init__(self, widget: tk.Widget, text: str) -> None:
        self._widget = widget
        self._text = text
        self._tw: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _event=None) -> None:
        x = self._widget.winfo_rootx() + 0
        y = self._widget.winfo_rooty() + self._widget.winfo_height() + 4
        self._tw = tk.Toplevel(self._widget)
        self._tw.wm_overrideredirect(True)
        self._tw.wm_geometry(f"+{x}+{y}")
        lbl = tk.Label(
            self._tw, text=self._text, justify="left",
            background="#ffffe0", relief="solid", borderwidth=1,
            font=("Segoe UI", 9), padx=6, pady=3,
        )
        lbl.pack()

    def _hide(self, _event=None) -> None:
        if self._tw:
            self._tw.destroy()
            self._tw = None
