"""Movie mode: every scene becomes a real acted cartoon clip made by Meta's Muse Video 2.

The characters move, act and speak their lines with moving mouths. To keep them consistent
from video to video, each clip gets:
  - the character reference sheets (assets/characters/*.png) as @Image1, @Image2, ...
  - a short voice sample of each speaker (made once with their voice from config.yaml) as
    @Audio1, @Audio2, ... so Aloo always sounds like Aloo.

All clips are requested at the same time, then collected, so a 5-scene video takes about as
long as one clip (usually 1-4 minutes). Any scene whose clip fails falls back to the normal
still-picture scene, so the video is always finished.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from pathlib import Path

import requests

from .common import ROOT, add_spend, paid_visuals_allowed

VOICE_DIR = ROOT / "assets" / "voices"
SAMPLE_TEXT = {
    "male": "नमस्ते दोस्तों! मैं आज बहुत खुश हूँ, चलो देखते हैं आज क्या नया ट्रेंड है।",
    "female": "नमस्ते दोस्तों! मैं आज बहुत खुश हूँ, चलो देखते हैं आज क्या नया ट्रेंड है।",
}


def settings(cfg: dict) -> dict:
    return cfg.get("movie", {})


def enabled(cfg: dict) -> bool:
    return bool(settings(cfg).get("enabled")) and bool(os.environ.get("MODEL_API_KEY"))


def _api() -> str:
    return os.environ.get("MODEL_API_BASE_URL", "https://api.meta.ai/v1").rstrip("/")


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ['MODEL_API_KEY']}"}


def shot_seconds(scene, cfg: dict) -> int:
    """Clip length: enough time to say every line at a natural pace, plus a beat to react."""
    m = settings(cfg)
    words = sum(len(ln.text.split()) for ln in scene.lines)
    secs = round(words / m.get("words_per_second", 2.3) + 1.5)
    return max(m.get("min_seconds", 5), min(m.get("max_seconds", 10), secs))


def plan_cost(plan, cfg: dict) -> float:
    return sum(shot_seconds(s, cfg) for s in plan.scenes) * settings(cfg).get("price_per_second", 0.08)


# ---------------------------------------------------------------- voice samples
def voice_sample(name: str, cfg: dict) -> Path | None:
    """A ~5 second sample of this character's voice, remade when their voice settings change."""
    from .media import _tts, speaker_settings
    v = speaker_settings(name, cfg)
    key = json.dumps({k: v.get(k) for k in ("voice", "rate", "pitch")}, sort_keys=True)
    out, tag = VOICE_DIR / f"{name.lower()}.mp3", VOICE_DIR / f"{name.lower()}.json"
    if out.exists() and tag.exists() and tag.read_text() == key:
        return out
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(_tts(SAMPLE_TEXT.get(v.get("gender", "male"), SAMPLE_TEXT["male"]),
                         v["voice"], v["rate"], v["pitch"], out))
    except Exception as exc:
        print(f"[movie] no voice sample for {name}: {exc}")
        return None
    tag.write_text(key)
    return out


def _data_url(path: Path, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


# ---------------------------------------------------------------- one clip request
def shot_request(scene, cfg: dict, still: Path | None) -> tuple[dict, int]:
    """The JSON body for one scene's clip, and its length in seconds."""
    from .visuals import character_sheet
    m = settings(cfg)
    cast = cfg.get("characters", {}).get("cast", {})
    names = [n for n in scene.characters if n in cast]
    for ln in scene.lines:  # anyone who speaks must be on screen
        if ln.speaker in cast and ln.speaker not in names:
            names.append(ln.speaker)
    names = names[:4]

    images, audios, who = [], [], []
    for n in names:
        sheet = character_sheet(n, cfg)
        if not sheet:
            continue
        images.append({"image_url": _data_url(sheet, "image/png")})
        desc = f"{n} is the character in @Image{len(images)}"
        if m.get("voice_samples", True) and any(ln.speaker == n for ln in scene.lines):
            sample = voice_sample(n, cfg)
            if sample:
                audios.append({"audio_url": _data_url(sample, "audio/mpeg")})
                desc += f" and speaks with the voice in @Audio{len(audios)}"
        who.append(desc)
    if still is not None and still.exists():
        images.append({"image_url": _data_url(still, "image/png")})
        who.append(f"the setting and camera framing look like @Image{len(images)}")

    narrator = [ln for ln in scene.lines if ln.speaker not in cast]
    dialogue = " ".join(
        (f'{ln.speaker} says in Hindi: "{ln.text}"' if ln.speaker in cast
         else f'A male narrator voice-over says in Hindi: "{ln.text}"')
        for ln in scene.lines)
    secs = shot_seconds(scene, cfg)
    prompt = (
        f"A {secs}-second shot of an animated cartoon comedy. {scene.visual_prompt}. "
        f"{'; '.join(who)}. Keep every character exactly identical to its reference image. "
        f"{cfg['characters']['style'].strip()}. "
        f"The characters act like real cartoon actors: big expressive faces, body language, "
        f"gestures and reactions that match the joke, natural movement around the set. "
        f"Dialogue, word for word, in this order, with lip-synced speech: {dialogue} "
        f"{'The narrator is heard but not seen. ' if narrator else ''}"
        f"Speech is clear and loud. Light comedic sound effects are fine. "
        f"No background music, no on-screen text, no subtitles, no letters."
    )
    body = {"model": m.get("model", "muse-video-2.0"), "prompt": prompt, "duration": secs,
            "ratio": "9:16", "reference_images": images}
    if audios:
        body["reference_audios"] = audios
    return body, secs


def submit(body: dict) -> str:
    for attempt in range(3):
        r = requests.post(f"{_api()}/videos", headers=_headers(), json=body, timeout=120)
        if r.status_code == 429 and attempt < 2:  # rate limit: wait and try again
            time.sleep(20)
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
        return r.json()["id"]
    raise RuntimeError("rate limited")


def collect(jobs: dict[int, str], outs: dict[int, Path], limit_s: int = 1200) -> dict[int, Path]:
    """Poll all jobs until they finish. Returns the scenes whose clips were downloaded."""
    done, started, pending = {}, time.time(), dict(jobs)
    while pending and time.time() - started < limit_s:
        time.sleep(15)
        for i, vid in list(pending.items()):
            try:
                r = requests.get(f"{_api()}/videos/{vid}", headers=_headers(), timeout=60)
                if r.status_code == 404:
                    continue  # just created, not visible yet
                r.raise_for_status()
                job = r.json()
            except Exception as exc:
                print(f"[movie] scene {i + 1}: status check failed ({exc}), retrying")
                continue
            if job.get("status") == "completed":
                clip = requests.get(f"{_api()}/videos/{vid}/content", headers=_headers(), timeout=300)
                clip.raise_for_status()
                outs[i].write_bytes(clip.content)
                done[i] = outs[i]
                del pending[i]
                print(f"[movie] scene {i + 1} clip ready")
            elif job.get("status") == "failed":
                err = job.get("error") or {}
                print(f"[movie] scene {i + 1} clip failed: {err.get('code')} {err.get('message')}")
                del pending[i]
    for i in pending:
        print(f"[movie] scene {i + 1} clip took too long, using a still scene instead")
    return done


def make_clips(plan, cfg: dict, workdir: Path, stills: dict[int, Path]) -> dict[int, Path]:
    """Request a clip for every scene at once. Returns {scene index: clip path}."""
    m = settings(cfg)
    price = m.get("price_per_second", 0.08)
    # Animate scenes in order while they fit the per-video limit; the rest stay still scenes.
    cap, chosen, cost = m.get("max_cost_per_video", 3.0), [], 0.0
    for i, scene in enumerate(plan.scenes):
        c = shot_seconds(scene, cfg) * price
        if cost + c > cap + 1e-9:
            print(f"[movie] scene {i + 1} and later stay still pictures (per-video limit ${cap:.2f})")
            break
        chosen.append(i)
        cost += c
    if not paid_visuals_allowed(cfg, cost):
        print(f"[movie] this video would cost ${cost:.2f} and the monthly budget is nearly used, "
              f"so it is made with still scenes instead")
        return {}
    print(f"[movie] requesting {len(chosen)} acted clips (about ${cost:.2f})...")
    jobs, outs, secs_of = {}, {}, {}
    for i in chosen:
        scene = plan.scenes[i]
        try:
            body, secs = shot_request(scene, cfg, stills.get(i))
            jobs[i] = submit(body)
            outs[i], secs_of[i] = workdir / f"s{i:02d}_clip.mp4", secs
        except Exception as exc:
            print(f"[movie] scene {i + 1}: request failed ({exc}), using a still scene")
    done = collect(jobs, outs) if jobs else {}
    for i in done:
        add_spend("meta", "movie_clip", secs_of[i] * price)
    return done
