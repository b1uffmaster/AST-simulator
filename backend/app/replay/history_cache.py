from __future__ import annotations

import logging
import math
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

import httpx

from app.config import Settings
from app.core.calendar import MarketSession, get_market_session, is_trading_day, to_et
from app.core.models import Bar
from app.market_data.alpaca_provider import _parse_ts
from app.market_data.mock_provider import _BASE_PRICES
from app.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)
_TWO_DP = Decimal("0.01")


def _q(val: float) -> Decimal:
    return Decimal(str(round(val, 2))).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


class HistoricalDataCache:
    """Fetches & caches past 7+warmup days of 1m OHLCV bars in SQLite.

    Uses Alpaca Data v2 REST when credentials are configured, with automatic
    synthetic fallback so Time-Travel Replay works offline or without API keys.
    """

    def __init__(self, settings: Settings, repo: SQLiteRepository) -> None:
        self.settings = settings
        self.repo = repo

    async def ensure_symbols_cached(
        self, symbols: list[str], *, force_refresh: bool = False
    ) -> dict[str, dict]:
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        fetch_days = self.settings.replay_window_days + self.settings.replay_warmup_days
        start = now - timedelta(days=fetch_days)
        results: dict[str, dict] = {}

        # Prune stale history beyond retention buffer
        self.repo.prune_old_hist_bars(now - timedelta(days=fetch_days + 3))

        for raw in symbols:
            sym = raw.strip().upper()
            if not sym:
                continue
            state = self.repo.get_hist_sync_state(sym)
            fresh = False
            if state and not force_refresh:
                try:
                    synced_at = datetime.fromisoformat(state["synced_at"]).astimezone(timezone.utc)
                    # Consider cache fresh for 5 minutes
                    if (now - synced_at).total_seconds() < 300 and state["bar_count"] > 50:
                        fresh = True
                except Exception:
                    fresh = False

            if fresh and state:
                results[sym] = state
                continue

            bars: list[Bar] = []
            source = "synthetic_replay"
            if self.settings.alpaca_api_key and self.settings.alpaca_api_secret:
                bars = await self._fetch_alpaca_1m_bars(sym, start, now)
                if bars:
                    source = f"alpaca_{self.settings.alpaca_feed}"

            if not bars:
                bars = self._generate_synthetic_history(sym, start, now)
                source = "synthetic_replay"

            count = self.repo.upsert_hist_bars(bars, source=source)
            self.repo.save_hist_sync_state(sym, start, now, source, count)
            results[sym] = self.repo.get_hist_sync_state(sym) or {
                "symbol": sym,
                "source": source,
                "bar_count": count,
            }
            logger.info("Cached %d 1m bars for %s (source=%s)", count, sym, source)

        return results

    async def _fetch_alpaca_1m_bars(
        self, symbol: str, start: datetime, end: datetime
    ) -> list[Bar]:
        headers = {
            "APCA-API-KEY-ID": self.settings.alpaca_api_key,
            "APCA-API-SECRET-KEY": self.settings.alpaca_api_secret,
        }
        # Avoid 15m SIP delay error on free tier when feed=sip
        query_end = end
        bars: list[Bar] = []
        page_token: str | None = None
        max_pages = 12

        try:
            async with httpx.AsyncClient(
                base_url=self.settings.alpaca_data_rest_url,
                headers=headers,
                timeout=20.0,
            ) as client:
                for _ in range(max_pages):
                    params: dict = {
                        "timeframe": "1Min",
                        "start": start.isoformat().replace("+00:00", "Z"),
                        "end": query_end.isoformat().replace("+00:00", "Z"),
                        "limit": 10000,
                        "adjustment": "split",
                        "feed": self.settings.alpaca_feed,
                        "sort": "asc",
                    }
                    if page_token:
                        params["page_token"] = page_token
                    resp = await client.get(f"/v2/stocks/{symbol}/bars", params=params)
                    if resp.status_code != 200:
                        logger.warning(
                            "Alpaca hist bars HTTP %s for %s: %s",
                            resp.status_code,
                            symbol,
                            resp.text[:200],
                        )
                        break
                    data = resp.json()
                    for b in data.get("bars") or []:
                        ts = _parse_ts(b.get("t"))
                        bars.append(
                            Bar(
                                symbol=symbol,
                                timeframe="1m",
                                open=Decimal(str(b["o"])),
                                high=Decimal(str(b["h"])),
                                low=Decimal(str(b["l"])),
                                close=Decimal(str(b["c"])),
                                volume=Decimal(str(b["v"])),
                                vwap=Decimal(str(b["vw"])) if b.get("vw") is not None else None,
                                session=get_market_session(ts),
                                start_time=ts,
                                is_closed=True,
                            )
                        )
                    page_token = data.get("next_page_token")
                    if not page_token:
                        break
        except Exception:
            logger.exception("Error fetching Alpaca 1m history for %s", symbol)
        return bars

    def _generate_synthetic_history(
        self, symbol: str, start: datetime, end: datetime
    ) -> list[Bar]:
        """Generate realistic multi-day 1m OHLCV bars covering RTH (09:30-16:00 ET)
        plus sample pre/after-hours activity for offline replay."""
        rng = random.Random(hash(symbol) & 0xFFFFFFFF)
        price = _BASE_PRICES.get(symbol, round(80 + rng.random() * 260, 2))
        cur = start.replace(second=0, microsecond=0)
        bars: list[Bar] = []

        while cur <= end:
            et = to_et(cur)
            if is_trading_day(et.date()):
                sess = get_market_session(cur)
                if sess == MarketSession.REGULAR:
                    sigma = 0.0014
                    base_vol = rng.uniform(22000, 95000)
                elif sess in (MarketSession.PRE_MARKET, MarketSession.AFTER_HOURS):
                    # Sparse extended hours bars (every 2 minutes)
                    if cur.minute % 2 != 0:
                        cur += timedelta(minutes=1)
                        continue
                    sigma = 0.0018
                    base_vol = rng.uniform(2500, 14000)
                else:
                    cur += timedelta(minutes=1)
                    continue

                o = price
                ret = rng.gauss(0.0, sigma)
                # Occasional momentum breakout bar for interesting AI coaching cases
                if rng.random() < 0.015:
                    ret *= rng.uniform(2.5, 4.0)
                    base_vol *= rng.uniform(2.4, 4.5)
                c = max(1.0, o * math.exp(ret))
                hi = max(o, c) * (1 + abs(rng.gauss(0, sigma * 0.6)))
                lo = min(o, c) * max(0.01, 1 - abs(rng.gauss(0, sigma * 0.6)))
                vw = (o + hi + lo + c) / 4.0
                bars.append(
                    Bar(
                        symbol=symbol,
                        timeframe="1m",
                        open=_q(o),
                        high=_q(hi),
                        low=_q(lo),
                        close=_q(c),
                        volume=Decimal(str(int(base_vol))),
                        vwap=_q(vw),
                        session=sess,
                        start_time=cur,
                        is_closed=True,
                    )
                )
                price = c
            cur += timedelta(minutes=1)
        return bars
