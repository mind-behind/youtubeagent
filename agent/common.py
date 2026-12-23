"""Shared config, paths and the local SQLite store."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUTPUT = ROOT / "output"
LEARNINGS = DATA / "learnings.md"
DATA.mkdir(exist_ok=True)
OUTPUT.mkdir(exist_ok=True)


def load_env() -> None:
    """Load KEY=VALUE lines from .env without overriding real env vars."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config() -> dict:
    return yaml.safe_load((ROOT / "config.yaml").read_text())


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DATA / "channel.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            trend TEXT,
            title TEXT,
            hook TEXT,
            style_notes TEXT,
            script_json TEXT,
            video_path TEXT,
            youtube_id TEXT,
            published_at TEXT
        );
        CREATE TABLE IF NOT EXISTS stats (
            youtube_id TEXT,
            fetched_at TEXT,
            hours_since_publish REAL,
            views INTEGER,
            likes INTEGER,
            comments INTEGER,
            avg_view_duration_s REAL,
            avg_view_pct REAL,
            subs_gained INTEGER,
            PRIMARY KEY (youtube_id, fetched_at)
        );
        CREATE TABLE IF NOT EXISTS spend (
            at TEXT,
            provider TEXT,
            item TEXT,
            usd REAL
        );
        """
    )
    return conn


def used_trends(days: int = 14) -> list[str]:
    with db() as conn:
        rows = conn.execute(
            "SELECT trend FROM videos WHERE created_at >= datetime('now', ?)",
            (f"-{days} days",),
        ).fetchall()
    return [r["trend"] for r in rows]


def read_learnings() -> str:
    return LEARNINGS.read_text() if LEARNINGS.exists() else "No data yet. This is an early video."


def dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- budget
CLAUDE_PRICE = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0),
                "claude-haiku-5-5": (0.10, 0.50)}  # USD per million input / output tokens


def add_spend(provider: str, item: str, usd: float) -> None:
    with db() as conn:
        conn.execute("INSERT INTO spend VALUES (?,?,?,?)", (now(), provider, item, round(usd, 4)))


def add_claude_spend(model: str, usage, item: str) -> None:
    pin, pout = CLAUDE_PRICE.get(model, (4.0, 20.0))
    usd = (getattr(usage, "input_tokens", 0) * pin + getattr(usage, "output_tokens", 0) * pout) / 1e6
    add_spend("claude", item, usd)


def month_spend() -> float:
    with db() as conn:
        row = conn.execute("SELECT COALESCE(SUM(usd),0) AS t FROM spend "
                           "WHERE strftime('%Y-%m', at) = strftime('%Y-%m', 'now')").fetchone()
    return float(row["t"])


def paid_visuals_allowed(cfg: dict, next_cost: float = 0.0) -> bool:
    b = cfg.get("budget", {})
    cap = b.get("monthly_usd", 20) * b.get("stop_paid_visuals_at", 0.9)
    return month_spend() + next_cost <= cap
