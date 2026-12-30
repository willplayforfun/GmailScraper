"""The cleaner's persistent settings."""
from dataclasses import dataclass, field

from common.settings import CommonSettings


@dataclass
class CleanerSettings(CommonSettings):
    rules_dir: str | None = None     # None → <data>/cleaner/rules
    add_starred_filter: bool = True  # start new rules with "Starred is No"
    ignore_trashed: bool = True      # leave mail in Trash out of lists and counts
    protect_sent: bool = True        # no rule touches sent mail or threads you wrote in
    protect_chat: bool = True        # no rule touches chats
    hidden_sender_columns: list[str] = field(default_factory=list)
    # table name → [column, descending]
    table_sorts: dict[str, list] = field(default_factory=dict)
