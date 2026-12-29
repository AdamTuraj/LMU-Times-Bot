"""Scheduling and validation for manually created events."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from utils.types import Tracks


def parse_utc(value: str) -> int:
    """Parse the UTC time format shown in the event editor."""
    try:
        return int(datetime.strptime(value.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
    except (ValueError, OverflowError):
        raise ValueError("Use YYYY-MM-DD HH:MM in UTC.") from None


def get_timezone(name: str):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("Choose a valid IANA timezone, such as Europe/London or UTC.") from None


def parse_local_time(value: str, zone_name: str) -> int:
    zone = get_timezone(zone_name)
    try:
        local = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("Use YYYY-MM-DD HH:MM.") from None
    candidates = set()
    for fold in (0, 1):
        stamp = int(local.replace(tzinfo=zone, fold=fold).timestamp())
        if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == local:
            candidates.add(stamp)
    if len(candidates) != 1:
        raise ValueError("That local time is missing or ambiguous due to a clock change. Choose another time.")
    return candidates.pop()


def format_local_time(stamp: int, zone_name: str) -> str:
    return datetime.fromtimestamp(stamp, get_timezone(zone_name)).strftime("%Y-%m-%d %H:%M")


def parse_track(value: str) -> str:
    key = value.strip().upper().replace(" ", "_")
    for track in Tracks:
        if key in (track.name, track.value):
            return track.value
    raise ValueError("Choose a track from the track list shown in the editor.")


def validate_schedule(rounds, scheduled, end_time):
    if not rounds:
        raise ValueError("Add at least one round.")
    if not scheduled:
        return
    starts = [r["starts_at"] for r in rounds]
    if any(t is None for t in starts) or any(a >= b for a, b in zip(starts, starts[1:])):
        raise ValueError("Round start times must be present and strictly increasing.")
    if end_time is not None and end_time <= starts[-1]:
        raise ValueError("The series end must be after the last round starts.")


def select_round(rounds, settings, now):
    """Return (active ID, highest started ID, finished). Never reopen skipped rounds."""
    if settings["finished"]:
        return None, settings["last_started"], True
    floor = settings["last_started"]
    if settings["scheduled"]:
        if settings["end_time"] is not None and now >= settings["end_time"]:
            return None, max((r["race_id"] for r in rounds), default=floor), True
        override = settings["override_race_id"]
        until = settings["override_until"]
        if override is not None and (until is None or now < until):
            return override, max(floor, override), False
        due = [r["race_id"] for r in rounds if r["starts_at"] is not None and r["starts_at"] <= now]
        active = max([floor, *due], default=0)
    else:
        active = floor or (rounds[0]["race_id"] if rounds else 0)
    return active or None, max(floor, active), False


def override_until(rounds, now, end_time):
    return min((r["starts_at"] for r in rounds if r["starts_at"] is not None and r["starts_at"] > now),
               default=end_time)


async def get_manual(conn, event_id):
    async with conn.execute(
        "SELECT scheduled,end_time,override_race_id,override_until,last_started,finished,timezone_name "
        "FROM manual_event_settings WHERE event_id=?", (event_id,)
    ) as cursor:
        row = await cursor.fetchone()
    if not row:
        return None
    settings = dict(zip(("scheduled", "end_time", "override_race_id", "override_until", "last_started", "finished", "timezone_name"), row))
    async with conn.execute(
        "SELECT r.race_id,r.track,r.starts_at,w.weather_json FROM manual_event_rounds r "
        "LEFT JOIN simgrid_round_weather w ON w.event_id=r.event_id AND w.race_id=r.race_id "
        "WHERE r.event_id=? ORDER BY r.race_id", (event_id,)
    ) as cursor:
        settings["rounds"] = [dict(zip(("race_id", "track", "starts_at", "weather_json"), r))
                              for r in await cursor.fetchall()]
    return settings
