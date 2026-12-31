"""Standing slots that are off on ONE date, stated by hand from the bulletin.

The stored `cancelled` flag means "not this week" and is only safe where a run
re-derives it every week. Adoration is never written by a run
(`UPDATE_ADORATION = False`), so a flag stored there would stay on for good.
These entries carry their own date and are applied at export time, for the
export's own week only: nothing is written to Notion, and an entry lapses by
itself on the next Saturday's export.

Two shapes:

- the whole slot is off: `cancelled: true` in export.json, `cancelled_on` in the
  mapboard's `Rules`;
- `closes_at`: the day ends early ("Chapel will close at Noon"). A slot already
  running is cut to that time, one starting at or after it is cancelled. The
  mapboard has no way to say "shorter on one date", so a cut slot is unchanged
  there.

A perpetual chapel (`is_perpetual`, no times) has no slot to mark, so a closure
there cannot be expressed.
"""

from dataclasses import dataclass
from datetime import date

_WEEKDAYS = (
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
)


@dataclass(frozen=True)
class DateException:
    parish_id: str
    when: date
    kind: str  # "mass", "confession" or "adoration"
    reason: str  # quotes the bulletin
    # Start times that are off; None means every standing slot that weekday.
    times: frozenset[int] | None = None
    closes_at: int | None = None  # ranges only


DATE_EXCEPTIONS: tuple[DateException, ...] = (
    # 12-27 bulletin, Mass Intentions: "Thursday: December 31 / 7:15am ... /
    # 4:00pm" - no 11:30.
    DateException(
        "saint-albert-the-great-north-royalton-oh", date(2026, 12, 31), "mass",
        "the Dec 31 listing prints 7:15am and 4:00pm only",
        times=frozenset({1130}),
    ),
    DateException(
        "saint-albert-the-great-north-royalton-oh", date(2026, 12, 31),
        "adoration",
        "'Thursday, December 31st the Chapel will close at Noon and will "
        "re-open on Monday, January 4th at 8:00am'",
        closes_at=1200,
    ),
    DateException(
        "saint-albert-the-great-north-royalton-oh", date(2027, 1, 1),
        "adoration", "same notice: closed until Monday, January 4th",
    ),
)


def apply_exceptions(
    items: list[dict], kind: str, parish_id: str | None, start: date, end: date,
) -> tuple[list[dict], dict[tuple[str, int], date]]:
    """Apply this parish's exceptions dated inside [start, end].

    `items` are stored entries. Returns (new entries, {(day, start time): date}
    for each one cancelled outright). Dated entries are never touched, and the
    input is not modified.
    """
    key = "time" if kind == "mass" else "start_time"
    out = [dict(i) for i in items]
    cancelled: dict[tuple[str, int], date] = {}
    for exc in DATE_EXCEPTIONS:
        if exc.parish_id != parish_id or exc.kind != kind:
            continue
        if not (start <= exc.when <= end):
            continue
        weekday = _WEEKDAYS[exc.when.weekday()]
        for item in out:
            begin = item.get(key)
            if item.get("mass_date") or item.get("day") != weekday or begin is None:
                continue
            if exc.times is not None and begin not in exc.times:
                continue
            if exc.closes_at is not None and begin < exc.closes_at:
                stop = item.get("end_time")
                if item.get("end_next_day") or (
                    stop is not None and stop > exc.closes_at
                ):
                    item["end_time"] = exc.closes_at
                    item["end_next_day"] = False
                continue
            item["cancelled"] = True
            cancelled[(weekday, begin)] = exc.when
    return out, cancelled
