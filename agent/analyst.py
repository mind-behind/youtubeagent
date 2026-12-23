"""Track every video's performance and have Claude explain why videos work or don't.

The analyst rewrites data/learnings.md, which the writer reads before every new video,
so the channel's style shifts toward what the audience actually watches.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import anthropic

from . import youtube
from .common import LEARNINGS, OUTPUT, add_claude_spend, db, dump, now, read_learnings

ANALYST_SYSTEM = """You are the performance analyst for an automated comedy YouTube Shorts channel.
You get every published video with its trend, title, hook, style notes, script, and metrics
(views, likes, comments, average % viewed, average seconds viewed, subscribers gained, and
a retention curve of (fraction of video, share of viewers still watching)).

Explain WHY videos worked or didn't. Compare like with like: a video only a few hours old can't be
judged on views; use retention and like rate for young videos and say how confident you are.
For Shorts, the first 2 seconds (hook) and % viewed matter most; a retention point above 1.0
means people rewatched.

Write two things, separated by the exact line =====REPORT=====
1) LEARNINGS (max 250 words): concrete, testable rules for the writer, e.g. "Hooks that open
   with a question about the viewer beat hooks that open with the character". Include what to
   KEEP, what to STOP, and ONE new experiment to try next so the channel keeps learning.
   With fewer than 5 videos, say that the data is thin and keep rules tentative.
2) REPORT for the channel owner: a short table of every video (title, age in hours, views,
   % viewed, like rate, verdict), then 3-6 bullets on why the winners won and the losers lost,
   with the evidence (numbers) behind each claim."""


def refresh_stats() -> list[dict]:
    with db() as conn:
        vids = [dict(r) for r in conn.execute(
            "SELECT * FROM videos WHERE youtube_id IS NOT NULL ORDER BY id DESC LIMIT 60")]
    if not vids:
        return []
    ids = [v["youtube_id"] for v in vids]
    since = youtube.default_since()
    pub = youtube.public_stats(ids)
    ana = youtube.analytics(ids, since)
    fetched = now()
    rows = []
    for v in vids:
        vid = v["youtube_id"]
        p, a = pub.get(vid, {}), ana.get(vid, {})
        published = p.get("published_at") or v["published_at"]
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(published.replace("Z", "+00:00"))
                 ).total_seconds() / 3600 if published else None
        row = {
            "youtube_id": vid, "title": v["title"], "trend": v["trend"], "hook": v["hook"],
            "style_notes": v["style_notes"], "hours_since_publish": round(age_h or 0, 1),
            "views": p.get("views"), "likes": p.get("likes"), "comments": p.get("comments"),
            "avg_view_pct": a.get("avg_view_pct"), "avg_view_duration_s": a.get("avg_view_duration_s"),
            "subs_gained": a.get("subs_gained"),
            "retention": youtube.retention_curve(vid, since) if a else [],
            "narration": [s.get("narration") or " ".join(f"{ln['speaker']}: {ln['text']}"
                                                         for ln in s.get("lines", []))
                          for s in json.loads(v["script_json"])["scenes"]],
        }
        rows.append(row)
        with db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO stats VALUES (?,?,?,?,?,?,?,?,?)",
                (vid, fetched, row["hours_since_publish"], row["views"], row["likes"], row["comments"],
                 row["avg_view_duration_s"], row["avg_view_pct"], row["subs_gained"]))
    return rows


def review(cfg: dict) -> str:
    rows = refresh_stats()
    if not rows:
        return "No published videos yet, nothing to analyse."
    client = anthropic.Anthropic()
    resp = client.beta.messages.create(
        model=cfg["claude"]["model"],
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": cfg["claude"].get("effort", "high")},
        system=ANALYST_SYSTEM,
        messages=[{"role": "user", "content":
                   "Current learnings file:\n" + read_learnings()
                   + "\n\nVideos and metrics (newest first):\n" + dump(rows)}],
    )
    add_claude_spend(cfg["claude"]["model"], resp.usage, "review")
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Analyst declined: {resp.stop_details}")
    text = "".join(b.text for b in resp.content if b.type == "text")
    learnings, _, report = text.partition("=====REPORT=====")
    LEARNINGS.write_text(learnings.strip() + "\n")
    path = OUTPUT / f"report-{date.today().isoformat()}.md"
    path.write_text(report.strip() + "\n")
    return f"Learnings updated. Report: {path}"
