"""Environment & configuration loading, strict paper-URL guard, and secret redaction."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ALLOWED_ALPACA_BASE_URL = "https://paper-api.alpaca.markets"

REQUIRED_ENV_NAMES = (
    "ALPACA_API_KEY_ID",
    "ALPACA_API_SECRET_KEY",
    "ALPACA_BASE_URL",
    "GMAIL_ADDRESS",
    "GMAIL_APP_PASSWORD",
    "GEMINI_API_KEY",
    "REPORT_TO",
    "RULES_FROM",
    "SEC_USER_AGENT",
)

SECRET_ENV_NAMES = (
    "ALPACA_API_KEY_ID",
    "ALPACA_API_SECRET_KEY",
    "GMAIL_APP_PASSWORD",
    "GEMINI_API_KEY",
)


class PaperTradingGuardError(RuntimeError):
    """Raised when ALPACA_BASE_URL is anything other than the official paper endpoint."""


def verify_paper_only(base_url: str | None) -> str:
    """Enforce PRD §0 rule 1: only https://paper-api.alpaca.markets is permitted."""
    if not base_url or not isinstance(base_url, str):
        raise PaperTradingGuardError(
            f"FATAL: ALPACA_BASE_URL is missing. Must be exactly {ALLOWED_ALPACA_BASE_URL!r}."
        )
    normalized = base_url.strip().rstrip("/")
    if normalized != ALLOWED_ALPACA_BASE_URL:
        raise PaperTradingGuardError(
            f"FATAL: Paper trading guard tripped. Only {ALLOWED_ALPACA_BASE_URL!r} is allowed "
            "(no /v2 suffix and never a live trading domain)."
        )
    return normalized


def find_repo_root(start: Path | None = None) -> Path:
    """Locate repository root containing config/pilot.json."""
    cur = (start or Path(__file__)).resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / "config" / "pilot.json").exists():
            return candidate
    return Path.cwd().resolve()


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    alpaca_api_key_id: str
    alpaca_api_secret_key: str
    alpaca_base_url: str
    gmail_address: str
    gmail_app_password: str
    gemini_api_key: str
    report_to: str
    rules_from: str
    sec_user_agent: str
    dry_run: bool = False

    @property
    def config_dir(self) -> Path:
        return self.repo_root / "config"

    @property
    def data_dir(self) -> Path:
        return self.repo_root / "data"

    @property
    def docs_dir(self) -> Path:
        return self.repo_root / "docs"

    def redact(self, text: str | None) -> str:
        """Scrub any loaded secret values from text before logging or saving."""
        if not text:
            return ""
        out = str(text)
        candidates = [
            self.alpaca_api_key_id,
            self.alpaca_api_secret_key,
            self.gmail_app_password,
            self.gmail_app_password.replace(" ", "") if self.gmail_app_password else "",
            self.gemini_api_key,
        ]
        for secret in candidates:
            s = (secret or "").strip()
            if len(s) >= 5:
                out = out.replace(s, "[REDACTED]")
        return out


def load_env_file(repo_root: Path | None = None, override: bool = False) -> Path:
    root = repo_root or find_repo_root()
    env_path = root / ".env"
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=override)
    return root


def env_presence_report(repo_root: Path | None = None) -> dict[str, bool]:
    """Return True/False presence for each expected env var without exposing values."""
    load_env_file(repo_root=repo_root, override=False)
    return {name: bool((os.environ.get(name) or "").strip()) for name in REQUIRED_ENV_NAMES}


def load_settings(
    repo_root: Path | None = None,
    require_alpaca: bool = True,
    require_all_secrets: bool = False,
) -> Settings:
    """Load settings from environment variables and enforce the paper-trading URL guard."""
    root = load_env_file(repo_root=repo_root, override=False)

    raw_base_url = os.environ.get("ALPACA_BASE_URL", ALLOWED_ALPACA_BASE_URL)
    verified_url = verify_paper_only(raw_base_url)

    alpaca_key = (os.environ.get("ALPACA_API_KEY_ID") or "").strip()
    alpaca_secret = (os.environ.get("ALPACA_API_SECRET_KEY") or "").strip()
    gmail_addr = (os.environ.get("GMAIL_ADDRESS") or "").strip()
    gmail_pwd = (os.environ.get("GMAIL_APP_PASSWORD") or "").strip()
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    report_to = (os.environ.get("REPORT_TO") or "").strip()
    rules_from = (os.environ.get("RULES_FROM") or "").strip()
    sec_ua = (os.environ.get("SEC_USER_AGENT") or "").strip()

    if require_alpaca and (not alpaca_key or not alpaca_secret):
        raise RuntimeError(
            "Missing ALPACA_API_KEY_ID or ALPACA_API_SECRET_KEY in environment."
        )

    if require_all_secrets:
        missing = [
            name
            for name, val in (
                ("ALPACA_API_KEY_ID", alpaca_key),
                ("ALPACA_API_SECRET_KEY", alpaca_secret),
                ("GMAIL_ADDRESS", gmail_addr),
                ("GMAIL_APP_PASSWORD", gmail_pwd),
                ("GEMINI_API_KEY", gemini_key),
                ("REPORT_TO", report_to),
                ("RULES_FROM", rules_from),
                ("SEC_USER_AGENT", sec_ua),
            )
            if not val
        ]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    dry_raw = (os.environ.get("DRY_RUN") or "").strip().lower()
    dry_run = dry_raw in {"1", "true", "yes", "on"}

    return Settings(
        repo_root=root,
        alpaca_api_key_id=alpaca_key,
        alpaca_api_secret_key=alpaca_secret,
        alpaca_base_url=verified_url,
        gmail_address=gmail_addr,
        gmail_app_password=gmail_pwd,
        gemini_api_key=gemini_key,
        report_to=report_to,
        rules_from=rules_from,
        sec_user_agent=sec_ua,
        dry_run=dry_run,
    )


def load_pilot_config(repo_root: Path | None = None) -> dict[str, str]:
    root = repo_root or find_repo_root()
    with (root / "config" / "pilot.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_rules_history(repo_root: Path | None = None) -> dict[str, Any]:
    root = repo_root or find_repo_root()
    with (root / "config" / "rules.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def get_active_rules(repo_root: Path | None = None) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Return (version_number, settings_dict, full_version_entry) for the latest rules version."""
    history = load_rules_history(repo_root)
    versions = history.get("versions") or []
    if not versions:
        raise RuntimeError("config/rules.json has no versions.")
    latest = sorted(versions, key=lambda v: int(v["version"]))[-1]
    return int(latest["version"]), dict(latest["settings"]), latest


def load_costs_config(repo_root: Path | None = None) -> dict[str, Any]:
    root = repo_root or find_repo_root()
    with (root / "config" / "costs.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)
