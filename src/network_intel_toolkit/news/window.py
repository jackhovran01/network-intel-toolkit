"""Batch and time-window model (methodology §3).

Two invariants are enforced here:

1. The batch date is always the *start* day (开工日) — never the completion day.
2. A window is defined by the batch's start weekday: the 2300 batch uses T-5
   (T-7 on Sundays so the week's window aligns with the weekly report), the
   0500 catch-up batch uses T-1.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

VALID_BATCHES = ("2300", "0500")

__all__ = ["BatchWindow", "compute_window", "parse_day", "date_in_window"]


@dataclass(frozen=True)
class BatchWindow:
    """Inclusive event-date window for one collection batch."""

    date: str  # 开工日 YYYY-MM-DD — attribution date for logs/paths/--date
    batch: str  # "2300" | "0500"
    window_from: str  # inclusive
    window_to: str  # inclusive (= date)

    @property
    def batch_id(self) -> str:
        return f"{self.date.replace('-', '')}_{self.batch}"

    @property
    def days(self) -> int:
        return (parse_day(self.window_to) - parse_day(self.window_from)).days + 1

    def contains(self, day: str) -> bool:
        return self.window_from <= day <= self.window_to


def parse_day(value: str | date | datetime) -> date:
    """Parse YYYY-MM-DD (or date/datetime) into ``date``."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()


def compute_window(start: str | date, batch: str = "2300") -> BatchWindow:
    """Compute the inclusive event-date window for ``start`` (开工日) and ``batch``.

    2300 batch: T-5 ~ T, or T-7 ~ T when 开工日 is Sunday (weekly alignment).
    0500 batch: T-1 ~ T (catch-up for items published after the prior 2300 run).
    """
    if batch not in VALID_BATCHES:
        raise ValueError(f"batch must be one of {VALID_BATCHES}, got {batch!r}")
    d = parse_day(start)
    if batch == "0500":
        span = 1
    else:
        span = 7 if d.weekday() == 6 else 5  # Sunday → T-7
    window_from = d - timedelta(days=span)
    return BatchWindow(
        date=d.isoformat(),
        batch=batch,
        window_from=window_from.isoformat(),
        window_to=d.isoformat(),
    )


def date_in_window(day: str, window: BatchWindow) -> bool:
    return window.contains(day)
