"""Optional AI illustration for the animate path (Hugging Face Inference).

The local cartoon renderer in :mod:`studio.cartoon` always works, but it is vector
art. When a free Hugging Face token is present (``HF_TOKEN``), beats are instead
illustrated by a text-to-image model and animated with a slow camera move - the
look of the reference shorts the channel wants.

Nothing here is required: without a token, or if the API refuses, ``animate``
falls back to the drawn cartoon automatically.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

# Tried in order; the first one that answers with real image bytes wins.
MODELS = (
    "black-forest-labs/FLUX.1-schnell",
    "stabilityai/stable-diffusion-xl-base-1.0",
)
ENDPOINT = "https://router.huggingface.co/hf-inference/models/{model}"

STYLE = (
    "cinematic digital illustration, anime-influenced, soft rim light, "
    "detailed painterly background, rich colour grading, 9:16 vertical composition, "
    "no text, no watermark"
)


def available() -> bool:
    return bool(os.getenv("HF_TOKEN", "").strip())


def _post(model: str, prompt: str, token: str, timeout: float = 120.0) -> bytes | None:
    body = {
        "inputs": f"{prompt}. {STYLE}",
        "parameters": {"width": 768, "height": 1344, "num_inference_steps": 4},
    }
    request = urllib.request.Request(
        ENDPOINT.format(model=model),
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "image/png",
            "User-Agent": "studio-animate/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as handle:
            blob = handle.read()
            ctype = handle.headers.get("content-type", "")
        if ctype.startswith("image/") and len(blob) > 20_000:
            return blob
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        # A cold model answers 503 with an estimated wait; one retry is enough.
        if exc.code == 503:
            time.sleep(6)
            return _post(model, prompt, token, timeout)
        print(f"  art: {model} -> HTTP {exc.code}: {detail}")
    except Exception as exc:  # noqa: BLE001 - offline, DNS, timeout
        print(f"  art: {model} -> {type(exc).__name__}: {exc}")
    return None


def illustrate(prompt: str, path: Path) -> bool:
    """Generate one illustration. False means "use the local cartoon instead"."""

    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        return False
    for model in MODELS:
        blob = _post(model, prompt, token)
        if blob:
            path.write_bytes(blob)
            return True
    return False
