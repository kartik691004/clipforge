"""Reaction split-screen Shorts: facecam on top, gameplay below, captions on the seam.

This is the layout the GTA/streamer Shorts that go viral use, and it is a new
production path only: it renders a picture from two existing videos and hands back
a file the publisher and the Instagram queue already accept. ``clip``,
``generate`` and ``animate`` are untouched.

Layout (1080x1920):

    +---------------------------+
    |  facecam, cropped to fill |  0    .. 960
    +---------------------------+  <- captions straddle this line
    |  gameplay, cropped to fill|  960  .. 1920
    +---------------------------+

Captions are 1-3 word chunks in a heavy face, outlined, alternating white and
yellow, pinned to the seam, with a small pop-in scale. A watermark sits in the
top-left corner and an optional game badge (``GTA 6``) sits at the bottom, which
is what makes a clip read as a series rather than a reupload.

Both panes can come from the same file: pass ``face`` for a proper reaction
recording, or leave it out and give ``face_crop`` to pull the streamer's
picture-in-picture box out of the gameplay video and blow it up.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

WIDTH, HEIGHT = 1080, 1920
PANE = HEIGHT // 2  # 960: half the frame per source, no letterboxing anywhere
FPS = 30
HOOK_Y = 160  # top of the face pane: clear of the mouth, like the reference title card
WM_Y = 60  # top-left corner: the seam band belongs to the captions
DEVANAGARI = re.compile(r"[\u0900-\u097F]")
TAGS = re.compile(r"\{[^}]*\}")


class ReactionError(RuntimeError):
    """The split-screen short could not be built."""


# --------------------------------------------------------------------- helpers


def parse_box(text: str | None) -> tuple[int, int, int, int] | None:
    """``X:Y:W:H`` in source pixels -> even ints ffmpeg's crop filter accepts."""

    if not text:
        return None
    parts = re.split(r"[:x, ]+", text.strip())
    if len(parts) != 4 or not all(part.lstrip("-").isdigit() for part in parts):
        raise ReactionError(f"crop box must be X:Y:W:H in pixels, got {text!r}")
    x, y, w, h = (int(part) for part in parts)
    if w <= 1 or h <= 1:
        raise ReactionError(f"crop box is too small: {text!r}")
    return (x - x % 2, y - y % 2, w - w % 2, h - h % 2)


def _duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        return float((result.stdout or "0").strip().splitlines()[0])
    except (IndexError, ValueError):
        return 0.0


def _has_audio(path: Path) -> bool:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index",
         "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return bool((result.stdout or "").strip())


# -------------------------------------------------------------------- captions


def _stamp(seconds: float) -> str:
    hours, rem = divmod(max(seconds, 0.0), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{int(hours)}:{int(minutes):02d}:{secs:05.2f}"


def parse_cues(path: Path) -> list[tuple[float, float, str]]:
    """Read an .ass or .srt file into (start, end, text) cues."""

    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    cues: list[tuple[float, float, str]] = []

    def clock(value: str) -> float:
        value = value.strip().replace(",", ".")
        bits = value.split(":")
        try:
            numbers = [float(bit) for bit in bits]
        except ValueError:
            return 0.0
        total = 0.0
        for number in numbers:
            total = total * 60 + number
        return total

    if "[Events]" in raw:
        for line in raw.splitlines():
            if not line.startswith("Dialogue:"):
                continue
            fields = line[len("Dialogue:"):].split(",", 9)
            if len(fields) < 10:
                continue
            if fields[3].strip().lower() == "hook":
                # A title card from the source render, not spoken words. Keeping it
                # would burn it into the seam on top of the first real caption.
                continue
            text = TAGS.sub("", fields[9]).replace("\\N", " ").strip()
            if text:
                cues.append((clock(fields[1]), clock(fields[2]), text))
    else:
        blocks = re.split(r"\n\s*\n", raw.replace("\r\n", "\n"))
        for block in blocks:
            lines = [line.strip() for line in block.splitlines() if line.strip()]
            if not lines or "-->" not in " ".join(lines[:2]):
                continue
            index = next(i for i, line in enumerate(lines) if "-->" in line)
            start, _, end = lines[index].partition("-->")
            text = " ".join(lines[index + 1:]).strip()
            if text:
                cues.append((clock(start), clock(end.split()[0]), text))
    if not cues:
        raise ReactionError(f"no captions found in {path}")
    return sorted(cues)


def pop_cues(
    cues: list[tuple[float, float, str]], *, max_words: int = 3, max_chars: int = 16
) -> list[tuple[float, float, str]]:
    """Cut each cue into 1-3 word chunks, timed by their share of the text.

    Short bursts are what the format needs: a whole sentence on screen for four
    seconds reads as a subtitle, three words flashing as they are shouted reads
    as a reaction.
    """

    out: list[tuple[float, float, str]] = []
    for start, end, text in cues:
        words = text.split()
        if not words:
            continue
        chunks: list[list[str]] = []
        current: list[str] = []
        for word in words:
            candidate = current + [word]
            if current and (len(candidate) > max_words or len(" ".join(candidate)) > max_chars):
                chunks.append(current)
                current = [word]
            else:
                current = candidate
        if current:
            chunks.append(current)
        if not chunks:
            continue
        span = max(end - start, 0.4)
        weights = [len(" ".join(chunk)) or 1 for chunk in chunks]
        total = sum(weights) or 1
        cursor = start
        for chunk, weight in zip(chunks, weights):
            chunk_span = max(span * weight / total, 0.32)
            chunk_end = min(end, cursor + chunk_span)
            if chunk_end - cursor >= 0.28:
                out.append((cursor, chunk_end, " ".join(chunk).upper()))
            cursor = chunk_end
    return out


def build_ass(
    cues: list[tuple[float, float, str]],
    path: Path,
    *,
    length: float,
    hook: str | None = None,
    watermark: str | None = None,
    badge: str | None = None,
    latin_font: str = "Arial Black",
    hindi_font: str = "Nirmala UI",
) -> None:
    """Write captions pinned to the seam, plus the watermark and series badge."""

    yellow = "&H0000D7FF"  # ASS colours are &HBBGGRR
    pink = "&H00AE3DFF"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Pop,{latin_font},96,&H00FFFFFF,&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,8,4,5,40,40,0,1
Style: PopHi,{latin_font},96,{yellow},&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,8,4,5,40,40,0,1
Style: Hook,{latin_font},64,{yellow},&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,7,3,5,40,40,0,1
Style: Wm,{latin_font},44,&H00FFFFFF,&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,2,0,1,4,2,7,0,0,0,1
Style: Badge,{latin_font},104,{pink},&H000000FF,&H00F0E6FF,&H00401018,-1,0,0,0,100,100,1,0,1,5,3,2,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    seam = PANE + 26  # text centre a hair below the join, like the reference
    events: list[str] = []
    if hook:
        # Kept at the top of the face pane: the caption chunks already own the seam
        # line, and a title card across the mouth makes the reaction unreadable.
        events.append(
            f"Dialogue: 1,{_stamp(0.05)},{_stamp(min(2.8, length))},Hook,,0,0,0,,"
            f"{{\\pos(540,{HOOK_Y})}}{_escape(hook)}"
        )
    for index, (start, end, text) in enumerate(cues):
        style = "PopHi" if index % 3 == 1 else "Pop"
        font = f"\\fn{hindi_font}" if DEVANAGARI.search(text) else ""
        events.append(
            f"Dialogue: 0,{_stamp(start)},{_stamp(end)},{style},,0,0,0,,"
            f"{{{font}\\pos(540,{seam})\\fscx108\\fscy108\\t(0,110,\\fscx100\\fscy100)}}{_escape(text)}"
        )
    if watermark:
        events.append(
            f"Dialogue: 2,{_stamp(0)},{_stamp(length)},Wm,,0,0,0,,"
            f"{{\\pos(56,{WM_Y})\\alpha&H46&}}{_escape(watermark)}"
        )
    if badge:
        events.append(
            f"Dialogue: 2,{_stamp(0)},{_stamp(length)},Badge,,0,0,0,,"
            f"{{\\pos(540,1832)}}{_escape(badge)}"
        )
    path.write_text(head + "\n".join(events) + "\n", encoding="utf-8")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


# ---------------------------------------------------------------------- render


def _pane(index: int, box: tuple[int, int, int, int] | None, grade: str) -> str:
    crop = f"crop={box[2]}:{box[3]}:{box[0]}:{box[1]}," if box else ""
    return (
        f"[{index}:v]{crop}"
        f"scale={WIDTH}:{PANE}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={WIDTH}:{PANE},{grade},setsar=1"
    )


def render(
    face: Path,
    game: Path,
    out: Path,
    *,
    ass: Path,
    start: float = 0.0,
    face_start: float | None = None,
    game_start: float | None = None,
    duration: float | None = None,
    face_crop: tuple[int, int, int, int] | None = None,
    game_crop: tuple[int, int, int, int] | None = None,
    audio: str = "mix",
    game_volume: float = 0.55,
    fps: int = FPS,
) -> dict[str, Any]:
    """Composite the two panes, burn the captions, normalise the mix."""

    face_start = start if face_start is None else face_start
    game_start = start if game_start is None else game_start
    if duration is None:
        duration = min(
            _duration(face) - face_start,
            _duration(game) - game_start,
        )
    if duration <= 0.5:
        raise ReactionError("nothing to render: the window is shorter than half a second")

    top = _pane(
        0,
        face_crop,
        "unsharp=5:5:0.7:5:5:0,eq=brightness=0.015:contrast=1.05:saturation=1.06",
    )
    bottom = _pane(1, game_crop, "eq=contrast=1.05:saturation=1.14")
    graph = f"{top}[top];{bottom}[bot];[top][bot]vstack=inputs=2[base];[base]ass={ass.name}[v]"

    mix = audio
    if mix == "mix" and not (_has_audio(face) and _has_audio(game)):
        mix = "face" if _has_audio(face) else "game"
    if mix == "mix":
        graph += (
            f";[0:a]aresample=48000,volume=1.0[fa];"
            f"[1:a]aresample=48000,volume={game_volume:.2f}[ga];"
            "[fa][ga]amix=inputs=2:duration=shortest:dropout_transition=0,"
            "loudnorm=I=-14:TP=-1.5:LRA=11[a]"
        )
    elif mix == "face":
        graph += ";[0:a]aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11[a]"
    else:
        graph += ";[1:a]aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11[a]"

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning",
        "-ss", f"{face_start:.3f}", "-t", f"{duration:.3f}", "-i", str(face.resolve()),
        "-ss", f"{game_start:.3f}", "-t", f"{duration:.3f}", "-i", str(game.resolve()),
        "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
        "-r", str(fps), "-c:a", "aac", "-b:a", "160k", "-ac", "2",
        "-movflags", "+faststart", "-shortest", str(out.resolve()),
    ]
    result = subprocess.run(
        cmd,
        cwd=str(ass.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 or not out.exists():
        raise ReactionError(f"render failed: {(result.stderr or '')[-600:]}")
    return {"duration": round(duration, 2), "audio": mix}


def build(
    *,
    game: Path,
    out: Path,
    face: Path | None = None,
    start: float = 0.0,
    duration: float | None = None,
    face_start: float | None = None,
    game_start: float | None = None,
    pip: tuple[int, int, int, int] | None = None,
    face_crop: tuple[int, int, int, int] | None = None,
    game_crop: tuple[int, int, int, int] | None = None,
    cues: list[tuple[float, float, str]] | None = None,
    hook: str | None = None,
    watermark: str | None = None,
    badge: str | None = None,
    audio: str = "mix",
    game_volume: float = 0.55,
    fps: int = FPS,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """One call: pick the face source, write the captions, render the file."""

    if not game.exists():
        raise ReactionError(f"no such file: {game}")
    if face is not None and not face.exists():
        raise ReactionError(f"no such file: {face}")

    if face is None:
        if pip is None:
            raise ReactionError(
                "pass --face (a reaction recording) or --pip X:Y:W:H to cut the "
                "streamer's picture-in-picture box out of the gameplay video"
            )
        face = game
        face_crop = pip
        # Same file on both panes: mixing it with itself would just double the
        # source audio, so the gameplay track stays the single bed.
        if audio == "mix":
            audio = "game"

    pop = pop_cues(cues or [])
    if not pop:
        raise ReactionError("no usable caption cues")
    length = duration or max(end for _start, end, _text in pop) + 0.4

    folder = work_dir or out.parent
    folder.mkdir(parents=True, exist_ok=True)
    ass = folder / f"{out.stem}.ass"
    build_ass(
        pop,
        ass,
        length=length,
        hook=hook,
        watermark=watermark,
        badge=badge,
    )
    info = render(
        face,
        game,
        out,
        ass=ass,
        start=start,
        face_start=face_start,
        game_start=game_start,
        duration=duration,
        face_crop=face_crop,
        game_crop=game_crop,
        audio=audio,
        game_volume=game_volume,
        fps=fps,
    )
    return {
        "file": str(out),
        "bytes": out.stat().st_size if out.exists() else 0,
        "duration": round(_duration(out), 2),
        "cues": len(pop),
        "face": str(face),
        "game": str(game),
        "captions": str(ass),
        "audio": info["audio"],
        "layout": f"{WIDTH}x{PANE} face / {WIDTH}x{PANE} game",
    }
