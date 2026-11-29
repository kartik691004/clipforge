"""Command line front door for the studio.

    python -m studio status              # what is up, what is primary, what is fallback
    python -m studio clip --url URL      # clip a long video, with engine failover
    python -m studio generate --subject "..."   # generate a video, with model failover
    python -m studio animate --topic "..."      # topic -> animated cartoon short
    python -m studio publish --file PATH # upload to the channel (needs credentials)

Every command prints one JSON document with --json so a scheduler can consume it
without scraping tables.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from studio import animate, igqueue, instagram
from studio import config as studio_config
from studio import engines, reaction, youtube


def _print_json(payload: dict[str, Any]) -> None:
    # Titles and descriptions carry emoji; a cp1252 console would raise on them
    # after the work is already done, so fall back instead of crashing.
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", "replace") + b"\n")


def _status(config: dict[str, Any]) -> int:
    clips = studio_config.section(config, "clips")
    order = studio_config.ordered(clips.get("order"))
    rows: list[dict[str, Any]] = []

    video = engines.video_health(config)
    video_cfg = studio_config.section(config, "video")
    rows.append(
        {
            "component": "video generation",
            "project": "MoneyPrinterTurbo",
            "role": "subject -> video",
            "url": video_cfg.get("base_url", ""),
            "healthy": video.ok,
            "detail": video.detail,
            "order": studio_config.ordered(video_cfg.get("sources")),
        }
    )

    healthy_engine = None
    for engine in engines.clip_engines(config):
        state = engine.health()
        if state.ok and healthy_engine is None:
            healthy_engine = engine.name
        rows.append(
            {
                "component": "clip extraction",
                "project": engine.name,
                "role": "primary" if engine.name == (order[0] if order else "") else "fallback",
                "url": engine.base_url,
                "healthy": state.ok,
                "detail": state.detail,
                "order": order,
            }
        )

    gateway = engines.gateway_probe(config)
    if gateway is not None:
        state, model = gateway
        rows.append(
            {
                "component": "clip models",
                "project": "gateway",
                "role": "model",
                "url": state.name,
                "healthy": state.ok,
                "detail": f"{model} - {state.detail}",
                "order": [],
            }
        )

    models = studio_config.section(config, "models")
    result = {
        "config": config.get("_path", ""),
        "components": rows,
        "clip_engine_in_use": healthy_engine,
        "clip_model_order": studio_config.ordered(models.get("order")),
        "publish_target": studio_config.section(config, "publish").get("target", ""),
    }

    width = max(len(str(row["project"])) for row in rows)
    print("component           project                role      healthy  url")
    for row in rows:
        print(
            f"{row['component']:<19} {row['project']:<{width}}  "
            f"{row['role']:<8} {'yes' if row['healthy'] else 'NO':<7}  {row['url']}"
        )
    print()
    print(f"clip engine in use : {result['clip_engine_in_use'] or 'none'}")
    print(f"clip model order   : {' -> '.join(result['clip_model_order']) or '(unset)'}")
    if gateway is not None:
        state, model = gateway
        print(
            f"clip model gateway : {'healthy' if state.ok else 'DOWN'} "
            f"({model or 'no model set'}) {state.detail[:70]}"
        )
    print(f"config             : {result['config']}")
    return 0 if video.ok or healthy_engine else 1


def _clip(config: dict[str, Any], args: argparse.Namespace) -> int:
    result = engines.clip_with_failover(
        config, args.url, prefer=args.engine, autostart=None if args.autostart else False
    )
    payload = {
        "engine": result.engine,
        "job_id": result.job_id,
        "clips": result.clips,
        "failed_engines": result.attempts,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"clipped with {result.engine} (job {result.job_id}) -> {len(result.clips)} clips")
        for attempt in result.attempts:
            print(f"  skipped: {attempt}")
        for clip in result.clips:
            print(f"  - {json.dumps(clip, ensure_ascii=False)[:200]}")
    return 0


def _generate(config: dict[str, Any], args: argparse.Namespace) -> int:
    params: dict[str, Any] = {}
    if args.aspect:
        params["video_aspect"] = args.aspect
    result = engines.generate_with_failover(
        config,
        args.subject,
        sources=args.sources,
        params=params,
        wait=not args.no_wait,
    )
    payload = {
        "task_id": result.task_id,
        "video_model": result.source,
        "videos": result.videos,
        "failed_models": result.attempts,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"generated with {result.source} (task {result.task_id})")
        for attempt in result.attempts:
            print(f"  skipped: {attempt}")
        for video in result.videos:
            print(f"  - {video}")
    return 0


# The two credential shapes the channel may hand us. Neither secret is ever
# written into a config file: they belong in the environment or a secret store.
_CREDENTIAL_SETS = {
    "youtube-data-api": ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"),
    "upload-post": ("UPLOAD_POST_API_KEY", "UPLOAD_POST_USERNAME"),
}


def _auth(config: dict[str, Any], args: argparse.Namespace) -> int:
    """One-time browser consent; afterwards uploads need no interaction."""

    creds = youtube.load_credentials(interactive=True)
    info = youtube.channel_info(creds)
    payload = {"channel": info, "token_file": str(youtube.token_path())}
    if args.json:
        _print_json(payload)
    else:
        print(f"authorised channel : {info['title']} ({info['id']})")
        print(f"token saved to     : {youtube.token_path()}")
    return 0


def _channel(config: dict[str, Any], args: argparse.Namespace) -> int:
    """Read or replace the channel description and keywords."""

    description = None
    if args.description_file:
        path = Path(args.description_file)
        if not path.exists():
            print(f"channel: no such file: {path}", file=sys.stderr)
            return 2
        description = path.read_text(encoding="utf-8").strip()
    keywords = args.keywords

    creds = youtube.load_credentials(interactive=False)
    current = youtube.branding(creds)
    if description is None and keywords is None:
        if args.json:
            _print_json({"channel": current})
        else:
            print(f"keywords    : {current['keywords'] or '(none)'}")
            print("description :")
            print(current["description"] or "(none)")
        return 0

    if args.dry_run:
        if args.json:
            _print_json(
                {"channel": current, "would_set": {"description": description, "keywords": keywords}}
            )
        else:
            print("dry run: nothing was sent to YouTube")
            print(f"keywords    -> {keywords if keywords is not None else '(unchanged)'}")
            if description is not None:
                print(f"description -> {len(description.split())} words, {len(description)} chars")
        return 0

    updated = youtube.set_branding(creds, description=description, keywords=keywords)
    if args.json:
        _print_json({"channel": updated})
    else:
        print(f"updated channel : {updated['id']}")
        print(f"keywords        : {updated['keywords'] or '(none)'}")
        print(f"description     : {len(updated['description'])} chars")
    return 0


def _publish(config: dict[str, Any], args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.exists():
        print(f"publish: no such file: {path}", file=sys.stderr)
        return 2

    publish_cfg = studio_config.section(config, "publish")
    title = args.title or f"{path.stem} #shorts"
    description = args.description or ""
    tags = args.tags or []
    privacy = args.privacy or publish_cfg.get("privacy", "unlisted")

    try:
        creds = youtube.load_credentials(interactive=False)
    except youtube.YouTubeError as exc:
        present = {
            name: all(os.getenv(key) for key in keys) for name, keys in _CREDENTIAL_SETS.items()
        }
        ready = [name for name, ok in present.items() if ok]
        payload = {
            "file": str(path),
            "target": publish_cfg.get("target", "youtube"),
            "credentials_detected": ready,
            "uploaded": False,
            "reason": str(exc),
        }
        if args.json:
            _print_json(payload)
        else:
            print(f"file     : {path}")
            print(f"target   : {payload['target']}")
            print(f"credential sets present: {', '.join(ready) if ready else 'none'}")
        print(f"publish: {exc}", file=sys.stderr)
        print(
            "\nTo authorise once (no password is used or stored):\n"
            "  1. Google Cloud Console -> enable 'YouTube Data API v3'\n"
            "  2. OAuth client -> type 'Desktop app' -> download JSON\n"
            f"  3. save it as {youtube.client_secret_path()}\n"
            "  4. python -m studio auth   (opens a browser, you click Allow)",
            file=sys.stderr,
        )
        return 2

    channel = youtube.channel_info(creds)
    print(f"uploading to {channel['title']} as {privacy}: {path.name}", flush=True)
    response = youtube.upload(
        creds,
        path,
        title=title,
        description=description,
        tags=tags,
        privacy=privacy,
    )
    video_id = response["id"]
    payload = {
        "file": str(path),
        "target": publish_cfg.get("target", "youtube"),
        "uploaded": True,
        "video_id": video_id,
        "url": f"https://youtube.com/shorts/{video_id}",
        "privacy": privacy,
        "channel": channel,
        "title": title,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"uploaded: {payload['url']}")
    return 0


def _ig_queue(args: argparse.Namespace) -> int:
    """Build the recurring timetable and/or publish whatever has fallen due."""

    data = None
    if args.plan:
        data = igqueue.plan(times=args.times)
    if args.reschedule:
        data = igqueue.reschedule(times=args.times)
    if data is not None:
        info = igqueue.summary(data)
        pending = info["pending"]
        if args.json:
            _print_json({"times": info["times"], "pending": pending})
        else:
            slots = ", ".join(info["times"])
            print(f"queue     : {igqueue.QUEUE} ({info['per_day']}/day at {slots})")
            print(
                f"pending   : {len(pending)}"
                f"   published: {len(info['published'])}"
                f"   failed: {len(info['failed'])}"
            )
            for post in pending[:12]:
                print(f"  {post['publish_at']}  {Path(post['file']).name}")
            if len(pending) > 12:
                print(f"  ... {len(pending) - 12} more")

    if args.due:
        result = igqueue.run_due(
            dry_run=args.dry_run,
            limit=args.limit,
            progress=None if args.dry_run else print,
            force=args.now,
        )
        if args.json:
            _print_json(result)
        else:
            for row in result["results"]:
                if row.get("would_publish"):
                    print(f"would post: {row['publish_at']}  {Path(row['file']).name}")
                elif row.get("error"):
                    print(f"failed    : {row['file']} -> {row['error'][:140]}")
                else:
                    print(f"published : {row['url']}")
            for name in result.get("deferred") or []:
                print(f"deferred  : {name} (slot too old, moved to the next free one)")
            if not result["results"] and not result.get("deferred"):
                print("instagram : nothing due right now")

    return 0


def _instagram(config: dict[str, Any], args: argparse.Namespace) -> int:
    """Check the Instagram account, and publish a Reel when --file is given."""

    try:
        if args.plan or args.due:
            return _ig_queue(args)
        if not args.file:
            scopes = instagram.permissions()
            try:
                info = instagram.account()
            except instagram.InstagramError as exc:
                payload = {"connected": False, "reason": str(exc), "scopes": scopes}
                if args.json:
                    _print_json(payload)
                else:
                    print("instagram : not connected")
                    print(f"  granted  : {', '.join(scopes['granted']) or 'none'}")
                    print(f"  missing  : {', '.join(scopes['missing_required'] + scopes['missing_discovery']) or 'none'}")
                    if scopes.get("note"):
                        print(f"  note     : {scopes['note']}")
                print(f"instagram: {exc}", file=sys.stderr)
                return 2
            payload = {"connected": True, "account": info, "scopes": scopes}
            if args.json:
                _print_json(payload)
            else:
                print(f"instagram : @{info['username']} ({info['id']})")
                if info.get("type"):
                    print(f"  type     : {info['type']}")
                print(f"  missing  : {', '.join(scopes['missing_required'] + scopes['missing_discovery']) or 'none'}")
                if scopes.get("note"):
                    print(f"  note     : {scopes['note']}")
            return 0

        path = Path(args.file)
        if not path.exists():
            print(f"ig: no such file: {path}", file=sys.stderr)
            return 2
        caption = args.caption or f"{path.stem} #shorts"
        result = instagram.publish_reel(path, caption, share_to_feed=not args.no_feed)
        if args.json:
            _print_json(result)
        else:
            print(f"published : {result['url']}")
            print(f"account   : @{result['account']['username']}")
        return 0
    except instagram.InstagramError as exc:
        print(f"instagram: {exc}", file=sys.stderr)
        return 2


def _animate(config: dict[str, Any], args: argparse.Namespace) -> int:
    """Topic -> animated vertical short. Leaves the clip/generate paths alone."""

    settings = studio_config.section(config, "animate")
    scenes = args.scenes or int(settings.get("scenes", 6))
    voice = args.voice or str(settings.get("voice", animate.DEFAULT_VOICE))
    music = None if args.no_music else (args.music if args.music is not None else settings.get("music"))

    script = None
    if args.script:
        script_path = Path(args.script)
        if not script_path.exists():
            print(f"animate: no such script file: {script_path}", file=sys.stderr)
            return 2
        script = json.loads(script_path.read_text(encoding="utf-8"))

    result = animate.produce(
        args.topic,
        scenes=scenes,
        voice=voice,
        music=music,
        out=Path(args.out) if args.out else None,
        facts=args.facts,
        script=script,
        progress=not args.json,
    )

    if args.upload:
        creds = youtube.load_credentials(interactive=False)
        title = (args.title or result["title"])[:100]
        description = args.description or (
            f"{result['hook']}\n\nAnimated explainer made with the studio animation path."
        )
        description = f"{description}\n\n{' '.join(result['hashtags'])}"[:5000]
        response = youtube.upload(
            creds,
            Path(result["file"]),
            title=title,
            description=description,
            tags=args.tags or [],
            privacy=args.privacy or "unlisted",
        )
        result["uploaded"] = {
            "video_id": response["id"],
            "url": f"https://youtube.com/shorts/{response['id']}",
        }

    if args.json:
        _print_json(result)
    else:
        print(f"title    : {result['title']}")
        print(f"file     : {result['file']}")
        print(f"length   : {result['duration']}s  ({result['beats']} beats, art from {result['art']})")
        if "uploaded" in result:
            print(f"uploaded : {result['uploaded']['url']}")
    return 0


def _split(config: dict[str, Any], args: argparse.Namespace) -> int:
    """Facecam-over-gameplay Short: the layout viral reaction clips use."""

    game = Path(args.game)
    face = Path(args.face) if args.face else None
    out = Path(args.out) if args.out else (
        Path("storage") / "shorts" / f"split-{game.stem}.mp4"
    )
    cues: list[tuple[float, float, str]] = []
    if args.captions:
        captions = Path(args.captions)
        if not captions.exists():
            print(f"split: no such captions file: {captions}", file=sys.stderr)
            return 2
        cues = reaction.parse_cues(captions)

    try:
        result = reaction.build(
            game=game,
            face=face,
            out=out,
            start=args.start,
            duration=args.duration,
            pip=reaction.parse_box(args.pip),
            face_crop=reaction.parse_box(args.face_crop),
            game_crop=reaction.parse_box(args.game_crop),
            cues=cues,
            hook=args.hook,
            watermark=args.watermark,
            badge=args.badge,
            audio=args.audio,
            game_volume=args.game_volume,
        )
    except reaction.ReactionError as exc:
        print(f"split: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _print_json(result)
    else:
        print(f"layout   : {result['layout']}")
        print(f"file     : {result['file']}  ({result['bytes'] // 1024} KB, {result['duration']}s)")
        print(f"captions : {result['cues']} chunks")
        print(f"face     : {result['face']}")
        print(f"game     : {result['game']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="studio", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="probe every project and show the failover order")

    clip = sub.add_parser("clip", help="cut a long video into clips with engine failover")
    clip.add_argument("--url", required=True, help="YouTube URL of the long video")
    clip.add_argument("--engine", help="try this engine first")
    clip.add_argument(
        "--autostart",
        action="store_true",
        default=True,
        help="start a configured engine that is not answering (default)",
    )
    clip.add_argument("--no-autostart", dest="autostart", action="store_false")
    clip.add_argument("--json", action="store_true")

    generate = sub.add_parser("generate", help="generate a video with provider failover")
    generate.add_argument("--subject", required=True)
    generate.add_argument("--sources", nargs="+", help="override the video model order")
    generate.add_argument("--aspect", choices=["16:9", "9:16", "1:1"])
    generate.add_argument("--no-wait", action="store_true", help="submit and return the task id")
    generate.add_argument("--json", action="store_true")

    animate_cmd = sub.add_parser(
        "animate", help="turn any topic into an animated vertical short (cartoon beats)"
    )
    animate_cmd.add_argument("--topic", required=True, help="what the short is about")
    animate_cmd.add_argument("--scenes", type=int, help="number of cartoon beats (default 6)")
    animate_cmd.add_argument(
        "--facts",
        nargs="*",
        help="dates/numbers the script must reproduce exactly (news, exams, launches)",
    )
    animate_cmd.add_argument(
        "--script",
        help="use a hand-written JSON script instead of asking the model (exact wording)",
    )
    animate_cmd.add_argument("--voice", help="Edge TTS voice (default en-US-AriaNeural)")
    animate_cmd.add_argument("--music", help="background track path (default: bundled song)")
    animate_cmd.add_argument("--no-music", action="store_true", help="narration only")
    animate_cmd.add_argument("--out", help="output file (default storage/shorts/animate-*.mp4)")
    animate_cmd.add_argument("--upload", action="store_true", help="upload after rendering")
    animate_cmd.add_argument("--title", help="upload title (default: script title)")
    animate_cmd.add_argument("--description", help="upload description")
    animate_cmd.add_argument("--tags", nargs="*", default=[], help="upload tags")
    animate_cmd.add_argument(
        "--privacy", choices=["public", "unlisted", "private"], help="upload visibility"
    )
    animate_cmd.add_argument("--json", action="store_true")

    split_cmd = sub.add_parser(
        "split", help="facecam-over-gameplay Short (the reaction layout), additive"
    )
    split_cmd.add_argument("--game", required=True, help="gameplay video (bottom pane)")
    split_cmd.add_argument("--face", help="reaction/facecam video (top pane)")
    split_cmd.add_argument(
        "--pip",
        help="X:Y:W:H of the streamer's picture-in-picture box in --game, when there is no --face",
    )
    split_cmd.add_argument(
        "--game-crop", help="X:Y:W:H of the gameplay pane, e.g. to drop a chat column"
    )
    split_cmd.add_argument(
        "--face-crop",
        help="X:Y:W:H of the facecam pane, e.g. to cut a burned-in cam out of a single source file",
    )
    split_cmd.add_argument("--start", type=float, default=0.0, help="seconds into both inputs")
    split_cmd.add_argument("--duration", type=float, help="length in seconds (default: to the end)")
    split_cmd.add_argument("--captions", help=".ass or .srt caption file to restyle")
    split_cmd.add_argument("--hook", help="2-second line burned under the seam")
    split_cmd.add_argument("--watermark", help="small handle in the gameplay pane's corner")
    split_cmd.add_argument("--badge", help="series badge at the bottom, e.g. 'GTA 6'")
    split_cmd.add_argument(
        "--audio", choices=["mix", "face", "game"], help="default: mix both, game ducked"
    )
    split_cmd.add_argument("--game-volume", type=float, default=0.55, help="game audio level")
    split_cmd.add_argument("--out", help="output file (default storage/shorts/split-*.mp4)")
    split_cmd.add_argument("--json", action="store_true")

    ig = sub.add_parser("ig", help="check the Instagram account, or publish a Reel")
    ig.add_argument("--file", help="video to publish as a Reel")
    ig.add_argument("--caption", default="", help="Reel caption (hashtags welcome)")
    ig.add_argument("--no-feed", action="store_true", help="do not share the Reel to the feed")
    ig.add_argument("--plan", action="store_true", help="build/extend the recurring 2-a-day timetable")
    ig.add_argument("--due", action="store_true", help="publish the posts whose slot has arrived")
    ig.add_argument(
        "--reschedule", action="store_true", help="re-time pending posts from the next slot"
    )
    ig.add_argument("--now", action="store_true", help="with --due: ignore the clock, post anyway")
    ig.add_argument("--dry-run", action="store_true", help="with --due: list what would go out")
    ig.add_argument("--times", nargs="+", help="daily slot times, e.g. 09:00 19:00")
    ig.add_argument("--limit", type=int, help="with --due: publish at most N posts")
    ig.add_argument("--json", action="store_true")

    auth = sub.add_parser("auth", help="authorise the channel once (opens a browser)")
    auth.add_argument("--json", action="store_true")

    channel = sub.add_parser("channel", help="read or update the channel description and keywords")
    channel.add_argument("--description-file", help="file whose text becomes the channel description")
    channel.add_argument("--keywords", help="channel keywords, space separated; quote multi-word ones")
    channel.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    channel.add_argument("--json", action="store_true")

    publish = sub.add_parser("publish", help="upload a finished video to the channel")
    publish.add_argument("--file", required=True)
    publish.add_argument("--title", help="video title (default: file name + #shorts)")
    publish.add_argument("--description", default="")
    publish.add_argument("--tags", nargs="*", default=[])
    publish.add_argument(
        "--privacy", choices=["public", "unlisted", "private"], help="default: unlisted"
    )
    publish.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        config = studio_config.load()
    except studio_config.ConfigError as exc:
        print(f"studio: {exc}", file=sys.stderr)
        return 2

    try:
        if args.command == "status":
            return _status(config)
        if args.command == "clip":
            return _clip(config, args)
        if args.command == "generate":
            return _generate(config, args)
        if args.command == "animate":
            return _animate(config, args)
        if args.command == "split":
            return _split(config, args)
        if args.command == "ig":
            return _instagram(config, args)
        if args.command == "auth":
            return _auth(config, args)
        if args.command == "channel":
            return _channel(config, args)
        if args.command == "publish":
            return _publish(config, args)
    except engines.EngineError as exc:
        print(f"studio: {exc}", file=sys.stderr)
        return 1
    except youtube.YouTubeError as exc:
        print(f"studio: {exc}", file=sys.stderr)
        return 2
    except animate.AnimateError as exc:
        print(f"studio: {exc}", file=sys.stderr)
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
