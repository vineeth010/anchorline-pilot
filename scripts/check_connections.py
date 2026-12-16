#!/usr/bin/env python3
"""Safe connectivity check for local .env (never prints secret values).

1. Reports SET / NOT SET for all 9 environment variables.
2. Runs scripts/setup_account.py (margin=1, no_shorting=True on paper account).
3. Tests GEMINI_API_KEY against client.models.list() + ordered candidate list
   from config/costs.json and performs a minimal structured-JSON test call.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from google import genai
from google.genai import types
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from anchorline.settings import (  # noqa: E402
    env_presence_report,
    load_costs_config,
    load_settings,
)
from anchorline.setup_account import run_setup_account  # noqa: E402


class _PingSchema(BaseModel):
    ok: bool


def _probe_gemini(api_key: str, candidate_models: list[str], vertexai: bool = False) -> dict:
    # Ensure ambient GOOGLE_API_KEY cannot silently shadow GEMINI_API_KEY
    saved_google_key = os.environ.pop("GOOGLE_API_KEY", None)
    try:
        client = (
            genai.Client(vertexai=True, api_key=api_key)
            if vertexai
            else genai.Client(api_key=api_key)
        )
        available: set[str] = set()
        for m in client.models.list():
            name = getattr(m, "name", "") or ""
            available.add(name)
            if name.startswith("models/"):
                available.add(name.split("models/", 1)[1])
            if "/" in name:
                available.add(name.rsplit("/", 1)[-1])

        chosen = None
        for cand in candidate_models:
            if cand in available or f"models/{cand}" in available:
                chosen = cand
                break
        if not chosen:
            # Fallback to any flash model visible on the key if none of the 3 exact names matched
            flash_matches = sorted(
                a for a in available if "flash" in a and "tts" not in a and "image" not in a and "live" not in a
            )
            if flash_matches:
                chosen = flash_matches[-1]
            else:
                chosen = candidate_models[0]

        resp = client.models.generate_content(
            model=chosen,
            contents="Return JSON confirming readiness.",
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=_PingSchema,
            ),
        )
        parsed = _PingSchema.model_validate_json(resp.text or "{}")
        usage = getattr(resp, "usage_metadata", None)
        return {
            "status": "ok",
            "mode": "vertexai_express" if vertexai else "gemini_developer_api",
            "resolved_model": chosen,
            "available_candidates": [c for c in candidate_models if c in available],
            "ping_ok": parsed.ok,
            "prompt_tokens": getattr(usage, "prompt_token_count", None),
            "output_tokens": getattr(usage, "candidates_token_count", None),
        }
    finally:
        if saved_google_key is not None:
            os.environ["GOOGLE_API_KEY"] = saved_google_key


def main() -> int:
    presence = env_presence_report(REPO_ROOT)
    print("ENV PRESENCE (names only):")
    for name, is_set in presence.items():
        print(f"  {name}: {'SET' if is_set else 'NOT SET'}")

    if not all(presence.values()):
        missing = [k for k, v in presence.items() if not v]
        print(f"\nWaiting for missing values: {', '.join(missing)}")
        return 2

    settings = load_settings(REPO_ROOT, require_alpaca=True, require_all_secrets=True)

    print("\n1) Running Alpaca paper account setup...")
    try:
        alpaca_summary = run_setup_account(settings)
        print(json.dumps(alpaca_summary, indent=2))
    except Exception as exc:
        print(f"ALPACA ERROR: {settings.redact(str(exc))}")
        return 1

    print("\n2) Probing Gemini API key & dynamic model selection...")
    costs_cfg = load_costs_config(REPO_ROOT)
    candidates = list(costs_cfg.get("models") or ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-2.5-flash-lite"])

    try:
        gem_res = _probe_gemini(settings.gemini_api_key, candidates, vertexai=False)
        print(json.dumps(gem_res, indent=2))
    except Exception as exc1:
        err1 = settings.redact(str(exc1))
        print(f"Gemini Developer API mode failed: {err1}")
        print("Trying Vertex AI Express mode (vertexai=True) for AQ. key...")
        try:
            gem_res = _probe_gemini(settings.gemini_api_key, candidates, vertexai=True)
            print(json.dumps(gem_res, indent=2))
        except Exception as exc2:
            err2 = settings.redact(str(exc2))
            print(f"Vertex AI Express mode also failed: {err2}")
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
