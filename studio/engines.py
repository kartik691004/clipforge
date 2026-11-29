"""Adapters for the three projects plus the failover rules that link them.

Roles:
    video  — MoneyPrinterTurbo (repository root) turns a subject into a video.
    clips  — OpenClip and AutoClip re-cut a long video into vertical clips.
             They are interchangeable, so they are tried in a configured order.

The studio never edits or imports those codebases; it talks to their HTTP APIs,
so each project keeps its own dependencies, database and upgrade path.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from studio import config as studio_config

Print = Callable[[str], None]


class EngineError(RuntimeError):
    """An engine answered, but not with a usable result."""


@dataclass
class Probe:
    name: str
    ok: bool
    detail: str


@dataclass
class ClipResult:
    engine: str
    source: str
    job_id: str
    clips: list[dict[str, Any]] = field(default_factory=list)
    attempts: list[str] = field(default_factory=list)


def http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 30.0,
    api_key: str = "",
) -> Any:
    """Call a JSON endpoint and return the decoded body.

    HTTP error bodies are quoted into the exception because every one of these
    projects returns a useful message there and a bare "HTTP 500" tells nobody
    which stage failed.
    """

    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["x-api-key"] = api_key

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise EngineError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise EngineError(f"{method} {url} -> unreachable: {exc.reason}") from exc

    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise EngineError(f"{method} {url} -> not JSON: {body[:200]!r}") from exc


def probe(base_url: str, health_path: str, *, timeout: float = 5.0, api_key: str = "") -> Probe:
    try:
        http_json("GET", base_url.rstrip("/") + health_path, timeout=timeout, api_key=api_key)
    except EngineError as exc:
        return Probe(base_url, False, str(exc))
    return Probe(base_url, True, "healthy")


def _unwrap(payload: Any) -> Any:
    """Unwrap MPT's ``{status, message, data}`` envelope when it is present."""

    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload


def _first(payload: Any, *keys: str) -> Any:
    if isinstance(payload, dict):
        for key in keys:
            if payload.get(key) not in (None, ""):
                return payload[key]
    return None


class ClipEngine:
    """One clip-extraction engine, addressed over HTTP."""

    kind = "clip"

    def __init__(self, name: str, settings: dict[str, Any], defaults: dict[str, Any]):
        self.name = name
        self.settings = settings
        self.defaults = defaults
        self.base_url = str(settings.get("base_url", "")).rstrip("/")
        self.health_path = str(settings.get("health_path", "/"))
        self.autostart = bool(settings.get("autostart", defaults.get("autostart", False)))
        self.poll_seconds = float(settings.get("poll_seconds", defaults.get("poll_seconds", 5)))
        self.timeout_seconds = float(
            settings.get("timeout_seconds", defaults.get("timeout_seconds", 3600))
        )
        self._process: subprocess.Popen[bytes] | None = None

    # -- lifecycle ---------------------------------------------------------
    def url(self, path: str) -> str:
        return self.base_url + path

    def health(self, *, timeout: float = 5.0) -> Probe:
        result = probe(self.base_url, self.health_path, timeout=timeout)
        result.name = self.name
        return result

    def log_path(self) -> Path:
        work_dir = Path(str(self.defaults.get("log_dir", "studio/.runs")))
        if not work_dir.is_absolute():
            work_dir = studio_config.ROOT / work_dir
        work_dir.mkdir(parents=True, exist_ok=True)
        return work_dir / f"{self.name}.log"

    def start(self, *, wait_seconds: float = 90.0, log: Print = print) -> Probe:
        """Launch the engine detached and wait until its health route answers.

        Detached matters: this process may exit while the engine keeps serving
        the next job, exactly as it would if a person had started it.
        """

        command = studio_config.resolve_command(self.settings.get("command"), self.settings)
        if not command:
            return Probe(self.name, self.health(timeout=2).ok, "no start command configured")

        cwd = self.settings.get("cwd")
        cwd_path = studio_config.ROOT / str(cwd) if cwd else studio_config.ROOT
        env = dict(os.environ)
        for key, value in (self.settings.get("env") or {}).items():
            # A relative path in the config is relative to the repository, not to
            # the engine's own working directory.
            text = str(value)
            resolved = Path(text)
            env[str(key)] = text if resolved.is_absolute() else str(studio_config.ROOT / resolved)
        if self.settings.get("python"):
            bindir = studio_config.venv_bin(self.settings.get("python"))
            if bindir:
                env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")

        log(f"[{self.name}] starting: {' '.join(command)}")
        handle = self.log_path().open("ab")
        creation = {}
        if sys.platform == "win32":
            creation["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            )
        else:
            creation["start_new_session"] = True
        self._process = subprocess.Popen(  # noqa: S603 - command comes from our config
            command,
            cwd=str(cwd_path),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            **creation,
        )

        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            time.sleep(1.5)
            state = self.health(timeout=3)
            if state.ok:
                log(f"[{self.name}] up at {self.base_url} (log: {self.log_path()})")
                return state
            if self._process.poll() is not None:
                tail = self._log_tail()
                return Probe(
                    self.name,
                    False,
                    f"exited with code {self._process.returncode}: {tail}",
                )
        return Probe(self.name, False, f"did not answer within {wait_seconds:.0f}s")

    def _log_tail(self, lines: int = 6) -> str:
        path = self.log_path()
        if not path.exists():
            return "no log written"
        with path.open("rb") as handle:
            content = handle.read()[-2000:].decode("utf-8", "replace").strip().splitlines()
        return " | ".join(content[-lines:]) if content else "empty log"

    # -- work --------------------------------------------------------------
    def clip(self, source: str, *, log: Print = print) -> ClipResult:
        raise NotImplementedError

    def _wait(self, poll: Callable[[], dict[str, Any]], *, done: set[str], failed: set[str],
              log: Print, label: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.timeout_seconds
        last = ""
        while time.monotonic() < deadline:
            payload = poll()
            status = str(_first(payload, "status", "state") or "").lower()
            if status:
                progress = payload.get("progress")
                line = f"[{self.name}] {label}: {status}" + (
                    f" {progress}%" if isinstance(progress, (int, float)) else ""
                )
                if line != last:
                    log(line)
                    last = line
            if status in failed:
                detail = _first(payload, "error", "message") or status
                raise EngineError(f"{self.name} reported {status}: {detail}")
            if status in done:
                return payload
            time.sleep(self.poll_seconds)
        raise EngineError(f"{self.name} did not finish within {self.timeout_seconds:.0f}s")


class OpenClipEngine(ClipEngine):
    """OpenClip: POST /api/projects, then poll GET /api/projects/{id}."""

    done = {"done"}
    failed = {"error", "failed", "cancelled", "canceled"}

    def clip(self, source: str, *, log: Print = print) -> ClipResult:
        created = http_json("POST", self.url("/api/projects"), {"youtube_url": source})
        project_id = _first(created, "id", "project_id")
        if not project_id:
            raise EngineError(f"{self.name} did not return a project id: {created!r}"[:400])
        log(f"[{self.name}] project {project_id} created")

        detail = self._wait(
            lambda: http_json("GET", self.url(f"/api/projects/{project_id}")),
            done=self.done,
            failed=self.failed,
            log=log,
            label="project",
        )
        clips = detail.get("clips") or []
        return ClipResult(self.name, source, str(project_id), [dict(c) for c in clips])


class AutoClipEngine(ClipEngine):
    """AutoClip: ingest a source, create a job, then poll the job."""

    done = {"done"}
    failed = {"failed", "cancelled", "cancelled", "error"}

    def clip(self, source: str, *, log: Print = print) -> ClipResult:
        created = http_json("POST", self.url("/api/sources/youtube"), {"url": source})
        source_id = _first(created, "id", "source_id")
        if not source_id:
            raise EngineError(f"{self.name} did not return a source id: {created!r}"[:400])

        job = http_json("POST", self.url("/api/jobs"), {"source_id": source_id})
        job_id = _first(job, "id", "job_id")
        if not job_id:
            raise EngineError(f"{self.name} did not return a job id: {job!r}"[:400])
        log(f"[{self.name}] job {job_id} queued")

        self._wait(
            lambda: http_json("GET", self.url(f"/api/jobs/{job_id}")),
            done=self.done,
            failed=self.failed,
            log=log,
            label="job",
        )
        clips = http_json("GET", self.url(f"/api/jobs/{job_id}/clips")) or []
        if isinstance(clips, dict):
            clips = clips.get("clips") or clips.get("items") or []
        return ClipResult(self.name, source, str(job_id), [dict(c) for c in clips])


ENGINES: dict[str, type[ClipEngine]] = {
    "openclip": OpenClipEngine,
    "autoclip": AutoClipEngine,
}


def clip_engines(config: dict[str, Any]) -> list[ClipEngine]:
    """Build the clip engines in configured priority order."""

    clips = studio_config.section(config, "clips")
    order = studio_config.ordered(clips.get("order")) or list(ENGINES)
    engines: list[ClipEngine] = []
    for name in order:
        factory = ENGINES.get(name)
        if factory is None:
            continue
        settings = clips.get(name) if isinstance(clips.get(name), dict) else {}
        engines.append(factory(name, dict(settings), dict(clips)))
    return engines


def clip_with_failover(
    config: dict[str, Any],
    source: str,
    *,
    prefer: str | None = None,
    autostart: bool | None = None,
    log: Print = print,
) -> ClipResult:
    """Try each clip engine in order and return the first real result.

    A clip engine fails in three ways and all three hand over to the next one:
    it is not answering, it refuses to start, or it accepts the job and then
    reports an error. Nothing is retried twice inside a single call.
    """

    engines = clip_engines(config)
    if prefer:
        engines.sort(key=lambda engine: engine.name != prefer)
    if not engines:
        raise EngineError("no clip engines configured")

    attempts: list[str] = []
    allow_start = (
        bool(studio_config.section(config, "clips").get("autostart", False))
        if autostart is None
        else autostart
    )

    for engine in engines:
        state = engine.health()
        if not state.ok:
            if allow_start and engine.autostart:
                state = engine.start(log=log)
            if not state.ok:
                attempts.append(f"{engine.name}: unavailable ({state.detail})")
                log(f"[{engine.name}] skipped: {state.detail}")
                continue
        else:
            log(f"[{engine.name}] healthy at {engine.base_url}")

        try:
            result = engine.clip(source, log=log)
        except EngineError as exc:
            attempts.append(f"{engine.name}: {exc}")
            log(f"[{engine.name}] failed, falling back: {exc}")
            continue
        result.attempts = attempts
        return result

    raise EngineError("every clip engine failed -> " + " || ".join(attempts))


# --------------------------------------------------------------------------
# Video generation (MoneyPrinterTurbo)
# --------------------------------------------------------------------------


@dataclass
class VideoResult:
    task_id: str
    source: str
    videos: list[str]
    attempts: list[str] = field(default_factory=list)


def gateway_probe(config: dict[str, Any]) -> tuple[Probe, str] | None:
    """Probe the optional local model gateway (OmniRoute) and report its model.

    Returns ``None`` when no gateway is configured, so the studio keeps working
    with direct provider keys alone.
    """

    models = studio_config.section(config, "models")
    gateway = models.get("gateway")
    if not isinstance(gateway, dict) or not gateway.get("base_url"):
        return None
    base = str(gateway["base_url"]).rstrip("/")
    state = probe(base, str(gateway.get("health_path", "/models")))
    state.name = base
    return state, str(gateway.get("model", ""))


def video_health(config: dict[str, Any]) -> Probe:
    video = studio_config.section(config, "video")
    return probe(
        str(video.get("base_url", "")),
        str(video.get("health_path", "/ping")),
        api_key=str(video.get("api_key", "")),
    )


def generate_with_failover(
    config: dict[str, Any],
    subject: str,
    *,
    sources: list[str] | None = None,
    params: dict[str, Any] | None = None,
    wait: bool = True,
    log: Print = print,
) -> VideoResult:
    """Generate a video, falling back through the configured material providers.

    MPT accepts ``video_source`` per request, so provider failover lives here
    instead of inside MPT: a task that dies at the material stage is retried
    with the next provider's key. That keeps MPT untouched and upgradeable.
    """

    video = studio_config.section(config, "video")
    if not video.get("base_url"):
        raise EngineError("video section is missing base_url")
    base = str(video["base_url"]).rstrip("/")
    api_key = str(video.get("api_key", ""))
    create_path = str(video.get("create_path", "/api/v1/videos"))
    task_path = str(video.get("task_path", "/api/v1/tasks/{task_id}"))
    poll_seconds = float(video.get("poll_seconds", 5))

    for name, path in (("base_url", base), ("create_path", create_path)):
        if not path:
            raise EngineError(f"video.{name} is empty")

    candidates = sources or studio_config.ordered(video.get("sources"))
    if not candidates:
        raise EngineError("video.sources is empty: no video model to generate with")

    state = video_health(config)
    if not state.ok:
        raise EngineError(f"MPT API is not answering: {state.detail}")

    attempts: list[str] = []
    for provider in candidates:
        payload: dict[str, Any] = dict(params or {})
        payload["video_subject"] = subject
        payload["video_source"] = provider
        try:
            created = http_json(
                "POST", base + create_path, payload, api_key=api_key, timeout=120
            )
        except EngineError as exc:
            attempts.append(f"{provider}: submit failed ({exc})")
            log(f"[video:{provider}] submit failed, next provider")
            continue

        created = _unwrap(created)
        task_id = _first(created, "task_id", "id")
        if not task_id:
            attempts.append(f"{provider}: no task id in {created!r}"[:300])
            continue
        log(f"[video:{provider}] task {task_id} started")
        if not wait:
            return VideoResult(str(task_id), provider, [], attempts)

        try:
            task = _wait_task(base, task_path, str(task_id), api_key, poll_seconds, log)
        except EngineError as exc:
            attempts.append(f"{provider}: {exc}")
            log(f"[video:{provider}] failed, next provider")
            continue

        videos = [
            str(item)
            for item in (task.get("videos") or task.get("combined_videos") or [])
            if item
        ]
        return VideoResult(str(task_id), provider, videos, attempts)

    raise EngineError("every video model failed -> " + " || ".join(attempts))


def _wait_task(
    base: str, task_path: str, task_id: str, api_key: str, poll_seconds: float, log: Print
) -> dict[str, Any]:
    deadline = time.monotonic() + 6 * 60 * 60
    last_state: int | None = None
    while time.monotonic() < deadline:
        payload = http_json("GET", base + task_path.format(task_id=task_id), api_key=api_key)
        data = payload.get("data") if isinstance(payload, dict) else None
        task = data if isinstance(data, dict) else (payload or {})
        state = task.get("state")
        progress = task.get("progress")
        if state != last_state:
            log(f"[video] task {task_id}: state={state} progress={progress}")
            last_state = state
        if state == -1:
            raise EngineError(f"task {task_id} failed at {task.get('failed_stage')}: {task.get('error')}")
        if state == 1 and progress == 100:
            return task
        time.sleep(poll_seconds)
    raise EngineError(f"task {task_id} did not finish")
