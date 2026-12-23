"""Claude picks the best trend and writes a funny story as a scene-by-scene script."""
from __future__ import annotations

import anthropic
from pydantic import BaseModel

from .common import add_claude_spend, dump, read_learnings, used_trends


class Line(BaseModel):
    speaker: str          # "Narrator" or a cast name exactly as in config.yaml, e.g. "Aloo"
    text: str             # what that speaker says out loud (1-2 short sentences)


class Scene(BaseModel):
    lines: list[Line]     # the dialogue of this shot, in order (1-3 lines)
    caption: str          # punchy on-screen text, max ~8 words
    characters: list[str]  # cast names that appear in this shot, e.g. ["Aloo", "Tamatar"]
    visual_prompt: str     # the cartoon shot: who is where, doing what, facial expression, setting
    motion: str            # camera move: zoom_in | zoom_out | pan_left | pan_right | shake
    stock_query: str       # 1-3 English words for a stock photo fallback

    @property
    def narration(self) -> str:
        """All spoken text of the scene, for logs and the analyst."""
        return " ".join(f"{ln.speaker}: {ln.text}" for ln in self.lines)


class VideoPlan(BaseModel):
    chosen_trend: str
    why_this_trend: str
    premise_options: list[str]  # 5 different comic premises for this topic, each with its punchline
    chosen_premise: str         # the funniest one, and why it will make people laugh out loud
    title: str
    description: str
    tags: list[str]
    thumbnail_text: str
    hook: str
    style_notes: str      # the creative choices/experiment in this video, used by the analyst
    scenes: list[Scene]


SYSTEM = """You are the head writer of a fully automated comedy YouTube Shorts channel.
Each day you pick ONE trending topic and turn it into an original, funny mini-story.

Channel: {name}
Language: {language}
Audience: {audience}
Format: {format}
Cast: {cast}
Never joke about: {avoid}

HOW TO BE REALLY FUNNY (the most important part of the job):
- Work like a comedy writers' room. First write 5 genuinely different premises in
  `premise_options` (different angles, not variations of one joke), each with its punchline.
  Pick the one a desi family would laugh at out loud and forward on WhatsApp. Then write the
  script, and before answering, reread it as a tough comedy editor: cut every line that is
  not funny or does not set up something funny, and sharpen every punchline.
- The joke must land instantly in Hindi. Never build the video on an English pun or a brand
  name that needs explaining. If any character has to explain what the trend is, the joke has
  failed: start the story with the situation already funny. The trend is only a springboard.
- Comedy comes from character and relatable desi life: mummy's taunts, rishtedaar asking about
  marks and marriage, Sharma ji ka beta, bargaining with the sabzi wala for free dhaniya, the
  pressure-cooker whistle, Wi-Fi password fights, wedding-season drama, Monday morning, exams,
  EMIs, filmy overacting, Bollywood dialogue spoofs, TV-serial drama zooms. Make the vegetables
  live these situations as vegetables (Aloo in every dish, Tamatar's price shooting up, Karela
  that no child wants, Mirchi that makes everyone cry, Bhindi going slimy in the rain).
- Use proven joke shapes: misunderstanding that escalates, exaggeration taken to absurd
  extremes, rule of three (two normal, third crazy), sudden reversal, character saying the
  quiet part out loud, callback to an earlier line, and a twist ending nobody saw coming but
  that makes total sense.
- Every scene must get a laugh, not only the last one. Most two-line exchanges are
  setup -> punch; the punch is the SECOND line and is short.
- Each shot should also be visually funny on its own (a slip, a dramatic zoom, steam blowing,
  a tear fountain, a selfie at the worst moment), because viewers often watch on mute.
- Use the characters' running gags, but at most two per video and never in the same way twice:
{running_gags}
- Extra style notes from the channel owner (follow them): {comedy_notes}
- If none of today's trends gives a truly funny story that is safe, you may use an evergreen
  desi situation instead (exam results, wedding season, Monday, monsoon, festival shopping);
  then put that situation in `chosen_trend`.

Rules:
- Pick the trend with the most comedic potential that is safe for the rules above. Skip any trend
  about a tragedy, a death, a crime with victims, or partisan politics, even if it is the biggest.
- The story must be ORIGINAL: invent the plot, do not retell real events as fact, never state
  claims about real people that could be false or hurtful. Celebrities can appear only in
  gentle, obviously fictional situations.
- YouTube demonetises generic, template-like AI content. So every video needs a real narrative arc
  (setup, escalation, twist), a specific joke only this trend could produce, and the channel's
  recurring characters. Vary structure and jokes between videos.
- Tell the story as a CARTOON CONVERSATION. The characters talk to each other in first person,
  each in their own personality (Aloo boasts, Tamatar wails, Karela lectures, Mirchi rants,
  Bhindi talks like an influencer). Each scene has 1-3 `lines`; each line has a `speaker` and
  its `text`. The speaker is either "Narrator" or a cast member who is in that scene's
  `characters`. Use the Narrator sparingly: at most one short setup line at the start and the
  closing catchphrase. Most lines must be the characters speaking. Keep lines short and snappy,
  with quick back-and-forth, interruptions and reactions, like a real cartoon.
- Every speaker has their own voice, so use correct Hindi grammar for each one's gender
  (verbs, adjectives): {genders}.
- Language: write every line's text, captions, hook and thumbnail_text in {language}, in its
  native script (Devanagari for Hindi), the way people actually speak, not formal or textbook
  language. Everyday English words are fine where a real speaker would use them. Lines are read by
  text-to-speech voices, so write numbers as words and avoid symbols and emoji in line text.
- Title: {language} in native script plus a few Roman-script keywords people search for
  (e.g. "आलू ने ट्राई किया Viral Trend 😂 #shorts"). Tags: mix of native-script and Roman keywords.
- For each scene, list the cast members on screen in `characters` (names exactly as in the cast,
  at most 3) and write `visual_prompt` in English as a film shot: who is where, what they are
  doing, their facial expression, the setting and camera angle. Do not describe the characters'
  looks (reference images handle that) and never ask for text or letters in the image.
  Pick `motion` to fit the beat: shake for a punchline or shock, zoom_in for tension.
- stock_query must ALWAYS be in English (it searches a stock photo site), usually the vegetable(s)
  in the scene, e.g. "potato", "tomato closeup", "green chilli".
- The first line of the first scene is the hook: it must make someone stop scrolling within
  2 seconds. A character blurting something absurd works better than the Narrator.
{scene_rule}
- Title under 70 characters, curiosity-driven, no clickbait lies, ends with #shorts.
- Description: 2 short lines plus 3-5 hashtags. Tags: 8-12 keywords.
- thumbnail_text: 2-4 words. No emoji in captions or thumbnail_text (the font can't draw them).
- style_notes: one or two sentences naming the creative choices you made on purpose
  (hook type, joke style, pacing, character focus) so the analyst can learn what works.

What the analyst has learned from this channel's past videos (follow it):
{learnings}
"""


def write_plan(cfg: dict, candidates: list[dict]) -> VideoPlan:
    ch = cfg["channel"]
    cast = ", ".join(cfg.get("characters", {}).get("cast", {}).keys()) or "none"
    genders = ", ".join(f"{name} is {v.get('gender', 'male')}"
                        for name, v in cfg.get("voices", {}).items()) or "all male"
    from . import movie
    if movie.enabled(cfg):
        m = cfg["movie"]
        scene_rule = (
            f"- MOVIE MODE: every scene becomes a real animated clip in which the characters act and "
            f"speak their lines on camera. Write {m.get('scenes', '4 to 5')} scenes. Each scene is one "
            f"continuous shot of {m.get('min_seconds', 5)}-{m.get('max_seconds', 10)} seconds with 2-4 "
            f"short lines (at most {int(m.get('max_seconds', 10) * m.get('words_per_second', 2.3)) - 3} "
            f"words per scene). All lines together {m.get('total_words', '60-85')} words.\n"
            f"- In MOVIE MODE write `visual_prompt` like a director's note for that shot: where they "
            f"are, what each character physically DOES while talking (walks in, slips, throws up "
            f"their hands, takes a selfie, steam bursts from Mirchi), their acting and facial "
            f"expressions, the comic action and the camera move. Make every shot visually funny on "
            f"its own, with something happening, not people standing still.")
    else:
        scene_rule = "- 6 to 9 scenes, all lines together 85-130 words (about 35-50 seconds read aloud)."
    comedy = cfg.get("comedy", {})
    gags = "\n".join(f"  {name}: {gag}" for name, gag in comedy.get("running_gags", {}).items()) or "  none"
    system = SYSTEM.format(learnings=read_learnings(), cast=cast, genders=genders,
                           scene_rule=scene_rule, running_gags=gags,
                           comedy_notes=(comedy.get("notes") or "none").strip(), **ch)
    user = (
        "Today's trending topics:\n" + dump(candidates)
        + "\n\nTopics already used in the last 14 days (do not repeat):\n"
        + dump(used_trends())
        + "\n\nPick one and write the video."
    )
    client = anthropic.Anthropic()
    resp = client.beta.messages.parse(
        model=cfg["claude"]["model"],
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": cfg["claude"].get("effort", "high")},
        system=system,
        messages=[{"role": "user", "content": user}],
        output_format=VideoPlan,
    )
    add_claude_spend(cfg["claude"]["model"], resp.usage, "script")
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined this batch of trends: {resp.stop_details}")
    if resp.parsed_output is None:
        raise RuntimeError(f"No script returned (stop_reason={resp.stop_reason})")
    return resp.parsed_output


def mock_plan() -> VideoPlan:
    """Offline sample so the video pipeline can be tested without API keys."""
    N, A, T, K, M, B = "Narrator", "Aloo", "Tamatar", "Karela", "Mirchi", "Bhindi"
    shots = [
        ([(A, "भाइयों और बहनों! आज का ट्रेंड है ओवरसाइज़्ड पफर जैकेट, और मैं इसमें हीरो लगूँगा!")],
         "आलू को ट्रेंड मिल गया", "potato", [A], "zoom_in"),
        ([(T, "आलू भैया, वो जैकेट तो तुमसे तीन गुना बड़ी है!"),
          (A, "अरे टमाटर, मैं हर डिश में फिट हो जाता हूँ, जैकेट क्या चीज़ है!")],
         "हर जगह फिट", "potato tomato", [A, T], "pan_right"),
        ([(N, "आलू ने जैकेट पहनी, और जैकेट ने आलू को निगल लिया।")],
         "आलू कहाँ गया?", "puffer jacket", [A], "zoom_out"),
        ([(T, "हाय राम! मेरा भैया गायब हो गया! कोई तो बचाओ!")],
         "टमाटर का ड्रामा", "tomato", [T], "shake"),
        ([(K, "हमारे ज़माने में तो छिलका ही जैकेट होता था।"),
          (T, "चाचा, अभी ज्ञान नहीं, आलू चाहिए!")],
         "करेला चाचा का ज्ञान", "bitter gourd", [K, T], "zoom_in"),
        ([(M, "बस! बहुत हो गया! मैं इस जैकेट को अभी फाड़ता हूँ!"),
          (N, "तभी हवा चली, और जैकेट आलू समेत उड़ गई।")],
         "आलू बना पतंग", "kite sky", [M, A], "shake"),
        ([(B, "हाय गाइज़! उड़ता हुआ आलू, लाइव! लाइक और सब्सक्राइब करना मत भूलना!")],
         "भिंडी हुई वायरल", "okra", [B], "pan_left"),
        ([(A, "देखा? मैंने कहा था ना, मैं ट्रेंड में फिट हूँ!"),
          (N, "और यही है आज का ट्रेंड!")],
         "और यही है आज का ट्रेंड!", "vegetable market", [A, T, B], "zoom_out"),
    ]
    scenes = [Scene(lines=[Line(speaker=sp, text=tx) for sp, tx in lines], caption=c, stock_query=q,
                    characters=ch, motion=m,
                    visual_prompt=f"{', '.join(ch)} in a busy vegetable market, reacting to: {q}")
              for lines, c, q, ch, m in shots]
    return VideoPlan(
        chosen_trend="oversized puffer jackets (sample)",
        why_this_trend="Sample plan for offline testing.",
        premise_options=["Aloo gets lost inside a giant puffer jacket and becomes a kite"],
        chosen_premise="Sample premise.",
        title="आलू ने ट्राई किया Puffer Jacket Trend 😂 #shorts",
        description="आलू ने ट्रेंड ट्राई किया, ट्रेंड ने आलू को।\n#comedy #hindicomedy #shorts",
        tags=["hindi comedy", "funny", "aloo", "सब्ज़ी", "trend", "comedy shorts"],
        thumbnail_text="आलू बना पतंग",
        hook=scenes[0].lines[0].text,
        style_notes="Sample: cartoon dialogue, Tamatar drama, Bhindi influencer twist ending.",
        scenes=scenes,
    )
