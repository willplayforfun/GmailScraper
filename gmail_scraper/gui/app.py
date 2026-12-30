"""Main application window and screen router."""
import argparse
import sys
import tkinter as tk
import tkinter.messagebox as _mb
import traceback
from pathlib import Path

import customtkinter as ctk

from common import theme
from common.auth import has_usable_token
from common.dpi import apply_scaling_before_root, apply_tk_scaling, scale_arg
from common.settings import settings_dir

from .settings import Settings

# Relative to this file, which also holds inside the packaged executable
_PACKAGE_DIR = Path(__file__).parents[1]
_LOGO_PNG = _PACKAGE_DIR / "resources" / "logo_transparent_120.png"
_ICON_ICO = _PACKAGE_DIR / "gui" / "assets" / "icon.ico"   # the same logo, for Windows


def _check_auth_state(settings: Settings) -> str:
    """
    Return one of: 'needs_credentials' | 'needs_auth' | 'ready'
    Does NOT hit the network — file-existence + credential parse only.
    """
    config_dir = settings.config_dir()
    if not (config_dir / "credentials.json").exists():
        return "needs_credentials"
    if not has_usable_token(config_dir):
        return "needs_auth"
    return "ready"


class App(ctk.CTk):
    def __init__(self, scale_override: float | None = None) -> None:
        scale = apply_scaling_before_root(scale_override)
        super().__init__()
        apply_tk_scaling(self, scale)
        self.title("Gmail Scraper")
        self.geometry("700x620")
        self.minsize(620, 520)
        self._set_icon()
        theme.bind_select_all(self)
        theme.bind_paste_over(self)

        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")

        self.settings = Settings.load()
        self._screen: ctk.CTkFrame | None = None

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._route()

    def _set_icon(self) -> None:
        if sys.platform == "win32":
            # CustomTkinter puts its own icon on the window unless iconbitmap is called
            self.iconbitmap(default=str(_ICON_ICO))
            self.iconbitmap(str(_ICON_ICO))
        else:
            self._icon = tk.PhotoImage(file=str(_LOGO_PNG))
            self.iconphoto(True, self._icon)   # True: dialogs get it too

    def _on_close(self) -> None:
        from .sync_screen import SyncScreen
        if isinstance(self._screen, SyncScreen) and self._screen._worker:
            worker = self._screen._worker
            if worker.is_running():
                worker.stop()
                self._show_closing_overlay()
                self._wait_for_worker(worker)
                return
        self.destroy()

    def _show_closing_overlay(self) -> None:
        import customtkinter as ctk
        overlay = ctk.CTkFrame(self, fg_color=("gray95", "gray10"), corner_radius=0)
        overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        inner = ctk.CTkFrame(overlay, fg_color="transparent")
        inner.place(relx=0.5, rely=0.5, anchor="center")
        spinner = ctk.CTkProgressBar(inner, width=220, mode="indeterminate")
        spinner.pack()
        spinner.start()
        ctk.CTkLabel(inner, text="Saving…", font=ctk.CTkFont(size=13),
                     text_color=("gray40", "gray60")).pack(pady=(10, 0))

    def _wait_for_worker(self, worker, interval_ms: int = 100) -> None:
        if worker.is_running():
            self.after(interval_ms, lambda: self._wait_for_worker(worker, interval_ms))
        else:
            self.destroy()

    def _route(self) -> None:
        state = _check_auth_state(self.settings)
        if state == "ready":
            self.show_sync()
        else:
            self.show_setup(initial_state=state)

    def show_setup(self, initial_state: str = "needs_credentials") -> None:
        from .setup_screen import SetupScreen
        self._swap(SetupScreen(self, self.settings, on_complete=self.show_sync))
        self._screen.set_state(initial_state)  # type: ignore[attr-defined]

    def show_sync(self) -> None:
        from .sync_screen import SyncScreen
        self._swap(
            SyncScreen(
                self,
                self.settings,
                on_sign_out=lambda: self.show_setup("needs_auth"),
            )
        )

    def _swap(self, new_screen: ctk.CTkFrame) -> None:
        if self._screen is not None:
            self._screen.destroy()
        new_screen.pack(fill="both", expand=True)
        self._screen = new_screen


class _ArgParser(argparse.ArgumentParser):
    """Shows argument errors in a dialog when there's no console to print to."""

    def error(self, message: str):
        if sys.stderr is None:  # windowed PyInstaller build
            try:
                _mb.showerror("Gmail Scraper",
                              f"{self.format_usage()}\n{self.prog}: error: {message}")
            except Exception:
                pass
            self.exit(2)
        super().error(message)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _ArgParser(prog="gmail-scraper-gui", description="Gmail Scraper GUI")
    parser.add_argument(
        "--scale", type=scale_arg, metavar="FACTOR",
        help="UI scale factor, e.g. 1.5. On Linux this replaces the scale "
             "detected from the system DPI; on Windows and macOS it multiplies "
             "the system's own scaling.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    try:
        app = App(scale_override=args.scale)
        app.mainloop()
    except Exception:
        tb = traceback.format_exc()
        crash_log = settings_dir() / "crash.log"
        try:
            crash_log.parent.mkdir(parents=True, exist_ok=True)
            crash_log.write_text(tb, encoding="utf-8")
            _mb.showerror(
                "Gmail Scraper — unexpected error",
                f"An unexpected error occurred.\nDetails written to:\n{crash_log}",
            )
        except Exception:
            pass
