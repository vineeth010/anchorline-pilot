"""Step 12 exit execution: simplified Day +2 time exit, pilot-end full liquidation,
and emailed rule-change exits (PRD §11, §13, Decision D6).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Sequence

from anchorline.broker import AlpacaBroker, to_ny_date, trading_days_elapsed
from anchorline.rules_engine import sync_orders_and_positions
from anchorline.settings import Settings
from anchorline.store import atomic_write_json, ensure_data_files, read_json


def run_scheduled_exits(
    settings: Settings,
    broker: AlpacaBroker,
    rules: dict[str, Any],
    current_ny_date: date,
    pilot_end_date: date,
    all_calendar_dates: Sequence[date],
    force_close_all: bool = False,
) -> list[dict[str, Any]]:
    """Close positions at exit window (19:30/20:00 UTC) on trading day +2 (or tightened max_hold_days)
    and close ALL open positions on pilot's last day (Decision D6).
    """
    ensure_data_files(settings)
    if settings.dry_run:
        return []

    # First sync any fills or broker-triggered stop/target legs
    sync_orders_and_positions(settings, broker, all_calendar_dates)

    trades_path = settings.data_dir / "trades.json"
    trades: list[dict[str, Any]] = read_json(trades_path, default=[])
    positions_by_sym = {p.symbol: p for p in broker.get_positions()}

    # Guard against duplicate market sells if an exit market sell is already in flight
    open_orders = broker.get_orders(status="open", nested=False)
    inflight_market_sells: set[str] = set()
    for o in open_orders:
        o_sym = str(getattr(o, "symbol", "") or "").upper()
        o_side = (o.side.value if hasattr(o.side, "value") else str(o.side)).lower()
        raw_t: Any = getattr(o, "type", None) or getattr(o, "order_type", "")
        o_type = str(getattr(raw_t, "value", raw_t)).lower()
        if o_sym and o_side == "sell" and o_type == "market":
            inflight_market_sells.add(o_sym)

    all_orders = broker.get_orders(status="all", nested=False, limit=200)
    existing_cids = {str(getattr(o, "client_order_id", "") or "") for o in all_orders}

    # Simplified rule (Decision D6): max hold at exit run is min(2, rules["max_hold_days"])
    max_hold_limit = min(2, max(1, int(rules.get("max_hold_days", 3))))
    is_pilot_end = force_close_all or (current_ny_date >= pilot_end_date)

    exited: list[dict[str, Any]] = []
    dirty = False

    for trade in trades:
        if str(trade.get("status") or "").lower() != "open":
            continue

        sym = str(trade.get("symbol") or "").upper()
        if sym in inflight_market_sells:
            continue
        pos = positions_by_sym.get(sym)
        if pos is None or pos.qty <= 0:
            continue

        entry_ts = str(trade.get("entry_time") or trade.get("created_utc") or "")
        entry_date = to_ny_date(entry_ts)
        days_held = trading_days_elapsed(entry_date, current_ny_date, all_calendar_dates)

        exit_reason: str | None = None
        if is_pilot_end:
            exit_reason = "pilot_end"
        elif days_held >= max_hold_limit:
            exit_reason = f"day{max_hold_limit}"

        if exit_reason is None:
            continue

        base_cid = f"{trade['id']}-EXIT-{exit_reason.upper()}"
        cid = base_cid
        attempt_idx = 2
        while cid in existing_cids:
            cid = f"{base_cid}-R{attempt_idx}"
            attempt_idx += 1

        sell_res = broker.submit_market_sell(sym, pos.qty, client_order_id=cid)
        if sell_res:
            trade["pending_exit_reason"] = exit_reason
            dirty = True
            exited.append(
                {
                    "trade_id": trade["id"],
                    "symbol": sym,
                    "qty": sell_res["qty"],
                    "exit_reason": exit_reason,
                    "days_held": days_held,
                }
            )

    if dirty:
        atomic_write_json(trades_path, trades)
        sync_orders_and_positions(settings, broker, all_calendar_dates)

    # Sweep any orphan open sell orders on symbols no longer held
    held_after = {p.symbol for p in broker.get_positions()}
    for o in broker.get_orders(status="open", nested=False):
        o_sym = str(getattr(o, "symbol", "") or "").upper()
        o_side = (o.side.value if hasattr(o.side, "value") else str(o.side)).lower()
        if o_side == "sell" and o_sym and o_sym not in held_after:
            broker.cancel_open_orders_for_symbol(o_sym)

    return exited


def enforce_rule_change_exits(
    settings: Settings,
    broker: AlpacaBroker,
    rules: dict[str, Any],
    current_ny_date: date,
    all_calendar_dates: Sequence[date],
) -> list[dict[str, Any]]:
    """PRD §13 #6: If a newly emailed rule blocks a held symbol/sector or shortens max_hold_days
    below current days_held, close affected positions at the next market-open run.
    """
    if settings.dry_run:
        return []

    clock = broker.get_clock()
    if not clock.is_open:
        return []

    trades_path = settings.data_dir / "trades.json"
    trades: list[dict[str, Any]] = read_json(trades_path, default=[])
    positions_by_sym = {p.symbol: p for p in broker.get_positions()}

    blocked_syms = {str(s).strip().upper() for s in (rules.get("blocked_symbols") or [])}
    blocked_secs = {str(s).strip().lower() for s in (rules.get("blocked_sectors") or [])}
    allowed_secs = {str(s).strip().lower() for s in (rules.get("allowed_sectors") or []) if str(s).strip()}
    max_hold_limit = min(2, max(1, int(rules.get("max_hold_days", 3))))

    closed_actions: list[dict[str, Any]] = []
    dirty = False

    for trade in trades:
        if str(trade.get("status") or "").lower() != "open":
            continue
        if trade.get("test") is True:
            continue

        sym = str(trade.get("symbol") or "").upper()
        sec = str(trade.get("sector") or "Other").lower()
        pos = positions_by_sym.get(sym)
        if pos is None or pos.qty <= 0:
            continue

        entry_date = to_ny_date(str(trade.get("entry_time") or trade.get("created_utc")))
        days_held = trading_days_elapsed(entry_date, current_ny_date, all_calendar_dates)

        must_close = (
            sym in blocked_syms
            or sec in blocked_secs
            or (bool(allowed_secs) and sec not in allowed_secs)
            or days_held > max_hold_limit
        )
        if not must_close:
            continue

        cid = f"{trade['id']}-EXIT-RULECHG"
        sell_res = broker.submit_market_sell(sym, pos.qty, client_order_id=cid)
        if sell_res:
            trade["pending_exit_reason"] = "rule_change"
            dirty = True
            closed_actions.append({"trade_id": trade["id"], "symbol": sym, "exit_reason": "rule_change"})

    if dirty:
        atomic_write_json(trades_path, trades)
        sync_orders_and_positions(settings, broker, all_calendar_dates)

    return closed_actions
