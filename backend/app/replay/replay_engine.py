from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from app.analytics.bar_aggregator import BarAggregator
from app.analytics.indicators import IndicatorEngine
from app.config import Settings
from app.core.calendar import MarketSession, get_market_session, trade_date_et
from app.core.models import (
    Account,
    AccountType,
    Bar,
    EngineMode,
    Fill,
    IndicatorSnapshot,
    Order,
    OrderCreateRequest,
    Position,
    Quote,
    ReplayClock,
    ReplayState,
    utc_now,
)
from app.execution.oms import OrderManagementSystem
from app.execution.portfolio import PortfolioManager
from app.replay.history_cache import HistoricalDataCache
from app.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)
_TWO_DP = Decimal("0.01")


def _q(val: Decimal) -> Decimal:
    return val.quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def synthesize_quote_from_price(
    symbol: str,
    price: Decimal,
    vol_slice: Decimal,
    cum_vol: Decimal,
    prev_close: Decimal | None,
    session: MarketSession,
    ts: datetime,
    source: str = "replay_synth",
) -> Quote:
    """Synthesize a realistic Level 1 Quote around a historical bar price point.

    Extended-hours spreads widen automatically to simulate thinner liquidity.
    """
    half_bps = Decimal("1.0") if symbol.upper() in {"SPY", "QQQ", "AAPL", "MSFT"} else Decimal("2.2")
    if session != MarketSession.REGULAR:
        half_bps *= Decimal("3.0")
    half_spread = max(Decimal("0.01"), (price * half_bps / Decimal("10000")).quantize(_TWO_DP, rounding=ROUND_HALF_UP))
    bid = max(Decimal("0.01"), price - half_spread)
    ask = price + half_spread
    depth = max(Decimal("200"), (vol_slice * Decimal("0.08")).quantize(Decimal("1")))
    if session != MarketSession.REGULAR:
        depth = max(Decimal("100"), (depth * Decimal("0.4")).quantize(Decimal("1")))

    return Quote(
        symbol=symbol.upper(),
        bid_price=bid,
        bid_size=depth,
        ask_price=ask,
        ask_size=depth,
        last_price=price,
        last_size=vol_slice,
        volume=cum_vol,
        prev_close=prev_close,
        session=session,
        source=source,
        is_synthetic_book=True,
        timestamp=ts,
    )


def intrabar_four_steps(bar: Bar) -> list[tuple[datetime, Decimal, Decimal]]:
    """Expand a 1m OHLCV bar into 4 chronological intrabar ticks (no future leak per step).

    - Bullish bar (close >= open): Open -> Low -> High -> Close
    - Bearish bar (close < open):  Open -> High -> Low -> Close
    """
    t0 = bar.start_time.astimezone(timezone.utc)
    v_quarter = max(Decimal("1"), (bar.volume / Decimal("4")).quantize(Decimal("1")))
    if bar.close >= bar.open:
        prices = [bar.open, bar.low, bar.high, bar.close]
    else:
        prices = [bar.open, bar.high, bar.low, bar.close]
    return [
        (t0 + timedelta(seconds=idx * 15), _q(p), v_quarter)
        for idx, p in enumerate(prices)
    ]


class ReplaySandbox:
    """Strictly No-Look-Ahead 7-day Time-Travel Replay engine with isolated OMS/Portfolio."""

    def __init__(
        self,
        settings: Settings,
        repo: SQLiteRepository,
        cache: HistoricalDataCache,
        on_frame: Callable[[dict], Awaitable[None]],
        on_exec: Callable[[list[Order], list[Fill], list[Position], list[Account]], Awaitable[None]],
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.cache = cache
        self.on_frame = on_frame
        self.on_exec = on_exec

        # Isolated Replay state (never shares instances with LIVE)
        self.bar_agg = BarAggregator(max_bars_per_series=1000)
        self.indicators = IndicatorEngine()
        self.portfolio = PortfolioManager(settings)
        self.oms = OrderManagementSystem(settings, self.portfolio)
        self.latest_quotes: dict[str, Quote] = {}
        self._cum_vol: dict[str, Decimal] = {}
        self._prev_close: dict[str, Decimal] = {}

        now = utc_now().replace(second=0, microsecond=0)
        self.clock = ReplayClock(
            state=ReplayState.PAUSED,
            window_start=now - timedelta(days=settings.replay_window_days),
            window_end=now,
            current_time=now - timedelta(days=1),
            speed=1,
            session=get_market_session(now - timedelta(days=1)),
            epoch_id=0,
            active_symbols=settings.symbols_list[:4],
            data_source="unloaded",
        )
        self._task: asyncio.Task | None = None
        self._running = False
        self._initialized = False
        self._seed_replay_accounts()

    def _seed_replay_accounts(self) -> None:
        cap = self.settings.initial_cash_usd.quantize(_TWO_DP)
        self.portfolio.accounts.clear()
        self.portfolio.positions.clear()
        self.portfolio.settlement_lots.clear()
        self.oms.orders.clear()
        self.oms.fills.clear()
        for acc_id, name, acc_type in (
            ("acc_replay_cash", "回放沙盒 · 现金账户 (T+1)", AccountType.CASH),
            ("acc_replay_margin", "回放沙盒 · 融资账户 (Reg T 2x)", AccountType.MARGIN),
        ):
            bp = cap if acc_type == AccountType.CASH else (cap / self.settings.margin_initial_req).quantize(_TWO_DP)
            self.portfolio.accounts[acc_id] = Account(
                account_id=acc_id,
                name=name,
                account_type=acc_type,
                settled_cash=cap,
                initial_capital=cap,
                nav=cap,
                high_water_mark=cap,
                buying_power=bp,
                max_position_pct=self.settings.default_max_position_pct,
            )

    async def initialize(
        self, symbols: list[str] | None = None, *, force_refresh: bool = False
    ) -> ReplayClock:
        syms = [s.strip().upper() for s in (symbols or self.clock.active_symbols or self.settings.symbols_list) if s.strip()]
        sync_info = await self.cache.ensure_symbols_cached(syms, force_refresh=force_refresh)
        sources = sorted({v.get("source", "unknown") for v in sync_info.values()})
        self.clock.active_symbols = syms
        self.clock.data_source = ",".join(sources) if sources else "empty"

        now = utc_now().replace(second=0, microsecond=0)
        min_ts, max_ts = self.repo.get_hist_bar_bounds(syms)
        w_start = max(now - timedelta(days=self.settings.replay_window_days), min_ts) if min_ts else (now - timedelta(days=self.settings.replay_window_days))
        w_end = min(now, max_ts) if max_ts else now
        if w_start > w_end:
            w_start = w_end - timedelta(hours=1)
        self.clock.window_start = w_start
        self.clock.window_end = w_end

        # Default cursor starts ~4 hours before window_end so user can immediately play or seek
        default_t = max(w_start, w_end - timedelta(hours=4))
        self._initialized = True
        await self.seek(default_t, reset_portfolio=True)
        return self.clock

    async def seek(self, target_time: datetime, *, reset_portfolio: bool = True) -> ReplayClock:
        """Jump strictly to target_time T and rebuild ALL bars/indicators from ts <= T.

        Increments epoch_id so stale async frames or evaluations are discarded.
        """
        t = target_time.astimezone(timezone.utc).replace(second=0, microsecond=0)
        if t < self.clock.window_start:
            t = self.clock.window_start
        if t > self.clock.window_end:
            t = self.clock.window_end

        # Snap away from empty weekend/closed segment when skip_closed_sessions enabled
        if self.clock.skip_closed_sessions and get_market_session(t) == MarketSession.CLOSED:
            nxt = self.repo.find_next_hist_bar_ts(self.clock.active_symbols, t)
            if nxt and nxt <= self.clock.window_end:
                t = nxt

        self.clock.state = ReplayState.PAUSED
        self.clock.epoch_id += 1
        self.clock.current_time = t
        self.clock.session = get_market_session(t)

        # Full state rebuild <= T (zero look-ahead leakage!)
        self.bar_agg = BarAggregator(max_bars_per_series=1000)
        self.indicators = IndicatorEngine()
        self.latest_quotes.clear()
        self._cum_vol.clear()
        self._prev_close.clear()
        if reset_portfolio:
            self._seed_replay_accounts()

        warmup_start = t - timedelta(days=self.settings.replay_warmup_days + 1)
        quotes_out: list[dict] = []
        bars_out: list[dict] = []
        inds_out: list[dict] = []

        for sym in self.clock.active_symbols:
            bars = self.repo.query_hist_bars_le(sym, warmup_start, t, limit=400)
            if not bars:
                continue
            self.bar_agg.seed_bars(sym, "1m", bars)
            snaps = self.indicators.warmup(sym, "1m", bars)

            # Determine cumulative volume for T's ET trading date only
            t_date = trade_date_et(t)
            day_bars = [b for b in bars if trade_date_et(b.start_time) == t_date]
            prev_bars = [b for b in bars if trade_date_et(b.start_time) < t_date]
            prev_close = prev_bars[-1].close if prev_bars else bars[0].open
            cum_vol = sum((b.volume for b in day_bars), Decimal("0"))
            self._prev_close[sym] = prev_close
            self._cum_vol[sym] = cum_vol

            last_bar = bars[-1]
            q = synthesize_quote_from_price(
                sym, last_bar.close, last_bar.volume, cum_vol, prev_close, last_bar.session, t
            )
            self.latest_quotes[sym] = q
            self.oms.update_quote_cache(q)
            self.portfolio.mark_quote(q)
            quotes_out.append(q.model_dump(mode="json"))
            bars_out.append(last_bar.model_dump(mode="json"))
            if snaps:
                inds_out.append(snaps[-1].model_dump(mode="json"))

        await self.on_frame(
            {
                "type": "replay_reset",
                "clock": self.clock.model_dump(mode="json"),
                "quotes": quotes_out,
                "bars": bars_out,
                "indicators": inds_out,
                "accounts": [a.model_dump(mode="json") for a in self.portfolio.list_accounts()],
                "positions": [p.model_dump(mode="json") for p in self.portfolio.list_positions()],
                "orders": [o.model_dump(mode="json") for o in self.oms.list_orders()],
                "fills": [f.model_dump(mode="json") for f in self.oms.list_fills()],
            }
        )
        return self.clock

    async def play(self, speed: Literal[1, 5, 10] | None = None) -> ReplayClock:
        if not self._initialized:
            await self.initialize()
        if speed in (1, 5, 10):
            self.clock.speed = speed
        self.clock.state = ReplayState.PLAYING
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._playback_loop(), name="replay_clock")
        await self._emit_clock()
        return self.clock

    async def pause(self) -> ReplayClock:
        self.clock.state = ReplayState.PAUSED
        await self._emit_clock()
        return self.clock

    async def set_speed(self, speed: Literal[1, 5, 10]) -> ReplayClock:
        self.clock.speed = speed
        await self._emit_clock()
        return self.clock

    async def stop(self) -> None:
        self._running = False
        self.clock.state = ReplayState.STOPPED
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def step_bars(self, minutes: int = 1) -> ReplayClock:
        """Advance playback deterministically by `minutes` bars using 4-step intrabar path."""
        if not self._initialized:
            await self.initialize()
        for _ in range(max(1, min(minutes, 60))):
            advanced = await self._advance_one_bar()
            if not advanced:
                self.clock.state = ReplayState.PAUSED
                break
        await self._emit_clock()
        return self.clock

    async def _playback_loop(self) -> None:
        while self._running:
            if self.clock.state != ReplayState.PLAYING:
                await asyncio.sleep(0.15)
                continue
            # 1x = 1m bar over 4s (1s per intrabar step); 5x = 0.2s/step; 10x = 0.1s/step
            step_sleep = max(0.08, 1.0 / float(self.clock.speed))
            ok = await self._advance_one_bar(substep_sleep=step_sleep)
            if not ok:
                self.clock.state = ReplayState.PAUSED
                await self._emit_clock()

    async def _advance_one_bar(self, substep_sleep: float = 0.0) -> bool:
        prev_t = self.clock.current_time
        epoch = self.clock.epoch_id
        nxt_ts = self.repo.find_next_hist_bar_ts(self.clock.active_symbols, prev_t)
        if nxt_ts is None or nxt_ts > self.clock.window_end:
            return False

        # Fetch ONLY the single next minute slice strictly at nxt_ts (no future peek!)
        bar_map: dict[str, Bar] = {}
        for sym in self.clock.active_symbols:
            rows = self.repo.query_hist_bars_window(sym, prev_t, nxt_ts)
            if rows:
                bar_map[sym] = rows[0]

        if not bar_map:
            self.clock.current_time = nxt_ts
            self.clock.session = get_market_session(nxt_ts)
            return True

        # Reset cumulative volume when crossing into a new ET trading day
        if trade_date_et(nxt_ts) != trade_date_et(prev_t):
            for sym, q in self.latest_quotes.items():
                self._prev_close[sym] = q.last_price
                self._cum_vol[sym] = Decimal("0")

        # Advance 4 intrabar steps chronologically across all symbols in sync
        steps_by_sym = {sym: intrabar_four_steps(b) for sym, b in bar_map.items()}
        for step_idx in range(4):
            if epoch != self.clock.epoch_id:
                return False  # Aborted by Seek
            if substep_sleep > 0 and self.clock.state != ReplayState.PLAYING:
                return True

            step_ts = nxt_ts + timedelta(seconds=step_idx * 15)
            self.clock.current_time = step_ts
            self.clock.session = get_market_session(step_ts)

            quotes_out: list[dict] = []
            bars_out: list[dict] = []
            inds_out: list[dict] = []
            touched_accs: dict[str, Account] = {}
            touched_positions: dict[str, Position] = {}

            for sym, b in bar_map.items():
                _, price, v_slice = steps_by_sym[sym][step_idx]
                self._cum_vol[sym] = self._cum_vol.get(sym, Decimal("0")) + v_slice
                q = synthesize_quote_from_price(
                    sym,
                    price,
                    v_slice,
                    self._cum_vol[sym],
                    self._prev_close.get(sym),
                    b.session,
                    step_ts,
                )
                self.latest_quotes[sym] = q

                # Update developing candle (ONLY using prices seen up to step_idx!)
                if step_idx == 0:
                    live_bar = Bar(
                        symbol=sym, timeframe="1m", open=price, high=price, low=price, close=price,
                        volume=v_slice, vwap=price, session=b.session, start_time=b.start_time, is_closed=False
                    )
                elif step_idx < 3:
                    prev_live = self.bar_agg.get_bars(sym, "1m", limit=1)
                    base_b = prev_live[-1] if (prev_live and prev_live[-1].start_time == b.start_time) else b
                    live_bar = Bar(
                        symbol=sym,
                        timeframe="1m",
                        open=base_b.open,
                        high=max(base_b.high, price),
                        low=min(base_b.low, price),
                        close=price,
                        volume=v_slice * (step_idx + 1),
                        vwap=price,
                        session=b.session,
                        start_time=b.start_time,
                        is_closed=False,
                    )
                else:
                    live_bar = b.model_copy(update={"is_closed": True})

                if step_idx < 3:
                    self.bar_agg._current[(sym, "1m")] = live_bar
                else:
                    self.bar_agg.ingest_external_bar(live_bar)
                ind = self.indicators.on_bar(live_bar)

                # Mark portfolio & match orders strictly on current synthetic quote
                for acc in self.portfolio.mark_quote(q):
                    touched_accs[acc.account_id] = acc
                    marked_pos = self.portfolio.get_position(acc.account_id, sym)
                    if marked_pos is not None:
                        touched_positions[f"{acc.account_id}:{sym}"] = marked_pos
                exec_res = self.oms.on_quote(q)
                if exec_res.orders_changed or exec_res.fills:
                    pos_changed = [
                        p for p in (
                            self.portfolio.get_position(f.account_id, f.symbol)
                            for f in exec_res.fills
                        ) if p is not None
                    ]
                    accs_changed = [
                        self.portfolio.get_account(o.account_id)
                        for o in exec_res.orders_changed
                    ]
                    await self.on_exec(
                        exec_res.orders_changed,
                        exec_res.fills,
                        pos_changed,
                        [a for a in accs_changed if a is not None],
                    )
                    for a in accs_changed:
                        if a is not None:
                            touched_accs[a.account_id] = a
                    for p in pos_changed:
                        touched_positions[f"{p.account_id}:{p.symbol}"] = p

                quotes_out.append(q.model_dump(mode="json"))
                bars_out.append(live_bar.model_dump(mode="json"))
                inds_out.append(ind.model_dump(mode="json"))

            await self.on_frame(
                {
                    "type": "replay_tick",
                    "clock": self.clock.model_dump(mode="json"),
                    "quotes": quotes_out,
                    "bars": bars_out,
                    "indicators": inds_out,
                    "accounts": [a.model_dump(mode="json") for a in touched_accs.values()],
                    "positions": [p.model_dump(mode="json") for p in touched_positions.values()],
                }
            )
            if substep_sleep > 0:
                await asyncio.sleep(substep_sleep)

        # Normalize current_time cleanly at bar close minute timestamp
        self.clock.current_time = nxt_ts
        return True

    def get_bars_with_indicators(
        self, symbol: str, limit: int = 180
    ) -> tuple[list[Bar], list[IndicatorSnapshot]]:
        """Strict No-Look-Ahead bar query: never returns bars with start_time > T."""
        bars = [
            b
            for b in self.bar_agg.get_bars(symbol, "1m", limit=limit)
            if b.start_time <= self.clock.current_time
        ]
        inds = self.indicators.compute_series(bars)
        return bars, inds

    async def submit_order(self, req: OrderCreateRequest) -> tuple[Order, list[Fill], list[Position], list[Account]]:
        req_copy = req.model_copy(update={"mode": EngineMode.REPLAY})
        order, res = self.oms.submit_order(req_copy)
        order.mode = EngineMode.REPLAY
        positions = [
            p for p in (self.portfolio.get_position(f.account_id, f.symbol) for f in res.fills) if p is not None
        ]
        accs = [a for a in (self.portfolio.get_account(o.account_id) for o in res.orders_changed) if a is not None]
        await self.on_exec(res.orders_changed, res.fills, positions, accs)
        return order, res.fills, positions, accs

    async def cancel_order(self, order_id: str) -> Order | None:
        order = self.oms.cancel_order(order_id, reason="回放沙盒撤单")
        if order:
            acc = self.portfolio.get_account(order.account_id)
            pos = self.portfolio.get_position(order.account_id, order.symbol)
            await self.on_exec([order], [], [pos] if pos else [], [acc] if acc else [])
        return order

    async def _emit_clock(self) -> None:
        await self.on_frame({"type": "replay_clock", "clock": self.clock.model_dump(mode="json")})
