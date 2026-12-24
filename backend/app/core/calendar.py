from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

PRE_MARKET_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
AFTER_HOURS_CLOSE = time(20, 0)


class MarketSession(str, Enum):
    PRE_MARKET = "PRE_MARKET"      # 04:00 - 09:30 ET
    REGULAR = "REGULAR"            # 09:30 - 16:00 ET
    AFTER_HOURS = "AFTER_HOURS"    # 16:00 - 20:00 ET
    CLOSED = "CLOSED"


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    offset = (weekday - d.weekday()) % 7
    return d + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        d = date(year, 12, 31)
    else:
        d = date(year, month + 1, 1) - timedelta(days=1)
    offset = (d.weekday() - weekday) % 7
    return d - timedelta(days=offset)


def _easter_sunday(year: int) -> date:
    # Anonymous Gregorian algorithm
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_date(d: date) -> date:
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def us_market_holidays(year: int) -> set[date]:
    """Major NYSE/NASDAQ full-day market closures."""
    holidays = {
        _observed_date(date(year, 1, 1)),          # New Year's Day
        _nth_weekday(year, 1, 0, 3),               # MLK Jr. Day (3rd Mon Jan)
        _nth_weekday(year, 2, 0, 3),               # Presidents' Day (3rd Mon Feb)
        _easter_sunday(year) - timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),                 # Memorial Day (last Mon May)
        _observed_date(date(year, 6, 19)),         # Juneteenth
        _observed_date(date(year, 7, 4)),          # Independence Day
        _nth_weekday(year, 9, 0, 1),               # Labor Day (1st Mon Sep)
        _nth_weekday(year, 11, 3, 4),              # Thanksgiving (4th Thu Nov)
        _observed_date(date(year, 12, 25)),        # Christmas Day
    }
    return holidays


def is_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d not in us_market_holidays(d.year)


def to_et(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ET)


def get_market_session(dt: datetime | None = None) -> MarketSession:
    et_dt = to_et(dt or datetime.now(timezone.utc))
    if not is_trading_day(et_dt.date()):
        return MarketSession.CLOSED
    t = et_dt.time()
    if PRE_MARKET_OPEN <= t < REGULAR_OPEN:
        return MarketSession.PRE_MARKET
    if REGULAR_OPEN <= t < REGULAR_CLOSE:
        return MarketSession.REGULAR
    if REGULAR_CLOSE <= t < AFTER_HOURS_CLOSE:
        return MarketSession.AFTER_HOURS
    return MarketSession.CLOSED


def trade_date_et(dt: datetime | None = None) -> date:
    return to_et(dt or datetime.now(timezone.utc)).date()


def add_trading_days(start: date, days: int = 1) -> date:
    """Compute US equity settlement date (T+1 effective May 28, 2024)."""
    cur = start
    remaining = days
    while remaining > 0:
        cur += timedelta(days=1)
        if is_trading_day(cur):
            remaining -= 1
    return cur


def next_settlement_date(trade_dt: datetime | None = None) -> date:
    return add_trading_days(trade_date_et(trade_dt), 1)
