"""Export Notion parish data to app-friendly JSON format.

Emits fully structured schedules — no display-string formatting. The consuming
app receives day-of-week, 24h HH:MM strings, language/notes/mass_date fields
as separate keys, so it never needs to regex-parse a flat schedule line.

See EXPORT_SHAPE_CHANGES.md for the migration notes handed to the Introibo app.
"""

import asyncio
import json
import logging
import os
import re
from datetime import date
from typing import Any

from notion_client import AsyncClient

try:
    from .notion_to_json import FullParishData, exportable, fetch_all_parishes
    from .monthly_recurrence import derive_ordinal
    from .bulletin_week import run_week
    from .holidays import replaced_by_holiday_mass
    from .date_exceptions import apply_exceptions
except ImportError:
    from notion_to_json import FullParishData, exportable, fetch_all_parishes
    from monthly_recurrence import derive_ordinal
    from bulletin_week import run_week
    from holidays import replaced_by_holiday_mass
    from date_exceptions import apply_exceptions

logger = logging.getLogger(__name__)

# Word-boundary keywords that mark a dated Mass entry as private (not for
# public listing). Word boundaries matter: "memorial" alone would catch
# "Memorial Day Mass", which IS public, so it's deliberately NOT on this list.
# If we ever need to filter "Memorial Mass for <name>" specifically, do it
# with a pattern, not a bare keyword.
PRIVATE_MASS_KEYWORDS = ("wedding", "funeral", "nuptial", "rehearsal")

# Issue statuses meaning "this parish's schedule is not currently being
# machine-verified": "Manual" is hand-entered static info (no bulletin to
# scrape), "Unsupported" is a parish whose site the scraper can't read
# (JS-heavy pages, Google Drive), and "Error" is a row whose last run failed.
# All three are cases where a user in the app is a better source of truth than
# we are, so the export invites feedback on them.
#
# "Error" was added 2026-09-09 because a failed row is otherwise invisible
# downstream. `sh-n`'s webpage had been 404ing for over a week: the row kept
# publishing the 10 Masses from its last good run, its GPT Timestamp simply
# stopped advancing, and `invite_feedback` stayed false - so in the app it was
# indistinguishable from a healthy parish whose data happened to be old.
# Nothing read the timestamp then and nothing does now; this is what acts on it.
# Note the data itself is still published, which is right - a stale schedule
# beats no schedule. The flag only says "and we know we are not checking it".
FEEDBACK_STATUSES = frozenset({"Manual", "Unsupported", "Error"})
_PRIVATE_RE = re.compile(
    r"\b(" + "|".join(PRIVATE_MASS_KEYWORDS) + r")\b", re.IGNORECASE
)


def _is_private_mass(entry: dict) -> bool:
    """True if this dated Mass entry looks private (wedding, funeral, etc).

    Only inspects `notes`. Regular weekly Masses (mass_date == null) are
    never considered private regardless of notes.
    """
    if not entry.get("mass_date"):
        return False
    notes = entry.get("notes") or ""
    return bool(_PRIVATE_RE.search(notes))


def _hhmm(t: int | None) -> str | None:
    """Convert a 24h integer (e.g. 1630) to a zero-padded HH:MM string."""
    if t is None:
        return None
    return f"{t // 100:02d}:{t % 100:02d}"


# The keys of a weekly entry - anything beyond them is a monthly rule.
_WEEKLY_KEYS = frozenset(
    {"day", "start", "mass_date", "language", "notes", "cancelled"}
)


def _structured_mass(
    mass_times: list[dict], today: str, parish_id: str | None = None
) -> list[dict[str, Any]]:
    """Structured mass entries.

    Regular weekly masses have mass_date == null.
    Holiday/special-occasion masses carry a YYYY-MM-DD mass_date; those in the
    past are dropped so a stale bulletin can't keep advertising last Christmas.
    Sorted by (mass_date or far-past, weekday-order, time) so the app can
    iterate without re-sorting.
    """
    weekday_order = {
        "Sunday": 0, "Monday": 1, "Tuesday": 2, "Wednesday": 3,
        "Thursday": 4, "Friday": 5, "Saturday": 6,
    }
    # On a holiday whose dated Mass replaces the day (Thanksgiving), the
    # standing Masses at other times that weekday are not celebrated - the
    # bulletin printed the holiday Mass instead. Derived here, at export time,
    # for the week this export is for, so it lapses with the holiday's own
    # dated Mass. See REPLACING_HOLIDAYS in utils/holidays.py.
    replaced = replaced_by_holiday_mass(
        [m for m in mass_times if not _is_private_mass(m)],
        *run_week(date.fromisoformat(today)),
        parish_id=parish_id,
    )
    out = []
    for m in mass_times:
        day = m.get("day")
        time = m.get("time")
        if not day or time is None:
            continue
        if _is_private_mass(m):
            logger.info(
                "filtered private mass: %s %s — %s",
                m.get("mass_date"), m.get("day"), m.get("notes"),
            )
            continue
        mass_date = m.get("mass_date")
        if mass_date and mass_date < today:
            logger.info(
                "filtered past-dated mass: %s %s — %s",
                mass_date, m.get("day"), m.get("notes"),
            )
            continue
        entry = {
            "day": day,
            "start": _hhmm(time),
            "mass_date": mass_date,  # null or "YYYY-MM-DD"
            "language": m.get("language"),
            "notes": m.get("notes"),
            # True only for the week this data was pulled for: the slot is part
            # of the standing schedule but is not being celebrated. Written by
            # utils/cancellations.py when the bulletin prints this time beside
            # a cancellation, and re-derived every run, so it clears itself as
            # soon as the parish resumes. Emitted always, not only when true -
            # an app cannot distinguish a missing key from a false one.
            "cancelled": bool(m.get("cancelled", False)),
        }
        # weeks_of_month / excluded_weeks: emitted only when derived, and
        # never on a dated Mass (mutually exclusive with mass_date per spec).
        if not mass_date:
            entry.update(derive_ordinal(day, m.get("notes")) or {})
            # A monthly slot is left alone: whether it falls on the holiday at
            # all is the app's question, and a struck-through ordinal would
            # read as the monthly Mass being off.
            if (day, time) in replaced and set(entry) == _WEEKLY_KEYS:
                entry["cancelled"] = True
        out.append(entry)
    out.sort(key=lambda e: (
        e["mass_date"] or "",
        weekday_order.get(e["day"], 99),
        e["start"] or "",
    ))
    return out


def _structured_ranges(
    items: list[dict], today: str | None = None
) -> list[dict[str, Any]]:
    """Shared shape for confessions and adoration time slots.

    With `today` (confessions, v2.5.44) each entry also carries `mass_date`:
    null for the standing schedule, "YYYY-MM-DD" for a one-off such as a
    penance service. The key is `mass_date` because the app parses every entry
    kind with one `ScheduleEntry.fromJson` that already reads it, so even
    installed 1.1.0 shows a dated confession on its date only. Past dates are
    dropped, a dated entry never carries an ordinal, and dated entries sort
    after the weekly ones, by date. Adoration passes no `today` and its shape
    is unchanged.

    `end_next_day` marks a slot that crosses midnight, so the app never has to
    infer it from `end < start`. Rows written before that field existed are
    backfilled here from the same comparison.

    `end` is null when the bulletin gave a start and no end ("confessions after
    the 8:15 Mass"). The app renders those as a bare start time and never counts
    them as in progress. Only `start` is required — dropping the slot for want
    of an end would lose a real, scheduled confession.
    """
    weekday_order = {
        "Sunday": 0, "Monday": 1, "Tuesday": 2, "Wednesday": 3,
        "Thursday": 4, "Friday": 5, "Saturday": 6,
    }
    out = []
    for item in items:
        day = item.get("day")
        start = item.get("start_time")
        end = item.get("end_time")
        if not day or start is None:
            continue
        mass_date = item.get("mass_date") if today is not None else None
        if mass_date and mass_date < today:
            logger.info(
                "filtered past-dated confession: %s %s - %s",
                mass_date, day, item.get("notes"),
            )
            continue
        entry = {
            "day": day,
            "start": _hhmm(start),
            "end": _hhmm(end),
            "end_next_day": bool(
                item.get("end_next_day", end < start if end is not None else False)
            ),
            "notes": item.get("notes"),
            "cancelled": bool(item.get("cancelled", False)),
        }
        if today is not None:
            entry["mass_date"] = mass_date  # null or "YYYY-MM-DD"
        # weeks_of_month / excluded_weeks, emitted only when derived - and
        # never on a dated entry, where "First Friday" in a note is not a rule.
        if not mass_date:
            entry.update(derive_ordinal(day, item.get("notes")) or {})
        out.append(entry)
    out.sort(key=lambda e: (
        e.get("mass_date") or "",
        weekday_order.get(e["day"], 99),
        e["start"] or "",
    ))
    return out


def _structured_adoration(adoration: dict) -> dict[str, Any]:
    """Adoration block. Always carries is_perpetual + times (possibly empty).

    Mirrors the internal Pydantic shape so there's no information loss.
    """
    return {
        "is_perpetual": bool(adoration.get("is_perpetual", False)),
        "times": _structured_ranges(adoration.get("times", [])),
    }


def _split_lonlat(lonlat: str | None) -> tuple[float | None, float | None]:
    """Split the legacy 'lon,lat' string into separate floats.

    Returns (latitude, longitude). Either may be None if the field is missing
    or malformed.
    """
    if not lonlat:
        return None, None
    try:
        lon_s, lat_s = lonlat.split(",")
        return float(lat_s.strip()), float(lon_s.strip())
    except (ValueError, AttributeError):
        return None, None


# Every parish in this database is in the Diocese of Cleveland, so anything
# outside Ohio's bounding box is a data-entry error, not a distant parish.
# A dropped decimal point (41099421.0 for 41.099421) fails this handily, and
# shipping it would put a pin somewhere off the map.
OHIO_BOUNDS = (38.4, 42.3, -84.8, -80.5)  # lat_min, lat_max, lon_min, lon_max


def _validated_coords(
    latitude: float | None, longitude: float | None, name: str
) -> tuple[float | None, float | None]:
    """Drop coordinates that can't be real, logging what was rejected."""
    if latitude is None or longitude is None:
        return latitude, longitude

    lat_min, lat_max, lon_min, lon_max = OHIO_BOUNDS
    if not (lat_min <= latitude <= lat_max and lon_min <= longitude <= lon_max):
        logger.warning(
            "dropped out-of-range coordinates for %s: %s, %s", name, latitude, longitude
        )
        return None, None
    return latitude, longitude


def format_parish_for_app(parish: FullParishData, today: str) -> dict[str, Any]:
    """Convert parish data to the structured app-friendly format."""
    latitude, longitude = _validated_coords(
        *_split_lonlat(parish.lonlat), parish.name or parish.parish_id
    )

    week = run_week(date.fromisoformat(today))

    def excepted(items: list[dict], kind: str) -> list[dict]:
        """Entries with this week's hand-stated one-date changes applied."""
        return apply_exceptions(items, kind, parish.parish_id, *week)[0]

    return {
        "name": parish.name or "",
        "parish_id": parish.parish_id,
        "address": parish.address,
        "city": parish.city,
        "zip_code": parish.zipcode,
        "phone": parish.phone,
        "website": parish.website,
        "latitude": latitude,
        "longitude": longitude,
        "bulletin_url": parish.bulletin_url,
        "timestamp": parish.last_run,
        "invite_feedback": parish.issues in FEEDBACK_STATUSES,
        "schedules": {
            "mass": _structured_mass(
                excepted(parish.mass_times, "mass"), today, parish.parish_id
            ),
            "confession": _structured_ranges(
                excepted(parish.confessions, "confession"), today
            ),
            "adoration": _structured_adoration({
                **parish.adoration,
                "times": excepted(parish.adoration.get("times", []), "adoration"),
            }),
        },
        "events_summary": parish.events_summary,
    }


async def main() -> str:
    """Export all parish data in structured format to export.json."""
    api_key = os.environ["NOTION_API_KEY"]
    database_id = os.environ["PARISH_DB_ID"]
    client = AsyncClient(auth=api_key)

    parishes = exportable(await fetch_all_parishes(client, database_id))
    today = date.today().isoformat()
    export_data = [format_parish_for_app(p, today) for p in parishes]

    with open("export.json", "w", encoding="utf-8") as f:
        json.dump(export_data, f, ensure_ascii=False, indent=2)

    return f"Exported {len(export_data)} parishes to export.json"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    print(asyncio.run(main()))
