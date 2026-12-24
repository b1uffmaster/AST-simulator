from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.ai.coach import AICoachService
from app.config import Settings
from app.core.calendar import MarketSession
from app.core.models import Bar, EngineMode, TradeActionType, TradeAnalysisSnapshot
from app.replay.history_cache import HistoricalDataCache
from app.replay.replay_engine import ReplaySandbox, intrabar_four_steps
from app.storage.sqlite_repo import SQLiteRepository


def test_intrabar_path_is_chronological_and_does_not_expose_future_close():
    t0 = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
    bar = Bar(
        symbol="AAPL", timeframe="1m", start_time=t0, open=Decimal("100"),
        high=Decimal("105"), low=Decimal("98"), close=Decimal("104"),
        volume=Decimal("400"), session=MarketSession.REGULAR,
    )
    steps = intrabar_four_steps(bar)
    assert [t for t, _, _ in steps] == [t0 + timedelta(seconds=n * 15) for n in range(4)]
    assert [p for _, p, _ in steps] == [Decimal("100.00"), Decimal("98.00"), Decimal("105.00"), Decimal("104.00")]
    assert all(v == Decimal("100") for _, _, v in steps)


@pytest.mark.asyncio
async def test_replay_seek_excludes_future_bars_and_uses_isolated_accounts(tmp_path):
    settings = Settings(market_data_provider="mock", database_path=str(tmp_path / "replay.db"), default_symbols="AAPL")
    repo = SQLiteRepository(tmp_path / "replay.db")
    start = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
    bars = [Bar(
        symbol="AAPL", timeframe="1m", start_time=start + timedelta(minutes=i),
        open=Decimal(100 + i), high=Decimal(101 + i), low=Decimal(99 + i),
        close=Decimal(100 + i), volume=Decimal("1000"), session=MarketSession.REGULAR,
    ) for i in range(3)]
    repo.upsert_hist_bars(bars, source="test")
    frames = []

    async def on_frame(frame):
        frames.append(frame)

    async def on_exec(*_args):
        return None

    replay = ReplaySandbox(settings, repo, HistoricalDataCache(settings, repo), on_frame, on_exec)
    replay.clock.active_symbols = ["AAPL"]
    replay.clock.window_start = start
    replay.clock.window_end = start + timedelta(minutes=2)
    await replay.seek(start + timedelta(minutes=1))
    visible, _ = replay.get_bars_with_indicators("AAPL", limit=10)
    assert [b.start_time for b in visible] == [start, start + timedelta(minutes=1)]
    assert {a.account_id for a in replay.portfolio.list_accounts()} == {"acc_replay_cash", "acc_replay_margin"}
    assert frames[-1]["type"] == "replay_reset"
    repo.close()


@pytest.mark.asyncio
async def test_rule_based_ai_evaluation_returns_complete_verdict():
    snap = TradeAnalysisSnapshot(
        mode=EngineMode.REPLAY, account_id="acc_replay_cash", order_id="order_test",
        action=TradeActionType.OPEN_LONG, symbol="AAPL",
        timestamp=datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc),
        session=MarketSession.REGULAR,
        execution_context={"side": "BUY", "exec_price": 100},
        price_context={"vwap": 99.5, "vwap_deviation_pct": 0.5, "recent_20_high": 103, "recent_20_low": 97},
        volume_context={"trend_alignment": "BULLISH_STACK", "volume_ratio_vs_sma20": 1.4},
        position_context={"exposure_pct_nav": 8},
        risk_context={"has_stop_loss": True, "planned_stop_loss": 98.5, "risk_pct_nav": 0.8, "risk_reward_ratio": 2.0},
    )
    result = await AICoachService(Settings(ai_coach_provider="rule_based")).evaluate(snap)
    assert result.status == "DONE"
    assert result.provider == "rule_based"
    assert result.verdict is not None
    assert 0 <= result.confidence <= 1
    assert result.strategy_tag
    assert isinstance(result.suggestions, list)
