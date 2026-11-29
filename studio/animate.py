"""Topic → animated vertical Short.

A separate production path from ``clip`` (re-cuts existing video) and ``generate``
(which drives MoneyPrinterTurbo). Nothing here imports or changes either of them;
the only shared piece is :mod:`studio.youtube` for upload.

Pipeline:

    topic -> script (LLM: hook, beats, keywords, emotions)
          -> one animated cartoon beat per line (studio.cartoon, drawn locally)
          -> narration per beat (Edge TTS) + near lip-sync from its loudness
          -> concatenation -> burned captions + ducked music + loudnorm

Every stage degrades instead of failing: no music file means a silent bed, and an
LLM outage only stops the run with a clear message rather than a traceback.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import subprocess
from pathlib import Path
from typing import Any

from studio import artgen, cartoon

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "storage" / "animate"
SONGS = ROOT / "resource" / "songs"
WIDTH, HEIGHT, FPS = 1080, 1920, cartoon.FPS

DEFAULT_VOICE = "en-US-AriaNeural"
EMOTION_NAMES = tuple(cartoon.EMOTIONS)


class AnimateError(RuntimeError):
    """The requested short could not be produced."""


# --------------------------------------------------------------------------- LLM


def _llm(messages: list[dict[str, str]], *, max_tokens: int = 2600) -> str:
    """Call Groq, falling back to Gemini's OpenAI-compatible endpoint."""

    attempts: list[tuple[str, str, str]] = []
    groq = os.getenv("GROQ_KEY", "").strip()
    if groq:
        attempts.append(
            ("https://api.groq.com/openai/v1/chat/completions", groq, "openai/gpt-oss-120b")
        )
    gemini = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini:
        attempts.append(
            (
                "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                gemini,
                "gemini-2.5-flash",
            )
        )
    if not attempts:
        raise AnimateError("no LLM key found: set GROQ_KEY (or GEMINI_API_KEY) in the environment")

    last = ""
    for url, key, model in attempts:
        for attempt in range(2):
            body = {
                "model": model,
                "temperature": 0.85 if attempt == 0 else 0.5,
                "max_tokens": max_tokens,
                "messages": messages,
            }
            if "gpt-oss" in model:
                # Without this the model spends the whole budget reasoning and
                # answers with an empty content string.
                body["reasoning_effort"] = "low"
            try:
                with urllib_request_open(urllib_request(url, key, body)) as handle:
                    payload = json.loads(handle.read().decode("utf-8"))
                content = (payload["choices"][0]["message"].get("content") or "").strip()
                if content:
                    return content
                last = f"{model}: empty completion"
            except Exception as exc:  # noqa: BLE001 - any provider error moves on
                last = f"{model}: {exc}"
    raise AnimateError(f"every LLM provider failed ({last})")


def urllib_request(url: str, key: str, body: dict[str, Any]):
    import urllib.request

    return urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "studio-animate/1.0",
        },
    )


def urllib_request_open(request):
    import urllib.request

    return urllib.request.urlopen(request, timeout=120)


def _json_from(text: str) -> dict[str, Any]:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise AnimateError(f"the model did not return JSON: {text[:200]}")
    return json.loads(text[start : end + 1])


def write_script(
    topic: str, scenes: int, facts: list[str] | None = None
) -> dict[str, Any]:
    """Hook-first, payoff-last script with a keyword and emotion per beat.

    ``facts`` are passed to the model as untouchable ground truth: dates and
    numbers in a news/exam Short must come from the source, never from the model.
    """

    system = (
        "You write viral YouTube Shorts. One topic in, one tight script out.\n"
        f"Rules: a hook in the first 2 seconds, exactly {scenes} beats, each narration is "
        "10-16 spoken words of plain simple English, no filler, no 'welcome', no sign-off, "
        "and a payoff or twist in the final beat. Every narration must be a COMPLETE "
        "sentence that ends with a period or question mark - never stop mid-sentence or on "
        "a linking word like 'for', 'and' or 'to'. Facts must be true; if the topic is "
        "speculative, say what is believed rather than inventing numbers. Never mention "
        "being an AI.\n"
        "Each beat also needs: keyword = 2-4 words burned on screen (ALL CAPS friendly), "
        f"and emotion = one of {', '.join(EMOTION_NAMES)}.\n"
        'Reply with JSON only: {"title":"<max 70 chars, no #shorts>",'
        '"hook":"<3-6 words burned on screen>","character":"<one line describing the cartoon '
        'mascot look>","beats":[{"narration":"...","keyword":"...","emotion":"..."}],'
        '"hashtags":["#shorts","#..."]}'
    )
    request = f"Topic: {topic}"
    if facts:
        request += (
            "\n\nHard facts - reproduce these exactly and never invent, round or "
            "change any date, number or name. Use only what is listed here:\n"
            + "\n".join(f"- {fact}" for fact in facts)
        )
    reply = _llm(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": request},
        ]
    )
    data = _json_from(reply)
    beats = data.get("beats") or []
    if len(beats) < 2:
        raise AnimateError("the model returned fewer than two beats")
    cleaned = []
    for beat in beats[:scenes]:
        narration = str(beat.get("narration", "")).strip()
        if not narration:
            continue
        if narration[-1] not in ".!?":
            narration = f"{narration.rstrip(' ,;:-')}."
        emotion = str(beat.get("emotion", "happy")).strip().lower()
        cleaned.append(
            {
                "narration": narration,
                "keyword": str(beat.get("keyword", "")).strip() or narration.split()[0],
                "emotion": emotion if emotion in EMOTION_NAMES else "happy",
            }
        )
    if len(cleaned) < 2:
        raise AnimateError("the script had fewer than two usable beats")
    data["beats"] = cleaned
    data.setdefault("hook", topic[:40])
    data.setdefault("title", topic[:70])
    data.setdefault("hashtags", ["#shorts", "#animation", "#viral"])
    return data


# ------------------------------------------------------------------ narration


def _ffprobe_duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


def narrate(text: str, voice: str, path: Path) -> bool:
    """Edge TTS (free, no key). False when the voice service is unreachable."""

    try:
        import edge_tts

        async def _run() -> None:
            await edge_tts.Communicate(text, voice, rate="+8%").save(str(path))

        asyncio.run(_run())
        return path.exists() and path.stat().st_size > 1000
    except Exception:  # noqa: BLE001 - offline or service hiccup
        return False


# -------------------------------------------------------------------- captions


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def _stamp(seconds: float) -> str:
    hours, rem = divmod(max(seconds, 0.0), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{int(hours)}:{int(minutes):02d}:{secs:05.2f}"


def _caption_chunks(text: str, max_chars: int = 38) -> list[str]:
    words = text.split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > max_chars and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return [" ".join(lines[i : i + 2]) for i in range(0, len(lines), 2)]


def build_ass(script: dict[str, Any], timeline: list[tuple[float, float, str]], path: Path) -> None:
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Arial,70,&H00FFFFFF,&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,60,60,200,1
Style: Hook,Arial,88,&H0000D7FF,&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,7,3,2,60,60,520,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = [f"Dialogue: 1,{_stamp(0.05)},{_stamp(2.4)},Hook,,0,0,0,,{_ass_escape(script['hook'])}"]
    for start, end, narration in timeline:
        chunks = _caption_chunks(narration)
        if not chunks:
            continue
        span = max(end - start - 0.25, 0.6) / len(chunks)
        for offset, chunk in enumerate(chunks):
            cue_start = start + 0.12 + offset * span
            cue_end = min(end - 0.08, cue_start + span)
            if cue_end - cue_start < 0.25:
                cue_end = cue_start + 0.25
            events.append(
                f"Dialogue: 0,{_stamp(cue_start)},{_stamp(cue_end)},Caption,,0,0,0,,{_ass_escape(chunk)}"
            )
    path.write_text(head + "\n".join(events) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------- render


def concat(clips: list[Path], out: Path, folder: Path) -> bool:
    listing = folder / "concat.txt"
    listing.write_text(
        "".join(f"file '{clip.resolve().as_posix()}'\n" for clip in clips), encoding="utf-8"
    )
    result = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-c", "copy", str(out)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.returncode == 0 and out.exists()


def finish(joined: Path, narration: Path, music: Path | None, ass: Path, out: Path) -> bool:
    """Burn captions, mix narration with ducked music, normalise loudness.

    FFmpeg runs inside the work folder and receives bare file names: the ass
    filter splits its arguments on ':' and a Windows drive letter breaks it.
    """

    inputs = ["-i", joined.name, "-i", narration.name]
    graph = f"[0:v]ass={ass.name}[vout];"
    if music is not None:
        inputs += ["-i", str(music)]
        graph += (
            "[2:a]volume=0.10,aloop=loop=-1:size=2e9[bed];"
            "[1:a][bed]amix=inputs=2:duration=first:dropout_transition=0,"
            "loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )
    else:
        graph += "[1:a]loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
    result = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
            "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
            "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-ac", "2",
            "-movflags", "+faststart", "-shortest", str(out.resolve()),
        ],
        cwd=str(joined.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        print(f"  finishing failed: {(result.stderr or '')[-400:]}")
    return out.exists()


def _music_path(configured: str | None) -> Path | None:
    if configured:
        candidate = Path(configured)
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        if candidate.exists():
            return candidate
    if SONGS.exists():
        tracks = sorted(SONGS.glob("*.mp3"))
        if tracks:
            return tracks[0]
    return None


def produce(
    topic: str,
    *,
    scenes: int = 6,
    voice: str = DEFAULT_VOICE,
    music: str | None = None,
    out: Path | None = None,
    facts: list[str] | None = None,
    script: dict[str, Any] | None = None,
    progress: bool = True,
) -> dict[str, Any]:
    """Build one animated short and return its metadata.

    Pass ``script`` (the same shape ``write_script`` returns) to skip the model
    entirely when every word and number has to be exact.
    """

    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:48] or "short"
    folder = WORK / f"{slug}-{random.randint(1000, 9999)}"
    folder.mkdir(parents=True, exist_ok=True)

    if script is None:
        script = write_script(topic, scenes, facts)
    script.setdefault("hook", topic[:40])
    script.setdefault("title", topic[:70])
    script.setdefault("hashtags", ["#shorts", "#animation", "#viral"])
    if progress:
        print(f"script: {script['title']} ({len(script['beats'])} beats)")

    look = cartoon.Look.for_topic(abs(hash(script.get("character", topic))) % 97)
    art_mode = "ai-illustration" if artgen.available() else "local-cartoon"
    clips: list[Path] = []
    narration_files: list[Path] = []
    timeline: list[tuple[float, float, str]] = []
    cursor = 0.0

    for index, beat in enumerate(script["beats"], start=1):
        narration = beat["narration"]
        audio = folder / f"beat{index}.mp3"
        if not narrate(narration, voice, audio):
            raise AnimateError("text-to-speech failed (Edge TTS unreachable or blocked)")
        duration = max(_ffprobe_duration(audio) + 0.35, 2.4)
        clip = folder / f"beat{index}.mp4"
        if progress:
            print(f"  beat {index}: {duration:.1f}s  [{beat['emotion']}] {beat['keyword']}")
        prompt = f"{beat['keyword']}. {narration}"
        character = str(script.get("character", "")).strip()
        if character:
            prompt += f" Character: {character}."
        art = folder / f"beat{index}.png"
        rendered = False
        if artgen.available() and artgen.illustrate(prompt, art):
            rendered = cartoon.render_art_beat(
                image=art,
                look=look,
                keyword=beat["keyword"],
                duration=duration,
                out=clip,
                seed=index * 7,
            )
        else:
            art_mode = "local-cartoon"
        if not rendered:
            rendered = cartoon.render_beat(
                look=look,
                keyword=beat["keyword"],
                emotion=beat["emotion"],
                audio=audio,
                duration=duration,
                out=clip,
                seed=index * 13,
            )
        if not rendered:
            raise AnimateError(f"rendering beat {index} failed")
        clips.append(clip)
        narration_files.append(audio)
        timeline.append((cursor, cursor + duration, narration))
        cursor += duration

    joined = folder / "visual.mp4"
    if not concat(clips, joined, folder):
        raise AnimateError("concatenating the beats failed")

    # Pad each beat's audio to its picture length so narration stays in sync.
    listing = folder / "audio.txt"
    parts: list[Path] = []
    for audio, (start, end, _text) in zip(narration_files, timeline):
        target = max(end - start, 0.5)
        fixed = folder / f"aligned-{audio.stem}.m4a"
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(audio),
             "-af", f"apad=pad_dur={target:.2f},atrim=0:{target:.2f}",
             "-c:a", "aac", "-b:a", "160k", str(fixed)],
            capture_output=True,
        )
        parts.append(fixed)
    listing.write_text(
        "".join(f"file '{part.resolve().as_posix()}'\n" for part in parts), encoding="utf-8"
    )
    padded = folder / "narration.m4a"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-c", "copy", str(padded)],
        capture_output=True,
    )

    ass = folder / "captions.ass"
    build_ass(script, timeline, ass)
    destination = out or (ROOT / "storage" / "shorts" / f"animate-{folder.name}.mp4")
    destination.parent.mkdir(parents=True, exist_ok=True)
    music_file = _music_path(music)
    if not finish(joined, padded, music_file, ass, destination):
        raise AnimateError("final render failed")

    return {
        "topic": topic,
        "title": script["title"],
        "hook": script["hook"],
        "file": str(destination),
        "duration": round(_ffprobe_duration(destination), 2),
        "beats": len(timeline),
        "art": art_mode,
        "music": str(music_file) if music_file else None,
        "hashtags": script["hashtags"],
        "script": script["beats"],
        "work_dir": str(folder),
    }
