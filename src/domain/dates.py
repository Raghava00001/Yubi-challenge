"""Calendar arithmetic: month stepping with end-of-month rules, business-day calendars.

Everything here is pure and works on `datetime.date`. No time zones, no clocks:
a valuation never depends on when it happens to run.
"""

from __future__ import annotations

import calendar as _cal
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum


class ConventionError(ValueError):
    """An unsupported or ambiguous convention. Never silently replaced by a default."""


_DIM = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def days_in_month(y: int, m: int) -> int:
    # table lookup: calendar.monthrange also computes a weekday we never use (profiled hot spot)
    return 29 if m == 2 and _cal.isleap(y) else _DIM[m - 1]


def is_month_end(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


def is_leap(y: int) -> bool:
    return _cal.isleap(y)


def add_months(d: date, n: int, end_of_month: bool = False) -> date:
    """Calendar month stepping. Day is clamped to the month's length (Jan 31 + 1M = Feb 28/29).

    With end_of_month=True and `d` the last day of its month, the result is the last day
    of the target month (Feb 28 + 1M = Mar 31): the standard bond-schedule EOM rule.
    """
    y, m0 = divmod(d.month - 1 + n, 12)
    y += d.year
    m = m0 + 1
    last = days_in_month(y, m)
    if end_of_month and is_month_end(d):
        return date(y, m, last)
    return date(y, m, min(d.day, last))


class BusinessDayConvention(StrEnum):
    UNADJUSTED = "Unadjusted"
    FOLLOWING = "Following"
    MODIFIED_FOLLOWING = "ModifiedFollowing"
    PRECEDING = "Preceding"

    @classmethod
    def parse(cls, value: str) -> BusinessDayConvention:
        for c in cls:
            if c.value.lower() == str(value).lower():
                return c
        raise ConventionError(f"unsupported business-day convention {value!r}")


@dataclass(frozen=True)
class BusinessCalendar:
    """Weekends (Sat/Sun) plus an explicit holiday list. Immutable and hashable."""

    name: str = "WeekendsOnly"
    holidays: frozenset[date] = field(default_factory=frozenset)

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def adjust(self, d: date, bdc: BusinessDayConvention) -> date:
        if bdc is BusinessDayConvention.UNADJUSTED or self.is_business_day(d):
            return d
        if bdc is BusinessDayConvention.PRECEDING:
            return self._step(d, -1)
        nxt = self._step(d, +1)
        if bdc is BusinessDayConvention.MODIFIED_FOLLOWING and nxt.month != d.month:
            return self._step(d, -1)
        return nxt

    def advance_business_days(self, d: date, n: int) -> date:
        """Move n business days (n >= 0) counting from d itself; n == 0 rolls d forward.

        Saturday + 1 business day = Monday (not Tuesday): stepping starts from the raw date.
        """
        if n < 0:
            raise ValueError("negative business-day offsets are not supported")
        if n == 0:
            return self.adjust(d, BusinessDayConvention.FOLLOWING)
        for _ in range(n):
            d = self._step(d, +1)
        return d

    def _step(self, d: date, direction: int) -> date:
        d = d + timedelta(days=direction)
        for _ in range(3660):  # 10 years of holidays would be absurd input
            if self.is_business_day(d):
                return d
            d = d + timedelta(days=direction)
        raise ConventionError(f"calendar {self.name!r} has no business day near {d}")
