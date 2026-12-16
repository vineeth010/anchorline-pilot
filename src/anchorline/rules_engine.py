"""Step 9 & 10 deterministic rules engine, position sizing, pacing, order execution,
fill synchronization, and portfolio cap guards (PRD §10, §11).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timezone
from typing import Any, Sequence

from anchorline.ai_gemini import VerifiedSignal
from anchorline.broker import (
    AccountSnapshot,
    AlpacaBroker,
    MarketClock,
    PositionInfo,
    nth_trading_day_after,
    to_ny_date,
    trading_days_elapsed,
)
from anchorline.filters import build_recent_traded_symbols
from anchorline.settings import Settings
from anchorline.store import atomic_write_json, ensure_data_files, make_record_id, read_json, utc_now_iso


@dataclass(frozen=True)
class RankedCandidate:
    signal: VerifiedSignal
    source_trust: float
    signal_score: float


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def compute_pacing_threshold(
    rules: dict[str, Any],
    trades: Sequence[dict[str, Any]],
    current_ny_date: date,
    pilot_trading_dates: Sequence[date],
) -> tuple[float, float, int]:
    """Compute effective entry_threshold using PRD §10 20-trade pacing rule.

    Returns (effective_threshold, expected_trades, completed_plus_open_count).
    """
    base_threshold = float(rules.get("entry_threshold", 0.35))
    floor = float(rules.get("entry_threshold_floor", 0.28))
    target = int(rules.get("trade_target", 20))

    active_or_done = sum(
        1
        for t in trades
        if not t.get("test") and str(t.get("status") or "").lower() in {"open", "closed"}
    )

    total_days = max(len(pilot_trading_dates), 1)
    elapsed_days = sum(1 for d in pilot_trading_dates if d < current_ny_date)
    expected = round(target * (elapsed_days / total_days), 2)

    if (expected - active_or_done) >= 3.0:
        eff = max(floor, round(base_threshold * 0.85, 4))
    else:
        eff = max(floor, round(base_threshold, 4))

    return eff, expected, active_or_done


def compute_position_size(
    equity: float,
    latest_ask: float,
    signal_score: float,
    threshold: float,
    rules: dict[str, Any],
) -> tuple[float, int, float]:
    """Compute (target_pct, whole_share_qty, order_value_usd) per PRD §10 #4."""
    size_min = float(rules.get("size_min_pct", 4.0))
    size_max = float(rules.get("size_max_pct", 7.0))
    entry_cap = float(rules.get("entry_cap_pct", 8.0))

    denom = max(1.0 - threshold, 0.01)
    ratio = clamp((signal_score - threshold) / denom, 0.0, 1.0)
    pct = min(entry_cap, size_min + (size_max - size_min) * ratio)

    if equity <= 0 or latest_ask <= 0:
        return round(pct, 4), 0, 0.0

    qty = math.floor((equity * (pct / 100.0)) / latest_ask)
    order_value = round(qty * latest_ask, 2)
    return round(pct, 4), int(qty), order_value


def is_within_entry_window_utc(
    now_utc: datetime,
    is_last_pilot_day: bool,
) -> tuple[bool, str | None]:
    """PRD §10 #1: entries allowed 14:45–19:30 UTC; on pilot's last day no entries after 17:00 UTC."""
    t = now_utc.astimezone(timezone.utc).time()
    start = dt_time(14, 45)
    end = dt_time(17, 0) if is_last_pilot_day else dt_time(19, 30)
    if t < start:
        return False, f"before_entry_window_utc({t.strftime('%H:%M')}<14:45)"
    if t > end:
        cutoff = "17:00" if is_last_pilot_day else "19:30"
        return False, f"after_entry_window_utc({t.strftime('%H:%M')}>{cutoff})"
    return True, None


def check_loss_stops(
    account: AccountSnapshot,
    starting_equity: float,
    rules: dict[str, Any],
) -> str | None:
    """PRD §10 #2: check -2% daily loss stop vs previous close and -5% pilot loss stop vs baseline."""
    daily_stop_pct = float(rules.get("daily_loss_stop_pct", 2.0))
    pilot_stop_pct = float(rules.get("pilot_loss_stop_pct", 5.0))

    if account.last_equity > 0:
        daily_drop_pct = ((account.last_equity - account.equity) / account.last_equity) * 100.0
        if daily_drop_pct >= daily_stop_pct:
            return f"daily_loss_stop_triggered(-{daily_drop_pct:.2f}%<=-{daily_stop_pct:.2f}%)"

    if starting_equity > 0:
        pilot_drop_pct = ((starting_equity - account.equity) / starting_equity) * 100.0
        if pilot_drop_pct >= pilot_stop_pct:
            return f"pilot_loss_stop_triggered(-{pilot_drop_pct:.2f}%<=-{pilot_stop_pct:.2f}%)"

    return None


def next_trade_id(trades: Sequence[dict[str, Any]], ny_date: date) -> str:
    prefix = f"T{ny_date.strftime('%Y%m%d')}-"
    existing_nums: list[int] = []
    for t in trades:
        tid = str(t.get("id") or "")
        if tid.startswith(prefix):
            tail = tid[len(prefix) :]
            if tail.isdigit():
                existing_nums.append(int(tail))
    seq = (max(existing_nums) + 1) if existing_nums else 1
    return f"{prefix}{seq:03d}"


def get_or_init_source_trust(settings: Settings, source_slug: str) -> float:
    """Look up source trust in data/sources.json; auto-register new wire publishers at 0.9."""
    ensure_data_files(settings)
    sources_path = settings.data_dir / "sources.json"
    sources: dict[str, Any] = read_json(sources_path, default={})
    key = (source_slug or "alpaca_news").strip().lower()
    if key not in sources:
        default_trust = 1.0 if "edgar" in key else 0.9
        sources[key] = {
            "id": f"SRC-{key}",
            "created_utc": utc_now_iso(),
            "trust": default_trust,
            "tier": "primary" if "edgar" in key else "wire/news",
            "wins": 0,
            "losses": 0,
            "history": [],
        }
        atomic_write_json(sources_path, sources)
    return float(sources[key].get("trust", 0.9))


def append_news_seen_records(
    settings: Settings,
    records: Sequence[dict[str, Any]],
) -> None:
    if not records:
        return
    ensure_data_files(settings)
    path = settings.data_dir / "news_seen.json"
    existing: list[dict[str, Any]] = read_json(path, default=[])
    known_ids = {str(r.get("news_id") or "") for r in existing}
    now_iso = utc_now_iso()

    for rec in records:
        nid = str(rec.get("news_id") or "")
        if nid and nid in known_ids:
            continue
        if nid:
            known_ids.add(nid)
        row = {
            "id": rec.get("id") or make_record_id("SEEN"),
            "created_utc": rec.get("created_utc") or now_iso,
            **rec,
        }
        existing.append(row)

    # Keep bounded history (last 3,000 items is <1MB while preserving entire 5-day pilot)
    if len(existing) > 3000:
        existing = existing[-3000:]
    atomic_write_json(path, existing)


def sync_orders_and_positions(
    settings: Settings,
    broker: AlpacaBroker,
    trading_dates: Sequence[date],
) -> list[dict[str, Any]]:
    """Reconcile data/trades.json against Alpaca orders and open positions (PRD §11).

    Returns list of trades that newly transitioned to status='closed' on this sync.
    """
    ensure_data_files(settings)
    trades_path = settings.data_dir / "trades.json"
    trades: list[dict[str, Any]] = read_json(trades_path, default=[])
    if not trades:
        return []

    orders = broker.get_orders(status="all", nested=True, limit=250)
    by_client_id = {str(o.client_order_id): o for o in orders if getattr(o, "client_order_id", None)}
    positions_by_sym = {p.symbol: p for p in broker.get_positions()}

    newly_closed: list[dict[str, Any]] = []
    dirty = False

    for trade in trades:
        status = str(trade.get("status") or "").lower()
        if status not in {"open", "submitted"}:
            continue

        tid = str(trade.get("id") or "")
        sym = str(trade.get("symbol") or "").upper()
        parent_order = by_client_id.get(tid)

        if parent_order is not None:
            p_status = (
                parent_order.status.value
                if hasattr(parent_order.status, "value")
                else str(parent_order.status)
            ).lower()

            if p_status == "filled":
                fill_px = float(parent_order.filled_avg_price or trade.get("entry_price") or 0.0)
                fill_qty = int(float(parent_order.filled_qty or trade.get("qty") or 0))
                if fill_px > 0 and fill_qty > 0:
                    if trade.get("entry_price") != round(fill_px, 4) or trade.get("qty") != fill_qty:
                        trade["entry_price"] = round(fill_px, 4)
                        trade["qty"] = fill_qty
                        trade["entry_value"] = round(fill_px * fill_qty, 2)
                        if getattr(parent_order, "filled_at", None):
                            trade["entry_time"] = (
                                parent_order.filled_at.astimezone(timezone.utc)
                                .replace(microsecond=0)
                                .isoformat()
                                .replace("+00:00", "Z")
                            )
                        dirty = True

                # Check if either child bracket leg (take-profit or stop-loss) filled
                for leg in getattr(parent_order, "legs", None) or []:
                    leg_status = (
                        leg.status.value if hasattr(leg.status, "value") else str(leg.status)
                    ).lower()
                    if leg_status == "filled":
                        exit_px = round(float(leg.filled_avg_price or 0.0), 4)
                        raw_leg_type: Any = getattr(leg, "type", None) or getattr(leg, "order_type", "")
                        leg_type = str(getattr(raw_leg_type, "value", raw_leg_type)).lower()
                        reason = "target" if "limit" in leg_type and "stop" not in leg_type else "stop"
                        exit_ts = (
                            leg.filled_at.astimezone(timezone.utc)
                            .replace(microsecond=0)
                            .isoformat()
                            .replace("+00:00", "Z")
                            if getattr(leg, "filled_at", None)
                            else utc_now_iso()
                        )
                        _finalize_closed_trade(trade, exit_px, exit_ts, reason, trading_dates)
                        broker.cancel_open_orders_for_symbol(sym)
                        newly_closed.append(trade)
                        dirty = True
                        break

            elif p_status in {"canceled", "cancelled", "expired", "rejected"}:
                trade["status"] = "rejected" if p_status == "rejected" else "cancelled"
                dirty = True
                continue

        # Also check if a separate exit sell order closed the position (e.g. exit-Sell-<tid>)
        if trade.get("status") == "open" and sym not in positions_by_sym:
            sell_client_prefix = f"{tid}-EXIT"
            matched_sell = None
            for o in orders:
                cid = str(getattr(o, "client_order_id", "") or "")
                o_sym = str(getattr(o, "symbol", "") or "").upper()
                o_side = (o.side.value if hasattr(o.side, "value") else str(o.side)).lower()
                o_stat = (o.status.value if hasattr(o.status, "value") else str(o.status)).lower()
                if o_sym == sym and o_side == "sell" and o_stat == "filled":
                    if cid.startswith(sell_client_prefix) or matched_sell is None:
                        matched_sell = o
                        if cid.startswith(sell_client_prefix):
                            break

            if matched_sell is not None:
                exit_px = round(float(matched_sell.filled_avg_price or 0.0), 4)
                exit_ts = (
                    matched_sell.filled_at.astimezone(timezone.utc)
                    .replace(microsecond=0)
                    .isoformat()
                    .replace("+00:00", "Z")
                    if getattr(matched_sell, "filled_at", None)
                    else utc_now_iso()
                )
                pending_reason = str(trade.get("pending_exit_reason") or "day2")
                _finalize_closed_trade(trade, exit_px, exit_ts, pending_reason, trading_dates)
                broker.cancel_open_orders_for_symbol(sym)
                newly_closed.append(trade)
                dirty = True

    if dirty:
        atomic_write_json(trades_path, trades)

    return newly_closed


def _finalize_closed_trade(
    trade: dict[str, Any],
    exit_price: float,
    exit_time_utc: str,
    exit_reason: str,
    trading_dates: Sequence[date],
) -> None:
    entry_px = float(trade.get("entry_price") or 0.0)
    qty = int(trade.get("qty") or 0)
    pnl_usd = round((exit_price - entry_px) * qty, 2) if entry_px > 0 else 0.0
    pnl_pct = round(((exit_price - entry_px) / entry_px) * 100.0, 4) if entry_px > 0 else 0.0

    entry_ts = str(trade.get("entry_time") or trade.get("created_utc") or exit_time_utc)
    days_held = trading_days_elapsed(to_ny_date(entry_ts), to_ny_date(exit_time_utc), trading_dates)

    trade["status"] = "closed"
    trade["exit_time"] = exit_time_utc
    trade["exit_price"] = round(exit_price, 4)
    trade["exit_reason"] = exit_reason
    trade["pnl_usd"] = pnl_usd
    trade["pnl_pct"] = pnl_pct
    trade["days_held"] = days_held
    trade.pop("pending_exit_reason", None)


def enforce_portfolio_caps_and_cash_guard(
    settings: Settings,
    broker: AlpacaBroker,
    rules: dict[str, Any],
    trading_dates: Sequence[date],
) -> list[dict[str, Any]]:
    """PRD §10 final paragraph: trim any position > abs_cap_pct (10%) back to 8%,
    and if cash < 0 immediately sell the weakest position.
    """
    if settings.dry_run:
        return []

    actions: list[dict[str, Any]] = []
    account = broker.get_account_snapshot()
    positions = broker.get_positions()
    if not positions or account.equity <= 0:
        return actions

    abs_cap_pct = float(rules.get("abs_cap_pct", 10.0))
    target_trim_pct = float(rules.get("entry_cap_pct", 8.0))
    trades_path = settings.data_dir / "trades.json"
    trades: list[dict[str, Any]] = read_json(trades_path, default=[])
    open_trades_by_sym = {
        str(t.get("symbol") or "").upper(): t
        for t in trades
        if str(t.get("status") or "").lower() == "open"
    }

    # 1. Check 10% absolute cap per stock
    for pos in positions:
        pct_of_eq = (pos.market_value / account.equity) * 100.0
        if pct_of_eq > abs_cap_pct and pos.current_price > 0:
            target_val = account.equity * (target_trim_pct / 100.0)
            excess_val = max(0.0, pos.market_value - target_val)
            trim_qty = min(pos.qty, max(1, math.ceil(excess_val / pos.current_price)))
            t_rec = open_trades_by_sym.get(pos.symbol)
            cid = f"{t_rec['id']}-EXIT-CAPTRIM" if t_rec else None
            sell_res = broker.submit_market_sell(pos.symbol, trim_qty, client_order_id=cid)
            if sell_res:
                if t_rec:
                    if trim_qty >= pos.qty:
                        t_rec["pending_exit_reason"] = "cap_trim"
                    else:
                        t_rec["qty"] = pos.qty - trim_qty
                        t_rec["entry_value"] = round(float(t_rec["entry_price"]) * t_rec["qty"], 2)
                actions.append({"action": "cap_trim", "symbol": pos.symbol, "qty": trim_qty})

    # 2. Negative cash emergency check
    refreshed_acct = broker.get_account_snapshot()
    if refreshed_acct.cash < 0:
        refreshed_positions = broker.get_positions()
        if refreshed_positions:
            weakest = min(refreshed_positions, key=lambda p: p.unrealized_plpc)
            t_rec = open_trades_by_sym.get(weakest.symbol)
            cid = f"{t_rec['id']}-EXIT-CASH" if t_rec else None
            sell_res = broker.submit_market_sell(weakest.symbol, weakest.qty, client_order_id=cid)
            if sell_res:
                if t_rec:
                    t_rec["pending_exit_reason"] = "rule_change"
                actions.append({"action": "negative_cash_sell", "symbol": weakest.symbol, "qty": weakest.qty})

    if actions:
        atomic_write_json(trades_path, trades)
        sync_orders_and_positions(settings, broker, trading_dates)

    return actions


def evaluate_and_execute_entries(
    settings: Settings,
    broker: AlpacaBroker,
    verified_signals: Sequence[VerifiedSignal],
    rules: dict[str, Any],
    rule_version: int,
    clock: MarketClock,
    pilot_trading_dates: Sequence[date],
    all_calendar_dates: Sequence[date],
    pilot_end_date: date,
    plan_only: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Rank verified signals, enforce all 7 PRD §10 checks, and place/plan bracket orders.

    Returns (created_trades, seen_records_for_signals, closest_missed_candidate).
    """
    ensure_data_files(settings)
    trades_path = settings.data_dir / "trades.json"
    trades: list[dict[str, Any]] = read_json(trades_path, default=[])
    meta_path = settings.data_dir / "meta.json"
    meta: dict[str, Any] = read_json(meta_path, default={})
    starting_equity = float(meta.get("starting_equity") or 100000.0)

    now_utc = clock.timestamp_utc
    current_ny_date = to_ny_date(now_utc)
    is_last_day = current_ny_date >= pilot_end_date

    threshold, expected_trades, active_count = compute_pacing_threshold(
        rules=rules,
        trades=trades,
        current_ny_date=current_ny_date,
        pilot_trading_dates=pilot_trading_dates,
    )

    # Rank signals by signal_score = materiality * confidence * source_trust
    ranked: list[RankedCandidate] = []
    for sig in verified_signals:
        trust = get_or_init_source_trust(settings, sig.candidate.item.source)
        score = round(sig.materiality * sig.confidence * trust, 4)
        ranked.append(RankedCandidate(signal=sig, source_trust=trust, signal_score=score))

    ranked.sort(
        key=lambda r: (r.signal_score, r.signal.confidence, r.signal.materiality),
        reverse=True,
    )

    account = broker.get_account_snapshot()
    positions = broker.get_positions()
    open_pos_by_sym: dict[str, PositionInfo] = {p.symbol: p for p in positions}
    reserved_buy_cash = broker.get_open_buy_orders_reserved_cash()

    # Map existing sector exposures from open trades + positions
    open_trade_sector: dict[str, str] = {
        str(t.get("symbol") or "").upper(): str(t.get("sector") or "Other")
        for t in trades
        if str(t.get("status") or "").lower() == "open"
    }
    sector_exposure: dict[str, float] = {}
    for p in positions:
        sec = open_trade_sector.get(p.symbol, "Other")
        sector_exposure[sec] = sector_exposure.get(sec, 0.0) + p.market_value

    used_news_ids = {str(t.get("news_id") or "") for t in trades if not t.get("test")}
    recent_syms = build_recent_traded_symbols(trades, current_ny_date, all_calendar_dates, cooldown_trading_days=3)
    entries_today = sum(
        1
        for t in trades
        if not t.get("test")
        and str(t.get("status") or "").lower() in {"open", "closed"}
        and t.get("entry_time")
        and to_ny_date(str(t["entry_time"])) == current_ny_date
    )

    available_cash = account.cash - reserved_buy_cash
    open_count = len(open_pos_by_sym)

    max_entries_per_day = int(rules.get("max_entries_per_day", 8))
    max_open_positions = int(rules.get("max_open_positions", 10))
    entry_cap_pct = float(rules.get("entry_cap_pct", 8.0))
    sector_cap_pct = float(rules.get("sector_cap_pct", 25.0))
    cash_floor_pct = float(rules.get("cash_floor_pct", 15.0))
    stop_loss_pct = float(rules.get("stop_loss_pct", 4.0))
    take_profit_pct = float(rules.get("take_profit_pct", 7.0))
    hold_cap_days = min(2, max(1, int(rules.get("max_hold_days", 3))))

    loss_stop_reason = check_loss_stops(account, starting_equity, rules)
    in_window, window_reason = is_within_entry_window_utc(now_utc, is_last_pilot_day=is_last_day)

    created_trades: list[dict[str, Any]] = []
    seen_records: list[dict[str, Any]] = []
    closest_missed: dict[str, Any] | None = None
    acted_symbols: set[str] = set()

    for rc in ranked:
        sig = rc.signal
        item = sig.candidate.item
        sym = sig.symbol

        def _record_skip(reason: str) -> None:
            nonlocal closest_missed
            if closest_missed is None or rc.signal_score > float(closest_missed.get("signal_score", 0.0)):
                closest_missed = {
                    "symbol": sym,
                    "signal_score": rc.signal_score,
                    "threshold": threshold,
                    "headline": item.headline,
                    "skip_reason": reason,
                }
            if reason == "market_closed" or reason.startswith("before_entry_window_utc"):
                # Keep pre-market positive catalysts eligible for the 14:45 UTC market-open window
                return
            seen_records.append(
                {
                    "news_id": item.news_id,
                    "url_hash": item.url_hash,
                    "url": item.url,
                    "headline": item.headline,
                    "source": item.source,
                    "symbols": [sym],
                    "signal_score": rc.signal_score,
                    "decision": "skipped",
                    "skip_reason": reason,
                }
            )

        if rc.signal_score < threshold:
            _record_skip(f"score_below_threshold({rc.signal_score:.3f}<{threshold:.3f})")
            continue

        if rules.get("trading_paused") is True:
            _record_skip("trading_paused_by_rule")
            continue

        if not plan_only and not settings.dry_run:
            if not clock.is_open:
                _record_skip("market_closed")
                continue
            if not in_window:
                _record_skip(window_reason or "outside_entry_window_utc")
                continue

        if loss_stop_reason:
            _record_skip(loss_stop_reason)
            continue

        if entries_today >= max_entries_per_day:
            _record_skip(f"max_entries_per_day_reached({max_entries_per_day})")
            continue

        if open_count >= max_open_positions:
            _record_skip(f"max_open_positions_reached({max_open_positions})")
            continue

        if sym in acted_symbols or sym in open_pos_by_sym or sym in recent_syms:
            _record_skip(f"duplicate_or_recent_symbol:{sym}")
            continue

        if item.news_id in used_news_ids:
            _record_skip("duplicate_news_id")
            continue

        quote = broker.get_live_quote(sym)
        if quote is None or quote.effective_entry_price <= 0:
            _record_skip(f"no_live_quote:{sym}")
            continue

        ask_ref = quote.effective_entry_price
        if ask_ref < float(rules.get("min_price", 5.0)):
            _record_skip(f"ask_below_min_price(${ask_ref:.2f})")
            continue

        pct, qty, order_val = compute_position_size(
            equity=account.equity,
            latest_ask=ask_ref,
            signal_score=rc.signal_score,
            threshold=threshold,
            rules=rules,
        )
        if qty < 1:
            _record_skip(f"qty_less_than_1_share(ask=${ask_ref:.2f})")
            continue

        # Gate 5a: position <= entry_cap_pct of equity
        if order_val > account.equity * (entry_cap_pct / 100.0) + 0.01:
            _record_skip(f"entry_cap_exceeded(${order_val:.2f})")
            continue

        # Gate 5b: sector total <= sector_cap_pct of equity
        new_sec_val = sector_exposure.get(sig.sector, 0.0) + order_val
        if new_sec_val > account.equity * (sector_cap_pct / 100.0) + 0.01:
            _record_skip(f"sector_cap_exceeded:{sig.sector}")
            continue

        # Gate 5c: cash after order >= cash_floor_pct of equity (using CASH, never buying_power)
        cash_floor_usd = account.equity * (cash_floor_pct / 100.0)
        if (available_cash - order_val) < cash_floor_usd:
            _record_skip(
                f"cash_floor_check_failed(after=${available_cash - order_val:.0f}<floor=${cash_floor_usd:.0f})"
            )
            continue

        # Gate 6: guaranteed exit date & bracket prices
        exit_target_date = nth_trading_day_after(current_ny_date, hold_cap_days, all_calendar_dates)
        if exit_target_date is None or exit_target_date > pilot_end_date:
            exit_target_date = pilot_end_date

        stop_px = round(ask_ref * (1.0 - stop_loss_pct / 100.0), 2)
        target_px = round(ask_ref * (1.0 + take_profit_pct / 100.0), 2)

        tid = next_trade_id(trades, current_ny_date)
        now_iso = utc_now_iso()

        is_planned_only = plan_only or settings.dry_run
        alpaca_order_id: str | None = None

        if not is_planned_only:
            order_res = broker.submit_bracket_buy(
                symbol=sym,
                qty=qty,
                entry_ref_price=ask_ref,
                stop_loss_pct=stop_loss_pct,
                take_profit_pct=take_profit_pct,
                client_order_id=tid,
            )
            alpaca_order_id = order_res["alpaca_order_id"]
            stop_px = order_res["stop_price"]
            target_px = order_res["target_price"]

        trade_record: dict[str, Any] = {
            "id": tid,
            "created_utc": now_iso,
            "alpaca_order_id": alpaca_order_id,
            "symbol": sym,
            "sector": sig.sector,
            "status": "planned" if is_planned_only else "open",
            "entry_time": now_iso,
            "entry_price": round(ask_ref, 4),
            "qty": qty,
            "entry_value": order_val,
            "pct_of_equity_at_entry": round((order_val / account.equity) * 100.0, 3),
            "stop_price": stop_px,
            "target_price": target_px,
            "must_sell_by": exit_target_date.isoformat(),
            "exit_time": None,
            "exit_price": None,
            "exit_reason": None,
            "pnl_usd": None,
            "pnl_pct": None,
            "days_held": 0,
            "news_id": item.news_id,
            "source": item.source,
            "news_url": item.url,
            "news_headline": item.headline,
            "news_time": item.published_utc,
            "news_quote": sig.supporting_quote,
            "event_type": sig.event_type,
            "materiality": sig.materiality,
            "confidence": sig.confidence,
            "source_trust_at_entry": rc.source_trust,
            "signal_score": rc.signal_score,
            "effective_threshold": threshold,
            "expected_trades_at_entry": expected_trades,
            "active_trades_at_entry": active_count,
            "reason": sig.reason,
            "rule_version": rule_version,
            "dry_run": settings.dry_run,
            "test": False,
        }

        trades.append(trade_record)
        created_trades.append(trade_record)
        acted_symbols.add(sym)
        used_news_ids.add(item.news_id)

        if not is_planned_only:
            available_cash -= order_val
            sector_exposure[sig.sector] = new_sec_val
            entries_today += 1
            open_count += 1

            seen_records.append(
                {
                    "news_id": item.news_id,
                    "url_hash": item.url_hash,
                    "url": item.url,
                    "headline": item.headline,
                    "source": item.source,
                    "symbols": [sym],
                    "signal_score": rc.signal_score,
                    "decision": "traded",
                    "skip_reason": None,
                    "trade_id": tid,
                }
            )

    if created_trades:
        atomic_write_json(trades_path, trades)

    # Only mark news_seen permanently when not doing a pre-open dry preview
    if not plan_only:
        append_news_seen_records(settings, seen_records)

    if closest_missed is not None:
        meta["last_closest_candidate"] = closest_missed
        atomic_write_json(meta_path, meta)

    return created_trades, seen_records, closest_missed
