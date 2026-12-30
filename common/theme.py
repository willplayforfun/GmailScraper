"""Colours and bindings used in more than one place. Colour pairs are (light, dark)."""
import sys

TEXT = ("gray10", "gray90")     # on a transparent button
HOVER = ("gray80", "gray25")    # behind a transparent button
ERROR = ("red", "#ff453a")
SELECTED = "#1f6aa5"            # highlighted row in plain Tk widgets
MUTED = ("gray40", "gray65")    # secondary text

# a secondary, outlined button
QUIET = {"fg_color": "transparent", "border_width": 1, "text_color": TEXT, "hover_color": HOVER}

RIGHT_CLICK = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"


def _select_all_entry(event) -> str:
    event.widget.selection_range(0, "end")
    event.widget.icursor("end")
    return "break"


def _select_all_text(event) -> str:
    event.widget.tag_add("sel", "1.0", "end-1c")
    return "break"


def bind_select_all(root) -> None:
    """Make Ctrl+A select all in every textbox; Tk on its own moves to the line start."""
    for key in ("<Control-a>", "<Control-A>"):   # the second is with Caps Lock on
        root.bind_class("Entry", key, _select_all_entry)
        root.bind_class("Text", key, _select_all_text)


def bind_paste_over(root) -> None:
    """Make pasting replace the selected text; on X11, Tk inserts beside it instead."""
    if root.tk.call("tk", "windowingsystem") != "x11":
        return
    # runs ahead of Tk's own paste, and only if there is something to paste
    delete = """if {![catch {::tk::GetSelection %W CLIPBOARD}]} {
        catch {%W delete sel.first sel.last}
    }
    """
    for widget in ("Entry", "Text"):
        root.bind_class(widget, "<<Paste>>", delete + root.bind_class(widget, "<<Paste>>"))
