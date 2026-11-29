# Project Overview — AI Shorts Pipeline ("studio + clippers")

> Portable brief. Everything here is tooling, repositories, structure and behaviour.
> API keys, OAuth secrets and tokens are **deliberately excluded**: this project's keys are
> scoped to this project only. Copy the key *names* into a new project, never the values.

## 1. What this project is

A local, Windows-first pipeline that turns long videos into vertical captioned Shorts and
uploads them to a YouTube channel. It has two independent production paths that share one
front door, plus automatic failover so a dead engine or provider does not stop the run.

- **Path A — clip an existing video** (primary use): find the best 30–45 s moments in a long
  YouTube video, cut them, reframe to 9:16, burn captions, upload.
- **Path B — generate a video from a subject** (MoneyPrinterTurbo): LLM writes a script,
  TTS voices it, stock footage is fetched, subtitles and music are rendered.

Everything runs on the local machine. There is no cloud backend and no paid required tier.

## 2. Repositories in use (all vendored as plain copies, no git submodules)

| Path | Role | Upstream repo | Pinned commit | Licence | Stack |
|---|---|---|---|---|---|
| `./` (root) | video generation engine | https://github.com/harry0703/MoneyPrinterTurbo | `c235354` | MIT | Python + FastAPI + Streamlit-style webui |
| `integrations/clippers/openclip/` | primary clipper | https://github.com/aionixOS/Openclip | `80c3d8b` (2026-10-01) | MIT | FastAPI backend + Next.js UI |
| `integrations/clippers/autoclip/` | fallback clipper | https://github.com/artbyjazi/autoclip | `5d0eac3` (2026-08-01) | MIT | Python package + React UI |
| `studio/` | orchestration CLI (our own code) | — | — | — | Python standard library only |

Vendored copies are kept byte-identical to upstream; isolation is done with
`.dockerignore`, `ruff`/`pytest` excludes and `.gitignore`, never by editing them.

## 3. Runtime and tooling (versions verified on this machine)

| Tool | Version / detail | Where |
|---|---|---|
| Python | 3.13.1 (Windows), one venv per project | `.venv/`, `integrations/clippers/*/.venv/` |
| FFmpeg | `N-128909-g604ef3784d` (2026-11-14), built with `--enable-libass`, `--enable-libx264` | `.tools/ffmpeg/bin/` (project-local, gitignored, no admin install) |
| yt-dlp | `2026.10.26` (also bundled inside AutoClip) | `integrations/clippers/openclip/.venv` |
| OpenCV | 5.0 + MediaPipe (inside clipper venvs; no Haar cascades available) | clipper venvs |
| Google client | `google-api-python-client` 2.202.0, `google-auth` 2.55.2, `google-auth-oauthlib` 1.5.0 | `.venv` |
| Others | `requests` 2.33.1, `httpx` 0.28.1, `pydantic` 2.12.5, `rich` 14.3.3 | `.venv` |
| `youtube-transcript-api` | lives in the **clipper venvs** (used by the scorer scripts), not in `.venv` | `integrations/clippers/openclip/.venv` |
| Fonts | `Arial` for Latin hooks, `Nirmala UI` (`Nirmala.ttc`) for Devanagari captions | `C:\Windows\Fonts` |

## 4. The orchestrator: `python -m studio`

| Command | What it does |
|---|---|
| `python -m studio status` | probes every engine and prints the current failover order |
| `python -m studio clip --url URL` | cuts a long video into clips, with engine failover |
| `python -m studio generate --subject "..."` | generates a video, with provider failover |
| `python -m studio animate --topic "..."` | any topic → animated cartoon vertical short (new path) |
| `python -m studio auth` | one-time YouTube OAuth consent (opens a browser) |
| `python -m studio publish --file PATH` | uploads a finished video (`--title --description --tags --privacy`) |

Every command prints one JSON document with `--json`, so a scheduler can consume it.

Files: `studio/cli.py`, `studio/config.py` (reads `config.toml`, override with `STUDIO_CONFIG`),
`studio/engines.py` (probe + failover), `studio/youtube.py` (OAuth, channel info, resumable
upload), `studio/config.example.toml`, `studio/README.md`.

## 5. Services and providers (all free tier; keys are project-specific and not listed)

| Purpose | Provider | Notes |
|---|---|---|
| LLM for scripts / clip ranking | **Groq** (`openai/gpt-oss-120b`, OpenAI-compatible) | free tier ≈ 30 RPM / 1K requests/day / 8K TPM / 200K tokens/day |
| LLM alternative | **Google Gemini** (AI Studio key) | used for generation fallback |
| Local model gateway | **OmniRoute** (`http://localhost:20128`) | OpenAI-compatible router; route is ignored by this project on purpose |
| Stock footage | **Pexels** API | `config.toml: video_source = "pexels"` |
| Text to speech | **Edge TTS** (Microsoft, free, no key) | MPT's default voice path |
| Subtitles/transcripts | **YouTube auto-captions** via `youtube-transcript-api` | free, no key; the cheapest source of timestamped speech |
| Upload | **YouTube Data API v3** + OAuth 2.0 installed-app flow | scope `youtube`; token cached locally `chmod 600` |
| Transcription reserves (unused) | AssemblyAI, Deepgram, TwelveLabs | kept as fallbacks only |
| Clipping API (rejected) | ClipSDK | auth works, but billing blocked a 143-min source ($4.28 vs $1.00 credit) |
| Render API (partially valid) | Shotstack | one of two provided values is not a key; `/edit/v1` endpoint only |

Never automate a Google password: uploads use OAuth consent, and the account password is
never stored anywhere in the tree.

## 6. Local ports

All endpoints are declared in `studio/config.example.toml` (`base_url` per engine).

| Service | Port |
|---|---|
| MoneyPrinterTurbo API + webui | `8080` (`listen_host = 0.0.0.0`) |
| OpenClip API | `8000` |
| AutoClip API | `8100` |
| OmniRoute gateway | `20128` |
| YouTube OAuth callback (loopback only, one-shot) | `8765`–`8771`, configurable via `YOUTUBE_AUTH_PORT` |

## 7. Path A — the clipping recipe used to produce the published Shorts

1. **Captions, not downloads.** `youtube-transcript-api` fetches the video's own
   auto-captions (English or Hindi). No video bytes are needed to decide what to clip.
2. **Local scoring, free.** Sliding windows (38–40 s, 6–8 s step) are scored on signal
   density: laughter markers `[हंसी]`/`[laughter]`, applause, exclamations, sentence
   fragments; windows with too little speech are penalised. Non-overlapping shortlist of
   ~14 candidates per 50 minutes.
3. **Groq ranks the shortlist** for virality (self-contained punchline, hook in 2 s, crowd
   reaction) and returns N picks with on-screen hook text and title.
4. **Cut only the chosen window** with `yt-dlp --download-sections` (no whole-video download).
5. **Render 9:16** with FFmpeg: full frame kept, blurred fill behind it, brightness and
   contrast lift, burned ASS captions (Nirmala UI for Devanagari, Arial for Latin hooks),
   `loudnorm I=-14:TP=-1.5:LRA=11`, H.264 CRF 19, 30 fps, AAC 160 k.
6. **Upload** via `studio publish --privacy public|unlisted` with title, credited
   description, up to 15 hashtags and tags, then verify with an API read-back.

Helper scripts used for this (kept in `.tools/work/`, gitignored):
`pick_clips.py` (English/Hinglish scorer), `pick_laughs.py` (Hindi laughter scorer),
`groq_pick3.py` (ranking), `build_multi.py` (batch render), `auth_url.py` (prints the OAuth
consent URL), `upload_three.py` (batch upload), `update_video.py` (metadata edit in place).

## 8. Path B — the generation recipe (MoneyPrinterTurbo)

1. `config.toml` selects the LLM provider (currently `llm_provider = "groq"`), TTS (Edge TTS)
   and footage source (Pexels).
2. Subject → LLM writes a script → Edge TTS voices it → stock clips are fetched and matched
   → subtitles burned → final 1080p MP4 in `storage/tasks/<uuid>/final-1.mp4`.
3. Verified end to end: 64.33 s, 1920×1080, 30 fps, audio present, 4.05 MB.

## 8b. Path C — any topic to an animated Short (`studio animate`)

A fourth, independent path added later. It does not touch the clipper or MPT code;
the only shared piece is the uploader.

1. **Script** — LLM (Groq, Gemini fallback) writes hook + N beats, each with a
   spoken line, a 2–4 word on-screen keyword and an emotion.
2. **Voice** — Edge TTS renders each beat separately (free, no key).
3. **Picture** — `studio/cartoon.py` draws the mascot locally with Pillow: gradient
   scene, big expressive head, blink, gaze drift, eyebrows and mouth per emotion,
   arm wave, ground shadow, on-screen keyword.
4. **Motion + lip-sync** — the mouth opening is driven by the beat's own RMS
   loudness envelope, so it moves while the narration talks.
5. **Assembly** — beats concatenated at 1080×1920/30 fps, captions burned with
   ASS, music ducked under the voice, `loudnorm I=-14`.
6. **Upload** — `--upload` reuses the same YouTube path, or run `publish` later.

**Why drawn instead of generated:** all free text-to-image endpoints tried had
quota/payment gates (Pollinations `402` at every resolution, Gemini image `429` on
the free tier). Drawing locally keeps the path free and deterministic for *any*
topic; a real image model can be added as another beat renderer in
`studio/cartoon.py` without changing the pipeline.

## 9. Failover model

- **Clippers:** OpenClip is primary, AutoClip is fallback (and vice versa if probing fails),
  driven by `studio/engines.py`; proven twice with the primary deliberately killed.
- **LLM providers:** Groq → Gemini → local OmniRoute, same idea.
- **Clipping strategy:** local captions + FFmpeg first; paid clipping APIs are last resort
  and are skipped when balance cannot cover the source.
- **Upload:** resumable YouTube upload; an unread response can be reconciled by listing the
  channel's uploads (that is why the token carries the `youtube` scope).

## 10. Verification status (as of 2026-11-16)

| Check | Result |
|---|---|
| MoneyPrinterTurbo tests | 3116 passed, 1 failure (symlink creation, Windows permission) |
| AutoClip tests | 275 passed, 1 failure (version guard) |
| OpenClip | ran as a service, no suite executed |
| `ruff check studio` | clean |
| `compileall studio` | clean |
| Failover drills | passed twice |
| MPT end-to-end generation | passed (64 s video) |
| Shorts produced | 9 uploaded, 1080×1920, 30 fps, H.264 + AAC, captions burned |
| `animate` path | runs end to end from a bare topic; no key beyond the LLM |
| Upload verification | API read-back confirms public/unlisted, processed, durations, tag counts |

## 11. Known gaps

- No Pexels key on this machine, so Path B has no real footage source configured.
- MediaPipe/OpenCV in the clipper venvs ship no Haar cascades → face tracking was abandoned;
  reframing uses a fixed crop/blur-fill instead of subject tracking.
- ClipSDK billing blocks long sources; TwelveLabs/AssemblyAI/Deepgram keys are unused reserves.
- AutoClip's byte-range fetching did not beat a local section download, so clipping downloads
  sections locally.
- Copyright: re-uploading another creator's footage will draw Content ID claims. The credit
  line is polite, not a licence.

## 12. Environment variables (names only — values are per project, never committed)

| Name | Purpose |
|---|---|
| `GROQ_KEY` | Groq API key for LLM calls |
| `STUDIO_CONFIG` | path to an alternative `config.toml` |
| `YOUTUBE_CLIENT_SECRET_FILE` | path to the OAuth desktop client JSON |
| `YOUTUBE_TOKEN_FILE` | where the cached OAuth token lives |
| `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` | alternative to the client JSON |
| `YOUTUBE_AUTH_PORT` | loopback port for the OAuth callback |
| plus `config.toml` fields | `listen_port`, `video_source`, `llm_provider`, `edge_tts_timeout`, … |

Secrets live in `studio/.keys.env` (gitignored), `studio/client_secret.json` (gitignored) and
`studio/.youtube-token.json` (gitignored, mode 600).

## 13. Layout

```
mpt/                          # MoneyPrinterTurbo root (git repo, upstream pinned)
  app/  webui/  resource/  test/  scripts/  docs/
  config.toml                 # live config (LLM provider, TTS, footage source)
  .venv/                      # orchestrator + MPT deps
  .tools/ffmpeg/bin/          # project-local FFmpeg (gitignored)
  .tools/work/                # scratch: scorers, builders, logs, frames (gitignored)
  integrations/
    README.md                 # pinned-commit table for vendored code
    clippers/openclip/        # primary clipper (own venv)
    clippers/autoclip/        # fallback clipper (own venv)
  studio/                     # orchestrator CLI, config, failover, YouTube upload
                              #   cli.py animate.py (topic→short) cartoon.py (frames)
  storage/
    tasks/<uuid>/             # generated videos and assets
    shorts/                   # finished Shorts + .srt/.md records
```

## 14. Reproducing on a new machine

1. Python 3.13 + one venv per project (`python -m venv .venv`; `pip install -r requirements.txt`).
2. FFmpeg built with `libass` and `libx264` (or a static build) on `PATH` or in `.tools/ffmpeg/bin`.
3. Clone the three repositories above and pin the commits listed in §2; vendor the clippers
   under `integrations/clippers/` without editing them.
4. Put provider keys in `studio/.keys.env`; create a Google Cloud project, enable
   **YouTube Data API v3**, make an OAuth **desktop** client, add the operating account as a
   *test user* while the app is in Testing, then run `python -m studio auth`.
5. `python -m studio status` should report both clippers and both LLM providers.
6. `.gitignore` additions that matter: `/.tools/`, `/studio/client_secret*.json`,
   `/studio/.youtube-token.json`, `/storage/`.
