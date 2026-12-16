"""CLI entrypoint for Anchorline Capital paper-trading pilot jobs (PRD §6, §19).

Usage:
    python -m anchorline.main <pre_open|intraday|exit|report|setup|dashboard> [--commit-push]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any

from anchorline.ai_gemini import GeminiService
from anchorline.broker import AlpacaBroker, to_ny_date
from anchorline.dashboard_build import build_dashboard_data
from anchorline.email_in import poll_and_process_inbound_emails
from anchorline.exits import enforce_rule_change_exits, run_scheduled_exits
from anchorline.filters import build_recent_traded_symbols, filter_news_items
from anchorline.learning import apply_learning_from_closed_trades
from anchorline.nav import record_nav_snapshot
from anchorline.news_alpaca import NewsItem, fetch_alpaca_news
from anchorline.report import IST_TZ, send_daily_report_if_due
from anchorline.rules_engine import (
    append_news_seen_records,
    enforce_portfolio_caps_and_cash_guard,
    evaluate_and_execute_entries,
    is_within_entry_window_utc,
    sync_orders_and_positions,
)
from anchorline.settings import (
    Settings,
    get_active_rules,
    load_pilot_config,
    load_settings,
)
from anchorline.setup_account import run_setup_account
from anchorline.store import (
    append_run_heartbeat,
    atomic_write_json,
    ensure_data_files,
    git_commit_and_push,
    read_json,
    utc_now_iso,
)


def _collect_all_news(settings: Settings, now_utc: datetime) -> list[NewsItem]:
    """Fetch recent news from Alpaca News API (and SEC EDGAR 8-K when enabled).

    Uses an overlapping look-back window and relies on data/news_seen.json for exact deduplication
    so pre-market catalysts remain eligible when the 14:45 UTC entry window opens.
    """
    meta: dict[str, Any] = read_json(settings.data_dir / "meta.json", default={})
    last_cursor = meta.get("last_news_cursor_utc")
    # Overlap by up to 6 hours if cursor exists so pre-market items deferred before 14:45 UTC are re-checked
    effective_since: str | None = None
    if last_cursor:
        overlap_dt = now_utc - timedelta(hours=6)
        effective_since = overlap_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    alpaca_items, new_cursor = fetch_alpaca_news(
        settings=settings,
        since_utc=effective_since,
        now_utc=now_utc,
        max_pages=4,
    )

    edgar_items: list[NewsItem] = []
    try:
        from anchorline.news_edgar import fetch_edgar_8k_news

        edgar_items = fetch_edgar_8k_news(settings=settings, now_utc=now_utc)
    except ImportError:
        pass
    except Exception as exc:
        # Never block Alpaca trading if SEC EDGAR has a transient 503
        meta["last_edgar_warning"] = settings.redact(str(exc))[:240]

    meta["last_news_cursor_utc"] = new_cursor
    atomic_write_json(settings.data_dir / "meta.json", meta)

    combined = list(alpaca_items) + list(edgar_items)
    combined.sort(key=lambda x: x.published_utc)
    return combined


def _run_news_scoring_and_entries(
    settings: Settings,
    broker: AlpacaBroker,
    gemini: GeminiService,
    rules: dict[str, Any],
    rule_version: int,
    pilot_trading_dates: list[date],
    all_calendar_dates: list[date],
    pilot_end_date: date,
    plan_only: bool,
) -> dict[str, Any]:
    clock = broker.get_clock()
    now_utc = clock.timestamp_utc
    current_ny_date = to_ny_date(now_utc)

    raw_items = _collect_all_news(settings, now_utc)
    news_seen: list[dict[str, Any]] = read_json(settings.data_dir / "news_seen.json", default=[])
    seen_ids = {str(r.get("news_id") or "") for r in news_seen if r.get("news_id")}
    seen_hashes = {str(r.get("url_hash") or "") for r in news_seen if r.get("url_hash")}

    trades: list[dict[str, Any]] = read_json(settings.data_dir / "trades.json", default=[])
    open_syms = {p.symbol for p in broker.get_positions()}
    recent_syms = build_recent_traded_symbols(trades, current_ny_date, all_calendar_dates, cooldown_trading_days=3)
    tradable_assets = broker.get_tradable_assets()

    survivors, step7_skipped = filter_news_items(
        items=raw_items,
        seen_ids=seen_ids,
        seen_url_hashes=seen_hashes,
        tradable_assets=tradable_assets,
        open_position_symbols=open_syms,
        recent_traded_symbols=recent_syms,
        rules=rules,
        stats_lookup_fn=broker.get_20d_stats,
        now_utc=now_utc,
    )

    if not plan_only:
        append_news_seen_records(
            settings,
            [
                {
                    "news_id": rec.item.news_id,
                    "url_hash": rec.item.url_hash,
                    "url": rec.item.url,
                    "headline": rec.item.headline,
                    "source": rec.item.source,
                    "symbols": rec.item.symbols[:5],
                    "signal_score": None,
                    "decision": "skipped",
                    "skip_reason": rec.skip_reason,
                }
                for rec in step7_skipped
            ],
        )

    verified_signals, ai_rejected, ai_cap_hit = gemini.score_candidates(
        candidates=survivors,
        rules=rules,
        batch_size=10,
    )

    if ai_cap_hit:
        meta = read_json(settings.data_dir / "meta.json", default={})
        meta["ai_cap_reached_date"] = now_utc.strftime("%Y-%m-%d")
        atomic_write_json(settings.data_dir / "meta.json", meta)

    if not plan_only:
        append_news_seen_records(
            settings,
            [
                {
                    "news_id": cand.item.news_id,
                    "url_hash": cand.item.url_hash,
                    "url": cand.item.url,
                    "headline": cand.item.headline,
                    "source": cand.item.source,
                    "symbols": cand.eligible_symbols,
                    "signal_score": None,
                    "decision": "skipped",
                    "skip_reason": reason,
                }
                for cand, reason in ai_rejected
            ],
        )

    created_trades, _, closest = evaluate_and_execute_entries(
        settings=settings,
        broker=broker,
        verified_signals=verified_signals,
        rules=rules,
        rule_version=rule_version,
        clock=clock,
        pilot_trading_dates=pilot_trading_dates,
        all_calendar_dates=all_calendar_dates,
        pilot_end_date=pilot_end_date,
        plan_only=plan_only,
    )

    return {
        "fetched_news": len(raw_items),
        "step7_survivors": len(survivors),
        "ai_verified": len(verified_signals),
        "trades_created": len(created_trades),
        "closest_missed": closest["symbol"] if closest else None,
    }


def execute_job(job: str, settings: Settings | None = None) -> dict[str, Any]:
    start_utc = utc_now_iso()
    cfg = settings or load_settings(
        require_alpaca=(job != "dashboard"),
        require_all_secrets=(job in {"pre_open", "intraday", "report"}),
    )
    ensure_data_files(cfg)

    if job == "setup":
        res = run_setup_account(cfg)
        build_dashboard_data(cfg)
        append_run_heartbeat(cfg, job, start_utc, utc_now_iso(), "ok", summary=res)
        return res

    if job == "dashboard":
        build_dashboard_data(cfg)
        res = {"dashboard_synced": True}
        append_run_heartbeat(cfg, job, start_utc, utc_now_iso(), "ok", summary=res)
        return res

    broker = AlpacaBroker(cfg)
    gemini = GeminiService(cfg)
    summary: dict[str, Any] = {"job": job, "dry_run": cfg.dry_run}

    try:
        # Step 1: Inbound email handling runs on pre_open & intraday even outside pilot dates (PRD §6)
        if job in {"pre_open", "intraday"}:
            processed_emails = poll_and_process_inbound_emails(cfg, gemini)
            summary["emails_processed"] = len(processed_emails)

        # Reload pilot dates & active rules AFTER processing any emailed rule/date updates
        pilot = load_pilot_config(cfg.repo_root)
        pilot_start_date = date.fromisoformat(pilot["start"])
        pilot_end_date = date.fromisoformat(pilot["end"])
        rule_version, rules, _ = get_active_rules(cfg.repo_root)

        clock = broker.get_clock()
        now_utc = clock.timestamp_utc
        current_ny_date = to_ny_date(now_utc)
        current_ist_date = now_utc.astimezone(IST_TZ).date()

        cal_start = min(pilot_start_date, current_ny_date) - timedelta(days=15)
        cal_end = max(pilot_end_date, current_ny_date) + timedelta(days=15)
        all_calendar_dates = broker.get_trading_dates(cal_start, cal_end)
        pilot_trading_dates = [
            d for d in all_calendar_dates if pilot_start_date <= d <= pilot_end_date
        ]

        # Step 2: Sync fills and update source-trust learning on any newly closed trades
        newly_closed = sync_orders_and_positions(cfg, broker, all_calendar_dates)
        learned = apply_learning_from_closed_trades(cfg)
        summary["newly_closed"] = len(newly_closed)
        summary["trust_updates"] = len(learned)

        in_pilot_ny = pilot_start_date <= current_ny_date <= pilot_end_date
        in_pilot_ist = pilot_start_date <= current_ist_date <= pilot_end_date
        is_us_trading_day = current_ny_date in set(all_calendar_dates)

        if job == "pre_open":
            # Check morning-after-pilot final wrap-up report (Decision D7)
            is_morning_after_end = (
                current_ist_date == (pilot_end_date + timedelta(days=1))
                and now_utc.hour < 10
            )
            if is_morning_after_end:
                record_nav_snapshot(cfg, broker)
                rpt = send_daily_report_if_due(cfg, now_utc=now_utc, is_final_wrapup=True)
                summary["final_report_sent"] = bool(rpt)
            elif in_pilot_ny or cfg.dry_run:
                if is_us_trading_day or cfg.dry_run:
                    pipeline_stats = _run_news_scoring_and_entries(
                        settings=cfg,
                        broker=broker,
                        gemini=gemini,
                        rules=rules,
                        rule_version=rule_version,
                        pilot_trading_dates=pilot_trading_dates,
                        all_calendar_dates=all_calendar_dates,
                        pilot_end_date=pilot_end_date,
                        plan_only=True,
                    )
                    summary.update(pipeline_stats)
                record_nav_snapshot(cfg, broker)
                if is_us_trading_day or cfg.dry_run:
                    rpt = send_daily_report_if_due(cfg, now_utc=now_utc, is_final_wrapup=False)
                    summary["daily_report_sent"] = bool(rpt)
            else:
                summary["skipped_outside_pilot_window"] = True
                record_nav_snapshot(cfg, broker)

        elif job == "intraday":
            rule_exits = enforce_rule_change_exits(
                cfg, broker, rules, current_ny_date, all_calendar_dates
            )
            cap_actions = enforce_portfolio_caps_and_cash_guard(
                cfg, broker, rules, all_calendar_dates
            )
            summary["rule_exits"] = len(rule_exits)
            summary["cap_actions"] = len(cap_actions)

            if (in_pilot_ny and is_us_trading_day) or cfg.dry_run:
                is_last_day = current_ny_date >= pilot_end_date
                in_win, win_note = is_within_entry_window_utc(now_utc, is_last_pilot_day=is_last_day)
                if (clock.is_open and in_win) or cfg.dry_run:
                    pipeline_stats = _run_news_scoring_and_entries(
                        settings=cfg,
                        broker=broker,
                        gemini=gemini,
                        rules=rules,
                        rule_version=rule_version,
                        pilot_trading_dates=pilot_trading_dates,
                        all_calendar_dates=all_calendar_dates,
                        pilot_end_date=pilot_end_date,
                        plan_only=cfg.dry_run,
                    )
                    summary.update(pipeline_stats)
                else:
                    summary["entry_window_status"] = win_note or "market_closed"
            else:
                summary["skipped_outside_pilot_window"] = True

            # Decision D10: every intraday run at or after 19:30 UTC also executes idempotent scheduled exits
            # so Day +2 / pilot_end exits cannot be missed if a concurrent workflow run is cancelled.
            if now_utc.astimezone(timezone.utc).time() >= dt_time(19, 30):
                has_open_pos = len(broker.get_positions()) > 0
                if (in_pilot_ny and is_us_trading_day) or (
                    current_ny_date >= pilot_end_date and has_open_pos
                ):
                    exited = run_scheduled_exits(
                        settings=cfg,
                        broker=broker,
                        rules=rules,
                        current_ny_date=current_ny_date,
                        pilot_end_date=pilot_end_date,
                        all_calendar_dates=all_calendar_dates,
                    )
                    learned_after = apply_learning_from_closed_trades(cfg)
                    summary["positions_exited"] = len(exited)
                    summary["trust_updates"] = summary.get("trust_updates", 0) + len(learned_after)

            record_nav_snapshot(cfg, broker)

        elif job == "exit":
            has_open_pos = len(broker.get_positions()) > 0
            if (in_pilot_ny and is_us_trading_day) or (current_ny_date >= pilot_end_date and has_open_pos):
                exited = run_scheduled_exits(
                    settings=cfg,
                    broker=broker,
                    rules=rules,
                    current_ny_date=current_ny_date,
                    pilot_end_date=pilot_end_date,
                    all_calendar_dates=all_calendar_dates,
                )
                learned_after = apply_learning_from_closed_trades(cfg)
                summary["positions_exited"] = len(exited)
                summary["trust_updates"] = summary.get("trust_updates", 0) + len(learned_after)
            else:
                summary["skipped_outside_pilot_window"] = True

            record_nav_snapshot(cfg, broker)

        elif job == "report":
            record_nav_snapshot(cfg, broker)
            rpt = send_daily_report_if_due(cfg, now_utc=now_utc, is_final_wrapup=False, force=cfg.dry_run)
            summary["daily_report_sent"] = bool(rpt)

        else:
            raise ValueError(f"Unknown job: {job}")

        build_dashboard_data(cfg)
        append_run_heartbeat(cfg, job, start_utc, utc_now_iso(), "ok", summary=summary)
        build_dashboard_data(cfg)
        return summary

    except Exception as exc:
        err_clean = cfg.redact(str(exc))
        append_run_heartbeat(
            cfg,
            job=job,
            start_utc=start_utc,
            end_utc=utc_now_iso(),
            status="error",
            error_text=err_clean,
            summary=summary,
        )
        build_dashboard_data(cfg)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Anchorline Capital paper-trading pilot runner")
    parser.add_argument(
        "job",
        choices=["pre_open", "intraday", "exit", "report", "setup", "dashboard"],
        help="Pipeline job to execute",
    )
    parser.add_argument(
        "--commit-push",
        action="store_true",
        help="Commit and push updated data/ and docs/data/ back to origin/main",
    )
    args = parser.parse_args(argv)

    settings = load_settings(
        require_alpaca=(args.job != "dashboard"),
        require_all_secrets=(args.job in {"pre_open", "intraday", "report"}),
    )

    exit_code = 0
    try:
        res = execute_job(args.job, settings=settings)
        print(json.dumps(res, indent=2))
    except Exception as exc:
        print(f"JOB FAILED ({args.job}): {settings.redact(str(exc))}", file=sys.stderr)
        exit_code = 1

    if args.commit_push:
        try:
            pushed = git_commit_and_push(
                repo_root=settings.repo_root,
                message=f"chore(state): {args.job} run update [skip ci]",
            )
            print(f"State git push: {'pushed' if pushed else 'no_changes'}")
        except Exception as git_exc:
            print(f"GIT PUSH ERROR: {settings.redact(str(git_exc))}", file=sys.stderr)
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
