"""YouTube upload and analytics (Data API v3 + Analytics API v2)."""
from __future__ import annotations

import json
import os
from datetime import date, timedelta

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from .common import DATA, ROOT

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
TOKEN = DATA / "token.json"


def credentials(interactive: bool = False) -> Credentials:
    creds = None
    if os.environ.get("YOUTUBE_TOKEN_JSON"):            # for cloud runners (GitHub Actions)
        creds = Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_TOKEN_JSON"]), SCOPES)
    elif TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("Not signed in to YouTube. Run: python run.py auth")
        flow = InstalledAppFlow.from_client_secrets_file(str(ROOT / "client_secret.json"), SCOPES)
        creds = flow.run_local_server(port=0)
    if not os.environ.get("YOUTUBE_TOKEN_JSON"):
        TOKEN.write_text(creds.to_json())
    return creds


def upload(video_path, thumb_path, plan, cfg) -> str:
    yt = build("youtube", "v3", credentials=credentials())
    pub = cfg["publish"]
    body = {
        "snippet": {
            "title": plan.title[:100],
            "description": plan.description,
            "tags": plan.tags[:15],
            "categoryId": pub["category_id"],
            "defaultLanguage": cfg["channel"].get("language_code", "en"),
            "defaultAudioLanguage": cfg["channel"].get("language_code", "en"),
        },
        "status": {
            "privacyStatus": pub["privacy"],
            "selfDeclaredMadeForKids": pub["made_for_kids"],
            "containsSyntheticMedia": pub["contains_synthetic_media"],
        },
    }
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(video_path), chunksize=-1, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp["id"]
    try:  # custom thumbnails need a phone-verified channel; skip quietly if not
        yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(str(thumb_path))).execute()
    except Exception as exc:
        print(f"[upload] thumbnail skipped: {exc}")
    return vid


def public_stats(video_ids: list[str]) -> dict[str, dict]:
    """Fresh counts from the Data API (near real time)."""
    yt = build("youtube", "v3", credentials=credentials())
    out = {}
    for i in range(0, len(video_ids), 50):
        r = yt.videos().list(part="statistics,snippet", id=",".join(video_ids[i:i + 50])).execute()
        for v in r.get("items", []):
            s = v["statistics"]
            out[v["id"]] = {"views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                            "comments": int(s.get("commentCount", 0)),
                            "published_at": v["snippet"]["publishedAt"]}
    return out


def analytics(video_ids: list[str], since: date) -> dict[str, dict]:
    """Watch-time metrics from the Analytics API (lags 1-3 days)."""
    ya = build("youtubeAnalytics", "v2", credentials=credentials())
    out = {}
    for i in range(0, len(video_ids), 200):
        r = ya.reports().query(
            ids="channel==MINE", startDate=since.isoformat(), endDate=date.today().isoformat(),
            metrics="views,averageViewDuration,averageViewPercentage,subscribersGained",
            dimensions="video", filters="video==" + ",".join(video_ids[i:i + 200]),
        ).execute()
        for row in r.get("rows", []) or []:
            out[row[0]] = {"avg_view_duration_s": row[2], "avg_view_pct": row[3], "subs_gained": row[4]}
    return out


def retention_curve(video_id: str, since: date) -> list[tuple[float, float]]:
    """(fraction of video elapsed, share of viewers still watching). Shows where people swipe away."""
    ya = build("youtubeAnalytics", "v2", credentials=credentials())
    try:
        r = ya.reports().query(
            ids="channel==MINE", startDate=since.isoformat(), endDate=date.today().isoformat(),
            metrics="audienceWatchRatio", dimensions="elapsedVideoTimeRatio",
            filters=f"video=={video_id}",
        ).execute()
    except Exception:
        return []
    rows = r.get("rows", []) or []
    return [(round(a, 2), round(b, 2)) for a, b in rows[::10]]  # every 10th point is enough


def default_since() -> date:
    return date.today() - timedelta(days=60)
