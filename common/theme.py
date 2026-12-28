"""Colours and bindings used in more than one place. Colour pairs are (light, dark)."""
import sys

TEXT = ("gray10", "gray90")     # on a transparent button
HOVER = ("gray80", "gray25")    # behind a transparent button
ERROR = ("red", "#ff453a")
SELECTED = "#1f6aa5"            # highlighted row in plain Tk widgets

RIGHT_CLICK = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"
