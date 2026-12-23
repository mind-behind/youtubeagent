# Sabzi Mandi Gossip: an automatic Hindi cartoon Shorts channel

Every day, without you, the agent:

1. **Studies yesterday's results.** It pulls views, likes, % watched, the second where people
   swipe away, and subscribers for every video. Claude explains why each video worked or flopped,
   writes rules for the next video plus one new experiment, and saves a report in `output/`.
2. **Finds India's trends** on Google Trends and YouTube's trending list.
3. **Writes a funny Hindi story.** Aloo, Tamatar, Karela chacha, Mirchi and Bhindi act out the
   trend in a 35-50 second Short that ends with "...और यही है आज का ट्रेंड!". It skips tragedies,
   politics, religion and caste.
4. **Draws cartoon scenes.** Each character has one reference picture (made once, kept in
   `assets/characters/`). Every scene is drawn with those pictures attached, so Aloo looks like
   the same Aloo every day. Meta Muse Image draws first; Gemini is the backup; free stock photos
   are the last resort.
5. **Brings them to life cheaply.** Hindi voice-over, camera moves on each picture (zoom, pan,
   a "shake" on punchlines), a big caption and word-by-word Hindi subtitles. Optionally, every
   other day, the first scene becomes a real AI-animated clip (Meta Muse Video or Google Veo).
6. **Uploads it** to YouTube as a Short, marked as AI-made.

It never spends more than your monthly budget (`budget.monthly_usd` in `config.yaml`, set to $20).
Near the limit it switches to free visuals and skips the AI clip. Run `python run.py budget` to see spend.

## What it costs per month (one video a day)

| What | Price | Per month |
|---|---|---|
| Claude Opus 5.5: story + daily review | about $0.15 a day | about $4.50 |
| Meta Muse Image: 8 scenes a day | $0.01 per image | about $2.40 |
| Character pictures (once) | 5 images | $0.05 one time |
| Optional AI clip, 6 seconds every other day | set `price_per_second` from the provider's price page | about $9 at $0.10/second |
| Voice, stock photos, YouTube API, GitHub schedule | free | $0 |
| **Total** | | **about $7 without the clip, about $16 with it** |

If Meta fails and Gemini draws instead, images cost about $0.04 each (about $10 a month).
To save more, set `claude.model` to `claude-sonnet-5-5` in `config.yaml`.

## Setup on Windows, step by step (about 45 minutes, once)

### 1. Install the tools
1. Install **Python** from python.org/downloads. On the first installer screen, tick
   **"Add python.exe to PATH"**.
2. Open **PowerShell** (Start menu → type PowerShell) and install ffmpeg:
   `winget install Gyan.FFmpeg`. Close and reopen PowerShell afterwards.
3. Download this `youtube-agent` folder to your computer, e.g. `C:\youtube-agent`.
4. In PowerShell: `cd C:\youtube-agent` then `pip install -r requirements.txt`

### 2. Get your keys (copy `.env.example` to a new file named `.env` and paste each key in)
| Key | Where to get it |
|---|---|
| `ANTHROPIC_API_KEY` | console.anthropic.com → sign up → add about $5 credit → API keys → Create key |
| `MODEL_API_KEY` | dev.meta.ai → sign in → API keys → Create (it looks like `LLM\|123\|abc`) → add credit |
| `GEMINI_API_KEY` | aistudio.google.com → Get API key (backup images; image models need billing turned on) |
| `YOUTUBE_API_KEY` | console.cloud.google.com → create a project → "APIs & Services" → Library → enable **YouTube Data API v3** and **YouTube Analytics API** → Credentials → Create credentials → API key |
| `PEXELS_API_KEY` | pexels.com/api → free key |

### 3. Let the agent post to your channel
1. In the same Google Cloud project: **OAuth consent screen** → External → fill in the app name and
   your email → add your Gmail as a test user.
2. **Credentials → Create credentials → OAuth client ID → Desktop app** → Download JSON →
   save it in the folder as `client_secret.json`.
3. Back on the OAuth consent screen, click **Publish app** (status "In production"). If you skip
   this, the sign-in expires every 7 days and uploads stop.
4. In PowerShell: `python run.py auth` → a browser opens → pick your channel's Google account →
   allow. (Google warns that the app is unverified; it is your own app, so click Advanced → continue.)

### 4. Try it
1. `python run.py test`: makes an offline sample video in `output\`. If it prints a warning about
   "complex-script support", Hindi letters will look broken on your PC; use step 5 (GitHub), which
   doesn't have this problem.
2. `python run.py characters`: draws the five vegetables once into `assets\characters\`.
   Look at them. Don't like one? Delete its file and run the command again, or change its
   description under `characters:` in `config.yaml`.
3. `python run.py daily --no-upload`: makes a real video without posting it. Watch it.
4. `python run.py daily`: makes and posts one.

### 5. Make it run every day by itself (free, your PC can be off)
1. Create a free account on github.com → New repository → **Private** → upload this folder
   (including `assets\characters`, but not `.env`, `client_secret.json` or `data\token.json`).
2. Repository → Settings → Secrets and variables → Actions → New secret, once for each key in
   your `.env`, plus `YOUTUBE_TOKEN_JSON` = the whole text of `data\token.json`.
3. That's it. It runs every day at 14:00 UTC (7:30 PM in India). Change the time in
   `.github\workflows\daily.yml`. Actions tab → daily-video → Run workflow runs it right away.

Alternative: Windows Task Scheduler running `python run.py daily` once a day (the PC must be on).

### 6. Turn on the AI clip (optional, once everything works)
In `config.yaml`, set `video_hook.enabled: true`, pick `provider: meta` or `gemini`, and set
`price_per_second` to the price on that provider's pricing page so the budget guard is accurate.

## Two things that stop "100% automatic" at the start

- **New Google API projects can only upload private videos** until they pass YouTube's free API
  audit (search "YouTube API Services Audit and Quota Extension form"; takes days to weeks).
  Apply on day one. Until then set `privacy: private` and switch videos to public in YouTube Studio.
- **YouTube doesn't pay for repetitive AI content** (policy clarified July 2026). The recurring
  cast, real story arcs and daily experiments are there to avoid that, but watch the first two
  weeks and tune `config.yaml`. Keep `contains_synthetic_media: true`.

## Commands

| Command | What it does |
|---|---|
| `python run.py daily` | Full day: review → trends → story → cartoon video → upload |
| `python run.py daily --no-upload` | Same, but only saves the video |
| `python run.py review` | Refresh stats and rewrite learnings + report |
| `python run.py characters` | Draw any missing character pictures |
| `python run.py budget` | This month's spend by provider |
| `python run.py test` | Offline sample, no keys needed |

## Files

| File | What it does |
|---|---|
| `config.yaml` | Channel, cast, voice, visuals, AI clip, budget, upload settings |
| `agent/trends.py` | Trend collection |
| `agent/writer.py` | Claude picks the trend and writes the scene-by-scene Hindi script |
| `agent/visuals.py` | Character pictures, cartoon scenes (Meta → Gemini), AI clip, budget checks |
| `agent/media.py` | Voice, camera moves, captions, subtitles, final video, thumbnail |
| `agent/youtube.py` | Upload and statistics |
| `agent/analyst.py` | Works out why videos win or lose and writes `data/learnings.md` |
| `assets/fonts` | Noto Sans Devanagari (free OFL licence) for Hindi captions |
