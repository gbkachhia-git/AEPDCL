"""Seed the AI stream's DEV database (`discom_main_ai`) with the deterministic test dataset (idempotent).

    set DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_ai
    <venv>\\python.exe -m tests.ai.dev_seed

Used to drive the /nlq and /knowledge UIs against realistic data while the Integration Hub (real simulator data) is being built.
"""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_ai")
os.environ["INTEG_AUTOSTART"] = "false"
os.environ["ALERTS_WORKERS"] = "false"
os.environ["DASHBOARD_INSIGHTS_BG"] = "false"

from sqlalchemy import text  # noqa: E402

from app.core import bootstrap  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402


def main() -> None:
    bootstrap.run_bootstrap()
    db = SessionLocal()
    try:
        n = db.execute(text("SELECT count(*) FROM assets")).scalar()
        if n:
            print(f"database already has {n} assets - nothing to do")
            return
        from tests.ai import seed_data

        info = seed_data.build(db)
        print("seeded", {k: v for k, v in info.items() if k in ("anchor", "outages", "n_steps")})
    finally:
        db.close()


if __name__ == "__main__":
    main()
