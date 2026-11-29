"""Upload to the channel with OAuth 2.0.

The account password is never used, stored or asked for. The first run opens a
browser, the owner approves the app once, and Google returns a refresh token that
lives in ``studio/.youtube-token.json`` (gitignored, mode 600). Later uploads are
unattended.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# One scope that covers the whole pipeline: upload, read back what landed, and
# edit or remove a video without re-uploading it. Asking for it once avoids a
# second consent screen the first time a title has to change.
SCOPES = ["https://www.googleapis.com/auth/youtube"]
DEFAULT_CLIENT = ROOT / "studio" / "client_secret.json"
DEFAULT_TOKEN = ROOT / "studio" / ".youtube-token.json"


class YouTubeError(RuntimeError):
    """Authorisation is missing or the upload failed."""


def client_secret_path() -> Path:
    return Path(os.getenv("YOUTUBE_CLIENT_SECRET_FILE", DEFAULT_CLIENT)).expanduser()


def token_path() -> Path:
    return Path(os.getenv("YOUTUBE_TOKEN_FILE", DEFAULT_TOKEN)).expanduser()


def load_credentials(interactive: bool = False):
    """Return usable credentials, refreshing or running the consent flow as needed."""

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token = token_path()
    creds = None
    if token.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token), SCOPES)
        except ValueError as exc:
            raise YouTubeError(f"token file is unreadable ({token}): {exc}") from exc

    def _missing_scopes(candidate) -> set[str]:
        return set(SCOPES) - set(candidate.scopes or [])

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save(creds, token)
        except Exception as exc:  # revoked, expired grant, network
            creds = None
            if not interactive:
                raise YouTubeError(
                    f"stored token can no longer be refreshed ({exc}); "
                    "run `python -m studio auth` again"
                ) from exc

    if creds and creds.valid:
        missing = _missing_scopes(creds)
        if not missing:
            return creds
        # A newer release asked for another scope: the stored grant cannot be
        # widened in place, so the owner has to approve the new set once.
        if not interactive:
            raise YouTubeError(
                "the saved token predates a required permission "
                f"({', '.join(sorted(missing))}); run `python -m studio auth`."
            )

    if not interactive:
        raise YouTubeError("not authorised yet: run `python -m studio auth`")

    secret = client_secret_path()
    if not secret.exists() and os.getenv("YOUTUBE_CLIENT_ID") and os.getenv("YOUTUBE_CLIENT_SECRET"):
        # Credentials supplied directly, so no downloaded JSON is needed.
        from google_auth_oauthlib.flow import InstalledAppFlow

        config = {
            "installed": {
                "client_id": os.environ["YOUTUBE_CLIENT_ID"],
                "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"],
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost:8765/"],
            }
        }
        flow = InstalledAppFlow.from_client_config(config, SCOPES)
        creds = flow.run_local_server(port=8765, open_browser=True, prompt="consent")
        _save(creds, token)
        return creds
    if not secret.exists():
        raise YouTubeError(
            f"OAuth client file not found: {secret}\n"
            "Create one in Google Cloud Console (OAuth client, type 'Desktop app'), "
            "enable 'YouTube Data API v3', then save the downloaded JSON to that path."
        )
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    port = int(os.getenv("YOUTUBE_AUTH_PORT", "8765"))
    try:
        creds = flow.run_local_server(port=port, open_browser=True, prompt="consent")
    except Exception as exc:
        raise YouTubeError(
            f"authorisation did not complete ({type(exc).__name__}: {exc}).\n"
            "If a browser tab from an earlier attempt is still open, close it and run "
            "`python -m studio auth` again; set YOUTUBE_AUTH_PORT to use a fresh port."
        ) from exc
    _save(creds, token)
    return creds


def _save(creds, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(creds.to_json(), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows ACLs; the file is gitignored either way


def _service(creds):
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def channel_info(creds) -> dict[str, Any]:
    """Look up the authorised channel.

    A 403 is tolerated rather than fatal: with a narrow token the name is not
    readable, and the upload response carries the channel name anyway.
    """

    from googleapiclient.errors import HttpError

    try:
        response = _service(creds).channels().list(part="snippet", mine=True).execute()
    except HttpError as exc:
        if getattr(exc.resp, "status", None) == 403:
            return {"id": "", "title": "(name available after upload)", "url": ""}
        raise YouTubeError(f"could not read channel info: {exc}") from exc
    items = response.get("items") or []
    if not items:
        raise YouTubeError("this Google account has no YouTube channel")
    item = items[0]
    return {
        "id": item["id"],
        "title": item["snippet"]["title"],
        "url": f"https://www.youtube.com/channel/{item['id']}",
    }


def branding(creds) -> dict[str, Any]:
    """Read the channel's current description and keywords."""

    from googleapiclient.errors import HttpError

    try:
        response = _service(creds).channels().list(part="brandingSettings", mine=True).execute()
    except HttpError as exc:
        raise YouTubeError(f"could not read channel branding: {exc}") from exc
    items = response.get("items") or []
    if not items:
        raise YouTubeError("this Google account has no YouTube channel")
    channel = (items[0].get("brandingSettings") or {}).get("channel") or {}
    return {
        "id": items[0]["id"],
        "description": channel.get("description", ""),
        "keywords": channel.get("keywords", ""),
    }


def set_branding(
    creds,
    *,
    description: str | None = None,
    keywords: str | None = None,
) -> dict[str, Any]:
    """Replace the channel description and/or keywords.

    ``channels.update`` replaces whatever it is sent, so a field left as ``None``
    is passed through with its current value instead of being wiped.
    """

    from googleapiclient.errors import HttpError

    if description is not None and len(description) > 1000:
        raise YouTubeError(
            f"channel description is {len(description)} characters; YouTube allows 1000"
        )

    current = branding(creds)
    channel: dict[str, Any] = {
        "description": current["description"] if description is None else description,
    }
    keywords = current["keywords"] if keywords is None else keywords
    if keywords:
        channel["keywords"] = keywords
    body = {"id": current["id"], "brandingSettings": {"channel": channel}}
    try:
        _service(creds).channels().update(part="brandingSettings", body=body).execute()
    except HttpError as exc:
        raise YouTubeError(f"could not update channel branding: {exc}") from exc
    return {"id": current["id"], "description": channel["description"], "keywords": keywords}


def upload(
    creds,
    video: Path,
    *,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    category_id: str = "24",
    privacy: str = "unlisted",
    publish_at: str | None = None,
) -> dict[str, Any]:
    """Resumable upload. Returns the API response with the new video id.

    With ``publish_at`` (ISO 8601 including a UTC offset, in the future) the video
    is uploaded private and YouTube publishes it by itself at that moment, so no
    scheduler or local process has to be running then.
    """

    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    if not video.exists():
        raise YouTubeError(f"no such file: {video}")

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": (tags or [])[:30],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": "private" if publish_at else privacy,
            "selfDeclaredMadeForKids": False,
            "madeForKids": False,
        },
    }
    if publish_at:
        body["status"]["publishAt"] = publish_at
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = _service(creds).videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        try:
            status, response = request.next_chunk()
        except HttpError as exc:
            raise YouTubeError(f"upload failed: {exc}") from exc
        if status:
            print(f"  uploaded {int(status.progress() * 100)}%", flush=True)
    if "id" not in response:
        raise YouTubeError(f"unexpected upload response: {response}")
    snippet = response.get("snippet") or {}
    response["channelTitle"] = snippet.get("channelTitle", "")
    response["channelId"] = snippet.get("channelId", "")
    return response
