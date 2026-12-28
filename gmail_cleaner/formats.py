"""Display formatting."""
from datetime import datetime


def date(ms) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d") if ms else ""


def size(number_of_bytes: int) -> str:
    if number_of_bytes >= 1e9:
        return f"{number_of_bytes / 1e9:.2f} GB"
    return f"{number_of_bytes / 1e6:.1f} MB"


def one_line(text: str | None) -> str:
    return " ".join((text or "").split())
