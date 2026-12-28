"""Tests for GUI scaling and command-line handling (no display needed)."""
import sys
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("customtkinter")

from common import dpi  # noqa: E402
from gmail_scraper.gui import app  # noqa: E402


class _FakeRoot:
    def __init__(self, tk_scaling: float) -> None:
        self.value = tk_scaling
        self.tk = MagicMock()
        self.tk.call.side_effect = self._call

    def _call(self, *args):
        if args == ("tk", "scaling"):
            return self.value
        self.value = args[2]


def test_tk_scaling_is_absolute_on_linux(monkeypatch):
    monkeypatch.setattr(dpi.sys, "platform", "linux")
    root = _FakeRoot(96 / 72)
    dpi.apply_tk_scaling(root, 1.5)
    assert root.value == pytest.approx(1.5 * 96 / 72)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_tk_scaling_multiplies_native_value_elsewhere(monkeypatch, platform):
    monkeypatch.setattr(dpi.sys, "platform", platform)
    root = _FakeRoot(2.0)          # e.g. Windows at 150%
    dpi.apply_tk_scaling(root, 1.25)
    assert root.value == pytest.approx(2.5)


def test_tk_scaling_untouched_at_1(monkeypatch):
    root = _FakeRoot(2.0)
    dpi.apply_tk_scaling(root, 1.0)
    root.tk.call.assert_not_called()


def test_no_detection_off_linux(monkeypatch):
    monkeypatch.setattr(dpi.sys, "platform", "win32")
    assert dpi.detect_scale() == 1.0


def test_bad_scale_shows_dialog_without_console(monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    with patch.object(app._mb, "showerror") as showerror:
        with pytest.raises(SystemExit) as exit_info:
            app._parse_args(["--scale", "150"])
    assert exit_info.value.code == 2
    assert "must be between" in showerror.call_args.args[1]


def test_bad_scale_prints_with_console(capsys):
    with pytest.raises(SystemExit):
        app._parse_args(["--scale", "abc"])
    assert "not a number" in capsys.readouterr().err


def test_scale_parses():
    assert app._parse_args(["--scale", "1.25"]).scale == 1.25
    assert app._parse_args([]).scale is None
