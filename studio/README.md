# Studio — one workflow over three projects

The end goal is a YouTube channel fed by two kinds of AI keys and three
codebases. This folder is the glue: a small, dependency-free layer that decides
**which project does what**, and **what happens when one of them stops**.

```
                    subject / keywords
                           │
                    ┌──────▼───────┐
                    │     MPT      │  video generation   (repo root, :8080)
                    │  (video key) │  subject -> finished video
                    └──────┬───────┘
                           │  long video (file or YouTube URL)
                    ┌──────▼───────────────────────────────┐
                    │  studio: clip_with_failover()        │
                    │  ┌──────────────┐  ┌──────────────┐  │
                    │  │   OpenClip   │→ │   AutoClip   │  │  clip models
                    │  │   :8000      │  │   :8100      │  │  (clip key)
                    │  │   primary    │  │   fallback   │  │
                    │  └──────────────┘  └──────────────┘  │
                    └──────┬───────────────────────────────┘
                           │  9:16 clips
                    ┌──────▼───────┐
                    │   publish    │  YouTube channel
                    └──────────────┘
```

Nothing is copied between projects. Every arrow is an HTTP call, so each project
keeps its own dependencies, its own database, and its own upgrade path.

## The two key groups

| Key group | What it buys | Where it is set | Used by |
| --- | --- | --- | --- |
| **Video-generative models** | text-to-video material (Seedance, MiniMax H3, OFOX, MuAPI, …) and the LLM that writes the script | MPT `config.toml` (`[app]`, e.g. `volcengine_seedance_api_key`, `metaso_minimax_api_key`, `llm_provider`/`moonshot_api_key`) | `studio generate` → `[video].sources` |
| **Clip-selection models** | decides *which moments* of a long video become clips | OpenClip settings (`POST /api/settings`) and AutoClip `autoclip config set-secret <provider>` (OS keyring) | `studio clip` → whichever engine runs |

Both engines accept the same families (`gemini`, `openai`, `anthropic`, `ollama`),
so one clip key works for the primary and the fallback. That is deliberate: a
fallback engine is useless if it needs a second, unrelated account.

Keep keys out of this repository: MPT's `config.toml` is gitignored, AutoClip
stores its keys in the OS keyring, and `studio/config.toml` is gitignored too.

## Local model gateway: OmniRoute

OmniRoute (npm, MIT) fronts many upstream providers behind one OpenAI-compatible
endpoint on `http://127.0.0.1:20128/v1`. It is optional: the studio works with
direct provider keys alone, and this section only applies when it is running.

It was checked on this machine (v3.8.48):

- `GET /v1/models` answers **without a key** (229 model ids) — there is no OmniRoute
  *client* key to extract; access is open on loopback.
- Of its providers, only `antigravity` was `active`; `gemini`, `arcee-ai`,
  `brave-search`, `opencode` were `error` and `huggingchat`, `zenmux-free` were
  `expired`. The `auto/*` aliases therefore fail with
  `503 Maximum combo retry limit reached`, which is what a routing alias looks like
  when every provider behind it is unusable.
- A real completion works through `antigravity/claude-sonnet-5` and
  `antigravity/claude-sonnet-4-6`. Antigravity's Gemini models were cooling down or
  retired upstream, so do **not** point the studio at `gemini-*` or at `auto/*`.

How it is wired:

| Piece | Setting |
| --- | --- |
| AutoClip | `active_provider = openai`, `providers.openai.base_url = http://127.0.0.1:20128/v1`, model `antigravity/claude-sonnet-5`. It treats a loopback base URL as local and supplies a placeholder key itself. |
| OpenClip | `llm_provider = openai`, same model, plus `OPENAI_BASE_URL` in `[clips.openclip].env` — the studio passes it when it autostarts the engine. |
| `studio status` | probes `[models.gateway]` so a dead gateway is visible separately from a dead clipper. |

Two vendor behaviours to remember when pointing anything else at it:

1. **It streams by default.** Without an explicit `"stream": false` the response is
   SSE, and a client that calls `resp.json()` gets a JSON decode error. Both the
   AutoClip SDK path and the patched OpenClip path set it explicitly.
2. **Model ids are `provider/model`.** A bare `claude-sonnet-5` is ambiguous; use
   `antigravity/claude-sonnet-5`.

**Security:** this OmniRoute instance listens on `0.0.0.0:20128` with no
`OMNIROUTE_API_KEY`, so anything on your LAN can spend your providers. Set
`OMNIROUTE_API_KEY` (then clients must send it) or bind it to loopback.

MPT's script LLM can use the same gateway without touching code — it has
`openai_base_url` / `openai_model_name` in `[app]`. This was deliberately **not**
changed, because your `config.toml` already runs `llm_provider = "gemini"`:

```toml
[app]
llm_provider = "openai"
openai_base_url = "http://127.0.0.1:20128/v1"
openai_model_name = "antigravity/claude-sonnet-5"
openai_api_key = "omniroute-local"
```

## Failover rules

Three independent fallback chains, each driven by one ordered list in
`studio/config.example.toml`:

1. **Video models** — `[video].sources`. A task that fails at any stage (bad
   key, quota, provider outage) is retried with the next provider and the same
   subject. MPT already accepts `video_source` per request, so this needs no
   change inside MPT.
2. **Clip engines** — `[clips].order`. The first engine that answers *and*
   finishes the job wins. An engine hands over when it is not answering, when it
   refuses to start, or when its job ends in `error`/`failed`/`cancelled`.
   OpenClip reports `done`/`error`; AutoClip reports `queued`→`running`→`done`/
   `failed`/`cancelled`.
3. **Autostart** — `[clips].autostart = true` starts a configured engine that is
   not answering (detached, logged to `studio/.runs/<engine>.log`) and waits for
   its health route before giving up on it.

Every chain reports what it skipped, so a silently degraded run is visible:

```
clipped with autoclip (job 4f1c…) -> 6 clips
  skipped: openclip: openclip reported error: ffmpeg not found
```

## Commands

```shell
python -m studio status                      # who is up, who is primary, who is fallback
python -m studio clip --url https://youtu.be/…   # primary clipper, AutoClip if it fails
python -m studio generate --subject "…"      # video, falling back across video models
python -m studio animate --topic "…"         # any topic -> animated cartoon short
python -m studio auth                        # one-time browser consent for the channel
python -m studio publish --file clip.mp4 --title "…" --tags "#shorts"   # upload
```

Add `--json` to any command for machine-readable output. `--engine autoclip`
tries a specific clipper first without changing the config; `--no-autostart`
never starts a stopped engine.

Runs need no third-party Python package: the layer uses `urllib` and `tomllib`
only, so `python -m studio …` works with the repo's `.venv` or any Python 3.11+.

## Animation path — any topic to an animated vertical short

`animate` is a fourth, independent path: it neither reads nor changes the clipper or
MoneyPrinterTurbo code. One topic in, one 9:16 cartoon Short out.

```shell
python -m studio animate --topic "Why planes still have ashtrays" --scenes 6
python -m studio animate --topic "…" --upload --privacy public --scenes 6 --json
```

| Stage | What happens | Cost |
|---|---|---|
| Script | LLM writes a hook-first script with a keyword and an emotion per beat | Groq free tier, Gemini fallback |
| Voice | Edge TTS, one clip per beat (free, no key) | free |
| Picture | `studio/cartoon.py` draws the mascot frame by frame | local CPU, no network |
| Motion | idle bob, blink, gaze drift, arm wave, mouth driven by the narration's loudness | local |
| Captions | burned ASS at 1080×1920, keyword chip on top, hook for the first 2.4 s | local |
| Audio | narration + ducked music from `resource/songs`, normalised to −14 LUFS | local |

**Optional AI illustrations:** set `HF_TOKEN` (a free Hugging Face token) and each beat is
illustrated by FLUX.1-schnell / SDXL through the HF Inference API, then animated with a
slow camera push and the same captions and audio (`studio/artgen.py`). Without a token, or
if the API refuses, the drawn mascot is used automatically — the path never breaks.

**Why the pictures are drawn by default:** every keyless text-to-image endpoint this
project tried put its quota behind payment — Pollinations answered `402 Payment
Required` at every size, and Gemini's image model answered `429` on the free tier.
Drawing locally means `animate` never fails because a third party said no, and the
topic can be anything. Swap in an image model later by adding a beat renderer in
`studio/cartoon.py`; nothing else has to change.

Useful flags: `--scenes N`, `--voice`, `--music PATH`, `--no-music`, `--out PATH`,
`--upload`, `--title`, `--description`, `--tags`, `--privacy`, `--json`.
Work files (script, per-beat audio, captions) are kept in `storage/animate/<slug>/`.

## Reaction layout — facecam over gameplay, captions on the seam

The format that carries the viral reaction Shorts: a 50/50 vertical split, the
streamer's face on top, the game underneath, and 1-3 word captions pinned to the
line between them. `studio/reaction.py` is a fifth, independent path; `clip`,
`generate` and `animate` are unchanged.

```shell
# a separate reaction recording over the gameplay
python -m studio split --game crash.mp4 --face reaction-cam.mp4 \
  --captions cues.ass --hook "GTA 6 IS LIVE 😱" \
  --watermark randoms --badge "GTA 6" --duration 30

# no separate cam: blow the streamer's picture-in-picture box up instead
python -m studio split --game stream.mp4 --pip 26:522:344:172 \
  --captions cues.ass --watermark randoms --badge "GTA 6"
```

| Pane | What is drawn |
|---|---|
| Top, 1080×960 | facecam, centre-cropped to fill (unsharpened after the crop) |
| Bottom, 1080×960 | gameplay, centre-cropped to fill, saturation +14% |
| Seam | caption chunks, Arial Black 96, 8 px outline, white/yellow alternating, 108 % → 100 % pop-in |
| Corners | optional handle in the top-left corner, optional series badge bottom-centre |

Captions are **restyled, not generated**: pass any `.ass` or `.srt` (the one
`stream_shorts.py make` already writes is fine). Each cue is cut into chunks of at
most 3 words / 16 characters, timed by their share of the cue, so a sentence
flashes word by word instead of sitting there as a subtitle. Devanagari chunks fall
back to Nirmala UI automatically. Source `Hook` events are dropped, since `--hook`
is the new title card and two hook lines would collide on the seam.

Audio is `--audio mix` by default (face at full level, game at `--game-volume`,
broadcast loudness −14 LUFS). Single-source PiP mode derives the game track only,
because mixing a file with itself just doubles it. `--start`, `--duration`,
`--game-crop X:Y:W:H` (for a chat column), `--face-crop X:Y:W:H` (for a cam burned
into the same file as the game, which needs `--audio game`) and `--out` are
available too.

A real face recording is sharper than a PiP: the box in a 1080p stream is roughly
340×170 px, so it is upscaled about 3x and looks soft at phone size. Use `--face`
whenever the reaction exists as its own file.

Output lands in `storage/shorts/split-<game>.mp4`; the Instagram queue picks it up
like any other file there.

## Publishing — YouTube Data API v3, already implemented

`studio/youtube.py` uploads with OAuth 2.0. **The account password is never
used, requested or stored** — the owner approves the app once in a browser and
Google returns a refresh token saved to `studio/.youtube-token.json`
(gitignored, chmod 600). Every later upload is unattended.

Setup, once:

1. Google Cloud Console → enable **YouTube Data API v3**.
2. Create an **OAuth client** of type *Desktop app* and download the JSON.
3. Save it as `studio/client_secret.json` (gitignored; `YOUTUBE_CLIENT_SECRET_FILE`
   overrides the path, and `YOUTUBE_CLIENT_ID` + `YOUTUBE_CLIENT_SECRET` in the
   environment skip the file entirely).
4. `python -m studio auth` → browser opens → choose the channel → **Allow**.

Then:

```shell
python -m studio publish --file storage/shorts/x.mp4 \
  --title "… #shorts" --description "…" --tags "#shorts" "#scary" --privacy unlisted
```

`--privacy` defaults to `unlisted` so a first upload can be reviewed before it
is public. Upload-Post (`UPLOAD_POST_API_KEY`, `UPLOAD_POST_USERNAME`) remains a
supported alternative and also covers TikTok/Instagram.

## Verified (2026-11-15, on this machine)

| Check | Result |
| --- | --- |
| `studio status` | all three healthy; primary clipper reported as `openclip`, `autoclip` as fallback |
| Clip failover, both engines stopped | `openclip` was autostarted and answered; it rejected the source; `autoclip` was autostarted; it rejected it too; the error names both engines instead of hiding the second failure |
| Video-model failover, bogus provider | task submitted (`task_id` returned), MPT failed it at `preflight`, the chain moved on and reported MPT's own message: `unsupported video source` |
| `studio publish`, no credentials | exits 2, names the missing token, prints the four setup steps |
| `studio auth`, no OAuth client | exits 2 with the expected path of `client_secret.json` |
| `google-api-python-client` + `google-auth-oauthlib` | installed in `.venv` |
| `ruff check studio` | clean |

**Not run yet:** a real clip job through OpenClip/AutoClip and a real upload.
The upload path is coded and its failure paths are tested, but it cannot run
until the OAuth client exists.

## Known environment gaps (not code faults)

- **FFmpeg / FFprobe on PATH** — required by both clippers before any real clip
  job can run. MPT is unaffected (it uses `imageio-ffmpeg`'s bundled binary),
  but that build has no `ffprobe` and no `libass`, so it cannot stand in for the
  clippers.
- **Python 3.13** — AutoClip declares `>=3.11,<3.13`. It installs and serves on
  3.13 with `pip install --ignore-requires-python`, but use 3.11/3.12 for a
  supported setup.
- **YouTube downloads** — both clippers shell out to `yt-dlp`; YouTube blocks
  many anonymous downloads, so ingested URLs may need cookies from a signed-in
  browser. Uploading a local file avoids the problem entirely.
