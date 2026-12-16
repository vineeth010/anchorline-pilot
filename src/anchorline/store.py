"""Atomic JSON read/write, data file bootstrapping, docs/data sync, and git state commit helper."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from anchorline.settings import Settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def make_record_id(prefix: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}-{stamp}-{uuid.uuid4().hex[:6]}"


def atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically via temp file + fsync + os.replace (PRD §7)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return copy.deepcopy(default)
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def ensure_data_files(settings: Settings) -> None:
    """Initialize all data/*.json files on first run without overwriting existing state."""
    data_dir = settings.data_dir
    cfg_dir = settings.config_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    now = utc_now_iso()

    meta_path = data_dir / "meta.json"
    if not meta_path.exists():
        atomic_write_json(
            meta_path,
            {
                "id": "meta",
                "created_utc": now,
                "starting_equity": 100000.0,
                "starting_equity_locked": False,
                "starting_spy_close": None,
                "account_configured": False,
                "last_setup_utc": None,
                "last_news_cursor_utc": None,
                "last_edgar_cursor_utc": None,
                "last_quiet_reason": None,
            },
        )

    sources_path = data_dir / "sources.json"
    if not sources_path.exists():
        seed_sources = read_json(cfg_dir / "sources.json", default={})
        for key, entry in seed_sources.items():
            entry.setdefault("id", f"SRC-{key}")
            entry.setdefault("created_utc", now)
        atomic_write_json(sources_path, seed_sources)

    families_path = data_dir / "families.json"
    if not families_path.exists():
        seed_families = read_json(cfg_dir / "families.json", default=[])
        for entry in seed_families:
            entry.setdefault("id", entry.get("code", make_record_id("FAM")))
            entry.setdefault("created_utc", now)
        atomic_write_json(families_path, seed_families)

    list_files = (
        "trades.json",
        "news_seen.json",
        "emails.json",
        "reports.json",
        "costs.json",
        "nav.json",
        "runs.json",
    )
    for filename in list_files:
        fp = data_dir / filename
        if not fp.exists():
            atomic_write_json(fp, [])


def append_run_heartbeat(
    settings: Settings,
    job: str,
    start_utc: str,
    end_utc: str,
    status: str,
    error_text: str | None = None,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append heartbeat entry to data/runs.json (keep last 500, secrets scrubbed)."""
    ensure_data_files(settings)
    runs_path = settings.data_dir / "runs.json"
    runs: list[dict[str, Any]] = read_json(runs_path, default=[])
    record: dict[str, Any] = {
        "id": make_record_id("RUN"),
        "created_utc": end_utc,
        "job": job,
        "start_utc": start_utc,
        "end_utc": end_utc,
        "status": status,
        "dry_run": settings.dry_run,
        "error": settings.redact(error_text) if error_text else None,
        "summary": summary or {},
    }
    runs.append(record)
    if len(runs) > 500:
        runs = runs[-500:]
    atomic_write_json(runs_path, runs)
    return record


def sync_docs_data(settings: Settings) -> None:
    """Copy data/*.json and active config JSON files into docs/data/ for GitHub Pages."""
    ensure_data_files(settings)
    docs_data = settings.docs_dir / "data"
    docs_data.mkdir(parents=True, exist_ok=True)

    nojekyll = settings.docs_dir / ".nojekyll"
    if not nojekyll.exists():
        nojekyll.write_text("", encoding="utf-8")

    for src in sorted(settings.data_dir.glob("*.json")):
        dst = docs_data / src.name
        payload = read_json(src)
        atomic_write_json(dst, payload)

    for cfg_name in ("pilot.json", "rules.json", "costs.json"):
        cfg_src = settings.config_dir / cfg_name
        if cfg_src.exists():
            atomic_write_json(docs_data / cfg_name, read_json(cfg_src))


def git_commit_and_push(
    repo_root: Path,
    message: str,
    paths: list[str] | None = None,
    max_retries: int = 3,
) -> bool:
    """Commit and push state updates with git pull --rebase and 3x retry (PRD §6)."""
    target_paths = paths or ["data", "docs/data", "config/rules.json", "config/pilot.json"]

    def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            cwd=str(repo_root),
            text=True,
            capture_output=True,
            check=False,
        )

    existing = [p for p in target_paths if (repo_root / p).exists()]
    if not existing:
        return False

    _run(["git", "add", "--", *existing])
    diff_chk = _run(["git", "diff", "--cached", "--quiet"])
    if diff_chk.returncode == 0:
        return False  # Nothing changed

    commit_res = _run(["git", "commit", "-m", message])
    if commit_res.returncode != 0:
        raise RuntimeError(f"git commit failed: {commit_res.stderr.strip()}")

    for attempt in range(1, max_retries + 1):
        pull_res = _run(["git", "pull", "--rebase", "origin", "main"])
        if pull_res.returncode != 0:
            _run(["git", "rebase", "--abort"])
            if attempt == max_retries:
                raise RuntimeError(f"git pull --rebase failed after {max_retries} attempts.")
            time.sleep(2 * attempt)
            continue

        push_res = _run(["git", "push", "origin", "main"])
        if push_res.returncode == 0:
            return True
        if attempt < max_retries:
            time.sleep(2 * attempt)

    raise RuntimeError(f"git push failed after {max_retries} attempts.")
