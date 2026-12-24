from datetime import date, datetime, timezone

from app.core.calendar import (
    MarketSession,
    add_trading_days,
    get_market_session,
    is_trading_day,
)


def test_us_sessions_winter_est():
    # Wednesday Jan 15, 2025 (EST = UTC-5)
    assert get_market_session(datetime(2025, 1, 15, 12, 0, tzinfo=timezone.utc)) == MarketSession.PRE_MARKET  # 07:00 ET
    assert get_market_session(datetime(2025, 1, 15, 14, 30, tzinfo=timezone.utc)) == MarketSession.REGULAR    # 09:30 ET
    assert get_market_session(datetime(2025, 1, 15, 21, 0, tzinfo=timezone.utc)) == MarketSession.AFTER_HOURS # 16:00 ET
    assert get_market_session(datetime(2025, 1, 16, 1, 5, tzinfo=timezone.utc)) == MarketSession.CLOSED       # 20:05 ET


def test_us_weekend_and_holiday_t_plus_1():
    # Friday July 3, 2026 is Independence Day observed (July 4 is Saturday)
    assert is_trading_day(date(2026, 7, 3)) is False
    # Trade on Thursday July 2, 2026 -> T+1 settles Monday July 6, 2026
    assert add_trading_days(date(2026, 7, 2), 1) == date(2026, 7, 6)
    # Normal weekday Tuesday -> Wednesday
    assert add_trading_days(date(2025, 1, 14), 1) == date(2025, 1, 15)
