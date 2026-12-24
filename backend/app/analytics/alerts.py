from __future__ import annotations

from collections import deque
from datetime import datetime, timezone

from app.core.calendar import MarketSession
from app.core.models import (
    AlertEvent,
    AlertRule,
    AlertRuleCreate,
    AlertType,
    IndicatorSnapshot,
    Quote,
)


class AlertEngine:
    """Evaluates real-time price breakout, volume spike, and extended-hours alerts."""

    def __init__(self, max_events: int = 200) -> None:
        self.rules: dict[str, AlertRule] = {}
        self.events: deque[AlertEvent] = deque(maxlen=max_events)

    def add_rule(self, req: AlertRuleCreate) -> AlertRule:
        rule = AlertRule(**req.model_dump())
        rule.symbol = rule.symbol.upper()
        self.rules[rule.rule_id] = rule
        return rule

    def load_rules(self, rules: list[AlertRule]) -> None:
        self.rules = {r.rule_id: r for r in rules}

    def remove_rule(self, rule_id: str) -> bool:
        return self.rules.pop(rule_id, None) is not None

    def list_rules(self) -> list[AlertRule]:
        return list(self.rules.values())

    def list_events(self, limit: int = 50) -> list[AlertEvent]:
        return list(reversed(list(self.events)[-limit:]))

    def _can_fire(self, rule: AlertRule, now: datetime) -> bool:
        if not rule.enabled:
            return False
        if rule.last_triggered_at is None:
            return True
        return (now - rule.last_triggered_at).total_seconds() >= rule.cooldown_seconds

    def _record(
        self, rule: AlertRule, message: str, value: float, session: MarketSession, now: datetime
    ) -> AlertEvent:
        rule.last_triggered_at = now
        evt = AlertEvent(
            rule_id=rule.rule_id,
            symbol=rule.symbol,
            alert_type=rule.alert_type,
            message=message,
            value=round(value, 4),
            threshold=rule.threshold,
            session=session,
            triggered_at=now,
        )
        self.events.append(evt)
        return evt

    def evaluate_quote(self, quote: Quote) -> list[AlertEvent]:
        now = quote.timestamp or datetime.now(timezone.utc)
        price = float(quote.last_price)
        fired: list[AlertEvent] = []
        for rule in self.rules.values():
            if rule.symbol != quote.symbol.upper() or not self._can_fire(rule, now):
                continue
            if rule.alert_type == AlertType.PRICE_ABOVE and price >= rule.threshold:
                fired.append(
                    self._record(
                        rule,
                        f"{quote.symbol} 向上突破 ${rule.threshold:.2f}，当前价 ${price:.2f}",
                        price,
                        quote.session,
                        now,
                    )
                )
            elif rule.alert_type == AlertType.PRICE_BELOW and price <= rule.threshold:
                fired.append(
                    self._record(
                        rule,
                        f"{quote.symbol} 向下跌破 ${rule.threshold:.2f}，当前价 ${price:.2f}",
                        price,
                        quote.session,
                        now,
                    )
                )
            elif rule.alert_type == AlertType.EXTENDED_MOVE_PCT and quote.session in (
                MarketSession.PRE_MARKET,
                MarketSession.AFTER_HOURS,
            ):
                chg_pct = abs(float(quote.change_pct))
                if chg_pct >= rule.threshold:
                    sess_label = "盘前" if quote.session == MarketSession.PRE_MARKET else "盘后"
                    fired.append(
                        self._record(
                            rule,
                            f"{quote.symbol} {sess_label}波动 {float(quote.change_pct):+.2f}%（阈值 ±{rule.threshold:.2f}%）",
                            chg_pct,
                            quote.session,
                            now,
                        )
                    )
        return fired

    def evaluate_indicator(
        self, indicator: IndicatorSnapshot, session: MarketSession = MarketSession.REGULAR
    ) -> list[AlertEvent]:
        if indicator.volume_ratio is None:
            return []
        now = indicator.timestamp or datetime.now(timezone.utc)
        fired: list[AlertEvent] = []
        for rule in self.rules.values():
            if (
                rule.symbol == indicator.symbol.upper()
                and rule.alert_type == AlertType.VOLUME_SPIKE
                and self._can_fire(rule, now)
                and indicator.volume_ratio >= rule.threshold
            ):
                fired.append(
                    self._record(
                        rule,
                        f"{indicator.symbol} 放量异动：量比 {indicator.volume_ratio:.2f}x（阈值 {rule.threshold:.2f}x）",
                        indicator.volume_ratio,
                        session,
                        now,
                    )
                )
        return fired
