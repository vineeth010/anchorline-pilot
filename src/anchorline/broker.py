"""Alpaca paper-trading broker and market-data wrapper (PRD §5, §6, §9, §10, §11)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import (
    StockBarsRequest,
    StockLatestQuoteRequest,
    StockLatestTradeRequest,
    StockSnapshotRequest,
)
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import (
    AssetClass,
    AssetStatus,
    OrderClass,
    OrderSide,
    QueryOrderStatus,
    TimeInForce,
)
from alpaca.trading.requests import (
    GetAssetsRequest,
    GetCalendarRequest,
    GetOrdersRequest,
    MarketOrderRequest,
    StopLossRequest,
    TakeProfitRequest,
)

from anchorline.settings import Settings, verify_paper_only

NY_TZ = ZoneInfo("America/New_York")
ALLOWED_EXCHANGES = {"NYSE", "NASDAQ", "AMEX"}

_ETF_FUND_PATTERNS = re.compile(
    r"\b("
    r"etf|etn|exchange\s+traded|trust|fund|ishares|vanguard|spdr|proshares|direxion|"
    r"invesco|wisdomtree|vaneck|global\s+x|graniteshares|yieldmax|defiance|ark\s+|"
    r"2x|3x|-1x|-2x|-3x|ultra\s+|ultrashort|bull\s+2x|bear\s+2x| bull | bear "
    r")\b",
    re.IGNORECASE,
)


def is_etf_or_fund_name(name: str | None) -> bool:
    """Detect ETFs, ETNs, mutual/closed-end funds, and leveraged products from asset name."""
    if not name:
        return False
    return bool(_ETF_FUND_PATTERNS.search(name))


def to_ny_date(ts: datetime | str) -> date:
    """Convert a datetime or ISO timestamp to US Eastern (market) calendar date."""
    if isinstance(ts, str):
        cleaned = ts.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
    else:
        dt = ts
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(NY_TZ).date()


def trading_days_elapsed(
    entry_date: date,
    current_date: date,
    trading_dates: Sequence[date],
) -> int:
    """Count US trading days strictly after entry_date up to and including current_date."""
    if current_date <= entry_date:
        return 0
    return sum(1 for d in trading_dates if entry_date < d <= current_date)


def nth_trading_day_after(
    entry_date: date,
    n: int,
    trading_dates: Sequence[date],
) -> date | None:
    """Return the Nth trading day strictly after entry_date from a sorted calendar."""
    if n <= 0:
        return entry_date
    future = sorted(d for d in trading_dates if d > entry_date)
    if len(future) < n:
        return future[-1] if future else None
    return future[n - 1]


@dataclass(frozen=True)
class AccountSnapshot:
    equity: float
    cash: float
    buying_power: float
    last_equity: float
    multiplier: str
    shorting_enabled: bool


@dataclass(frozen=True)
class MarketClock:
    is_open: bool
    timestamp_utc: datetime
    next_open_utc: datetime
    next_close_utc: datetime


@dataclass(frozen=True)
class TradingCalendarDay:
    date: date
    open_utc: datetime
    close_utc: datetime


@dataclass(frozen=True)
class AssetInfo:
    symbol: str
    name: str
    exchange: str
    tradable: bool
    active: bool
    fractionable: bool
    is_etf: bool


@dataclass(frozen=True)
class SymbolMarketStats:
    symbol: str
    last_close: float
    avg_dollar_volume_20d: float
    bars_count: int


@dataclass(frozen=True)
class QuoteSnapshot:
    symbol: str
    ask_price: float
    bid_price: float
    last_trade_price: float
    effective_entry_price: float


@dataclass(frozen=True)
class PositionInfo:
    symbol: str
    qty: int
    avg_entry_price: float
    current_price: float
    market_value: float
    unrealized_pl: float
    unrealized_plpc: float


class AlpacaBroker:
    """Paper-only wrapper around alpaca-py TradingClient and StockHistoricalDataClient."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_url = verify_paper_only(settings.alpaca_base_url)
        self.trading = TradingClient(
            api_key=settings.alpaca_api_key_id,
            secret_key=settings.alpaca_api_secret_key,
            paper=True,
            url_override=self.base_url,
        )
        self.market_data = StockHistoricalDataClient(
            api_key=settings.alpaca_api_key_id,
            secret_key=settings.alpaca_api_secret_key,
        )
        self._assets_cache: dict[str, AssetInfo] | None = None

    def _ensure_paper(self) -> None:
        verify_paper_only(self.settings.alpaca_base_url)

    def get_account_snapshot(self) -> AccountSnapshot:
        self._ensure_paper()
        acct: Any = self.trading.get_account()
        equity = float(acct.equity)
        last_eq = float(acct.last_equity) if acct.last_equity is not None else equity
        return AccountSnapshot(
            equity=round(equity, 2),
            cash=round(float(acct.cash), 2),
            buying_power=round(float(acct.buying_power), 2),
            last_equity=round(last_eq, 2),
            multiplier=str(acct.multiplier),
            shorting_enabled=bool(acct.shorting_enabled),
        )

    def get_clock(self) -> MarketClock:
        self._ensure_paper()
        clk: Any = self.trading.get_clock()
        return MarketClock(
            is_open=bool(clk.is_open),
            timestamp_utc=clk.timestamp.astimezone(timezone.utc),
            next_open_utc=clk.next_open.astimezone(timezone.utc),
            next_close_utc=clk.next_close.astimezone(timezone.utc),
        )

    def get_calendar(self, start_date: date, end_date: date) -> list[TradingCalendarDay]:
        self._ensure_paper()
        req = GetCalendarRequest(start=start_date, end=end_date)
        cal: Any = self.trading.get_calendar(req)
        days: list[TradingCalendarDay] = []
        for item in cal:
            open_dt = item.open
            close_dt = item.close
            if open_dt.tzinfo is None:
                open_dt = open_dt.replace(tzinfo=NY_TZ)
            if close_dt.tzinfo is None:
                close_dt = close_dt.replace(tzinfo=NY_TZ)
            days.append(
                TradingCalendarDay(
                    date=item.date,
                    open_utc=open_dt.astimezone(timezone.utc),
                    close_utc=close_dt.astimezone(timezone.utc),
                )
            )
        days.sort(key=lambda d: d.date)
        return days

    def get_trading_dates(self, start_date: date, end_date: date) -> list[date]:
        return [d.date for d in self.get_calendar(start_date, end_date)]

    def get_tradable_assets(self, force_refresh: bool = False) -> dict[str, AssetInfo]:
        self._ensure_paper()
        if self._assets_cache is not None and not force_refresh:
            return self._assets_cache

        req = GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY)
        raw_assets: Any = self.trading.get_all_assets(req)
        assets: dict[str, AssetInfo] = {}
        for a in raw_assets:
            exch = a.exchange.value if hasattr(a.exchange, "value") else str(a.exchange)
            active = (a.status.value if hasattr(a.status, "value") else str(a.status)).lower() == "active"
            tradable = bool(a.tradable)
            if not (active and tradable and exch in ALLOWED_EXCHANGES):
                continue
            name = str(a.name or "")
            assets[a.symbol.upper()] = AssetInfo(
                symbol=a.symbol.upper(),
                name=name,
                exchange=exch,
                tradable=tradable,
                active=active,
                fractionable=bool(getattr(a, "fractionable", False)),
                is_etf=is_etf_or_fund_name(name),
            )
        self._assets_cache = assets
        return assets

    def get_20d_stats(self, symbols: Sequence[str]) -> dict[str, SymbolMarketStats]:
        """Fetch 20-day average daily dollar volume and last close using 16-min delayed SIP bars."""
        clean_syms = sorted({s.strip().upper() for s in symbols if s and s.strip()})
        if not clean_syms:
            return {}

        now_utc = datetime.now(timezone.utc)
        end_utc = now_utc - timedelta(minutes=17)
        start_utc = end_utc - timedelta(days=45)

        out: dict[str, SymbolMarketStats] = {}
        # Query in chunks of 50 symbols
        for idx in range(0, len(clean_syms), 50):
            batch = clean_syms[idx : idx + 50]
            req = StockBarsRequest(
                symbol_or_symbols=batch,
                timeframe=TimeFrame.Day,
                start=start_utc,
                end=end_utc,
                feed=DataFeed.SIP,
                adjustment=Adjustment.RAW,
            )
            barset = self.market_data.get_stock_bars(req)
            data_map = getattr(barset, "data", None) or {}
            for sym in batch:
                bars = list(data_map.get(sym) or [])
                if not bars:
                    continue
                recent = bars[-20:]
                dvols: list[float] = []
                for b in recent:
                    px = float(getattr(b, "vwap", None) or b.close or 0.0)
                    vol = float(b.volume or 0.0)
                    dvols.append(px * vol)
                avg_dv = sum(dvols) / len(dvols) if dvols else 0.0
                last_close = float(recent[-1].close)
                out[sym] = SymbolMarketStats(
                    symbol=sym,
                    last_close=round(last_close, 4),
                    avg_dollar_volume_20d=round(avg_dv, 2),
                    bars_count=len(recent),
                )
        return out

    def get_live_quote(self, symbol: str) -> QuoteSnapshot | None:
        """Fetch live IEX quote + trade snapshot, guarding against empty/stub IEX quotes."""
        sym = symbol.strip().upper()
        try:
            snap_map: Any = self.market_data.get_stock_snapshot(
                StockSnapshotRequest(symbol_or_symbols=[sym], feed=DataFeed.IEX)
            )
            snap = snap_map.get(sym)
        except Exception:
            snap = None

        ask = 0.0
        bid = 0.0
        last_trade = 0.0

        if snap is not None:
            if getattr(snap, "latest_quote", None) is not None:
                ask = float(snap.latest_quote.ask_price or 0.0)
                bid = float(snap.latest_quote.bid_price or 0.0)
            if getattr(snap, "latest_trade", None) is not None:
                last_trade = float(snap.latest_trade.price or 0.0)
            if last_trade <= 0 and getattr(snap, "daily_bar", None) is not None:
                last_trade = float(snap.daily_bar.close or 0.0)
        else:
            try:
                q_map: Any = self.market_data.get_stock_latest_quote(
                    StockLatestQuoteRequest(symbol_or_symbols=[sym], feed=DataFeed.IEX)
                )
                q = q_map.get(sym)
                if q:
                    ask = float(q.ask_price or 0.0)
                    bid = float(q.bid_price or 0.0)
            except Exception:
                pass
            try:
                t_map: Any = self.market_data.get_stock_latest_trade(
                    StockLatestTradeRequest(symbol_or_symbols=[sym], feed=DataFeed.IEX)
                )
                t = t_map.get(sym)
                if t:
                    last_trade = float(t.price or 0.0)
            except Exception:
                pass

        # Guard against missing ask or wide IEX stub quote (>8% away from recent trade)
        if ask > 0 and (last_trade <= 0 or (0.92 * last_trade <= ask <= 1.08 * last_trade)):
            effective = ask
        elif last_trade > 0:
            effective = round(last_trade * 1.001, 4)
        else:
            stats = self.get_20d_stats([sym]).get(sym)
            if not stats or stats.last_close <= 0:
                return None
            effective = stats.last_close
            last_trade = stats.last_close

        return QuoteSnapshot(
            symbol=sym,
            ask_price=round(ask, 4),
            bid_price=round(bid, 4),
            last_trade_price=round(last_trade, 4),
            effective_entry_price=round(effective, 4),
        )

    def get_spy_price(self) -> float | None:
        """Return latest SPY price (IEX live trade/daily bar, falling back to delayed SIP close)."""
        q = self.get_live_quote("SPY")
        if q and q.last_trade_price > 0:
            return round(q.last_trade_price, 2)
        stats = self.get_20d_stats(["SPY"]).get("SPY")
        return round(stats.last_close, 2) if stats else None

    def get_positions(self) -> list[PositionInfo]:
        self._ensure_paper()
        raw: Any = self.trading.get_all_positions()
        out: list[PositionInfo] = []
        for p in raw:
            qty = int(float(p.qty))
            if qty <= 0:
                continue
            out.append(
                PositionInfo(
                    symbol=p.symbol.upper(),
                    qty=qty,
                    avg_entry_price=round(float(p.avg_entry_price), 4),
                    current_price=round(float(p.current_price), 4),
                    market_value=round(float(p.market_value), 2),
                    unrealized_pl=round(float(p.unrealized_pl), 2),
                    unrealized_plpc=round(float(p.unrealized_plpc) * 100.0, 4),
                )
            )
        return out

    def get_orders(
        self,
        status: str = "open",
        symbols: list[str] | None = None,
        nested: bool = True,
        after: datetime | None = None,
        limit: int = 200,
    ) -> list[Any]:
        self._ensure_paper()
        q_status = {
            "open": QueryOrderStatus.OPEN,
            "closed": QueryOrderStatus.CLOSED,
            "all": QueryOrderStatus.ALL,
        }[status]
        req = GetOrdersRequest(
            status=q_status,
            symbols=symbols,
            nested=nested,
            after=after,
            limit=limit,
        )
        raw_orders: Any = self.trading.get_orders(filter=req)
        return list(raw_orders)

    def get_open_buy_orders_reserved_cash(self) -> float:
        """Estimate cash reserved by any open buy orders so cash floor check is exact."""
        open_orders = self.get_orders(status="open", nested=False)
        reserved = 0.0
        for o in open_orders:
            side = o.side.value if hasattr(o.side, "value") else str(o.side)
            if side.lower() != "buy":
                continue
            qty = float(o.qty or 0) - float(o.filled_qty or 0)
            if qty <= 0:
                continue
            px = float(o.limit_price or o.stop_price or 0.0)
            if px <= 0:
                q = self.get_live_quote(o.symbol)
                px = q.effective_entry_price if q else 0.0
            reserved += qty * px
        return round(reserved, 2)

    def submit_bracket_buy(
        self,
        symbol: str,
        qty: int,
        entry_ref_price: float,
        stop_loss_pct: float,
        take_profit_pct: float,
        client_order_id: str,
    ) -> dict[str, Any]:
        """Submit a long-only whole-share GTC market bracket order (PRD §11, Decision D5)."""
        self._ensure_paper()
        whole_qty = int(qty)
        if whole_qty < 1:
            raise ValueError(f"Bracket buy qty must be >= 1 whole share, got {qty}")
        if entry_ref_price <= 0:
            raise ValueError(f"Invalid entry_ref_price={entry_ref_price}")

        tp_price = round(entry_ref_price * (1.0 + take_profit_pct / 100.0), 2)
        sl_price = round(entry_ref_price * (1.0 - stop_loss_pct / 100.0), 2)

        # Enforce Alpaca minimum $0.01 separation from base price
        tp_price = max(tp_price, round(entry_ref_price + 0.02, 2))
        sl_price = min(sl_price, round(entry_ref_price - 0.02, 2))
        if sl_price <= 0:
            raise ValueError(f"Computed stop_loss_price <= 0 ({sl_price}) for {symbol}")

        req = MarketOrderRequest(
            symbol=symbol.strip().upper(),
            qty=whole_qty,
            side=OrderSide.BUY,
            time_in_force=TimeInForce.GTC,
            order_class=OrderClass.BRACKET,
            client_order_id=client_order_id,
            take_profit=TakeProfitRequest(limit_price=tp_price),
            stop_loss=StopLossRequest(stop_price=sl_price),
        )
        order: Any = self.trading.submit_order(order_data=req)
        return {
            "alpaca_order_id": str(order.id),
            "client_order_id": str(order.client_order_id),
            "symbol": order.symbol,
            "qty": whole_qty,
            "status": order.status.value if hasattr(order.status, "value") else str(order.status),
            "stop_price": sl_price,
            "target_price": tp_price,
            "submitted_at": order.submitted_at.astimezone(timezone.utc).isoformat()
            if getattr(order, "submitted_at", None)
            else datetime.now(timezone.utc).isoformat(),
        }

    def cancel_open_orders_for_symbol(self, symbol: str, timeout_sec: float = 15.0) -> list[str]:
        """Cancel all open/held orders (including bracket legs) for symbol and wait until cleared."""
        self._ensure_paper()
        sym = symbol.strip().upper()
        cancelled_ids: list[str] = []

        open_orders = self.get_orders(status="open", symbols=[sym], nested=True)
        ids_to_cancel: set[str] = set()
        for o in open_orders:
            ids_to_cancel.add(str(o.id))
            for leg in getattr(o, "legs", None) or []:
                leg_status = (
                    leg.status.value if hasattr(leg.status, "value") else str(leg.status)
                ).lower()
                if leg_status not in {"filled", "canceled", "cancelled", "expired", "rejected"}:
                    ids_to_cancel.add(str(leg.id))

        for oid in ids_to_cancel:
            try:
                self.trading.cancel_order_by_id(oid)
                cancelled_ids.append(oid)
            except Exception:
                # May already be cancelled as part of OCO sibling cancellation
                pass

        if not ids_to_cancel:
            return cancelled_ids

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            remaining = self.get_orders(status="open", symbols=[sym], nested=False)
            if not remaining:
                return cancelled_ids
            time.sleep(0.5)

        remaining_after = self.get_orders(status="open", symbols=[sym], nested=False)
        if remaining_after:
            raise RuntimeError(
                f"Timed out waiting to cancel {len(remaining_after)} open order(s) for {sym}"
            )
        return cancelled_ids

    def submit_market_sell(
        self,
        symbol: str,
        qty: int,
        client_order_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Cancel any open bracket legs first, verify held qty, and submit a market sell."""
        self._ensure_paper()
        sym = symbol.strip().upper()
        self.cancel_open_orders_for_symbol(sym)

        positions = {p.symbol: p for p in self.get_positions()}
        pos = positions.get(sym)
        if not pos or pos.qty <= 0:
            return None

        # PRD §11 hard rule: never submit a sell larger than the held qty
        sell_qty = min(int(qty), pos.qty)
        if sell_qty <= 0:
            return None

        kwargs: dict[str, Any] = {
            "symbol": sym,
            "qty": sell_qty,
            "side": OrderSide.SELL,
            "time_in_force": TimeInForce.DAY,
        }
        if client_order_id:
            kwargs["client_order_id"] = client_order_id

        order: Any = self.trading.submit_order(order_data=MarketOrderRequest(**kwargs))
        return {
            "alpaca_order_id": str(order.id),
            "client_order_id": str(order.client_order_id),
            "symbol": sym,
            "qty": sell_qty,
            "status": order.status.value if hasattr(order.status, "value") else str(order.status),
        }
