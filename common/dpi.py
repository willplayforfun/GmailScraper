"""
System DPI detection for Linux.

CustomTkinter handles DPI awareness itself on Windows and macOS, but on Linux
its ScalingTracker always reports 1.0, and Tk reads the X server's physical
DPI (almost always a fake 96) rather than the desktop's scaling setting.

Desktops publish their scaling for X11/XWayland apps through the `Xft.dpi`
X resource (KDE, GNOME, XFCE, Cinnamon all set it), so we read that.
The `--scale` command-line option overrides detection.
"""
import argparse
import ctypes
import ctypes.util
import sys

import customtkinter as ctk

_BASE_DPI = 96.0


def _xft_dpi() -> float | None:
    """Return the Xft.dpi X resource, or None if unavailable."""
    lib = ctypes.util.find_library("X11")
    if not lib:
        return None
    try:
        x11 = ctypes.CDLL(lib)
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XGetDefault.restype = ctypes.c_char_p
        x11.XGetDefault.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

        display = x11.XOpenDisplay(None)
        if not display:
            return None
        try:
            value = x11.XGetDefault(display, b"Xft", b"dpi")
        finally:
            x11.XCloseDisplay(display)
        return float(value) if value else None
    except (OSError, ValueError, AttributeError):
        return None


MIN_SCALE = 0.5
MAX_SCALE = 4.0


def detect_scale() -> float:
    """Return the UI scale factor for this system (1.0 = 96 DPI)."""
    if not sys.platform.startswith("linux"):
        return 1.0  # CustomTkinter handles Windows/macOS natively

    dpi = _xft_dpi()
    if not dpi or dpi <= 0:
        return 1.0
    return max(MIN_SCALE, min(MAX_SCALE, dpi / _BASE_DPI))


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def apply_scaling_before_root(override: float | None = None) -> float:
    """
    Configure CustomTkinter scaling. Must run before the CTk root exists.

    On Linux the scale is absolute (detected, or `override`). On Windows and
    macOS, CustomTkinter already applies the system's DPI scaling and
    multiplies ours on top, so `override` acts as an extra multiplier there.
    """
    if override is not None:
        scale = override
    else:
        scale = detect_scale()  # always 1.0 off Linux
    if scale != 1.0:
        ctk.set_widget_scaling(scale)
        ctk.set_window_scaling(scale)
    return scale


def apply_tk_scaling(root, scale: float) -> None:
    """Scale plain-Tk widgets (tk.Text, tk.Label) whose fonts are in points."""
    if scale == 1.0:
        return
    if _is_linux():
        # Tk's own value comes from the X server's (usually fake) 96 DPI
        root.tk.call("tk", "scaling", scale * _BASE_DPI / 72.0)
    else:
        # Tk already reflects the real DPI here; multiply, as CustomTkinter does
        current = float(root.tk.call("tk", "scaling"))
        root.tk.call("tk", "scaling", current * scale)


def scale_arg(value: str) -> float:
    """argparse type for a --scale option."""
    try:
        scale = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}")
    if not MIN_SCALE <= scale <= MAX_SCALE:
        raise argparse.ArgumentTypeError(
            f"must be between {MIN_SCALE} and {MAX_SCALE}"
        )
    return scale
