"""Unit tests for common.settings."""
from dataclasses import dataclass

import pytest

from common.settings import CommonSettings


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
