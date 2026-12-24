from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.analytics.indicators import IndicatorEngine
from app.core.calendar import MarketSession
from app.core.models import Bar


def _make_bars(closes: list[float], start: datetime, step_min: int = 1) -> list[Bar]:
    bars: list[Bar] = []
    for i, c in enumerate(closes):
        p = Decimal(str(round(c, 2)))
        bars.append(
            Bar(
                symbol="AAPL",
                timeframe="1m",
                open=p,
                high=p + Decimal("0.50"),
                low=p - Decimal("0.50"),
                close=p,
                volume=Decimal("1000"),
                vwap=p,
                session=MarketSession.REGULAR,
                start_time=start + timedelta(minutes=i * step_min),
                is_closed=True,
            )
        )
    return bars


def test_indicators_warmup_and_vwap_reset():
    eng = IndicatorEngine()
    # Steady uptrend across 40 bars
    t0 = datetime(2025, 1, 15, 14, 30, tzinfo=timezone.utc)
    closes = [100.0 + i * 0.5 for i in range(40)]
    snaps = eng.warmup("AAPL", "1m", _make_bars(closes, t0))
    last = snaps[-1]

    assert last.sma_20 is not None
    assert last.ema_12 is not None and last.ema_26 is not None
    assert last.ema_12 > last.ema_26
    assert last.macd is not None and last.macd > 0
    assert last.macd_signal is not None
    assert last.rsi_14 is not None and last.rsi_14 > 90.0

    # Next trading day resets intraday VWAP cleanly
    next_day = datetime(2025, 1, 16, 14, 30, tzinfo=timezone.utc)
    new_bar = _make_bars([200.0], next_day)[0]
    next_snap = eng.on_bar(new_bar)
    assert next_snap.vwap == 200.0
