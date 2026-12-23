"""Collect today's trending topics from Google Trends and YouTube."""
from __future__ import annotations

import os

import feedparser
import requests

GOOGLE_TRENDS_RSS = "https://trends.google.com/trending/rss?geo={geo}"


def google_trends(geo: str) -> list[dict]:
    feed = feedparser.parse(GOOGLE_TRENDS_RSS.format(geo=geo))
    out = []
    for e in feed.entries:
        traffic = e.get("ht_approx_traffic", "")
        news = e.get("ht_news_item_title", "")
        out.append({"source": "google_trends", "topic": e.title,
                    "detail": f"searches: {traffic}. headline: {news}".strip()})
    return out


def youtube_trending(geo: str, max_results: int = 25) -> list[dict]:
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        return []
    r = requests.get(
        "https://www.googleapis.com/youtube/v3/videos",
        params={"part": "snippet,statistics", "chart": "mostPopular",
                "regionCode": geo, "maxResults": max_results, "key": key},
        timeout=30,
    )
    r.raise_for_status()
    out = []
    for v in r.json().get("items", []):
        s = v["snippet"]
        out.append({"source": "youtube_trending", "topic": s["title"],
                    "detail": f"channel: {s['channelTitle']}, views: "
                              f"{v.get('statistics', {}).get('viewCount', '?')}"})
    return out


def collect(cfg: dict) -> list[dict]:
    geo = cfg["trends"]["country"]
    items: list[dict] = []
    for fn in (google_trends, youtube_trending):
        try:
            items += fn(geo)
        except Exception as exc:  # one dead source should not stop the run
            print(f"[trends] {fn.__name__} failed: {exc}")
    seen, unique = set(), []
    for it in items:
        k = it["topic"].lower().strip()
        if k not in seen:
            seen.add(k)
            unique.append(it)
    return unique[: cfg["trends"]["max_candidates"]]
