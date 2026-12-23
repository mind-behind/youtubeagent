"""YouTube trend-story agent.

  python run.py auth              sign in to YouTube once (opens a browser)
  python run.py daily             full run: review stats -> trends -> story -> video -> upload
  python run.py daily --no-upload make the video but don't publish it (check it first)
  python run.py review            only refresh stats and rewrite the learnings + report
  python run.py characters        draw the cartoon cast once (check them before going live)
  python run.py budget            show this month's spend
  python run.py test              offline sample video, no API keys needed
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

from agent.common import OUTPUT, db, load_config, load_env, now


def make_video(cfg, plan, offline=False):
    from agent.media import build_video
    slug = datetime.now().strftime("%Y%m%d-%H%M%S")
    workdir = OUTPUT / slug
    video, thumb = build_video(plan, cfg, workdir, offline=offline)
    (workdir / "plan.json").write_text(plan.model_dump_json(indent=2))
    return video, thumb


def daily(cfg, upload: bool):
    from agent import analyst, trends, writer

    if upload:
        try:
            print("[1/5] Reviewing past videos...")
            print("     ", analyst.review(cfg))
        except Exception as exc:  # analytics hiccups must not stop today's video
            print(f"      review skipped: {exc}")

    print("[2/5] Collecting trends...")
    candidates = trends.collect(cfg)
    if not candidates:
        raise SystemExit("No trends found (check network / YOUTUBE_API_KEY).")
    print(f"      {len(candidates)} candidates")

    for n in range(cfg["publish"].get("videos_per_run", 1)):
        print("[3/5] Writing story and script with Claude...")
        plan = writer.write_plan(cfg, candidates)
        print(f"      trend: {plan.chosen_trend}\n      title: {plan.title}")

        print("[4/5] Producing voice, visuals and video...")
        video, thumb = make_video(cfg, plan)
        print(f"      {video}")

        yt_id = None
        if upload and cfg["publish"]["enabled"]:
            from agent import youtube
            print("[5/5] Uploading to YouTube...")
            yt_id = youtube.upload(video, thumb, plan, cfg)
            print(f"      https://youtube.com/shorts/{yt_id}")
        else:
            print("[5/5] Upload skipped.")

        with db() as conn:
            conn.execute(
                "INSERT INTO videos (created_at, trend, title, hook, style_notes, script_json,"
                " video_path, youtube_id, published_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (now(), plan.chosen_trend, plan.title, plan.hook, plan.style_notes,
                 plan.model_dump_json(), str(video), yt_id, now() if yt_id else None))
        candidates = [c for c in candidates if c["topic"] != plan.chosen_trend]


def main():
    load_env()
    cfg = load_config()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["auth", "daily", "review", "test", "characters", "budget"])
    p.add_argument("--no-upload", action="store_true")
    args = p.parse_args()

    if args.command == "auth":
        from agent import youtube
        youtube.credentials(interactive=True)
        print("Signed in. Token saved to data/token.json")
    elif args.command == "daily":
        daily(cfg, upload=not args.no_upload)
    elif args.command == "review":
        from agent import analyst
        print(analyst.review(cfg))
    elif args.command == "characters":
        from agent import visuals
        for name in cfg["characters"]["cast"]:
            print(name, "->", visuals.character_sheet(name, cfg) or "failed (check MODEL_API_KEY / GEMINI_API_KEY)")
    elif args.command == "budget":
        from agent.common import db, month_spend
        with db() as conn:
            for r in conn.execute("SELECT provider, item, COUNT(*) n, ROUND(SUM(usd),2) usd FROM spend "
                                  "WHERE strftime('%Y-%m', at) = strftime('%Y-%m', 'now') "
                                  "GROUP BY provider, item ORDER BY usd DESC"):
                print(f"{r['provider']:8} {r['item']:22} x{r['n']:<4} ${r['usd']}")
        print(f"This month: ${month_spend():.2f} of ${cfg['budget']['monthly_usd']}")
    elif args.command == "test":
        from agent.writer import mock_plan
        video, _ = make_video(cfg, mock_plan(), offline=True)
        print(f"Sample video: {video}")


if __name__ == "__main__":
    main()
