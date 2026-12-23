"""Turn a VideoPlan into a finished vertical MP4: voice, visuals, captions, assembly."""
from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .writer import VideoPlan

from .common import ROOT

CAPTION_FONT = ""  # set from config.yaml in build_video
FONT_CANDIDATES = [
    str(ROOT / "assets/fonts/NotoSansDevanagari-Bold.ttf"),
    "C:/Windows/Fonts/NirmalaB.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]
PALETTES = [((255, 94, 98), (255, 195, 113)), ((72, 85, 255), (0, 210, 255)),
            ((17, 153, 142), (56, 239, 125)), ((142, 45, 226), (74, 0, 224)),
            ((252, 70, 107), (63, 94, 251))]


def font(size: int) -> ImageFont.FreeTypeFont:
    from PIL import features
    engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
    for p in [os.environ.get("CAPTION_FONT", ""), CAPTION_FONT] + FONT_CANDIDATES:
        if p and Path(p).exists():
            return ImageFont.truetype(p, size, layout_engine=engine)
    return ImageFont.load_default(size=size)


def run(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{' '.join(cmd)}\n{res.stderr[-2000:]}")


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True).stdout
    return float(json.loads(out)["format"]["duration"])


# ---------------------------------------------------------------- voice
LINE_GAP = 0.15  # seconds of silence between two speakers' lines


async def _tts(text: str, voice: str, rate: str, pitch: str, out: Path) -> list[dict]:
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    words = []
    with open(out, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append({"text": chunk["text"], "start": chunk["offset"] / 1e7,
                              "end": (chunk["offset"] + chunk["duration"]) / 1e7})
    return words


def speaker_settings(speaker: str, cfg: dict) -> dict:
    """Voice, speed, pitch, colour and movement for one speaker (falls back to the narrator)."""
    voices = cfg.get("voices", {})
    v = dict(voices.get("Narrator", {}))
    v.update(voices.get(speaker, {}))
    v.setdefault("voice", cfg["video"]["voice"])
    v.setdefault("rate", cfg["video"]["voice_rate"])
    v.setdefault("pitch", "+0Hz")
    return v


def _silent_line(text: str, out: Path) -> tuple[float, list[dict]]:
    """Silent track at a natural reading pace, words spread evenly (offline test only)."""
    toks = text.split() or ["..."]
    dur = max(1.2, len(toks) / 2.7)
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{dur:.2f}",
         "-c:a", "libmp3lame", "-q:a", "6", str(out)])
    step = dur / len(toks)
    return dur, [{"text": w, "start": i * step, "end": (i + 1) * step} for i, w in enumerate(toks)]


def voice_scene(scene, cfg: dict, out: Path, offline: bool) -> tuple[float, list[dict], list[dict]]:
    """Speak every line of the scene in its speaker's own voice and join them into one track.

    Returns (duration seconds, word timings with speaker, one segment per line)."""
    words, segments, parts, t = [], [], [], 0.0
    warned = False
    for j, ln in enumerate(scene.lines):
        part = out.with_name(f"{out.stem}_l{j}.mp3")
        v = speaker_settings(ln.speaker, cfg)
        try:
            w = asyncio.run(_tts(ln.text, v["voice"], v["rate"], v["pitch"], part))
            d = probe_duration(part)
        except Exception as exc:
            if not offline:
                raise
            if not warned:
                print(f"[voice] TTS unavailable ({exc.__class__.__name__}), using silent tracks")
                warned = True
            d, w = _silent_line(ln.text, part)
        words += [{**x, "start": x["start"] + t, "end": x["end"] + t, "speaker": ln.speaker} for x in w]
        segments.append({"speaker": ln.speaker, "start": t, "end": t + d})
        parts.append(part)
        t += d + (LINE_GAP if j < len(scene.lines) - 1 else 0)

    cmd, filt = ["ffmpeg", "-y"], ""
    for j, part in enumerate(parts):
        cmd += ["-i", str(part)]
        pad = f",apad=pad_dur={LINE_GAP}" if j < len(parts) - 1 else ""
        filt += f"[{j}:a]aresample=24000,aformat=channel_layouts=mono{pad}[a{j}];"
    filt += "".join(f"[a{j}]" for j in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1[out]"
    run(cmd + ["-filter_complex", filt, "-map", "[out]", "-c:a", "libmp3lame", "-q:a", "4", str(out)])
    return probe_duration(out), words, segments


# ---------------------------------------------------------------- visuals
def stock_photo(query: str) -> Image.Image | None:
    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        return None
    try:
        r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": key},
                         params={"query": query, "orientation": "portrait", "per_page": 8},
                         timeout=30)
        r.raise_for_status()
        photos = r.json().get("photos", [])
        if not photos:
            return None
        url = random.choice(photos[:5])["src"]["large2x"]
        return Image.open(BytesIO(requests.get(url, timeout=60).content)).convert("RGB")
    except Exception as exc:
        print(f"[visuals] stock photo failed for '{query}': {exc}")
        return None


def gradient(w: int, h: int, seed: int) -> Image.Image:
    a, b = PALETTES[seed % len(PALETTES)]
    top = Image.new("RGB", (w, h), a)
    bottom = Image.new("RGB", (w, h), b)
    mask = Image.linear_gradient("L").resize((w, h))
    img = Image.composite(bottom, top, mask)
    d = ImageDraw.Draw(img)
    rnd = random.Random(seed)
    for _ in range(14):  # soft bokeh circles so cards don't look flat
        r = rnd.randint(60, 260)
        x, y = rnd.randint(0, w), rnd.randint(0, h)
        d.ellipse([x - r, y - r, x + r, y + r], outline=(255, 255, 255), width=6)
    return img.filter(ImageFilter.GaussianBlur(3))


def cover(img: Image.Image, w: int, h: int) -> Image.Image:
    scale = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


def wrap(draw, text, fnt, max_w):
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=fnt) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def draw_text_block(img, text, size, center_y, fill=(255, 255, 255), stroke=(0, 0, 0)):
    d = ImageDraw.Draw(img)
    fnt = font(size)
    lines = wrap(d, text, fnt, img.width * 0.86)
    lh = int(size * 1.15)
    y = center_y - lh * len(lines) // 2
    for ln in lines:
        tw = d.textlength(ln, font=fnt)
        d.text(((img.width - tw) / 2, y), ln, font=fnt, fill=fill,
               stroke_width=max(4, size // 12), stroke_fill=stroke)
        y += lh


def scene_background(scene, i: int, w: int, h: int, out: Path, cfg: dict, use_ai: bool) -> None:
    """Base image for the scene: AI cartoon, else stock photo, else colour card."""
    img = None
    if use_ai:
        from . import visuals
        img = visuals.scene_image(scene, cfg)
    if img is None:
        img = stock_photo(scene.stock_query)
    (cover(img, w, h) if img else gradient(w, h, i)).save(out)


def caption_overlay(text: str, w: int, h: int, out: Path) -> None:
    """Transparent layer: dark bands top and bottom so text reads, plus the punchline caption."""
    alpha = Image.new("L", (1, h))
    for y in range(h):
        t = y / h
        alpha.putpixel((0, y), int(150 * max(0, 1 - t / 0.3) + 170 * max(0, (t - 0.6) / 0.4)))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    layer.putalpha(alpha.resize((w, h)))
    draw_text_block(layer, text.upper(), 92, int(h * 0.15), fill=(255, 230, 0))
    layer.save(out)


def hex_rgb(color: str, default=(255, 255, 255)) -> tuple[int, int, int]:
    try:
        c = color.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def subtitle_png(text: str, w: int, h: int, out: Path, color=(255, 255, 255)) -> None:
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw_text_block(img, text, 78, int(h * 0.74), fill=color)
    img.save(out)


def chunk_words(words: list[dict], size: int = 3) -> list[dict]:
    chunks = []
    i = 0
    while i < len(words):
        grp = [words[i]]
        while (len(grp) < size and i + len(grp) < len(words)
               and words[i + len(grp)].get("speaker") == grp[0].get("speaker")):
            grp.append(words[i + len(grp)])
        chunks.append({"text": " ".join(x["text"] for x in grp), "speaker": grp[0].get("speaker"),
                       "start": grp[0]["start"], "end": grp[-1]["end"]})
        i += len(grp)
    for a, b in zip(chunks, chunks[1:]):  # no gaps between captions
        a["end"] = b["start"]
    return chunks


def thumbnail(plan: VideoPlan, bg_path: Path, out: Path) -> None:
    img = Image.open(bg_path).convert("RGB").resize((1280, 2276)).crop((0, 498, 1280, 1218))
    draw_text_block(img, plan.thumbnail_text.upper(), 150, 360, fill=(255, 230, 0))
    img.save(out, quality=92)


# ---------------------------------------------------------------- talking badges
BADGE_D = 360   # circle diameter in pixels
BADGE_RING = 12


def badge(name: str, cfg: dict) -> Path | None:
    """A round cartoon portrait of one character with its name, cut from its reference sheet.

    Made once into assets/characters/badges/ and remade if the sheet changes."""
    from .visuals import CHAR_DIR
    sheet = CHAR_DIR / f"{name.lower()}.png"
    if not sheet.exists():
        return None
    out = CHAR_DIR / "badges" / f"{name.lower()}.png"
    if out.exists() and out.stat().st_mtime >= sheet.stat().st_mtime:
        return out
    v = speaker_settings(name, cfg)
    color = hex_rgb(v.get("color", "#FFFFFF"))
    im = Image.open(sheet).convert("RGB")
    # Find the character: non-white pixels in the top 60% (props usually sit at the bottom).
    small = im.resize((im.width // 8, im.height // 8))
    px = small.load()
    rows, cols = [], []
    for y in range(int(small.height * 0.6)):
        for x in range(small.width):
            r, g, b = px[x, y]
            if min(r, g, b) < 225:
                rows.append(y)
                cols.append(x)
    if not rows:
        return None
    x0, x1, y0, y1 = min(cols) * 8, max(cols) * 8, min(rows) * 8, max(rows) * 8
    side = int(min(x1 - x0, (y1 - y0) * 0.9, im.width) * 1.05)
    cx = (x0 + x1) // 2
    top = max(0, y0 - int(side * 0.04))
    box = (cx - side // 2, top, cx - side // 2 + side, top + side)
    face = Image.new("RGB", (side, side), (255, 255, 255))
    face.paste(im.crop(box), (0, 0))
    face = face.resize((BADGE_D, BADGE_D), Image.LANCZOS)

    D, R = BADGE_D, BADGE_RING
    W, H = D + 2 * R + 24, D + 2 * R + 100
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([16, 22, 16 + D + 2 * R, 22 + D + 2 * R], fill=(0, 0, 0, 120))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(9)))
    d = ImageDraw.Draw(canvas)
    d.ellipse([12, 12, 12 + D + 2 * R, 12 + D + 2 * R], fill=color + (255,))
    mask = Image.new("L", (D, D), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, D - 1, D - 1], fill=255)
    canvas.paste(face, (12 + R, 12 + R), mask)
    # name pill under the circle
    label = v.get("label", name)
    fnt = font(46)
    tw = d.textlength(label, font=fnt)
    pw, ph = tw + 48, 70
    px0, py0 = (W - pw) / 2, 12 + D + 2 * R - 34
    d.rounded_rectangle([px0, py0, px0 + pw, py0 + ph], radius=35, fill=color + (255,),
                        outline=(255, 255, 255, 255), width=5)
    d.text(((W - tw) / 2, py0 + 6), label, font=fnt, fill=(20, 20, 20), stroke_width=0)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    return out


# Per-character movement while talking. u = seconds since that line started.
BADGE_MOVES = {
    "bob": ("0", "10*sin(u*7)"),
    "wobble": ("6*sin(u*9)", "8*sin(u*14)"),
    "nod": ("0", "7*sin(u*4)"),
    "shake": ("7*sin(u*45)", "5*sin(u*38)"),
    "bounce": ("0", "-24*abs(sin(u*6))"),
}


def talking_badges(segments: list[dict], cfg: dict) -> list[tuple[Path, dict, str, str]]:
    """(png, segment, x expr, y expr) for every line spoken by a cast member."""
    if not cfg.get("animation", {}).get("talking_badges", True):
        return []
    h = cfg["video"]["height"]
    # One badge per run of lines by the same speaker, so it doesn't slide in twice in a row.
    merged = []
    for seg in segments:
        if merged and merged[-1]["speaker"] == seg["speaker"]:
            merged[-1]["end"] = seg["end"]
        else:
            merged.append(dict(seg))
    if merged:
        merged[-1]["until_end"] = True  # the last speaker stays on screen until the cut
    out = []
    for seg in merged:
        if seg["speaker"] not in cfg.get("characters", {}).get("cast", {}):
            continue  # the Narrator has no face
        png = badge(seg["speaker"], cfg)
        if not png:
            continue
        mx, my = BADGE_MOVES.get(speaker_settings(seg["speaker"], cfg).get("move", "bob"),
                                 BADGE_MOVES["bob"])
        u, X0, Y0, bw = f"(t-{seg['start']:.2f})", 30, int(h * 0.48), BADGE_D + 60
        slide = f"if(lt({u},0.22),{X0}-({bw}+{X0})*(1-{u}/0.22),{X0})"  # slides in from the left
        x = f"{slide}+{mx.replace('u', u)}"
        y = f"{Y0}+{my.replace('u', u)}"
        out.append((png, seg, x, y))
    return out


# ---------------------------------------------------------------- assembly
MOTIONS = {
    "zoom_in": ("min(1+0.0009*on,1.12)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "zoom_out": ("max(1.12-0.0009*on,1)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "pan_left": ("1.12", "(iw-iw/zoom)*(1-on/{F})", "ih/2-(ih/zoom/2)"),
    "pan_right": ("1.12", "(iw-iw/zoom)*on/{F}", "ih/2-(ih/zoom/2)"),
    # a quick camera jolt that settles: good for punchlines
    "shake": ("1.1", "iw/2-(iw/zoom/2)+40*sin(on*1.9)*exp(-on/18)",
              "ih/2-(ih/zoom/2)+40*cos(on*2.3)*exp(-on/18)"),
}


def render_scene(base: Path, audio: Path, dur: float, overlay: Path, subs: list[tuple[Path, dict]],
                 cfg: dict, out: Path, motion: str, is_clip: bool = False,
                 badges: list[tuple[Path, dict, str, str]] | None = None) -> None:
    w, h, fps = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    total = dur + 0.25
    frames = int(total * fps)
    if is_clip:  # AI video hook: fill the frame, loop if shorter than the voice
        cmd = ["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(base)]
        filt = f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},setsar=1[v0]"
    else:
        z, x, y = (e.replace("{F}", str(frames)) for e in MOTIONS.get(motion, MOTIONS["zoom_in"]))
        cmd = ["ffmpeg", "-y", "-loop", "1", "-i", str(base)]
        filt = (f"[0:v]scale={w * 2}:{h * 2},zoompan=z='{z}':x='{x}':y='{y}':"
                f"d={frames}:s={w}x{h}:fps={fps}[v0]")
    cmd += ["-i", str(audio), "-i", str(overlay)]
    filt += ";[v0][2:v]overlay=0:0[vc]"
    last = "vc"
    for k, (png, c) in enumerate(subs):
        cmd += ["-i", str(png)]
        filt += (f";[{last}][{k + 3}:v]overlay=0:0:enable='between(t,{c['start']:.2f},"
                 f"{c['end'] if k < len(subs) - 1 else total:.2f})'[v{k + 1}]")
        last = f"v{k + 1}"
    n = 3 + len(subs)
    for k, (png, seg, x, y) in enumerate(badges or []):
        cmd += ["-i", str(png)]
        end = total if seg.get("until_end") else seg["end"]
        filt += (f";[{last}][{n + k}:v]overlay=x='{x}':y='{y}':"
                 f"enable='between(t,{seg['start']:.2f},{end:.2f})'[b{k}]")
        last = f"b{k}"
    cmd += ["-filter_complex", filt, "-map", f"[{last}]", "-map", "1:a", "-t", f"{total:.2f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-c:a", "aac", "-ar", "44100", "-ac", "2", "-af", "apad", str(out)]
    run(cmd)


def has_audio(path: Path) -> bool:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                          "stream=index", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return bool(out.stdout.strip())


def render_movie_shot(clip: Path, scene, overlay: Path, cfg: dict, workdir: Path, i: int,
                      out: Path) -> None:
    """An acted clip with the scene caption and coloured subtitles on top, in the same format
    as the other scenes so they can be joined."""
    w, h, fps = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    dur = probe_duration(clip)
    # Subtitles: the clip has no word timings, so share its time between the lines by length.
    start, end = 0.3, max(0.8, dur - 0.4)
    weights = [max(1, len(ln.text)) for ln in scene.lines]
    t, subs = start, []
    for ln, wgt in zip(scene.lines, weights):
        span = (end - start) * wgt / sum(weights)
        toks = ln.text.split()
        groups = [toks[k:k + 3] for k in range(0, len(toks), 3)] or [[ln.text]]
        for g in groups:
            seg = span / len(groups)
            subs.append({"text": " ".join(g), "speaker": ln.speaker, "start": t, "end": t + seg})
            t += seg
    cmd = ["ffmpeg", "-y", "-i", str(clip), "-i", str(overlay)]
    filt = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},"
            f"setsar=1[v0];[v0][1:v]overlay=0:0[vc]")
    last = "vc"
    if cfg.get("movie", {}).get("subtitles", True):
        for k, c in enumerate(subs):
            png = workdir / f"s{i:02d}_msub{k:02d}.png"
            subtitle_png(c["text"], w, h, png,
                         hex_rgb(speaker_settings(c["speaker"], cfg).get("color", "#FFFFFF")))
            cmd += ["-i", str(png)]
            filt += (f";[{last}][{k + 2}:v]overlay=0:0:enable='between(t,{c['start']:.2f},"
                     f"{c['end']:.2f})'[m{k}]")
            last = f"m{k}"
    if has_audio(clip):
        amap = "0:a"
    else:  # should not happen (Muse Video 2 always has sound), but never break the video
        cmd += ["-f", "lavfi", "-t", f"{dur:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
        amap = f"{sum(1 for x in cmd if x == '-i') - 1}:a"
    cmd += ["-filter_complex", filt, "-map", f"[{last}]", "-map", amap, "-t", f"{dur:.2f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-c:a", "aac", "-ar", "44100", "-ac", "2", str(out)]
    run(cmd)


def build_video(plan: VideoPlan, cfg: dict, workdir: Path, offline: bool = False) -> tuple[Path, Path]:
    global CAPTION_FONT
    from PIL import features
    if not features.check("raqm"):
        print("[video] WARNING: Pillow has no complex-script support (libraqm), so Hindi text will "
              "render broken. See README > Hindi text.")
    cf = cfg["video"].get("caption_font", "")
    CAPTION_FONT = str(ROOT / cf) if cf and not Path(cf).is_absolute() else cf
    workdir.mkdir(parents=True, exist_ok=True)
    w, h = cfg["video"]["width"], cfg["video"]["height"]
    parts = []
    from . import movie, visuals
    # Scene pictures first: movie mode uses them as the look of each clip, and they are the
    # fallback (and the thumbnail) if a clip fails.
    stills = {}
    for i, scene in enumerate(plan.scenes):
        bg = workdir / f"s{i:02d}.png"
        scene_background(scene, i, w, h, bg, cfg, use_ai=not offline)
        stills[i] = bg
    clips = movie.make_clips(plan, cfg, workdir, stills) if (not offline and movie.enabled(cfg)) else {}

    for i, scene in enumerate(plan.scenes):
        bg = stills[i]
        overlay = workdir / f"s{i:02d}_caption.png"
        caption_overlay(scene.caption, w, h, overlay)
        part = workdir / f"s{i:02d}.mp4"
        if i in clips:
            render_movie_shot(clips[i], scene, overlay, cfg, workdir, i, part)
            parts.append(part)
            print(f"[video] scene {i + 1}/{len(plan.scenes)} done (acted clip)")
            continue
        audio = workdir / f"s{i:02d}.mp3"
        dur, words, segments = voice_scene(scene, cfg, audio, offline)
        base, is_clip = bg, False
        if i == 0 and not offline and not clips and visuals.hook_due(cfg):
            clip = visuals.video_hook(bg, scene, cfg, workdir / "hook.mp4")
            if clip:
                base, is_clip = clip, True
        subs = []
        for k, c in enumerate(chunk_words(words)):
            png = workdir / f"s{i:02d}_sub{k:02d}.png"
            subtitle_png(c["text"], w, h, png,
                         hex_rgb(speaker_settings(c["speaker"] or "Narrator", cfg).get("color", "#FFFFFF")))
            subs.append((png, c))
        render_scene(base, audio, dur, overlay, subs, cfg, part, scene.motion, is_clip,
                     talking_badges(segments, cfg))
        parts.append(part)
        print(f"[video] scene {i + 1}/{len(plan.scenes)} done ({dur:.1f}s)")

    listing = workdir / "parts.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts))
    joined = workdir / "joined.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])

    final = workdir / "final.mp4"
    music = cfg["video"].get("music_file")
    if music and Path(music).exists():
        vol = cfg["video"].get("music_volume", 0.12)
        run(["ffmpeg", "-y", "-i", str(joined), "-stream_loop", "-1", "-i", music,
             "-filter_complex", f"[1:a]volume={vol}[m];[0:a][m]amix=inputs=2:duration=first[a]",
             "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", str(final)])
    else:
        joined.replace(final)

    thumb = workdir / "thumbnail.jpg"
    thumbnail(plan, workdir / "s00.png", thumb)
    return final, thumb
