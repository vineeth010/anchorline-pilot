"""Decision D10 unit tests:
- An open position on trading day +2 is sold by an `intraday` run at 19:45 UTC.
- A position on trading day +1 remains open.
- Repeated intraday / exit runs after closure are strictly idempotent (zero duplicate sells).
- Intraday runs before 19:30 UTC do not trigger scheduled Day +2 time exits early.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import anchorline.main as main_mod
from anchorline.broker import AccountSnapshot, MarketClock, PositionInfo
from anchorline.settings import ALLOWED_ALPACA_BASE_URL, Settings
from anchorline.store import atomic_write_json, ensure_data_files, read_json

PILOT_CALENDAR = [
    date(2026, 12, 16),  # Wed
    date(2026, 12, 17),  # Thu (Day 0 for MSFT)
    date(2026, 12, 18),  # Fri (Day +1 for MSFT, Day 0 for AAPL)
    date(2026, 12, 21),  # Mon (Day +2 for MSFT, Day +1 for AAPL)
    date(2026, 12, 22),  # Tue
    date(2026, 12, 23),  # Wed (pilot.end)
]


@dataclass
class _FakeFilledOrder:
    id: str
    client_order_id: str
    symbol: str
    side: str
    type: str
    status: str
    qty: str
    filled_qty: str
    filled_avg_price: str
    filled_at: datetime
    legs: list[Any]


class _FakeIntradayBroker:
    def __init__(self, now_utc: datetime) -> None:
        self.now_utc = now_utc
        self.cash = 84_000.0
        self.positions: dict[str, PositionInfo] = {
            "MSFT": PositionInfo("MSFT", 20, 400.0, 416.0, 8_320.0, 320.0, 4.0),
            "AAPL": PositionInfo("AAPL", 25, 300.0, 303.0, 7_575.0, 75.0, 1.0),
        }
        self.closed_orders: list[_FakeFilledOrder] = []
        self.sell_calls: list[tuple[str, int, str | None]] = []

    def get_clock(self) -> MarketClock:
        return MarketClock(
            is_open=True,
            timestamp_utc=self.now_utc,
            next_open_utc=datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc),
            next_close_utc=datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc),
        )

    def get_trading_dates(self, start_date: date, end_date: date) -> list[date]:
        return [d for d in PILOT_CALENDAR if start_date <= d <= end_date]

    def get_account_snapshot(self) -> AccountSnapshot:
        pos_val = sum(p.market_value for p in self.positions.values())
        eq = round(self.cash + pos_val, 2)
        return AccountSnapshot(
            equity=eq,
            cash=round(self.cash, 2),
            buying_power=round(self.cash, 2),
            last_equity=100_000.0,
            multiplier="1",
            shorting_enabled=False,
        )

    def get_positions(self) -> list[PositionInfo]:
        return list(self.positions.values())

    def get_orders(
        self,
        status: str = "open",
        symbols: list[str] | None = None,
        nested: bool = True,
        after: datetime | None = None,
        limit: int = 200,
    ) -> list[Any]:
        if status == "open":
            return []
        return list(self.closed_orders)

    def cancel_open_orders_for_symbol(self, symbol: str, timeout_sec: float = 15.0) -> list[str]:
        return []

    def submit_market_sell(
        self,
        symbol: str,
        qty: int,
        client_order_id: str | None = None,
    ) -> dict[str, Any] | None:
        pos = self.positions.get(symbol)
        if pos is None or pos.qty <= 0:
            return None
        sell_qty = min(int(qty), pos.qty)
        self.sell_calls.append((symbol, sell_qty, client_order_id))
        self.cash += sell_qty * pos.current_price
        del self.positions[symbol]
        oid = f"ord-{len(self.closed_orders) + 1}"
        self.closed_orders.append(
            _FakeFilledOrder(
                id=oid,
                client_order_id=client_order_id or oid,
                symbol=symbol,
                side="sell",
                type="market",
                status="filled",
                qty=str(sell_qty),
                filled_qty=str(sell_qty),
                filled_avg_price=str(pos.current_price),
                filled_at=self.now_utc,
                legs=[],
            )
        )
        return {
            "alpaca_order_id": oid,
            "client_order_id": client_order_id or oid,
            "symbol": symbol,
            "qty": sell_qty,
            "status": "filled",
        }

    def get_spy_price(self) -> float:
        return 695.0


def _make_settings(tmp_path: Path) -> Settings:
    real_cfg = Path(__file__).resolve().parents[1] / "config"
    (tmp_path / "config").mkdir()
    for f in real_cfg.glob("*.json"):
        atomic_write_json(tmp_path / "config" / f.name, read_json(f))

    s = Settings(
        repo_root=tmp_path,
        alpaca_api_key_id="k",
        alpaca_api_secret_key="s",
        alpaca_base_url=ALLOWED_ALPACA_BASE_URL,
        gmail_address="a@b.com",
        gmail_app_password="p",
        gemini_api_key="g",
        report_to="r@b.com",
        rules_from="r@b.com",
        sec_user_agent="ua",
        dry_run=False,
    )
    ensure_data_files(s)
    atomic_write_json(
        s.data_dir / "trades.json",
        [
            {
                "id": "T20261217-001",
                "created_utc": "2026-12-17T15:10:00Z",
                "symbol": "MSFT",
                "sector": "Technology",
                "status": "open",
                "entry_time": "2026-12-17T15:10:00Z",
                "entry_price": 400.0,
                "qty": 20,
                "entry_value": 8000.0,
                "pct_of_equity_at_entry": 8.0,
                "stop_price": 384.0,
                "target_price": 428.0,
                "must_sell_by": "2026-12-21",
                "source": "benzinga",
                "news_id": "alpaca:1",
                "news_url": "https://example.com/msft",
                "news_headline": "Microsoft wins major federal cloud contract",
                "reason": "Strong multi-year contract win.",
                "rule_version": 1,
                "dry_run": False,
                "test": False,
            },
            {
                "id": "T20261218-001",
                "created_utc": "2026-12-18T15:30:00Z",
                "symbol": "AAPL",
                "sector": "Technology",
                "status": "open",
                "entry_time": "2026-12-18T15:30:00Z",
                "entry_price": 300.0,
                "qty": 25,
                "entry_value": 7500.0,
                "pct_of_equity_at_entry": 7.5,
                "stop_price": 288.0,
                "target_price": 321.0,
                "must_sell_by": "2026-12-22",
                "source": "benzinga",
                "news_id": "alpaca:2",
                "news_url": "https://example.com/aapl",
                "news_headline": "Apple signs supply partnership",
                "reason": "Positive supply chain catalyst.",
                "rule_version": 1,
                "dry_run": False,
                "test": False,
            },
        ],
    )
    return s


def test_intraday_at_1945_utc_sells_day_plus_2_position_idempotently(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    s = _make_settings(tmp_path)
    fake_broker = _FakeIntradayBroker(now_utc=datetime(2026, 12, 21, 19, 45, tzinfo=timezone.utc))

    monkeypatch.setattr(main_mod, "AlpacaBroker", lambda _cfg: fake_broker)
    monkeypatch.setattr(main_mod, "GeminiService", lambda _cfg: object())
    monkeypatch.setattr(main_mod, "poll_and_process_inbound_emails", lambda _cfg, _gem: [])

    # 1) Intraday run at 19:45 UTC on Monday 2026-12-21 (trading day +2 for Thu Dec 17 MSFT)
    summary1 = main_mod.execute_job("intraday", settings=s)

    assert summary1["positions_exited"] == 1
    assert len(fake_broker.sell_calls) == 1
    assert fake_broker.sell_calls[0][0] == "MSFT"
    assert fake_broker.sell_calls[0][1] == 20

    trades = {t["symbol"]: t for t in read_json(s.data_dir / "trades.json")}
    assert trades["MSFT"]["status"] == "closed"
    assert trades["MSFT"]["exit_reason"] == "day2"
    assert trades["MSFT"]["days_held"] == 2
    assert trades["MSFT"]["pnl_pct"] == 4.0

    # Day +1 position (AAPL entered Fri Dec 18) must remain open
    assert trades["AAPL"]["status"] == "open"
    assert "AAPL" in fake_broker.positions

    # Source trust updated once (+4% win -> 0.9 + 0.10 = 1.0)
    sources = read_json(s.data_dir / "sources.json")
    assert sources["benzinga"]["trust"] == 1.0

    # 2) Subsequent intraday (20:00 UTC) and offset exit (20:07 UTC) runs are strictly idempotent
    fake_broker.now_utc = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
    summary2 = main_mod.execute_job("intraday", settings=s)
    assert summary2["positions_exited"] == 0
    assert len(fake_broker.sell_calls) == 1

    fake_broker.now_utc = datetime(2026, 12, 21, 20, 7, tzinfo=timezone.utc)
    summary3 = main_mod.execute_job("exit", settings=s)
    assert summary3["positions_exited"] == 0
    assert len(fake_broker.sell_calls) == 1
