"""Configuration for the studio layer.

The studio does not own any video-processing code. It reads one TOML file that
says which project plays which role, where each one listens, and in what order to
fall back. Everything that must stay secret (API keys, YouTube credentials) is
read from the environment instead, so a config file can be shared and committed.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """The studio configuration is missing or unusable."""


def config_path() -> Path:
    """STUDIO_CONFIG wins, then studio/config.toml, then the committed example."""

    override = os.getenv("STUDIO_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    local = Path(__file__).with_name("config.toml")
    return local if local.exists() else Path(__file__).with_name("config.example.toml")


def load() -> dict[str, Any]:
    path = config_path()
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as exc:
        raise ConfigError(f"studio config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"studio config is not valid TOML ({path}): {exc}") from exc
    data.setdefault("_path", str(path))
    return data


def section(config: dict[str, Any], name: str) -> dict[str, Any]:
    value = config.get(name)
    if not isinstance(value, dict):
        return {}
    return value


def ordered(value: Any) -> list[str]:
    """Normalise a configured fallback list to a list of non-empty strings."""

    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def venv_bin(python_dir: str | Path | None) -> Path | None:
    """Return the Scripts/ or bin/ directory of a configured venv."""

    if not python_dir:
        return None
    base = Path(python_dir)
    if not base.is_absolute():
        base = ROOT / base
    return base / ("Scripts" if sys.platform == "win32" else "bin")


def resolve_command(parts: Any, engine: dict[str, Any]) -> list[str]:
    """Expand {python}, {bin} and {root} in a configured start command."""

    if not isinstance(parts, list) or not parts:
        return []
    bindir = venv_bin(engine.get("python"))
    python = bindir / "python.exe" if bindir and sys.platform == "win32" else None
    if python is None and bindir is not None:
        python = bindir / "python"
    replacements = {
        "{python}": str(python) if python and python.exists() else sys.executable,
        "{bin}": str(bindir) if bindir else "",
        "{root}": str(ROOT),
    }
    expanded: list[str] = []
    for part in parts:
        text = str(part)
        for token, value in replacements.items():
            text = text.replace(token, value)
        expanded.append(text)
    # A console script written as ``{bin}/autoclip`` has no suffix, but Windows
    # only executes the ``.exe`` that pip generated next to it.
    if expanded and sys.platform == "win32":
        executable = Path(expanded[0])
        if not executable.exists() and executable.with_suffix(".exe").exists():
            expanded[0] = str(executable.with_suffix(".exe"))
    return expanded
