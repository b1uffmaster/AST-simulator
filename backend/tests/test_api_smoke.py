from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_rest_and_ws_smoke(tmp_path: Path):
    cfg = Settings(
        market_data_provider="mock",
        database_path=str(tmp_path / "smoke.db"),
        allow_market_order_off_hours=True,
        default_symbols="AAPL,NVDA",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        accs = client.get("/api/accounts").json()
        assert len(accs) == 2

        bars = client.get("/api/bars/AAPL?timeframe=1m&limit=60").json()
        assert len(bars["bars"]) >= 30
        assert len(bars["indicators"]) == len(bars["bars"])

        with client.websocket_connect("/ws/stream") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"
            assert len(snap["accounts"]) == 2


def test_replay_rest_ws_and_ai_status_are_wired(tmp_path: Path):
    cfg = Settings(
        market_data_provider="mock",
        database_path=str(tmp_path / "replay-api.db"),
        default_symbols="AAPL",
        replay_window_days=1,
        replay_warmup_days=1,
        ai_coach_provider="rule_based",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        initialized = client.post("/api/replay/init", json={"symbols": ["AAPL"]})
        assert initialized.status_code == 200
        clock = initialized.json()
        assert clock["active_symbols"] == ["AAPL"]
        assert clock["data_source"] != "unloaded"

        accounts = client.get("/api/accounts?mode=REPLAY").json()
        assert {a["account_id"] for a in accounts} == {"acc_replay_cash", "acc_replay_margin"}
        replay_bars = client.get("/api/bars/AAPL?mode=REPLAY&timeframe=1m&limit=30").json()
        assert replay_bars["mode"] == "REPLAY"
        assert replay_bars["bars"]

        ai_status = client.get("/api/ai/status").json()
        assert ai_status["provider"] == "rule_based"
        assert client.get("/api/ai/evaluations?mode=REPLAY").status_code == 200

        with client.websocket_connect("/ws/stream") as ws:
            snapshot = ws.receive_json()
            assert {a["account_id"] for a in snapshot["replay_accounts"]} == {
                "acc_replay_cash", "acc_replay_margin"
            }
            assert snapshot["replay_clock"]["data_source"] != "unloaded"
            stepped = client.post("/api/replay/step", json={"minutes": 1})
            assert stepped.status_code == 200
            frame = ws.receive_json()
            assert frame["type"] in {"replay_tick", "replay_clock"}
            assert frame["clock"]["current_time"]
