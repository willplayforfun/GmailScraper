"""The scraper's persistent settings."""
from dataclasses import dataclass

from common.settings import CommonSettings


@dataclass
class Settings(CommonSettings):
    batch_size: int = 7
    max_concurrency: int = 3
    include_spam_trash: bool = False
