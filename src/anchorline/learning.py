"""Step 13 source trust learning from closed trades (PRD §12)."""

from __future__ import annotations

from typing import Any

from anchorline.rules_engine import clamp
from anchorline.settings import Settings
from anchorline.store import atomic_write_json, ensure_data_files, read_json, utc_now_iso


def compute_updated_trust(trust_old: float, pnl_pct: float) -> float:
    """PRD §12 formula:
    trust_new = clamp(trust_old + 0.10 * sign(ret) * min(|ret| / 4, 1), 0.3, 1.5)
    where ret = pnl_pct in percentage points (e.g. +4.0 for +4%).
    """
    if pnl_pct > 0:
        sign = 1.0
    elif pnl_pct < 0:
        sign = -1.0
    else:
        sign = 0.0

    step = 0.10 * sign * min(abs(pnl_pct) / 4.0, 1.0)
    return round(clamp(trust_old + step, 0.3, 1.5), 4)


def apply_learning_from_closed_trades(settings: Settings) -> list[dict[str, Any]]:
    """Update source trust for any newly closed non-test trades not yet learned from."""
    ensure_data_files(settings)
    trades_path = settings.data_dir / "trades.json"
    sources_path = settings.data_dir / "sources.json"

    trades: list[dict[str, Any]] = read_json(trades_path, default=[])
    sources: dict[str, Any] = read_json(sources_path, default={})

    updates: list[dict[str, Any]] = []
    dirty = False
    now_iso = utc_now_iso()

    for trade in trades:
        if trade.get("test") is True or trade.get("dry_run") is True:
            continue
        if str(trade.get("status") or "").lower() != "closed":
            continue
        if trade.get("learning_applied") is True:
            continue
        if trade.get("pnl_pct") is None:
            continue

        src_key = str(trade.get("source") or "alpaca_news").strip().lower()
        if src_key not in sources:
            sources[src_key] = {
                "id": f"SRC-{src_key}",
                "created_utc": now_iso,
                "trust": 1.0 if "edgar" in src_key else 0.9,
                "tier": "primary" if "edgar" in src_key else "wire/news",
                "wins": 0,
                "losses": 0,
                "history": [],
            }

        entry = sources[src_key]
        old_trust = float(entry.get("trust", 0.9))
        ret = float(trade["pnl_pct"])
        new_trust = compute_updated_trust(old_trust, ret)

        if ret > 0:
            entry["wins"] = int(entry.get("wins", 0)) + 1
        elif ret < 0:
            entry["losses"] = int(entry.get("losses", 0)) + 1

        exit_ts = str(trade.get("exit_time") or now_iso)
        hist_item = {
            "date": exit_ts[:10],
            "timestamp_utc": exit_ts,
            "old": old_trust,
            "new": new_trust,
            "pnl_pct": round(ret, 4),
            "trade_id": trade["id"],
            "symbol": trade.get("symbol"),
        }
        history = list(entry.get("history") or [])
        history.append(hist_item)
        entry["history"] = history
        entry["trust"] = new_trust

        trade["learning_applied"] = True
        updates.append({"source": src_key, **hist_item})
        dirty = True

    if dirty:
        atomic_write_json(sources_path, sources)
        atomic_write_json(trades_path, trades)

    return updates
