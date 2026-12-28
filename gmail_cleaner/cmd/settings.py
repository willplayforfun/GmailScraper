"""The cleaner's persistent settings."""
from dataclasses import dataclass

from common.settings import CommonSettings


@dataclass
class CleanerSettings(CommonSettings):
    rules_dir: str | None = None     # None → <data>/cleaner/rules
    add_starred_filter: bool = True  # start new rules with "Starred is No"
