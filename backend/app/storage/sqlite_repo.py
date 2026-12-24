from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from app.core.calendar import MarketSession
from app.core.models import (
    Account,
    AlertEvent,
    AlertRule,
    Bar,
    EngineMode,
    EquityPoint,
    Fill,
    Order,
    Position,
    SettlementLot,
    TradeAnalysisSnapshot,
)


class SQLiteRepository:
    """Single-file SQLite WAL ledger repository with JSON-serialized Pydantic records."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                account_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS positions (
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (account_id, symbol)
            );
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                status TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS fills (
                fill_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                executed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settlement_lots (
                lot_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                settle_date TEXT NOT NULL,
                settled INTEGER NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS equity_curve (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_eq_acc_ts ON equity_curve(account_id, timestamp);
            CREATE TABLE IF NOT EXISTS alert_rules (
                rule_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS alert_events (
                event_id TEXT PRIMARY KEY,
                triggered_at TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS hist_bars_1m (
                symbol TEXT NOT NULL,
                ts_utc TEXT NOT NULL,
                open TEXT NOT NULL,
                high TEXT NOT NULL,
                low TEXT NOT NULL,
                close TEXT NOT NULL,
                volume TEXT NOT NULL,
                vwap TEXT,
                session TEXT NOT NULL,
                source TEXT NOT NULL,
                PRIMARY KEY (symbol, ts_utc)
            );
            CREATE INDEX IF NOT EXISTS idx_hist_bars_ts ON hist_bars_1m(ts_utc);
            CREATE TABLE IF NOT EXISTS hist_sync_state (
                symbol TEXT PRIMARY KEY,
                window_start TEXT NOT NULL,
                window_end TEXT NOT NULL,
                source TEXT NOT NULL,
                bar_count INTEGER NOT NULL,
                synced_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trade_evaluations (
                snapshot_id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_eval_mode_ts ON trade_evaluations(mode, timestamp DESC);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # Accounts
    def save_account(self, acc: Account) -> None:
        self._conn.execute(
            """
            INSERT INTO accounts(account_id, payload, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                payload=excluded.payload,
                updated_at=excluded.updated_at
            """,
            (acc.account_id, acc.model_dump_json(), acc.updated_at.isoformat()),
        )
        self._conn.commit()

    def load_accounts(self) -> list[Account]:
        rows = self._conn.execute("SELECT payload FROM accounts ORDER BY account_id").fetchall()
        return [Account.model_validate_json(r[0]) for r in rows]

    # Positions
    def save_position(self, pos: Position) -> None:
        if pos.quantity == 0:
            self._conn.execute(
                "DELETE FROM positions WHERE account_id=? AND symbol=?",
                (pos.account_id, pos.symbol.upper()),
            )
        else:
            self._conn.execute(
                """
                INSERT INTO positions(account_id, symbol, payload, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(account_id, symbol) DO UPDATE SET
                    payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (pos.account_id, pos.symbol.upper(), pos.model_dump_json(), pos.updated_at.isoformat()),
            )
        self._conn.commit()

    def load_positions(self) -> list[Position]:
        rows = self._conn.execute("SELECT payload FROM positions").fetchall()
        return [Position.model_validate_json(r[0]) for r in rows]

    # Orders
    def save_order(self, order: Order) -> None:
        self._conn.execute(
            """
            INSERT INTO orders(order_id, account_id, symbol, status, payload, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_id) DO UPDATE SET
                status=excluded.status,
                payload=excluded.payload,
                updated_at=excluded.updated_at
            """,
            (
                order.order_id,
                order.account_id,
                order.symbol.upper(),
                order.status.value,
                order.model_dump_json(),
                order.created_at.isoformat(),
                order.updated_at.isoformat(),
            ),
        )
        self._conn.commit()

    def load_orders(self) -> list[Order]:
        rows = self._conn.execute("SELECT payload FROM orders ORDER BY created_at DESC").fetchall()
        return [Order.model_validate_json(r[0]) for r in rows]

    # Fills
    def save_fill(self, fill: Fill) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO fills(fill_id, order_id, account_id, payload, executed_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (fill.fill_id, fill.order_id, fill.account_id, fill.model_dump_json(), fill.executed_at.isoformat()),
        )
        self._conn.commit()

    def load_fills(self) -> list[Fill]:
        rows = self._conn.execute("SELECT payload FROM fills ORDER BY executed_at ASC").fetchall()
        return [Fill.model_validate_json(r[0]) for r in rows]

    # Settlement Lots
    def save_settlement_lot(self, lot: SettlementLot) -> None:
        self._conn.execute(
            """
            INSERT INTO settlement_lots(lot_id, account_id, settle_date, settled, payload)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(lot_id) DO UPDATE SET
                settled=excluded.settled,
                payload=excluded.payload
            """,
            (lot.lot_id, lot.account_id, lot.settle_date.isoformat(), 1 if lot.settled else 0, lot.model_dump_json()),
        )
        self._conn.commit()

    def load_settlement_lots(self) -> list[SettlementLot]:
        rows = self._conn.execute("SELECT payload FROM settlement_lots").fetchall()
        return [SettlementLot.model_validate_json(r[0]) for r in rows]

    # Equity Curve
    def append_equity_point(self, pt: EquityPoint) -> None:
        self._conn.execute(
            "INSERT INTO equity_curve(account_id, timestamp, payload) VALUES (?, ?, ?)",
            (pt.account_id, pt.timestamp.isoformat(), pt.model_dump_json()),
        )
        self._conn.commit()

    def load_equity_curve(self, account_id: str, limit: int = 300) -> list[EquityPoint]:
        rows = self._conn.execute(
            """
            SELECT payload FROM (
                SELECT id, payload FROM equity_curve
                WHERE account_id=? ORDER BY id DESC LIMIT ?
            ) ORDER BY id ASC
            """,
            (account_id, limit),
        ).fetchall()
        return [EquityPoint.model_validate_json(r[0]) for r in rows]

    # Alerts
    def save_alert_rule(self, rule: AlertRule) -> None:
        self._conn.execute(
            """
            INSERT INTO alert_rules(rule_id, symbol, payload)
            VALUES (?, ?, ?)
            ON CONFLICT(rule_id) DO UPDATE SET
                symbol=excluded.symbol,
                payload=excluded.payload
            """,
            (rule.rule_id, rule.symbol.upper(), rule.model_dump_json()),
        )
        self._conn.commit()

    def delete_alert_rule(self, rule_id: str) -> None:
        self._conn.execute("DELETE FROM alert_rules WHERE rule_id=?", (rule_id,))
        self._conn.commit()

    def load_alert_rules(self) -> list[AlertRule]:
        rows = self._conn.execute("SELECT payload FROM alert_rules").fetchall()
        return [AlertRule.model_validate_json(r[0]) for r in rows]

    def save_alert_event(self, event: AlertEvent) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO alert_events(event_id, triggered_at, payload) VALUES (?, ?, ?)",
            (event.event_id, event.triggered_at.isoformat(), event.model_dump_json()),
        )
        self._conn.commit()

    def load_alert_events(self, limit: int = 100) -> list[AlertEvent]:
        rows = self._conn.execute(
            "SELECT payload FROM alert_events ORDER BY triggered_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [AlertEvent.model_validate_json(r[0]) for r in rows]

    def reset_account_data(self, account_id: str) -> None:
        self._conn.execute("DELETE FROM positions WHERE account_id=?", (account_id,))
        self._conn.execute("DELETE FROM orders WHERE account_id=?", (account_id,))
        self._conn.execute("DELETE FROM fills WHERE account_id=?", (account_id,))
        self._conn.execute("DELETE FROM settlement_lots WHERE account_id=?", (account_id,))
        self._conn.execute("DELETE FROM equity_curve WHERE account_id=?", (account_id,))
        self._conn.execute("DELETE FROM trade_evaluations WHERE account_id=?", (account_id,))
        self._conn.commit()

    # ------------------------------------------------------------------
    # Historical 1m Bars Cache (Strictly partitioned by ts_utc <= T)
    # ------------------------------------------------------------------
    def upsert_hist_bars(self, bars: list[Bar], source: str = "alpaca") -> int:
        if not bars:
            return 0
        rows = [
            (
                b.symbol.upper(),
                b.start_time.astimezone(timezone.utc).isoformat(),
                format(b.open, "f"),
                format(b.high, "f"),
                format(b.low, "f"),
                format(b.close, "f"),
                format(b.volume, "f"),
                format(b.vwap, "f") if b.vwap is not None else None,
                b.session.value,
                source,
            )
            for b in bars
        ]
        self._conn.executemany(
            """
            INSERT INTO hist_bars_1m(symbol, ts_utc, open, high, low, close, volume, vwap, session, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, ts_utc) DO UPDATE SET
                open=excluded.open,
                high=excluded.high,
                low=excluded.low,
                close=excluded.close,
                volume=excluded.volume,
                vwap=excluded.vwap,
                session=excluded.session,
                source=excluded.source
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def save_hist_sync_state(
        self, symbol: str, window_start: datetime, window_end: datetime, source: str, bar_count: int
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO hist_sync_state(symbol, window_start, window_end, source, bar_count, synced_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                window_start=excluded.window_start,
                window_end=excluded.window_end,
                source=excluded.source,
                bar_count=excluded.bar_count,
                synced_at=excluded.synced_at
            """,
            (
                symbol.upper(),
                window_start.astimezone(timezone.utc).isoformat(),
                window_end.astimezone(timezone.utc).isoformat(),
                source,
                bar_count,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()

    def get_hist_sync_state(self, symbol: str) -> dict | None:
        row = self._conn.execute(
            "SELECT symbol, window_start, window_end, source, bar_count, synced_at FROM hist_sync_state WHERE symbol=?",
            (symbol.upper(),),
        ).fetchone()
        if not row:
            return None
        return {
            "symbol": row[0],
            "window_start": row[1],
            "window_end": row[2],
            "source": row[3],
            "bar_count": row[4],
            "synced_at": row[5],
        }

    def query_hist_bars_le(
        self, symbol: str, start_utc: datetime, end_utc: datetime, limit: int | None = None
    ) -> list[Bar]:
        """Strict No-Look-Ahead query: ONLY returns bars with start_utc <= ts_utc <= end_utc."""
        s = start_utc.astimezone(timezone.utc).isoformat()
        e = end_utc.astimezone(timezone.utc).isoformat()
        if limit is not None:
            rows = self._conn.execute(
                """
                SELECT symbol, ts_utc, open, high, low, close, volume, vwap, session FROM (
                    SELECT * FROM hist_bars_1m
                    WHERE symbol=? AND ts_utc >= ? AND ts_utc <= ?
                    ORDER BY ts_utc DESC LIMIT ?
                ) ORDER BY ts_utc ASC
                """,
                (symbol.upper(), s, e, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT symbol, ts_utc, open, high, low, close, volume, vwap, session
                FROM hist_bars_1m
                WHERE symbol=? AND ts_utc >= ? AND ts_utc <= ?
                ORDER BY ts_utc ASC
                """,
                (symbol.upper(), s, e),
            ).fetchall()
        return [
            Bar(
                symbol=r[0],
                timeframe="1m",
                start_time=datetime.fromisoformat(r[1]).astimezone(timezone.utc),
                open=Decimal(r[2]),
                high=Decimal(r[3]),
                low=Decimal(r[4]),
                close=Decimal(r[5]),
                volume=Decimal(r[6]),
                vwap=Decimal(r[7]) if r[7] is not None else None,
                session=MarketSession(r[8]),
                is_closed=True,
            )
            for r in rows
        ]

    def query_hist_bars_window(
        self, symbol: str, after_exclusive_utc: datetime, end_inclusive_utc: datetime
    ) -> list[Bar]:
        """Return bars strictly inside (after_exclusive_utc, end_inclusive_utc] for playback advancement."""
        a = after_exclusive_utc.astimezone(timezone.utc).isoformat()
        e = end_inclusive_utc.astimezone(timezone.utc).isoformat()
        rows = self._conn.execute(
            """
            SELECT symbol, ts_utc, open, high, low, close, volume, vwap, session
            FROM hist_bars_1m
            WHERE symbol=? AND ts_utc > ? AND ts_utc <= ?
            ORDER BY ts_utc ASC
            """,
            (symbol.upper(), a, e),
        ).fetchall()
        return [
            Bar(
                symbol=r[0],
                timeframe="1m",
                start_time=datetime.fromisoformat(r[1]).astimezone(timezone.utc),
                open=Decimal(r[2]),
                high=Decimal(r[3]),
                low=Decimal(r[4]),
                close=Decimal(r[5]),
                volume=Decimal(r[6]),
                vwap=Decimal(r[7]) if r[7] is not None else None,
                session=MarketSession(r[8]),
                is_closed=True,
            )
            for r in rows
        ]

    def prune_old_hist_bars(self, cutoff_utc: datetime) -> None:
        self._conn.execute(
            "DELETE FROM hist_bars_1m WHERE ts_utc < ?",
            (cutoff_utc.astimezone(timezone.utc).isoformat(),),
        )
        self._conn.commit()

    def get_hist_bar_bounds(self, symbols: list[str]) -> tuple[datetime | None, datetime | None]:
        if not symbols:
            return None, None
        placeholders = ",".join("?" for _ in symbols)
        row = self._conn.execute(
            f"SELECT MIN(ts_utc), MAX(ts_utc) FROM hist_bars_1m WHERE symbol IN ({placeholders})",
            [s.upper() for s in symbols],
        ).fetchone()
        if not row or not row[0] or not row[1]:
            return None, None
        return (
            datetime.fromisoformat(row[0]).astimezone(timezone.utc),
            datetime.fromisoformat(row[1]).astimezone(timezone.utc),
        )

    def find_next_hist_bar_ts(self, symbols: list[str], after_utc: datetime) -> datetime | None:
        if not symbols:
            return None
        placeholders = ",".join("?" for _ in symbols)
        row = self._conn.execute(
            f"SELECT MIN(ts_utc) FROM hist_bars_1m WHERE symbol IN ({placeholders}) AND ts_utc > ?",
            [*[s.upper() for s in symbols], after_utc.astimezone(timezone.utc).isoformat()],
        ).fetchone()
        if not row or not row[0]:
            return None
        return datetime.fromisoformat(row[0]).astimezone(timezone.utc)

    # ------------------------------------------------------------------
    # AI Trade Evaluations
    # ------------------------------------------------------------------
    def save_trade_evaluation(self, snap: TradeAnalysisSnapshot) -> None:
        self._conn.execute(
            """
            INSERT INTO trade_evaluations(snapshot_id, mode, account_id, symbol, timestamp, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_id) DO UPDATE SET
                payload=excluded.payload
            """,
            (
                snap.snapshot_id,
                snap.mode.value,
                snap.account_id,
                snap.symbol.upper(),
                snap.timestamp.astimezone(timezone.utc).isoformat(),
                snap.model_dump_json(),
            ),
        )
        self._conn.commit()

    def load_trade_evaluations(
        self, mode: EngineMode | None = None, account_id: str | None = None, limit: int = 50
    ) -> list[TradeAnalysisSnapshot]:
        clauses: list[str] = []
        params: list = []
        if mode is not None:
            clauses.append("mode=?")
            params.append(mode.value)
        if account_id is not None:
            clauses.append("account_id=?")
            params.append(account_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT payload FROM trade_evaluations {where} ORDER BY timestamp DESC LIMIT ?",
            params,
        ).fetchall()
        return [TradeAnalysisSnapshot.model_validate_json(r[0]) for r in rows]
