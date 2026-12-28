"""Display formatting."""
from datetime import datetime


def date(ms) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d") if ms else ""


def date_time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")


def size(number_of_bytes: int) -> str:
    if number_of_bytes >= 1e9:
        return f"{number_of_bytes / 1e9:.2f} GB"
    return f"{number_of_bytes / 1e6:.1f} MB"


def duration(seconds: float) -> str:
    minutes, seconds = divmod(max(1, round(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


class Eta:
    """
    Time left, from the average rate so far. tick() as time passes; time spent
    paused isn't counted. It counts down between progress reports.
    """

    # the first few return together when several are sent at once, so wait for more
    _ENOUGH_DONE, _ENOUGH_SECONDS = 10, 3.0

    def __init__(self) -> None:
        self.start()

    def start(self) -> None:
        self._active = 0.0
        self._last: float | None = None
        self._estimate: tuple[float, float] | None = None   # (seconds left, when worked out)

    def tick(self, now: float, paused: bool) -> None:
        if self._last is not None and not paused:
            self._active += now - self._last
        self._last = now

    def progress(self, done: int, total: int) -> None:
        if done <= 0:
            self._active, self._estimate = 0.0, None
        elif done >= self._ENOUGH_DONE or self._active >= self._ENOUGH_SECONDS:
            self._estimate = (self._active * (total - done) / done, self._active)

    def left(self) -> float | None:
        """Seconds, or None until there is enough to go on."""
        if self._estimate is None:
            return None
        seconds, at = self._estimate
        return max(seconds - (self._active - at), 0.0)


def one_line(text: str | None) -> str:
    return " ".join((text or "").split())
