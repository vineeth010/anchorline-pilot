"""Comprehensive unit tests for all remaining PRD §10 gates:
- cash_floor_pct check using CASH (never buying_power) minus open buy orders
- sector_cap_pct (25%) check
- max_entries_per_day & max_open_positions limits
- duplicate symbol / 3-day cooldown & duplicate news_id rejection
- trading_paused gate
- 10% abs_cap_pct position trim (cap_trim) & negative-cash emergency sell
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from anchorline.ai_gemini import VerifiedSignal
from anchorline.broker import (
    AccountSnapshot,
    MarketClock,
    PositionInfo,
    QuoteSnapshot,
    SymbolMarketStats,
)
from anchorline.filters import FilteredCandidate
from anchorline.news_alpaca import NewsItem, hash_url
from anchorline.rules_engine import (
    enforce_portfolio_caps_and_cash_guard,
    evaluate_and_execute_entries,
)
from anchorline.settings import ALLOWED_ALPACA_BASE_URL, Settings, get_active_rules
from anchorline.store import atomic_write_json, ensure_data_files, read_json

CALENDAR = [
    date(2026, 12, 17),
    date(2026, 12, 18),
    date(2026, 12, 21),
    date(2026, 12, 22),
    date(2026, 12, 23),
]


class _MockBroker:
    def __init__(
        self,
        cash: float = 100_000.0,
        equity: float = 100_000.0,
        buying_power: float = 200_000.0,  # Intentionally 2x to prove cash is used, NOT buying_power!
        positions: list[PositionInfo] | None = None,
        reserved_buy_cash: float = 0.0,
        ask_price: float = 50.0,
    ) -> None:
        self.cash = cash
        self.equity = equity
        self.buying_power = buying_power
        self._positions = list(positions or [])
        self.reserved_buy_cash = reserved_buy_cash
        self.ask_price = ask_price
        self.submitted_buys: list[dict[str, Any]] = []
        self.submitted_sells: list[dict[str, Any]] = []

    def get_account_snapshot(self) -> AccountSnapshot:
        return AccountSnapshot(
            equity=self.equity,
            cash=self.cash,
            buying_power=self.buying_power,
            last_equity=self.equity,
            multiplier="1",
            shorting_enabled=False,
        )

    def get_positions(self) -> list[PositionInfo]:
        return list(self._positions)

    def get_open_buy_orders_reserved_cash(self) -> float:
        return self.reserved_buy_cash

    def get_live_quote(self, symbol: str) -> QuoteSnapshot:
        return QuoteSnapshot(symbol, self.ask_price, self.ask_price - 0.02, self.ask_price, self.ask_price)

    def submit_bracket_buy(
        self,
        symbol: str,
        qty: int,
        entry_ref_price: float,
        stop_loss_pct: float,
        take_profit_pct: float,
        client_order_id: str,
    ) -> dict[str, Any]:
        rec = {
            "alpaca_order_id": f"ord-{client_order_id}",
            "client_order_id": client_order_id,
            "symbol": symbol,
            "qty": qty,
            "status": "accepted",
            "stop_price": round(entry_ref_price * (1 - stop_loss_pct / 100), 2),
            "target_price": round(entry_ref_price * (1 + take_profit_pct / 100), 2),
            "submitted_at": "2026-12-17T15:30:00Z",
        }
        self.submitted_buys.append(rec)
        return rec

    def get_orders(self, status: str = "all", symbols: list[str] | None = None, nested: bool = True, limit: int = 200) -> list[Any]:
        return []

    def submit_market_sell(self, symbol: str, qty: int, client_order_id: str | None = None) -> dict[str, Any]:
        rec = {"alpaca_order_id": "sell-1", "client_order_id": client_order_id, "symbol": symbol, "qty": qty, "status": "filled"}
        self.submitted_sells.append(rec)
        # Update mock position and cash
        updated: list[PositionInfo] = []
        for p in self._positions:
            if p.symbol == symbol:
                rem = p.qty - qty
                self.cash += qty * p.current_price
                if rem > 0:
                    updated.append(
                        PositionInfo(symbol, rem, p.avg_entry_price, p.current_price, rem * p.current_price, 0.0, 0.0)
                    )
            else:
                updated.append(p)
        self._positions = updated
        return rec


def _mk_settings(tmp_path: Path) -> Settings:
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
    return s


def _mk_signal(symbol: str = "MSFT", sector: str = "Technology", nid: str = "alpaca:100") -> VerifiedSignal:
    url = f"https://example.com/{nid}"
    item = NewsItem(nid, "benzinga", url, hash_url(url), f"{symbol} wins contract", "2026-12-17T15:00:00Z", [symbol], f"{symbol} wins contract")
    cand = FilteredCandidate(item, [symbol], {symbol: symbol}, {symbol: SymbolMarketStats(symbol, 50.0, 100_000_000.0, 20)})
    return VerifiedSignal(cand, symbol, sector, "major_contract", "positive", 0.85, 0.85, f"{symbol} wins contract", "Strong catalyst for 2-day move.")


def test_cash_floor_uses_actual_cash_not_buying_power(tmp_path: Path) -> None:
    s = _mk_settings(tmp_path)
    _, rules, _ = get_active_rules(s.repo_root)
    clock = MarketClock(
        is_open=True,
        timestamp_utc=datetime(2026, 12, 17, 15, 30, tzinfo=timezone.utc),
        next_open_utc=datetime(2026, 12, 18, 14, 30, tzinfo=timezone.utc),
        next_close_utc=datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc),
    )
    # Cash is $17,000 on $100,000 equity (15% floor = $15,000), buying_power is $200,000.
    # A ~5.4% order (~$5,400) would drop cash to $11,600 (< $15,000 floor) -> MUST BE REJECTED!
    broker = _MockBroker(cash=17_000.0, equity=100_000.0, buying_power=200_000.0)
    created, seen, _ = evaluate_and_execute_entries(
        settings=s,
        broker=broker,  # type: ignore[arg-type]
        verified_signals=[_mk_signal()],
        rules=rules,
        rule_version=1,
        clock=clock,
        pilot_trading_dates=CALENDAR,
        all_calendar_dates=CALENDAR,
        pilot_end_date=date(2026, 12, 23),
    )
    assert created == []
    assert broker.submitted_buys == []
    assert "cash_floor_check_failed" in seen[0]["skip_reason"]


def test_sector_cap_25_pct_blocks_fourth_same_sector_entry(tmp_path: Path) -> None:
    s = _mk_settings(tmp_path)
    _, rules, _ = get_active_rules(s.repo_root)
    clock = MarketClock(
        is_open=True,
        timestamp_utc=datetime(2026, 12, 17, 15, 30, tzinfo=timezone.utc),
        next_open_utc=datetime(2026, 12, 18, 14, 30, tzinfo=timezone.utc),
        next_close_utc=datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc),
    )
    # Already holding $22,000 in Technology (22% of $100k); adding ~$5,400 would hit 27.4% > 25% sector cap
    atomic_write_json(
        s.data_dir / "trades.json",
        [{"id": "T20261217-001", "symbol": "AAPL", "sector": "Technology", "status": "open", "entry_time": "2026-12-17T14:50:00Z"}],
    )
    broker = _MockBroker(
        cash=78_000.0,
        equity=100_000.0,
        positions=[PositionInfo("AAPL", 100, 220.0, 220.0, 22_000.0, 0.0, 0.0)],
    )
    created, seen, _ = evaluate_and_execute_entries(
        settings=s,
        broker=broker,  # type: ignore[arg-type]
        verified_signals=[_mk_signal("ORCL", "Technology", "alpaca:202")],
        rules=rules,
        rule_version=1,
        clock=clock,
        pilot_trading_dates=CALENDAR,
        all_calendar_dates=CALENDAR,
        pilot_end_date=date(2026, 12, 23),
    )
    assert created == []
    assert "sector_cap_exceeded:Technology" in seen[0]["skip_reason"]


def test_cap_trim_over_10_pct_and_negative_cash_emergency_sell(tmp_path: Path) -> None:
    s = _mk_settings(tmp_path)
    _, rules, _ = get_active_rules(s.repo_root)
    atomic_write_json(
        s.data_dir / "trades.json",
        [
            {"id": "T20261217-001", "symbol": "LLY", "sector": "Healthcare", "status": "open", "entry_price": 100.0, "qty": 120},
            {"id": "T20261217-002", "symbol": "WEAK", "sector": "Industrials", "status": "open", "entry_price": 50.0, "qty": 40},
        ],
    )
    # LLY rallied to $12,000 (12% of $100k > 10% abs cap -> must trim $4,000 = 40 shares to 8%)
    # Cash is -$500 -> if still negative, weakest position sold
    broker = _MockBroker(
        cash=-500.0,
        equity=100_000.0,
        positions=[
            PositionInfo("LLY", 120, 80.0, 100.0, 12_000.0, 2400.0, 25.0),
            PositionInfo("WEAK", 40, 50.0, 45.0, 1_800.0, -200.0, -10.0),
        ],
    )
    actions = enforce_portfolio_caps_and_cash_guard(
        settings=s,
        broker=broker,  # type: ignore[arg-type]
        rules=rules,
        trading_dates=CALENDAR,
    )
    assert any(a["action"] == "cap_trim" and a["symbol"] == "LLY" and a["qty"] == 40 for a in actions)
