# clipforge

**One local pipeline for turning video into vertical shorts.** Long videos in, captioned
9:16 clips or generated shorts out — uploaded to YouTube Shorts and Instagram Reels
without a cloud backend and without a per-video API bill.

Runs on Windows (tested), macOS or Linux. One repo, one `python -m studio` front door.

---

## What it does

Five production paths, all sharing the same orchestrator:

| Path | Input | Output | Command |
| --- | --- | --- | --- |
| **Clip** | a long video (YouTube URL) | the best moments, cut and reframed to 9:16 | `studio clip` |
| **Generate** | a subject or keyword | script → voice → footage → finished video | `studio generate` |
| **Animate** | any topic | cartoon vertical short with narration and captions | `studio animate` |
| **Split** | gameplay + facecam | facecam-over-gameplay reaction short | `studio split` |
| **Publish** | a finished file | a YouTube upload, or a queued Instagram Reel | `studio publish` / `studio ig` |

Everything is local: an engine that dies or a provider that runs out of quota hands the
same job to the next one instead of ending the run.

```
                    subject / keywords / long video / topic
                                    │
                    ┌───────────────▼────────────────┐
                    │  studio: python -m studio      │
                    │  status · clip · generate ·    │
                    │  animate · split · publish     │
                    └───┬───────────┬────────────┬───┘
                        │           │            │
             ┌──────────▼──┐  ┌─────▼──────┐  ┌──▼───────────┐
             │ Generation  │  │  Clippers  │  │  Rendering    │
             │ engine      │  │ OpenClip   │  │  reaction.py  │
             │ :8080       │  │ :8000      │  │  cartoon.py   │
             │ (failover)  │  │ AutoClip   │  │  ffmpeg/libass│
             │             │  │ :8100      │  │               │
             └─────────────┘  └────────────┘  └──────┬────────┘
                                                      │ 9:16 MP4
                                        ┌─────────────▼──────────────┐
                                        │ YouTube Data API v3        │
                                        │ Instagram Graph API        │
                                        └────────────────────────────┘
```

## Requirements

- **Python 3.11+** (3.11 / 3.12 recommended)
- **uv** for dependency management
- **FFmpeg + ffprobe with `libass`** on `PATH` — required by the clippers and by the
  reaction renderer. The bundled `imageio-ffmpeg` build has no `ffprobe` and no
  `libass`, so it cannot stand in.
- Optional: a clipper engine (`integrations/clippers/openclip`, `autoclip`) for
  `studio clip`; nothing else is needed for `generate`, `animate`, `split` or `publish`.

## Install

```shell
git clone https://github.com/kartik691004/clipforge.git
cd clipforge

uv sync                                   # Python dependencies
cp config.example.toml config.toml        # generation engine settings
cp studio/config.example.toml studio/config.toml   # orchestrator settings
```

Both copies stay out of git, so keys and machine-specific paths never leave the machine.

> **Two asset folders are kept out of this repository** because they are large binaries:
> `resource/fonts/` (CJK subtitle fonts) and `resource/songs/` (background music).
> The pipeline runs without them for English/Hindi content; copy them in from your own
> source if you need Chinese subtitles or the bundled music library.

## Run

```shell
python main.py          # generation API on http://127.0.0.1:8080  (docs at /docs)
webui.bat               # optional web UI on http://127.0.0.1:8501
python -m studio status # who is up, who is primary, who is the fallback
```

## Commands

Every command accepts `--json` for machine-readable output, so a scheduler can consume it.

```shell
# 1. Long video → vertical clips, with engine failover
python -m studio clip --url "https://youtu.be/VIDEO_ID"

# 2. Subject → generated video, with provider failover
python -m studio generate --subject "why planes still have ashtrays" --aspect 9:16

# 3. Topic → animated cartoon short (script, TTS, drawn frames, captions, music)
python -m studio animate --topic "why planes still have ashtrays" --scenes 6

# 4. Facecam-over-gameplay reaction short
python -m studio split --game crash.mp4 --face cam.mp4 \
  --captions cues.ass --hook "GTA 6 IS LIVE" --watermark randoms --duration 30

# 5. Upload
python -m studio publish --file storage/shorts/clip.mp4 \
  --title "…" --description "…" --tags "#shorts" --privacy unlisted
```

| Flag | Applies to | Effect |
| --- | --- | --- |
| `--engine openclip` / `--engine autoclip` | `clip` | try that clipper first, without editing config |
| `--no-autostart` | `clip` | never start a stopped engine |
| `--sources …` | `generate` | override the video-model order for one run |
| `--upload` `--title` `--tags` `--privacy` | `animate` | render and upload in one step |
| `--no-music`, `--voice`, `--out` | `animate` | narration-only, TTS voice, output path |
| `--script FILE` | `animate` | use a hand-written JSON script for exact wording |
| `--pip X:Y:W:H` | `split` | no separate cam: blow up the streamer's picture-in-picture box |
| `--game-crop`, `--face-crop` | `split` | drop a chat column, or cut a burned-in cam out of one file |
| `HF_TOKEN` (environment) | `animate` | illustrate beats with FLUX/SDXL instead of the drawn mascot |

## Publishing

### YouTube

`studio publish` uses **OAuth 2.0** — the account password is never requested, used or
stored. One browser consent, then every upload is unattended.

1. Google Cloud Console → enable **YouTube Data API v3**.
2. Create an **OAuth client** of type *Desktop app* and download the JSON.
3. Save it as `studio/client_secret.json` (gitignored).
4. `python -m studio auth` → choose the channel → **Allow**.

The refresh token lands in `studio/.youtube-token.json` (gitignored). `--privacy`
defaults to `unlisted`, so a first upload can be reviewed before going public.

### Instagram

`studio ig` maintains a timetable of Reels slots and publishes what is due:

```shell
python -m studio ig --plan --times 09:00 19:00   # build the recurring 2-a-day plan
python -m studio ig --due --dry-run             # what would go out now
python -m studio ig --due                       # publish the due posts
```

Non-interactive daily runs are wired up in `run-ig-queue.cmd`, which is safe to add to
Windows Task Scheduler.

## Repository layout

| Path | What lives there |
| --- | --- |
| `app/`, `webui/`, `cli.py`, `main.py` | generation engine: FastAPI service, Streamlit UI, CLI |
| `studio/` | the orchestrator — probing, failover, rendering, publishing |
| `integrations/clippers/` | OpenClip and AutoClip, cloned locally (not committed — each has its own upstream) |
| `resource/` | fonts, music, templates (large binaries kept local) |
| `storage/` | rendered output, task work dirs, queues (gitignored) |
| `docs/` | project notes, packaging and provider documentation |

Key files inside `studio/`:

| File | Responsibility |
| --- | --- |
| `cli.py` | argument parsing and command dispatch |
| `engines.py` | health probes, autostart, failover chains |
| `reaction.py` | 1080×1920 split layout, caption restyling, loudness normalisation |
| `cartoon.py` / `artgen.py` | drawn mascot frames, optional FLUX/SDXL illustrations |
| `animate.py` | topic → script → voice → frames → captioned short |
| `youtube.py` | OAuth, channel info, resumable upload |
| `instagram.py` / `igqueue.py` | Reels publishing and the recurring timetable |
| `config.py` | reads `studio/config.toml` (override with `STUDIO_CONFIG`) |

## Configuration

`studio/config.toml` is one ordered list per fallback chain:

```toml
[clips]
order = ["openclip", "autoclip"]   # first healthy engine wins
autostart = true                   # start a stopped engine, then wait on it

[video]
sources = ["volcengine_seedance", "metaso_minimax", "pexels"]  # tried top to bottom
```

Each engine block holds its `base_url`, health route and start command; see
`studio/config.example.toml` for the annotated version. Runs report what they skipped, so
a silently degraded run is visible:

```
clipped with autoclip (job 4f1c…) -> 6 clips
  skipped: openclip: openclip reported error: ffmpeg not found
```

## Notes and limits

- **YouTube downloads** — clippers shell out to `yt-dlp`; YouTube blocks many anonymous
  downloads, so ingested URLs may need cookies from a signed-in browser. Uploading a local
  file avoids the problem entirely.
- **Python 3.13** — AutoClip declares `>=3.11,<3.13`. Use 3.11/3.12 for a supported setup.
- **Local model gateway (optional)** — an OpenAI-compatible router on loopback lets one
  key family drive script writing and clip selection; it is never required.

## Licence

MIT — see [LICENSE](LICENSE). The licence text retains the copyright notice of the
open-source projects this work builds on.
