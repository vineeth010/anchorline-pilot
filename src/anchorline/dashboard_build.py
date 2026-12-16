"""Step 15 dashboard data synchronization and static build helper (PRD §15)."""

from __future__ import annotations

from anchorline.settings import Settings
from anchorline.store import sync_docs_data


def build_dashboard_data(settings: Settings) -> None:
    """Sync all data/*.json and config/*.json snapshots into docs/data/ for GitHub Pages."""
    sync_docs_data(settings)
