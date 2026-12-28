"""Unit tests for common.settings."""
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from common.settings import CommonSettings, default_data_dir, exe_dir, settings_dir


@dataclass
class OtherToolSettings(CommonSettings):
    other_option: int = 1


@pytest.fixture(autouse=True)
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(CommonSettings, "settings_path", classmethod(lambda cls: path))
    return path


def test_save_keeps_other_tools_keys():
    OtherToolSettings(other_option=7).save()
    CommonSettings(data_dir="/somewhere").save()
    loaded = OtherToolSettings.load()
    assert (loaded.other_option, loaded.data_dir) == (7, "/somewhere")


@pytest.mark.parametrize("content", ["not json", "[1]"])
def test_unreadable_file_gives_defaults(settings_file, content):
    settings_file.write_text(content)
    assert CommonSettings.load() == CommonSettings()


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/opt/app/App")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)


def test_linux_build_uses_home_folders(frozen, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    assert settings_dir() == tmp_path / ".config" / "gmail-scraper"
    assert default_data_dir() == tmp_path / ".local/share" / "gmail-scraper"
    monkeypatch.setenv("XDG_DATA_HOME", "/mnt/xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    assert default_data_dir() == Path("/mnt/xdg/gmail-scraper")
    assert settings_dir() == tmp_path / ".config" / "gmail-scraper"


def test_windows_build_stays_portable(frozen, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert settings_dir() == exe_dir() == Path("/opt/app")
    assert default_data_dir() == Path("/opt/app/data")


def test_save_creates_the_folder(monkeypatch, tmp_path):
    path = tmp_path / "new" / "folder" / "settings.json"
    monkeypatch.setattr(CommonSettings, "settings_path", classmethod(lambda cls: path))
    CommonSettings(email="a@b.c").save()
    assert CommonSettings.load().email == "a@b.c"
