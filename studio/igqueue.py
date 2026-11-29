"""A recurring Instagram Reels queue for clips that are already on YouTube.

Instagram's API cannot schedule anything, so the timetable lives in
``storage/shorts/ig-queue.json`` and something external (Windows Task Scheduler,
``run-ig-queue.cmd``) wakes this up to publish whatever has fallen due.

    python -m studio ig --plan              # build / extend the timetable
    python -m studio ig --due --dry-run     # what would go out right now
    python -m studio ig --due               # publish it

Two posts a day by default, 09:00 and 19:00 local time. A slot missed while the
machine was asleep is re-timed rather than posted hours late, so a long gap never
lands the whole backlog on the feed in one burst.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable

from studio import instagram

ROOT = Path(__file__).resolve().parent.parent
SHORTS = ROOT / "storage" / "shorts"
QUEUE = SHORTS / "ig-queue.json"
DEFAULT_TIMES = ("09:00", "19:00")
MAX_ATTEMPTS = 3
# How late a slot may still be published when the machine wakes up. Anything
# older than this is moved to the next free slots instead of going out now.
STALE_AFTER_HOURS = 6.0

TAGS = (
    "#shorts #reels #reelitfeelit #explorepage #fyp #viral #trending #funny "
    "#reaction #clips #watchtillend"
)

# Caption per clip, written now so a scheduled run needs no model or network call.
CAPTIONS: dict[str, str] = {
    "afcat-2027-short.mp4": (
        "AFCAT 2027 notification is out — last date to apply is 11 December 2026. 🚀\n\n"
        "📅 Exam: Sunday, 31 January 2027, 10:00–12:00\n"
        "🌐 Apply: afcat.edcil.co.in\n"
        "💳 ₹550 + GST · Aadhaar mandatory · Admit card 27 January 2027\n\n"
        "100 questions · 300 marks · 2 hours · English only · +3 correct, −1 wrong\n"
        "Sections: General Awareness • Verbal English • Numerical Ability • Reasoning & Military Aptitude\n"
        "Flying branch: EKT on the same day · Tentative vacancies: 284\n\n"
        "Save this and send it to someone who wants to fly for the IAF. ✈️\n"
        "Verify everything on the official notification.\n\n"
        "#AFCAT #AFCAT2027 #IndianAirForce #IAF #DefenceJobs #SSB #AFCATPreparation "
        "#GovtJobs #DefenceAspirants #reels"
    ),
    "ishowspeed-door-scare-short.mp4": (
        "He heard the door bang once. Then it banged again — and he was done. 😱\n\n"
        "🎬 Credit: @IShowSpeed — all rights belong to the original creator.\n\n"
        + TAGS
        + " #ishowspeed #hauntedhouse #scary #jumpscare"
    ),
    "beast-hunger-01.mp4": (
        "MrBeast handed out swords… then everyone ran 😳\n\n"
        "🎬 Credit: @MrBeast — all rights belong to the original creator.\n\n"
        + TAGS
        + " #mrbeast #challenge #money"
    ),
    "beast-hunger-02.mp4": (
        "Only ONE of them takes the $250,000 😱\n\n"
        "🎬 Credit: @MrBeast — all rights belong to the original creator.\n\n"
        + TAGS
        + " #mrbeast #challenge #money"
    ),
    "ksi-virgin-01.mp4": (
        "Pop the balloon: virgin edition 😂 KSI could not keep a straight face.\n\n"
        "🎬 Credit: @KSI — all rights belong to the original creator.\n\n"
        + TAGS
        + " #ksi #poptheballoon"
    ),
    "ksi-virgin-02.mp4": (
        "KSI cannot believe that name 😭\n\n"
        "🎬 Credit: @KSI — all rights belong to the original creator.\n\n"
        + TAGS
        + " #ksi #poptheballoon"
    ),
    "igl-01-let-s-go-bhai.mp4": (
        "Samay Raina's entry be like 😂 “Let's go bhai!”\n\n"
        "🎬 Credit: Samay Raina — India's Got Latent S2 EP9. All rights belong to the creator.\n\n"
        + TAGS
        + " #samayraina #indiasgotlatent #comedy"
    ),
    "igl-02-aapko-gaana-bhi-aata-hai.mp4": (
        "“Aapko gaana bhi aata hai?” 😭 Auto-tune disaster\n\n"
        "🎬 Credit: Samay Raina — India's Got Latent S2 EP9. All rights belong to the creator.\n\n"
        + TAGS
        + " #samayraina #indiasgotlatent #comedy"
    ),
    "igl-03-jab-legal-notice-aaya-tha.mp4": (
        "Legal notice aaya tha 😨 phir bhai ka call aaya\n\n"
        "🎬 Credit: Samay Raina — India's Got Latent S2 EP9. All rights belong to the creator.\n\n"
        + TAGS
        + " #samayraina #indiasgotlatent #comedy"
    ),
    "animate-why-planes-still-have-ashtrays-in-the-bathroom-8049.mp4": (
        "Why do planes still have ashtrays in the bathroom? ✈️\n\n"
        "The smoking ban is exactly the reason — someone who ignores it still needs "
        "somewhere safe to stub it out.\n\n"
        "#aviation #planefacts #didyouknow #reels #shorts #fyp #viral #trending"
    ),
    "speed-gta6-graphics.mp4": (
        "Speed went from “look at the graphics” to full road rage in four seconds 😭\n\n"
        "🎬 Credit: @IShowSpeed — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #ishowspeed"
    ),
    "speed-gta6-lucia.mp4": (
        "Nobody talks about Lucia like that in front of Speed 😤\n\n"
        "🎬 Credit: @IShowSpeed — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #ishowspeed #lucia"
    ),
    "speed-gta6-its-time.mp4": (
        "“It's that time baby!” — Speed on day one of GTA 6 🔥\n\n"
        "🎬 Credit: @IShowSpeed — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #ishowspeed"
    ),
    "carry-gta6-launch.mp4": (
        "Carry counted down the last three seconds of GTA 6 launch night 😳\n\n"
        "🎬 Credit: @CarryisLive — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #carryminati #carryislive"
    ),
    "carry-gta6-bike-crash.mp4": (
        "The bike had other plans 💀\n\n"
        "🎬 Credit: @CarryisLive — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #carryminati #gaming"
    ),
    "carry-gta6-plane.mp4": (
        "Carry took the plane instead of the boat — GTA 6 side mission ✈️\n\n"
        "🎬 Credit: @CarryisLive — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #carryminati #gaming"
    ),
    "gfleet-01-reaction.mp4": (
        "GamerFleet's face when GTA 6 actually loaded 😂\n\n"
        "🎬 Credit: @GamerFleet — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #gamerfleet #reaction"
    ),
    "gfleet-02-police-chase.mp4": (
        "GTA 6 night chase — cops everywhere 🚨\n\n"
        "🎬 Credit: @GamerFleet — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #gamerfleet #policechase"
    ),
    "gfleet-03-highway.mp4": (
        "Belville highway at speed 🔥\n\n"
        "🎬 Credit: @GamerFleet — all rights belong to the original creator.\n\n"
        + TAGS
        + " #gtavi #gta6 #gamerfleet #driving"
    ),
}

# Parked on purpose: the AFCAT short is an exam explainer, not a Reel for this account.
SKIP = {"afcat-2027-short.mp4"}

# Strongest hooks first, as the clips land.
PRIORITY = (
    "speed-gta6-graphics.mp4",
    "carry-gta6-launch.mp4",
    "gfleet-02-police-chase.mp4",
    "carry-gta6-bike-crash.mp4",
    "speed-gta6-lucia.mp4",
    "gfleet-01-reaction.mp4",
    "carry-gta6-plane.mp4",
    "gfleet-03-highway.mp4",
    "speed-gta6-its-time.mp4",
    "ishowspeed-door-scare-short.mp4",
    "beast-hunger-01.mp4",
    "beast-hunger-02.mp4",
    "ksi-virgin-01.mp4",
    "ksi-virgin-02.mp4",
    "igl-01-let-s-go-bhai.mp4",
    "igl-02-aapko-gaana-bhi-aata-hai.mp4",
    "igl-03-jab-legal-notice-aaya-tha.mp4",
)


def load() -> dict[str, Any]:
    if not QUEUE.exists():
        return {"times": list(DEFAULT_TIMES), "posts": []}
    data = json.loads(QUEUE.read_text(encoding="utf-8"))
    data.setdefault("times", list(DEFAULT_TIMES))
    data.setdefault("posts", [])
    return data


def save(data: dict[str, Any]) -> None:
    QUEUE.parent.mkdir(parents=True, exist_ok=True)
    QUEUE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _captions_for(name: str) -> str:
    caption = CAPTIONS.get(name)
    if caption:
        return caption
    return f"{Path(name).stem.replace('-', ' ').title()}\n\n{TAGS}"


def _candidates() -> list[Path]:
    """Clips waiting for a slot: the priority list first, then anything new."""

    found = {
        path.name: path
        for path in SHORTS.glob("*.mp4")
        if path.is_file() and path.name not in SKIP
    }
    ordered = [found.pop(name) for name in PRIORITY if name in found]
    ordered.extend(sorted(found.values(), key=lambda p: p.stat().st_mtime, reverse=True))
    return ordered


def _slots(times: list[str], start: datetime, count: int) -> list[datetime]:
    slots: list[datetime] = []
    day = start.date()
    while len(slots) < count:
        for hhmm in times:
            hour, minute = (int(part) for part in hhmm.split(":"))
            moment = datetime.combine(day, time(hour, minute))
            if moment >= start:
                slots.append(moment)
                if len(slots) >= count:
                    break
        day += timedelta(days=1)
    return slots


def plan(times: list[str] | None = None, start: datetime | None = None) -> dict[str, Any]:
    """Give every clip without a slot the next free one, two per day."""

    data = load()
    if times:
        data["times"] = list(times)
    schedule = [str(value) for value in data["times"]]

    queued = {Path(post["file"]).name for post in data["posts"]}
    waiting = [path for path in _candidates() if path.name not in queued]
    if waiting:
        first = start or datetime.now().replace(second=0, microsecond=0)
        for path, moment in zip(waiting, _slots(schedule, first, len(waiting))):
            data["posts"].append(
                {
                    "file": path.relative_to(ROOT).as_posix(),
                    "caption": _captions_for(path.name),
                    "publish_at": moment.isoformat(timespec="seconds"),
                    "status": "pending",
                    "attempts": 0,
                    "media_id": None,
                    "url": None,
                    "published_at": None,
                    "error": None,
                }
            )
    data["posts"].sort(key=lambda post: post["publish_at"])
    save(data)
    return data


def reschedule(
    times: list[str] | None = None,
    start: datetime | None = None,
    only: list[str] | None = None,
) -> dict[str, Any]:
    """Re-time pending posts from the next free slot, two per day.

    ``only`` limits the re-timing to the named files, so a stale backlog can be
    pushed forward without touching the rest of the timetable.
    """

    data = load()
    if times:
        data["times"] = list(times)
    schedule = [str(value) for value in data["times"]]
    wanted = set(only) if only is not None else None
    pending = sorted(
        (
            post
            for post in data["posts"]
            if post.get("status") == "pending" and (wanted is None or post["file"] in wanted)
        ),
        key=lambda post: post["publish_at"],
    )
    first = start or datetime.now().replace(second=0, microsecond=0)
    for post, moment in zip(pending, _slots(schedule, first, len(pending))):
        post["publish_at"] = moment.isoformat(timespec="seconds")
    data["posts"].sort(key=lambda post: post["publish_at"])
    save(data)
    return data


def due(now: datetime | None = None) -> list[dict[str, Any]]:
    moment = now or datetime.now()
    return [
        post
        for post in load()["posts"]
        if post.get("status") == "pending" and datetime.fromisoformat(post["publish_at"]) <= moment
    ]


def run_due(
    now: datetime | None = None,
    dry_run: bool = False,
    limit: int | None = None,
    progress: Callable[[str], None] | None = None,
    force: bool = False,
    max_late_hours: float | None = STALE_AFTER_HOURS,
) -> dict[str, Any]:
    """Publish everything that has fallen due, one post at a time.

    ``force`` ignores the clock and takes the next pending posts in order. A slot
    older than ``max_late_hours`` is never published late: after a long sleep the
    backlog is moved to the next free slots, which keeps the two-a-day rhythm.
    """

    data = load()
    moment = now or datetime.now()
    ready = [
        post
        for post in data["posts"]
        if post.get("status") == "pending"
        and (force or datetime.fromisoformat(post["publish_at"]) <= moment)
    ]
    ready.sort(key=lambda post: post["publish_at"])
    stale: list[str] = []
    if not force and max_late_hours is not None:
        stale = [
            post["file"]
            for post in ready
            if moment - datetime.fromisoformat(post["publish_at"]) > timedelta(hours=max_late_hours)
        ]
        if stale:
            overdue = set(stale)
            ready = [post for post in ready if post["file"] not in overdue]
            if not dry_run:
                reschedule(only=stale, start=moment)
    if limit:
        ready = ready[:limit]

    results: list[dict[str, Any]] = []
    for post in ready:
        path = ROOT / post["file"]
        entry = {"file": post["file"], "publish_at": post["publish_at"]}
        if dry_run:
            entry["would_publish"] = True
            results.append(entry)
            continue
        if not path.exists():
            post["status"] = "failed"
            post["error"] = f"missing file: {post['file']}"
            save(data)
            results.append({**entry, "error": post["error"]})
            continue
        if progress:
            progress(f"publishing {post['file']} (slot {post['publish_at']})")
        try:
            outcome = instagram.publish_reel(path, post["caption"])
        except instagram.InstagramError as exc:
            post["attempts"] = int(post.get("attempts", 0)) + 1
            post["error"] = str(exc)[:400]
            if post["attempts"] >= MAX_ATTEMPTS:
                post["status"] = "failed"
            save(data)
            results.append({**entry, "error": post["error"], "attempts": post["attempts"]})
            continue

        post.update(
            status="published",
            attempts=int(post.get("attempts", 0)) + 1,
            media_id=outcome.get("media_id"),
            container_id=outcome.get("container_id"),
            url=outcome.get("url"),
            published_at=datetime.now().isoformat(timespec="seconds"),
            error=None,
        )
        save(data)
        results.append({**entry, "url": post["url"], "media_id": post["media_id"]})

    return {"dry_run": dry_run, "due": len(ready), "deferred": stale, "results": results}


def summary(data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or load()
    posts = data["posts"]
    pending = [post for post in posts if post.get("status") == "pending"]
    published = [post for post in posts if post.get("status") == "published"]
    failed = [post for post in posts if post.get("status") == "failed"]
    return {
        "times": data["times"],
        "per_day": len(data["times"]),
        "total": len(posts),
        "pending": pending,
        "published": published,
        "failed": failed,
    }
