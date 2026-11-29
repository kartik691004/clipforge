"""A small local cartoon renderer: one character, animated, no network or key.

Why hand-drawn instead of an image model: every free text-to-image endpoint put
its quota behind payment (Pollinations answered 402, Gemini image answered 429),
and a Short that silently ships grey placeholders is worse than one that always
looks the same. So the character is drawn with Pillow and animated per frame:

    * idle bob, blink and gaze drift so the frame is never static
    * the mouth follows the narration's own loudness envelope (rough lip-sync)
    * eyebrows and props change per beat, so beats read as different emotions

Frames are piped straight into FFmpeg, which scales the 720x1280 canvas up to
1080x1920 - drawing flat cartoon shapes at the smaller size is ~2x faster and
visually identical after scaling.
"""

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CANVAS_W, CANVAS_H = 720, 1280
FPS = 30
ROOT = Path(__file__).resolve().parent.parent
FONT_CANDIDATES = [
    ROOT / "resource" / "fonts" / "BeVietnamPro-Bold.ttf",
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("C:/Windows/Fonts/Arial.ttf"),
]


@dataclass(frozen=True)
class Look:
    """One visual identity; kept stable across every beat of a short."""

    bg_top: tuple[int, int, int]
    bg_bottom: tuple[int, int, int]
    accent: tuple[int, int, int]
    skin: tuple[int, int, int]
    hair: tuple[int, int, int]
    shirt: tuple[int, int, int]

    @classmethod
    def for_topic(cls, seed: int) -> "Look":
        palettes = [
            ((18, 14, 46), (86, 33, 120), (255, 214, 64), (255, 219, 186), (40, 30, 34), (66, 133, 244)),
            ((8, 30, 46), (12, 92, 110), (255, 138, 76), (247, 206, 172), (28, 24, 28), (0, 190, 190)),
            ((44, 12, 28), (120, 20, 56), (120, 240, 160), (255, 224, 196), (46, 26, 20), (255, 196, 60)),
            ((14, 34, 22), (36, 104, 60), (255, 236, 120), (238, 198, 170), (24, 20, 18), (236, 96, 96)),
        ]
        top, bottom, accent, skin, hair, shirt = palettes[seed % len(palettes)]
        return cls(top, bottom, accent, skin, hair, shirt)


# emotion -> (left brow lift, right brow lift, eye scale, brow tilt)
EMOTIONS = {
    "shocked": (34, 34, 1.3, 0),
    "happy": (16, 16, 1.06, 4),
    "thinking": (6, 22, 1.0, 10),
    "sad": (0, 0, 0.94, -8),
    "smug": (22, 2, 0.92, 12),
}


def _font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if candidate.exists():
            try:
                return ImageFont.truetype(str(candidate), size)
            except OSError:
                continue
    return ImageFont.load_default()


def _outlined(draw: ImageDraw.ImageDraw, xy, text, font, fill, outline=(12, 12, 16), width=6):
    x, y = xy
    for dx in (-width, 0, width):
        for dy in (-width, 0, width):
            if dx or dy:
                draw.text((x + dx, y + dy), text, font=font, fill=outline)
    draw.text((x, y), text, font=font, fill=fill)


def background(look: Look, seed: int) -> Image.Image:
    """Gradient, glow, light rays, vignette and grain: the cinematic base layer.

    Drawn once per beat and reused for every frame, so the extra detail costs
    nothing at 30 fps.
    """

    image = Image.new("RGB", (CANVAS_W, CANVAS_H), look.bg_top)
    draw = ImageDraw.Draw(image)
    for y in range(CANVAS_H):
        ratio = y / CANVAS_H
        draw.line(
            [(0, y), (CANVAS_W, y)],
            fill=tuple(int(a + (b - a) * ratio) for a, b in zip(look.bg_top, look.bg_bottom)),
        )

    # Light rays falling from the top corner, like the reference shorts.
    rays = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    ray_draw = ImageDraw.Draw(rays)
    origin = ((seed * 61) % CANVAS_W, -140)
    for index in range(7):
        spread = 90 + index * 46
        ray_draw.polygon(
            [origin, (origin[0] - spread - 40, CANVAS_H), (origin[0] - spread + 90, CANVAS_H)],
            fill=(255, 255, 255, 16 + (index % 3) * 6),
        )
    image = Image.alpha_composite(image.convert("RGBA"), rays.filter(ImageFilter.GaussianBlur(26)))

    # Soft coloured blobs for depth behind the character.
    blobs = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    splash = ImageDraw.Draw(blobs)
    for index in range(6):
        cx = (seed * 97 + index * 211) % CANVAS_W
        cy = (seed * 53 + index * 307) % CANVAS_H
        radius = 120 + (index % 3) * 70
        colour = look.accent if index % 2 else (255, 255, 255)
        splash.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=(*colour, 30))
    image = Image.alpha_composite(image, blobs.filter(ImageFilter.GaussianBlur(60)))

    # Vignette: darkens corners so the mascot reads as lit.
    vignette = Image.new("L", (CANVAS_W, CANVAS_H), 0)
    v_draw = ImageDraw.Draw(vignette)
    v_draw.ellipse(
        [-CANVAS_W * 0.25, -CANVAS_H * 0.1, CANVAS_W * 1.25, CANVAS_H * 1.1], fill=255
    )
    vignette = vignette.filter(ImageFilter.GaussianBlur(120))
    dark = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 120))
    image = Image.composite(image, Image.alpha_composite(image, dark), vignette)

    # Fine grain, the cheapest trick that stops flat art looking like clip art.
    import numpy as np

    pixels = np.asarray(image.convert("RGB")).astype(np.int16)
    noise = np.random.default_rng(seed).normal(0, 5.5, (CANVAS_H, CANVAS_W, 1))
    pixels = np.clip(pixels + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(pixels, "RGB")


def _mouth(draw: ImageDraw.ImageDraw, emotion: str, cx: int, mouth_top: int, open_amount: float) -> None:
    """Mouth shape per emotion, opening with the voice."""

    dark = (92, 24, 38, 255)
    tongue = (226, 92, 116, 255)
    lip = 13
    if emotion in ("shocked", "happy"):
        width = 82 if emotion == "shocked" else 70
        height = int((open_amount * 96) + (58 if emotion == "shocked" else 16))
        height = max(height, 24)
        draw.ellipse([cx - width, mouth_top, cx + width, mouth_top + height], fill=dark)
        if height > 34:
            draw.ellipse(
                [cx - width + 18, mouth_top + height - 34, cx + width - 18, mouth_top + height + 4],
                fill=tongue,
            )
        if emotion == "happy" and height > 40:
            draw.rectangle([cx - width + 8, mouth_top + 2, cx + width - 8, mouth_top + 16], fill=(255, 255, 255, 255))
    elif emotion == "sad":
        draw.arc([cx - 78, mouth_top - 6, cx + 78, mouth_top + 74], start=200, end=340, fill=dark, width=lip)
    elif emotion == "thinking":
        width = 46
        draw.ellipse([cx - width, mouth_top + 10, cx + width, mouth_top + 30 + int(open_amount * 20)], fill=dark)
    else:  # smug: a lopsided smirk
        draw.arc([cx - 74, mouth_top - 18, cx + 60, mouth_top + 54], start=10, end=150, fill=dark, width=lip)
        draw.ellipse([cx + 40, mouth_top + 8, cx + 62, mouth_top + 26], fill=dark)


def _draw_character(
    look: Look, emotion: str, mouth_open: float, blink: float, bob: float, gaze: float
) -> Image.Image:
    """The mascot on a full-canvas tile, so it can be pasted at the frame origin."""

    tile = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)
    brow_l, brow_r, eye_scale, tilt = EMOTIONS.get(emotion, EMOTIONS["happy"])
    cx, cy = CANVAS_W // 2, 430 + int(bob)
    head_r = 190

    # Ground shadow, so the mascot reads as standing in the scene.
    draw.ellipse([cx - 210, cy + 520, cx + 210, cy + 590], fill=(0, 0, 0, 70))

    def shade(colour: tuple[int, int, int], factor: float) -> tuple[int, int, int, int]:
        return (
            max(0, min(255, int(colour[0] * factor))),
            max(0, min(255, int(colour[1] * factor))),
            max(0, min(255, int(colour[2] * factor))),
            255,
        )

    def cel(base: tuple[int, int, int], box: list[int], radius: int) -> None:
        """Flat fill plus a shadow band and a highlight band (cel shading)."""

        draw.rounded_rectangle(box, radius=radius, fill=(*base, 255))
        shadow = [box[0], box[1] + int((box[3] - box[1]) * 0.62), box[2], box[3]]
        draw.rounded_rectangle(shadow, radius=radius, fill=shade(base, 0.88))
        highlight = [box[0] + 12, box[1] + 10, box[2] - 12, box[1] + int((box[3] - box[1]) * 0.26)]
        draw.rounded_rectangle(highlight, radius=max(radius - 10, 4), fill=shade(base, 1.08))

    # Torso, neck and arms (arms overlap the torso so nothing looks detached).
    cel(look.shirt, [cx - 185, cy + 175, cx + 185, cy + 560], 95)
    wave = math.sin(bob / 18) * 26
    for side in (-1, 1):
        lift = 0 if side > 0 else -wave
        draw.rounded_rectangle(
            [cx + side * 218 - 34, cy + 205 + lift, cx + side * 218 + 34, cy + 450 + lift],
            radius=34,
            fill=(*look.skin, 255),
        )
        draw.ellipse(
            [cx + side * 218 - 42, cy + 412 + lift, cx + side * 218 + 42, cy + 496 + lift],
            fill=(*look.skin, 255),
        )
    cel(look.skin, [cx - 72, cy + 120, cx + 72, cy + 220], 30)

    # Head with cel shading: base, shadow crescent, rim light.
    draw.ellipse([cx - head_r, cy - head_r, cx + head_r, cy + head_r], fill=(*look.skin, 255))
    draw.arc(
        [cx - head_r + 10, cy - head_r + 14, cx + head_r - 10, cy + head_r - 10],
        start=192, end=236, fill=shade(look.skin, 1.12), width=8,
    )
    draw.pieslice(
        [cx - head_r - 8, cy - head_r - 26, cx + head_r + 8, cy + 52],
        start=178, end=362, fill=(*look.hair, 255),
    )
    draw.arc(
        [cx - head_r + 14, cy - head_r - 14, cx + head_r - 14, cy + 40],
        start=205, end=300, fill=shade(look.hair, 2.2), width=5,
    )
    for side in (-1, 1):
        draw.ellipse(
            [cx + side * head_r - 30, cy - 26, cx + side * head_r + 30, cy + 58],
            fill=(*look.skin, 255),
        )

    # Eyes
    eye_y = cy - 34
    eye_dx = 72
    eye_w, eye_h = int(38 * eye_scale), int(46 * eye_scale * max(0.1, 1 - blink))
    for side in (-1, 1):
        ex = cx + side * eye_dx
        draw.ellipse([ex - eye_w, eye_y - eye_h, ex + eye_w, eye_y + eye_h], fill=(255, 255, 255, 255))
        if eye_h > 14:
            pupil_x = ex + gaze * 10
            draw.ellipse([pupil_x - 14, eye_y - 14, pupil_x + 14, eye_y + 14], fill=(26, 26, 32, 255))
            draw.ellipse([pupil_x - 5, eye_y - 9, pupil_x + 1, eye_y - 3], fill=(255, 255, 255, 255))
        # Brows, lifted and tilted per emotion
        lift = brow_l if side < 0 else brow_r
        by = eye_y - 70 - lift
        brow = Image.new("RGBA", (90, 26), (0, 0, 0, 0))
        ImageDraw.Draw(brow).rounded_rectangle([0, 0, 90, 22], radius=11, fill=(*look.hair, 255))
        brow = brow.rotate(side * tilt, resample=Image.BICUBIC, expand=True)
        tile.alpha_composite(brow, (ex - brow.width // 2, by - brow.height // 2))

    # Nose
    draw.ellipse([cx - 12, cy + 16, cx + 12, cy + 50], fill=(214, 162, 132, 255))

    _mouth(draw, emotion, cx, cy + 84, mouth_open)

    # Emotion flourishes
    if emotion == "shocked":
        for side in (-1, 1):
            sx = cx + side * (head_r + 34)
            draw.ellipse([sx - 15, cy - 120, sx + 15, cy - 78], fill=(150, 220, 255, 255))
    if emotion == "happy":
        for dx, dy, size in ((-head_r - 30, -140, 14), (head_r + 24, -170, 10), (head_r + 40, -90, 8)):
            x, y = cx + dx, cy + dy
            draw.polygon([(x, y - size), (x + size, y), (x, y + size), (x - size, y)], fill=(*look.accent, 255))
    return tile


def _keyword_overlay(text: str, accent: tuple[int, int, int]) -> Image.Image:
    """Big top keyword, so a muted viewer still gets the beat's point."""

    overlay = Image.new("RGBA", (CANVAS_W, 300), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _font(58)
    words = text.upper().split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > 16 and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    lines = lines[:2]
    y = 96 - len(lines) * 32
    for line in lines:
        width = draw.textlength(line, font=font)
        _outlined(draw, ((CANVAS_W - width) / 2, y), line, font, accent, width=5)
        y += 70
    return overlay


def envelope(audio: Path, duration: float) -> list[float]:
    """Per-frame loudness of the narration, 0..1, for the mouth."""

    frames = max(int(duration * FPS), 1)
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "8000",
         "-f", "s16le", "-"],
        capture_output=True,
    )
    raw = result.stdout
    if not raw:
        return [0.35] * frames
    import numpy as np

    samples = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    per_frame = max(len(samples) // frames, 1)
    out: list[float] = []
    for index in range(frames):
        window = samples[index * per_frame : (index + 1) * per_frame]
        rms = float(np.sqrt((window ** 2).mean())) if window.size else 0.0
        out.append(min(1.0, rms * 6.5))
    return out


def _cover(image: Image.Image) -> Image.Image:
    """Fill the canvas with the image, cropping the overflow evenly."""

    scale = max(CANVAS_W / image.width, CANVAS_H / image.height)
    resized = image.resize((int(image.width * scale) + 1, int(image.height * scale) + 1), Image.LANCZOS)
    left = (resized.width - CANVAS_W) // 2
    top = (resized.height - CANVAS_H) // 2
    return resized.crop((left, top, left + CANVAS_W, top + CANVAS_H))


def _grade(image: Image.Image, seed: int) -> Image.Image:
    """Vignette plus grain, so generated art matches the drawn look."""

    import numpy as np

    vignette = Image.new("L", (CANVAS_W, CANVAS_H), 0)
    ImageDraw.Draw(vignette).ellipse(
        [-CANVAS_W * 0.2, -CANVAS_H * 0.08, CANVAS_W * 1.2, CANVAS_H * 1.08], fill=255
    )
    vignette = vignette.filter(ImageFilter.GaussianBlur(110))
    dark = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 110))
    rgba = image.convert("RGBA")
    graded = Image.composite(rgba, Image.alpha_composite(rgba, dark), vignette)
    pixels = np.asarray(graded.convert("RGB")).astype(np.int16)
    noise = np.random.default_rng(seed).normal(0, 4.5, (CANVAS_H, CANVAS_W, 1))
    return Image.fromarray(np.clip(pixels + noise, 0, 255).astype(np.uint8), "RGB")


def render_art_beat(
    *,
    image: Path,
    look: Look,
    keyword: str,
    duration: float,
    out: Path,
    seed: int = 0,
) -> bool:
    """Animate a generated illustration: slow push-in, grade, keyword chip."""

    base = _grade(_cover(Image.open(image).convert("RGB")), seed)
    overlay = _keyword_overlay(keyword, look.accent)
    frames = max(int(duration * FPS), 2)
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{CANVAS_W}x{CANVAS_H}", "-r", str(FPS),
        "-i", "-",
        "-vf", f"scale=1080:1920:flags=lanczos,fps={FPS}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        str(out),
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE)
    assert process.stdin is not None
    try:
        for index in range(frames):
            progress = index / max(frames - 1, 1)
            zoom = 1.02 + 0.09 * progress
            crop_w = int(CANVAS_W / zoom)
            crop_h = int(CANVAS_H / zoom)
            left = (CANVAS_W - crop_w) // 2 + int(math.sin(progress * 3.1) * 10)
            top = (CANVAS_H - crop_h) // 2
            frame = base.crop((left, top, left + crop_w, top + crop_h)).resize(
                (CANVAS_W, CANVAS_H), Image.BICUBIC
            )
            frame.paste(overlay, (0, 0), overlay)
            process.stdin.write(frame.tobytes())
    finally:
        process.stdin.close()
        process.wait()
    return out.exists() and out.stat().st_size > 10_000


def render_beat(
    *,
    look: Look,
    keyword: str,
    emotion: str,
    audio: Path,
    duration: float,
    out: Path,
    seed: int,
) -> bool:
    """Draw one beat frame by frame and encode it with FFmpeg."""

    base = background(look, seed)
    overlay = _keyword_overlay(keyword, look.accent)
    mouth = envelope(audio, duration)
    frames = max(int(duration * FPS), 2)

    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{CANVAS_W}x{CANVAS_H}", "-r", str(FPS),
        "-i", "-",
        "-vf", f"scale=1080:1920:flags=lanczos,fps={FPS}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        str(out),
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE)
    assert process.stdin is not None
    try:
        for index in range(frames):
            phase = index / FPS
            bob = math.sin(phase * 2.4) * 10
            blink = 1.0 if (index % (FPS * 3) in (0, 1, 2)) else 0.0
            gaze = math.sin(phase * 0.9) * 0.8
            openness = mouth[min(index, len(mouth) - 1)]
            frame = base.copy()
            character = _draw_character(look, emotion, openness, blink, bob, gaze)
            frame.paste(character, (0, 0), character)
            frame.paste(overlay, (0, 0), overlay)

            # Slow camera push-in with a little lateral drift: the reference
            # shorts never hold a perfectly still frame.
            progress = index / max(frames - 1, 1)
            zoom = 1.0 + 0.07 * progress
            crop_w = int(CANVAS_W / zoom)
            crop_h = int(CANVAS_H / zoom)
            left = (CANVAS_W - crop_w) // 2 + int(math.sin(phase * 0.7) * 8)
            top = (CANVAS_H - crop_h) // 2
            frame = frame.crop((left, top, left + crop_w, top + crop_h)).resize(
                (CANVAS_W, CANVAS_H), Image.BICUBIC
            )
            process.stdin.write(frame.tobytes())
    finally:
        process.stdin.close()
        process.wait()
    return out.exists() and out.stat().st_size > 10_000
