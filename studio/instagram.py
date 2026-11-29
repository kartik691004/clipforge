"""Instagram Reels publishing over the Meta Graph API.

Same shape as :mod:`studio.youtube`: read a token from the environment, find the
account, publish, report back.

Two flavours of the API are supported, picked from the token itself:

* ``graph.facebook.com`` — a Facebook Login for Business token (``EAA…``) for an
  Instagram professional account linked to a Facebook Page. Video bytes go up
  through the resumable upload host, so a local file needs no public server.
* ``graph.instagram.com`` — an Instagram Login token (``IGA…``) for a
  professional account with no Page at all. Meta fetches the video itself, so the
  file is parked on a public host for the length of the upload.

Token: ``IG_META_TOKEN`` (``studio/.keys.env`` is read automatically).
Account: ``IG_USER_ID`` (optional; otherwise discovered from the token).
Host: ``IG_GRAPH`` can force ``instagram`` / ``facebook`` or a full base URL.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
KEYS_FILE = ROOT / "studio" / ".keys.env"

GRAPH_FACEBOOK = "https://graph.facebook.com/v23.0"
GRAPH_INSTAGRAM = "https://graph.instagram.com/v23.0"
UPLOAD_HOST = "https://rupload.facebook.com"
PUBLIC_HOST = "https://catbox.moe/user/api.php"
PUBLIC_HOST_LIMIT = 200 * 1024 * 1024


class InstagramError(RuntimeError):
    """Instagram refused the request."""


def _load_keys() -> None:
    """Pick up ``KEY=value`` lines from studio/.keys.env without overriding the shell."""

    if not KEYS_FILE.exists():
        return
    for raw in KEYS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and value and not os.getenv(name):
            os.environ[name] = value


def token() -> str:
    _load_keys()
    value = os.getenv("IG_META_TOKEN", "").strip()
    if not value:
        raise InstagramError(
            "IG_META_TOKEN is not set. Put the Meta access token in the environment "
            "(studio/.keys.env) and try again."
        )
    return value


def flavour() -> str:
    """``instagram`` for Instagram Login tokens, ``facebook`` for Facebook Login ones."""

    forced = os.getenv("IG_GRAPH", "").strip().lower()
    if forced.startswith("http"):
        return "instagram" if "graph.instagram" in forced else "facebook"
    if forced in ("instagram", "facebook"):
        return forced
    return "instagram" if token().startswith("IG") else "facebook"


def graph_base() -> str:
    forced = os.getenv("IG_GRAPH", "").strip()
    if forced.startswith("http"):
        return forced.rstrip("/")
    return GRAPH_INSTAGRAM if flavour() == "instagram" else GRAPH_FACEBOOK


def _get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    query = dict(params or {})
    query["access_token"] = token()
    url = f"{graph_base()}/{path}?{urllib.parse.urlencode(query)}"
    request = urllib.request.Request(url, headers={"User-Agent": "studio-instagram/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise InstagramError(f"{path} -> HTTP {exc.code}: {detail[:400]}") from exc


def _post(path: str, fields: dict[str, str]) -> dict[str, Any]:
    payload = dict(fields)
    payload["access_token"] = token()
    request = urllib.request.Request(
        f"{graph_base()}/{path}",
        data=urllib.parse.urlencode(payload).encode("utf-8"),
        headers={"User-Agent": "studio-instagram/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise InstagramError(f"{path} -> HTTP {exc.code}: {detail[:400]}") from exc


REQUIRED = ("instagram_basic", "instagram_content_publish")
DISCOVERY = ("pages_show_list", "pages_read_engagement", "business_management")
REQUIRED_IG = ("instagram_business_basic", "instagram_business_content_publish")


def permissions() -> dict[str, list[str]]:
    """Granted scopes, plus what is missing to publish without manual ids."""

    if flavour() == "instagram":
        # The Instagram host exposes no /me/permissions; the App Dashboard shows them.
        return {
            "granted": [],
            "missing_required": [],
            "missing_discovery": [],
            "note": (
                "Instagram Login token: scopes are not readable from the API. "
                f"The app must hold {', '.join(REQUIRED_IG)}."
            ),
        }

    granted = [row.get("permission", "") for row in _get("me/permissions").get("data", [])]
    missing_required = [scope for scope in REQUIRED if scope not in granted]
    missing_discovery = [scope for scope in DISCOVERY if scope not in granted]
    return {
        "granted": granted,
        "missing_required": missing_required,
        "missing_discovery": missing_discovery,
    }


def account() -> dict[str, str]:
    """Find the Instagram professional account this token can publish to."""

    forced = os.getenv("IG_USER_ID", "").strip()

    if flavour() == "instagram":
        info = _get(forced or "me", {"fields": "id,username,account_type"})
        kind = str(info.get("account_type", "")).upper()
        if kind == "PERSONAL":
            raise InstagramError(
                "this Instagram account is still personal, so it cannot publish. "
                "In the Instagram app: Settings -> Account type and tools -> "
                "Switch to professional account -> Creator."
            )
        return {
            "id": str(info.get("id", forced)),
            "username": str(info.get("username", "")),
            "type": kind,
        }

    if forced:
        info = _get(forced, {"fields": "id,username"})
        return {
            "id": str(info.get("id", forced)),
            "username": str(info.get("username", "")),
            "type": "",
        }

    # Business integration / system-user tokens see their assets here, with no Page
    # and no pages_show_list involved; ordinary user tokens see Pages instead.
    routes = (
        ("me/assigned_instagram_accounts", {"fields": "id,username"}),
        ("me/accounts", {"fields": "id,name,instagram_business_account{id,username}"}),
    )
    for path, params in routes:
        try:
            data = _get(path, params)
        except InstagramError:
            continue
        for row in data.get("data", []):
            asset = row.get("instagram_business_account") or row
            if asset.get("id"):
                return {
                    "id": str(asset["id"]),
                    "username": str(asset.get("username", "")),
                    "type": str(asset.get("account_type", "")),
                }

    raise InstagramError(
        "could not find an Instagram professional account for this token. Add the "
        "account to the app (Instagram > API setup) or assign it to the system user, "
        "or set IG_USER_ID to its numeric id (1784…)."
    )


def _public_url(video: Path) -> str:
    """Park the file somewhere Meta can cURL it (Instagram Login has no upload host)."""

    size = video.stat().st_size
    if size > PUBLIC_HOST_LIMIT:
        raise InstagramError(
            f"{video.name} is {size / 1e6:.0f} MB; the temporary host takes up to "
            f"{PUBLIC_HOST_LIMIT / 1e6:.0f} MB. Compress the file or host it yourself "
            "and set IG_VIDEO_URL."
        )
    boundary = f"----studio{int(time.time() * 1000)}"
    body = bytearray()
    for name, value in (("reqtype", "fileupload"), ("userhash", "")):
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        ).encode("utf-8")
    body += (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="fileToUpload"; filename="{video.name}"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode("utf-8")
    body += video.read_bytes()
    body += f"\r\n--{boundary}--\r\n".encode("utf-8")

    request = urllib.request.Request(
        PUBLIC_HOST,
        data=bytes(body),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "studio-instagram/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            url = response.read().decode("utf-8", "replace").strip()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise InstagramError(f"public host -> HTTP {exc.code}: {detail[:300]}") from exc
    if not url.startswith("http"):
        raise InstagramError(f"public host refused the upload: {url[:300]}")
    return url


def _wait_ready(container_id: str, timeout: float = 300.0) -> None:
    """Container processing is async; publishing too early fails."""

    deadline = time.time() + timeout
    while time.time() < deadline:
        info = _get(container_id, {"fields": "status_code,status"})
        status = str(info.get("status_code", ""))
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise InstagramError(f"container {container_id} failed: {info}")
        time.sleep(6)
    raise InstagramError(f"container {container_id} was still processing after {timeout:.0f}s")


def _upload_resumable(video: Path, container: dict[str, Any], container_id: str) -> dict[str, Any]:
    """Push the local file straight to Meta (Facebook Login tokens only).

    http.client is used on purpose: urllib re-cases header names (``File_size``),
    and the rupload host only accepts the exact lowercase ``offset`` / ``file_size``.
    """

    size = video.stat().st_size
    upload_url = container.get("uri") or f"{UPLOAD_HOST}/ig-api-upload/v23.0/{container_id}"
    parts = urllib.parse.urlsplit(upload_url)
    if not parts.hostname:
        raise InstagramError(f"unusable upload url: {upload_url}")
    path = parts.path + (f"?{parts.query}" if parts.query else "")

    connection = http.client.HTTPSConnection(parts.hostname, timeout=600)
    try:
        connection.putrequest("POST", path, skip_accept_encoding=True)
        connection.putheader("authorization", f"OAuth {token()}")
        connection.putheader("offset", "0")
        connection.putheader("file_size", str(size))
        connection.putheader("content-type", "application/octet-stream")
        connection.putheader("content-length", str(size))
        connection.putheader("user-agent", "studio-instagram/1.0")
        connection.endheaders()
        with video.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                connection.send(chunk)
        response = connection.getresponse()
        status = response.status
        body = response.read().decode("utf-8", "replace")
    finally:
        connection.close()

    if status >= 400:
        raise InstagramError(f"video upload -> HTTP {status}: {body[:300]}")
    try:
        return json.loads(body or "{}")
    except ValueError:
        return {"raw": body[:300]}


def publish_reel(video: Path, caption: str, *, share_to_feed: bool = True) -> dict[str, Any]:
    """Upload a local mp4 as a Reel and publish it."""

    if not video.exists():
        raise InstagramError(f"no such file: {video}")
    ig = account()
    kind = flavour()
    hosted = os.getenv("IG_VIDEO_URL", "").strip()

    fields = {
        "media_type": "REELS",
        "caption": caption[:2200],
        "share_to_feed": "true" if share_to_feed else "false",
    }
    uploaded: dict[str, Any] = {}
    note = ""

    if kind == "instagram" or hosted:
        container = _post(f"{ig['id']}/media", {**fields, "video_url": hosted or _public_url(video)})
    else:
        container = _post(f"{ig['id']}/media", {**fields, "upload_type": "resumable"})
        first_id = str(container.get("id", ""))
        try:
            if not first_id:
                raise InstagramError(f"unexpected container response: {container}")
            uploaded = _upload_resumable(video, container, first_id)
        except InstagramError as exc:
            # Direct upload is the fragile half; Meta can always fetch a public link.
            note = f"direct upload refused ({exc}); retried through a public link"
            container = _post(f"{ig['id']}/media", {**fields, "video_url": _public_url(video)})

    container_id = container.get("id")
    if not container_id:
        raise InstagramError(f"unexpected container response: {container}")

    _wait_ready(str(container_id))
    published = _post(f"{ig['id']}/media_publish", {"creation_id": str(container_id)})
    media_id = published.get("id")
    permalink = ""
    if media_id:
        try:
            permalink = str(_get(str(media_id), {"fields": "permalink"}).get("permalink", ""))
        except InstagramError:
            permalink = ""  # the numeric form still gets you there in the app
    return {
        "account": ig,
        "flavour": kind,
        "container_id": container_id,
        "media_id": media_id,
        "upload": uploaded,
        "note": note,
        "url": permalink
        or (f"https://www.instagram.com/reel/{media_id}/" if media_id else ""),
    }
