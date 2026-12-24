from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Literal

from app.ai.coach import AICoachService
from app.ai.features import build_trade_snapshot
from app.analytics.alerts import AlertEngine
from app.analytics.bar_aggregator import BarAggregator
from app.analytics.indicators import IndicatorEngine
from app.config import Settings
from app.core.calendar import MarketSession, get_market_session, trade_date_et
from app.core.event_bus import EventBus
from app.core.models import (
    Account,
    AccountRiskUpdate,
    AccountType,
    AlertRule,
    AlertRuleCreate,
    AlertType,
    Bar,
    EngineMode,
    Fill,
    IndicatorSnapshot,
    Order,
    OrderCreateRequest,
    Position,
    Quote,
    Trade,
    TradeAnalysisSnapshot,
)
from app.execution.oms import OrderManagementSystem
from app.execution.portfolio import PortfolioManager
from app.market_data import create_market_data_provider
from app.market_data.alpaca_provider import AlpacaMarketDataProvider
from app.market_data.base import MarketDataProvider
from app.replay.history_cache import HistoricalDataCache
from app.replay.replay_engine import ReplaySandbox
from app.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)


def _stamp_order_rr(order: Order, account: Account, ref_price: Decimal | None) -> None:
    if ref_price is None or ref_price <= 0 or order.attach_stop_loss is None:
        return
    risk_ps = abs(ref_price - order.attach_stop_loss)
    if risk_ps <= 0:
        return
    risk_usd = (risk_ps * order.quantity).quantize(Decimal("0.01"))
    order.risk_amount_usd = risk_usd
    if account.nav > 0:
        order.risk_pct_nav = (risk_usd / account.nav * Decimal("100")).quantize(Decimal("0.01"))
    if order.attach_take_profit is not None:
        reward_ps = abs(order.attach_take_profit - ref_price)
        order.risk_reward_ratio = (reward_ps / risk_ps).quantize(Decimal("0.01"))


class TradingSystem:
    """Top-level orchestrator for LIVE monitoring, 7-day REPLAY sandbox, and AI coaching."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.bus = EventBus()
        self.repo = SQLiteRepository(settings.db_file)
        self.bar_agg = BarAggregator()
        self.indicators = IndicatorEngine()
        self.alerts = AlertEngine()
        self.portfolio = PortfolioManager(settings)
        self.oms = OrderManagementSystem(settings, self.portfolio)
        self.latest_quotes: dict[str, Quote] = {}
        self.provider_notice: str | None = None
        self.provider: MarketDataProvider
        self.provider, self.provider_notice = create_market_data_provider(
            settings,
            on_quote=self._handle_quote,
            on_trade=self._handle_trade,
            on_bar=self._handle_external_bar,
        )

        # v2: Historical cache, isolated Replay sandbox & AI Coach
        self.history_cache = HistoricalDataCache(settings, self.repo)
        self.replay = ReplaySandbox(
            settings=settings,
            repo=self.repo,
            cache=self.history_cache,
            on_frame=self._on_replay_frame,
            on_exec=self._on_replay_exec,
        )
        self.ai_coach = AICoachService(settings)
        self._ai_tasks: set[asyncio.Task] = set()
        self._housekeeping_task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        self._running = True
        accounts = self.repo.load_accounts()
        positions = self.repo.load_positions()
        lots = self.repo.load_settlement_lots()
        orders = self.repo.load_orders()
        fills = self.repo.load_fills()
        alert_rules = self.repo.load_alert_rules()
        alert_events = self.repo.load_alert_events(limit=100)

        self.portfolio.load_state(accounts, positions, lots)
        created_accs = self.portfolio.seed_default_accounts()
        for acc in created_accs:
            self.repo.save_account(acc)
            self.repo.append_equity_point(self.portfolio.snapshot_equity(acc.account_id))

        self.oms.load_state(orders, fills)

        if alert_rules:
            self.alerts.load_rules(alert_rules)
        else:
            for sym in self.settings.symbols_list[:3]:
                r = self.alerts.add_rule(
                    AlertRuleCreate(
                        symbol=sym,
                        alert_type=AlertType.VOLUME_SPIKE,
                        threshold=2.5,
                        cooldown_seconds=120,
                        note="默认放量异动告警 (2.5x 20周期均量)",
                    )
                )
                self.repo.save_alert_rule(r)
        for ev in reversed(alert_events):
            self.alerts.events.append(ev)

        symbols = self.settings.symbols_list
        await self.provider.start(symbols)
        await asyncio.gather(*(self._warmup_symbol(s) for s in symbols), return_exceptions=True)

        self._housekeeping_task = asyncio.create_task(self._housekeeping_loop(), name="housekeeping")
        logger.info(
            "TradingSystem started (provider=%s, ai_coach=%s, symbols=%s)",
            self.provider.name,
            self.ai_coach.active_provider,
            symbols,
        )

    async def stop(self) -> None:
        self._running = False
        if self._housekeeping_task:
            self._housekeeping_task.cancel()
            try:
                await self._housekeeping_task
            except asyncio.CancelledError:
                pass
        await self.replay.stop()
        for t in list(self._ai_tasks):
            t.cancel()
        await self.provider.stop()
        for acc in self.portfolio.list_accounts():
            self.repo.save_account(acc)
        for pos in self.portfolio.list_positions():
            self.repo.save_position(pos)
        self.repo.close()

    async def _warmup_symbol(self, symbol: str) -> None:
        for tf in ("1m", "1d"):
            bars = await self.provider.get_historical_bars(symbol, tf, limit=180)
            if bars:
                self.bar_agg.seed_bars(symbol, tf, bars)
                self.indicators.warmup(symbol, tf, bars)

    async def subscribe_symbols(self, symbols: list[str]) -> list[str]:
        clean = [s.strip().upper() for s in symbols if s.strip()]
        await self.provider.subscribe(clean)
        await asyncio.gather(*(self._warmup_symbol(s) for s in clean), return_exceptions=True)
        return sorted(self.provider.subscribed_symbols)

    # ------------------------------------------------------------------
    # Replay callbacks
    # ------------------------------------------------------------------
    async def _on_replay_frame(self, frame: dict) -> None:
        await self.bus.publish("replay.frame", frame)

    async def _on_replay_exec(
        self,
        orders: list[Order],
        fills: list[Fill],
        positions: list[Position],
        accounts: list[Account],
    ) -> None:
        for p in positions:
            p.mode = EngineMode.REPLAY
            acc = self.replay.portfolio.get_account(p.account_id)
            if acc and acc.nav > 0:
                p.exposure_pct_nav = (abs(p.market_value) / acc.nav * Decimal("100")).quantize(Decimal("0.01"))
        await self.bus.publish(
            "replay.frame",
            {
                "type": "replay_exec",
                "clock": self.replay.clock.model_dump(mode="json"),
                "orders": [o.model_dump(mode="json") for o in orders],
                "fills": [f.model_dump(mode="json") for f in fills],
                "positions": [p.model_dump(mode="json") for p in positions],
                "accounts": [a.model_dump(mode="json") for a in accounts],
            },
        )

    # ------------------------------------------------------------------
    # Real-time LIVE Market Data Callbacks
    # ------------------------------------------------------------------
    async def _handle_quote(self, quote: Quote) -> None:
        sym = quote.symbol.upper()
        self.latest_quotes[sym] = quote
        updated_accs = self.portfolio.mark_quote(quote)
        exec_res = self.oms.on_quote(quote)
        await self._persist_and_publish_exec(exec_res)

        fired = self.alerts.evaluate_quote(quote)
        for ev in fired:
            self.repo.save_alert_event(ev)
            await self.bus.publish("alert.triggered", ev)

        await self.bus.publish("quote.l1", quote)
        for acc in updated_accs:
            await self.bus.publish("account.update", acc)

    async def _handle_trade(self, trade: Trade) -> None:
        updates = self.bar_agg.on_trade(trade)
        for bar in updates:
            ind = self.indicators.on_bar(bar)
            await self.bus.publish("bar.update", bar)
            await self.bus.publish("indicator.update", ind)
            if bar.timeframe == "1m":
                fired = self.alerts.evaluate_indicator(ind, session=bar.session)
                for ev in fired:
                    self.repo.save_alert_event(ev)
                    await self.bus.publish("alert.triggered", ev)

    async def _handle_external_bar(self, bar: Bar) -> None:
        ingested = self.bar_agg.ingest_external_bar(bar)
        ind = self.indicators.on_bar(ingested)
        await self.bus.publish("bar.update", ingested)
        await self.bus.publish("indicator.update", ind)

    async def _persist_and_publish_exec(self, exec_res) -> None:
        touched_accs: set[str] = set()
        touched_syms: set[tuple[str, str]] = set()
        for o in exec_res.orders_changed:
            self.repo.save_order(o)
            touched_accs.add(o.account_id)
            touched_syms.add((o.account_id, o.symbol))
            await self.bus.publish("order.state", o)
        for f in exec_res.fills:
            self.repo.save_fill(f)
            touched_accs.add(f.account_id)
            touched_syms.add((f.account_id, f.symbol))
            await self.bus.publish("fill.executed", f)
        for lot in exec_res.settlement_lots:
            self.repo.save_settlement_lot(lot)
        for aid, sym in touched_syms:
            pos = self.portfolio.get_position(aid, sym)
            if pos:
                acc = self.portfolio.get_account(aid)
                if acc and acc.nav > 0:
                    pos.exposure_pct_nav = (abs(pos.market_value) / acc.nav * Decimal("100")).quantize(Decimal("0.01"))
                self.repo.save_position(pos)
                await self.bus.publish("position.update", pos)
        for aid in touched_accs:
            acc = self.portfolio.get_account(aid)
            if acc:
                self.repo.save_account(acc)
                await self.bus.publish("account.update", acc)

    # ------------------------------------------------------------------
    # AI Evaluation Dispatch (Async, non-blocking, strictly <= T)
    # ------------------------------------------------------------------
    async def _schedule_ai_evaluation(
        self,
        *,
        mode: EngineMode,
        order: Order,
        fill: Fill | None,
        qty_before: Decimal,
    ) -> None:
        if order.source_tag in ("BRACKET",):
            return
        if mode == EngineMode.REPLAY:
            acc = self.replay.portfolio.get_account(order.account_id)
            pos_after = self.replay.portfolio.get_position(order.account_id, order.symbol)
            quote = self.replay.latest_quotes.get(order.symbol)
            t = self.replay.clock.current_time
            bars_le_t, inds_le_t = self.replay.get_bars_with_indicators(order.symbol, limit=80)
            epoch_id = self.replay.clock.epoch_id
        else:
            acc = self.portfolio.get_account(order.account_id)
            pos_after = self.portfolio.get_position(order.account_id, order.symbol)
            quote = self.latest_quotes.get(order.symbol)
            if not quote:
                return
            t = quote.timestamp
            bars_le_t, inds_le_t = self.get_bars_with_indicators(order.symbol, timeframe="1m", limit=80)
            epoch_id = 0

        if not acc or not quote:
            return

        snap = build_trade_snapshot(
            mode=mode,
            epoch_id=epoch_id,
            account=acc,
            order=order,
            fill=fill,
            quote=quote,
            bars_le_t=bars_le_t,
            indicators_le_t=inds_le_t,
            qty_before=qty_before,
            position_after=pos_after,
            timestamp_t=t,
        )
        self.repo.save_trade_evaluation(snap)
        await self.bus.publish("ai.evaluation", snap)

        async def _run_eval() -> None:
            try:
                done_snap = await self.ai_coach.evaluate(snap)
                self.repo.save_trade_evaluation(done_snap)
                await self.bus.publish("ai.evaluation", done_snap)
            except Exception as exc:
                snap.status = "ERROR"
                snap.error_message = str(exc)
                self.repo.save_trade_evaluation(snap)
                await self.bus.publish("ai.evaluation", snap)

        task = asyncio.create_task(_run_eval(), name=f"ai_eval_{snap.snapshot_id}")
        self._ai_tasks.add(task)
        task.add_done_callback(self._ai_tasks.discard)

    # ------------------------------------------------------------------
    # Dual-Mode Order Commands
    # ------------------------------------------------------------------
    def _resolve_mode(self, mode: EngineMode | str | None, account_id: str | None = None) -> EngineMode:
        if account_id and account_id.startswith("acc_replay_"):
            return EngineMode.REPLAY
        if isinstance(mode, EngineMode):
            return mode
        if isinstance(mode, str) and mode.upper() == "REPLAY":
            return EngineMode.REPLAY
        return EngineMode.LIVE

    async def submit_order(self, req: OrderCreateRequest) -> Order:
        mode = self._resolve_mode(req.mode, req.account_id)
        if mode == EngineMode.REPLAY:
            pos_before = self.replay.portfolio.get_position(req.account_id, req.symbol)
            qty_before = pos_before.quantity if pos_before else Decimal("0")
            quote = self.replay.latest_quotes.get(req.symbol.upper())
            order, fills, _, accs = await self.replay.submit_order(req)
            if accs and quote:
                _stamp_order_rr(order, accs[0], order.avg_fill_price or order.limit_price or quote.last_price)
            if order.status.value != "REJECTED":
                await self._schedule_ai_evaluation(
                    mode=EngineMode.REPLAY,
                    order=order,
                    fill=fills[-1] if fills else None,
                    qty_before=qty_before,
                )
            return order

        pos_before = self.portfolio.get_position(req.account_id, req.symbol)
        qty_before = pos_before.quantity if pos_before else Decimal("0")
        order, res = self.oms.submit_order(req)
        acc = self.portfolio.get_account(req.account_id)
        quote = self.latest_quotes.get(req.symbol.upper())
        if acc and quote:
            _stamp_order_rr(order, acc, order.avg_fill_price or order.limit_price or quote.last_price)
        await self._persist_and_publish_exec(res)
        if order.status.value != "REJECTED":
            await self._schedule_ai_evaluation(
                mode=EngineMode.LIVE,
                order=order,
                fill=res.fills[-1] if res.fills else None,
                qty_before=qty_before,
            )
        return order

    async def cancel_order(self, order_id: str, mode: EngineMode = EngineMode.LIVE) -> Order | None:
        if mode == EngineMode.REPLAY or order_id in self.replay.oms.orders:
            return await self.replay.cancel_order(order_id)
        order = self.oms.cancel_order(order_id, reason="用户主动撤单")
        if order:
            self.repo.save_order(order)
            acc = self.portfolio.get_account(order.account_id)
            if acc:
                self.repo.save_account(acc)
                await self.bus.publish("account.update", acc)
            pos = self.portfolio.get_position(order.account_id, order.symbol)
            if pos:
                self.repo.save_position(pos)
                await self.bus.publish("position.update", pos)
            await self.bus.publish("order.state", order)
        return order

    async def update_account_risk(self, account_id: str, upd: AccountRiskUpdate) -> Account | None:
        is_replay = account_id.startswith("acc_replay_")
        pm = self.replay.portfolio if is_replay else self.portfolio
        acc = pm.get_account(account_id)
        if not acc:
            return None
        if upd.max_position_pct is not None:
            acc.max_position_pct = upd.max_position_pct
        if "auto_stop_loss_pct" in upd.model_fields_set:
            acc.auto_stop_loss_pct = upd.auto_stop_loss_pct
        pm.recalculate_account(account_id)
        if not is_replay:
            self.repo.save_account(acc)
            await self.bus.publish("account.update", acc)
        return acc

    async def update_position_stop_loss(
        self, account_id: str, symbol: str, stop_loss_price: Decimal | None
    ) -> Position | None:
        is_replay = account_id.startswith("acc_replay_")
        pm = self.replay.portfolio if is_replay else self.portfolio
        pos = pm.get_position(account_id, symbol)
        if not pos or pos.quantity == 0:
            return None
        pos.stop_loss_price = stop_loss_price
        if not is_replay:
            self.repo.save_position(pos)
            await self.bus.publish("position.update", pos)
        return pos

    async def reset_account(self, account_id: str) -> Account | None:
        if account_id.startswith("acc_replay_"):
            await self.replay.seek(self.replay.clock.current_time, reset_portfolio=True)
            return self.replay.portfolio.get_account(account_id)
        acc = self.portfolio.get_account(account_id)
        if not acc:
            return None
        acc_type = acc.account_type
        acc_name = acc.name
        cap = self.settings.initial_cash_usd.quantize(Decimal("0.01"))
        self.repo.reset_account_data(account_id)
        self.portfolio.positions = {k: v for k, v in self.portfolio.positions.items() if k[0] != account_id}
        self.portfolio.settlement_lots = [l for l in self.portfolio.settlement_lots if l.account_id != account_id]
        self.oms.orders = {k: v for k, v in self.oms.orders.items() if v.account_id != account_id}
        self.oms.fills = [f for f in self.oms.fills if f.account_id != account_id]
        bp = cap if acc_type == AccountType.CASH else (cap / self.settings.margin_initial_req).quantize(Decimal("0.01"))
        new_acc = Account(
            account_id=account_id,
            name=acc_name,
            account_type=acc_type,
            settled_cash=cap,
            initial_capital=cap,
            nav=cap,
            high_water_mark=cap,
            buying_power=bp,
            max_position_pct=self.settings.default_max_position_pct,
        )
        self.portfolio.accounts[account_id] = new_acc
        self.repo.save_account(new_acc)
        self.repo.append_equity_point(self.portfolio.snapshot_equity(account_id))
        await self.bus.publish("account.update", new_acc)
        return new_acc

    def get_bars_with_indicators(
        self,
        symbol: str,
        timeframe: Literal["1m", "1d"] = "1m",
        limit: int = 180,
        mode: EngineMode = EngineMode.LIVE,
    ) -> tuple[list[Bar], list[IndicatorSnapshot]]:
        if mode == EngineMode.REPLAY:
            return self.replay.get_bars_with_indicators(symbol, limit=limit)
        bars = self.bar_agg.get_bars(symbol, timeframe, limit=limit)
        inds = self.indicators.compute_series(bars)
        return bars, inds

    def add_alert_rule(self, req: AlertRuleCreate) -> AlertRule:
        rule = self.alerts.add_rule(req)
        self.repo.save_alert_rule(rule)
        return rule

    def remove_alert_rule(self, rule_id: str) -> bool:
        ok = self.alerts.remove_rule(rule_id)
        if ok:
            self.repo.delete_alert_rule(rule_id)
        return ok

    def market_status(self) -> dict:
        st = self.provider.status()
        st["configured_provider"] = self.settings.market_data_provider
        st["resolved_provider"] = self.settings.resolved_provider
        st["alpaca_feed"] = self.settings.alpaca_feed if self.provider.name == "alpaca" else None
        st["session"] = get_market_session().value
        st["trade_date_et"] = trade_date_et().isoformat()
        st["notice"] = self.provider_notice
        st["ai_coach_provider"] = self.ai_coach.active_provider
        st["gemini_model"] = self.settings.gemini_model if self.ai_coach.active_provider == "gemini" else None
        return st

    async def test_alpaca_paper_account(self) -> dict:
        if isinstance(self.provider, AlpacaMarketDataProvider):
            return await self.provider.test_paper_trading_auth()
        if self.settings.alpaca_api_key and self.settings.alpaca_api_secret:
            tmp = AlpacaMarketDataProvider(self.settings, self._handle_quote, self._handle_trade, self._handle_external_bar)
            return await tmp.test_paper_trading_auth()
        return {"ok": False, "error": "未配置 ALPACA_API_KEY / ALPACA_API_SECRET"}

    async def _housekeeping_loop(self) -> None:
        last_session = get_market_session()
        while self._running:
            await asyncio.sleep(30)
            try:
                settled = self.portfolio.settle_due_lots()
                for lot in settled:
                    self.repo.save_settlement_lot(lot)
                    acc = self.portfolio.get_account(lot.account_id)
                    if acc:
                        self.repo.save_account(acc)
                        await self.bus.publish("account.update", acc)

                cur_session = get_market_session()
                if last_session == MarketSession.REGULAR and cur_session == MarketSession.AFTER_HOURS:
                    for o in self.oms.expire_day_orders(include_extended=False):
                        self.repo.save_order(o)
                        await self.bus.publish("order.state", o)
                elif last_session == MarketSession.AFTER_HOURS and cur_session == MarketSession.CLOSED:
                    for o in self.oms.expire_day_orders(include_extended=True):
                        self.repo.save_order(o)
                        await self.bus.publish("order.state", o)
                last_session = cur_session

                for acc in self.portfolio.list_accounts():
                    pt = self.portfolio.snapshot_equity(acc.account_id)
                    self.repo.append_equity_point(pt)
                    self.repo.save_account(acc)
                    await self.bus.publish("portfolio.nav", pt)
            except Exception:
                logger.exception("Housekeeping loop error")
