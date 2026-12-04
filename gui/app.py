"""Main application window and screen router."""
import argparse
import sys
import tkinter.messagebox as _mb
import traceback

import customtkinter as ctk

from .dpi import MAX_SCALE, MIN_SCALE, apply_scaling_before_root, apply_tk_scaling
from .settings import Settings, exe_dir


def _check_auth_state(settings: Settings) -> str:
    """
    Return one of: 'needs_credentials' | 'needs_auth' | 'ready'
    Does NOT hit the network — file-existence + credential parse only.
    """
    creds_path = settings.config_dir() / "credentials.json"
    token_path = settings.config_dir() / "token.json"

    if not creds_path.exists():
        return "needs_credentials"
    if not token_path.exists():
        return "needs_auth"

    # Try loading the token to catch obviously invalid JSON
    try:
        from google.oauth2.credentials import Credentials
        creds = Credentials.from_authorized_user_file(
            str(token_path),
            ["https://www.googleapis.com/auth/gmail.readonly"],
        )
        if not creds.refresh_token:
            return "needs_auth"
    except Exception:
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

        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")

        self.settings = Settings.load()
        self._screen: ctk.CTkFrame | None = None

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._route()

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


def _scale_arg(value: str) -> float:
    try:
        scale = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}")
    if not MIN_SCALE <= scale <= MAX_SCALE:
        raise argparse.ArgumentTypeError(
            f"must be between {MIN_SCALE} and {MAX_SCALE}"
        )
    return scale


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
        "--scale", type=_scale_arg, metavar="FACTOR",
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
        crash_log = exe_dir() / "crash.log"
        try:
            crash_log.write_text(tb, encoding="utf-8")
            _mb.showerror(
                "Gmail Scraper — unexpected error",
                f"An unexpected error occurred.\nDetails written to:\n{crash_log}",
            )
        except Exception:
            pass
