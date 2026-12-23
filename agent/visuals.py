"""Cartoon scene images with consistent characters, and an optional AI video hook clip.

Consistency trick: each cast member gets ONE reference sheet (generated once, saved in
assets/characters/). Every scene image is drawn with the sheets of the characters in that shot
attached as reference images, so Aloo looks like the same Aloo every day.
"""
from __future__ import annotations

import base64
import os
import time
from datetime import date
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image

from .common import ROOT, add_spend, db, paid_visuals_allowed

CHAR_DIR = ROOT / "assets" / "characters"
META_API = os.environ.get("MODEL_API_BASE_URL", "https://api.meta.ai/v1").rstrip("/")
GEMINI_IMAGE_USD = 0.04
META_IMAGE_USD = {"muse-image-1.0": 0.01}


def _data_url(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


# ---------------------------------------------------------------- Meta Muse Image
def _meta_client():
    from openai import OpenAI  # Meta's Model API speaks the OpenAI Responses format
    # Give up after 2 minutes (one retry) so a slow server falls back to Gemini instead of hanging.
    return OpenAI(base_url=META_API, api_key=os.environ["MODEL_API_KEY"], timeout=120, max_retries=1)


def meta_image(prompt: str, refs: list[Path], size: str, model: str) -> Image.Image:
    content = [{"type": "input_text", "text": prompt}]
    content += [{"type": "input_image", "image_url": _data_url(p)} for p in refs]
    resp = _meta_client().responses.create(
        model=model,
        input=[{"role": "user", "content": content}],
        tools=[{"type": "image_generation", "size": size}],
    )
    b64 = next(i.result for i in resp.output if i.type == "image_generation_call")
    return Image.open(BytesIO(base64.b64decode(b64))).convert("RGB")


# ---------------------------------------------------------------- Gemini image
def gemini_image(prompt: str, refs: list[Path], model: str) -> Image.Image:
    from google import genai
    from google.genai import types
    client = genai.Client(http_options=types.HttpOptions(timeout=120_000))  # reads GEMINI_API_KEY
    contents = [prompt] + [Image.open(p) for p in refs]
    resp = client.models.generate_content(
        model=model, contents=contents,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio="9:16")),
    )
    for part in resp.candidates[0].content.parts:
        if part.inline_data and part.inline_data.data:
            return Image.open(BytesIO(part.inline_data.data)).convert("RGB")
    raise RuntimeError("Gemini returned no image")


# ---------------------------------------------------------------- provider chain
def _available(provider: str) -> bool:
    return {"meta": bool(os.environ.get("MODEL_API_KEY")),
            "gemini": bool(os.environ.get("GEMINI_API_KEY"))}.get(provider, False)


def _cost(provider: str, cfg: dict) -> float:
    v = cfg["visuals"]
    return META_IMAGE_USD.get(v["meta_model"], 0.02) if provider == "meta" else GEMINI_IMAGE_USD


def generate(prompt: str, refs: list[Path], cfg: dict, item: str) -> Image.Image | None:
    """Try each AI provider in order; None means use the free fallbacks."""
    v = cfg.get("visuals", {})
    for provider in v.get("providers", []):
        if provider not in ("meta", "gemini") or not _available(provider):
            continue
        cost = _cost(provider, cfg)
        if not paid_visuals_allowed(cfg, cost):
            print("[visuals] monthly budget nearly used, switching to free visuals")
            return None
        try:
            if provider == "meta":
                img = meta_image(prompt, refs, v["image_size"], v["meta_model"])
            else:
                img = gemini_image(prompt, refs, v["gemini_model"])
            add_spend(provider, item, cost)
            return img
        except Exception as exc:
            print(f"[visuals] {provider} failed: {exc}")
    return None


def character_sheet(name: str, cfg: dict) -> Path | None:
    """One reference image per character, made once and reused forever."""
    CHAR_DIR.mkdir(parents=True, exist_ok=True)
    path = CHAR_DIR / f"{name.lower()}.png"
    if path.exists():
        return path
    desc = cfg["characters"]["cast"].get(name)
    if not desc:
        return None
    prompt = (f"Character reference sheet of {name}: {desc}. Full body, front view, friendly pose, "
              f"centered on a plain white background. {cfg['characters']['style']}")
    img = generate(prompt, [], cfg, f"character:{name}")
    if img is None:
        return None
    img.save(path)
    print(f"[visuals] created character sheet {path.name} (edit or replace it any time)")
    return path


def scene_image(scene, cfg: dict) -> Image.Image | None:
    if "characters" not in cfg:
        return None
    names = [n for n in scene.characters if n in cfg["characters"]["cast"]][:3]
    refs = [p for p in (character_sheet(n, cfg) for n in names) if p]
    who = "; ".join(f"{n} looks exactly like the reference image {i + 1}" for i, n in enumerate(names))
    prompt = (f"{scene.visual_prompt}. {who}. Keep each character identical to its reference. "
              f"{cfg['characters']['style']}")
    return generate(prompt, refs, cfg, "scene")


# ---------------------------------------------------------------- optional AI video hook
def hook_due(cfg: dict) -> bool:
    h = cfg.get("video_hook", {})
    if not h.get("enabled"):
        return False
    with db() as conn:
        last = conn.execute("SELECT MAX(at) AS t FROM spend WHERE item='video_hook'").fetchone()["t"]
    if last and (date.today() - date.fromisoformat(last[:10])).days < h.get("every_n_days", 2):
        return False
    return paid_visuals_allowed(cfg, h["seconds"] * h["price_per_second"])


def video_hook(still: Path, scene, cfg: dict, out: Path) -> Path | None:
    """Animate the first scene's image into a short clip. Returns None on any failure."""
    h = cfg["video_hook"]
    prompt = (f"Animate this cartoon scene: {scene.visual_prompt}. Lively, expressive cartoon "
              f"motion, characters move and react, camera gently moves. No text. No speech.")
    try:
        if h["provider"] == "meta":
            _meta_video(still, prompt, h, out)
        else:
            _veo_video(still, prompt, h, out)
    except Exception as exc:
        print(f"[video_hook] skipped: {exc}")
        return None
    add_spend(h["provider"], "video_hook", h["seconds"] * h["price_per_second"])
    return out


def _meta_video(still: Path, prompt: str, h: dict, out: Path) -> None:
    hdr = {"Authorization": f"Bearer {os.environ['MODEL_API_KEY']}"}
    body = {"model": h["meta_model"], "prompt": prompt + " Character from @Image1.",
            "reference_images": [{"image_url": _data_url(still)}],
            "duration": int(h["seconds"]), "ratio": "9:16"}
    r = requests.post(f"{META_API}/videos", headers=hdr, json=body, timeout=60)
    r.raise_for_status()
    job, started = r.json(), time.time()
    while job["status"] in ("queued", "in_progress"):
        time.sleep(10)
        r = requests.get(f"{META_API}/videos/{job['id']}", headers=hdr, timeout=60)
        if r.status_code == 404 and time.time() - started < 60:
            continue
        r.raise_for_status()
        job = r.json()
        if time.time() - started > 900:
            raise TimeoutError("video took longer than 15 minutes")
    if job["status"] != "completed":
        raise RuntimeError(f"job ended as {job['status']}: {job.get('error')}")
    clip = requests.get(f"{META_API}/videos/{job['id']}/content", headers=hdr, timeout=300)
    clip.raise_for_status()
    out.write_bytes(clip.content)


def _veo_video(still: Path, prompt: str, h: dict, out: Path) -> None:
    from google import genai
    from google.genai import types
    client = genai.Client()
    op = client.models.generate_videos(
        model=h["gemini_model"], prompt=prompt,
        image=types.Image(image_bytes=still.read_bytes(), mime_type="image/png"),
        config=types.GenerateVideosConfig(aspect_ratio="9:16", duration_seconds=int(h["seconds"])),
    )
    started = time.time()
    while not op.done:
        if time.time() - started > 900:
            raise TimeoutError("video took longer than 15 minutes")
        time.sleep(10)
        op = client.operations.get(op)
    vid = op.response.generated_videos[0]
    client.files.download(file=vid.video)
    vid.video.save(str(out))
