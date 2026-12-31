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
    DateException(
        "1841", date(2027, 1, 2), "mass",
        "'Saturday, January 2nd: NO 6:45am Mass'", times=frozenset({645}),
    ),
    DateException(
        "1905", date(2027, 1, 1), "mass",
        "'Jan. 1 - 10:00am Mass at St. Malachi (only Mass of the day)'",
        times=frozenset({1730}),
    ),
)

# 2026-12-31: the usual Thursday Mass is missing from the parish's own Dec 31
# listing (12-27 bulletins). Each was read off the PAGE, not the text layer:
# st-basil-the-g looked the same in text, where its Thursday and Friday blocks
# come out swapped, and keeps its 8:00. Parishes whose bulletin contradicts
# itself were left alone.
_NOT_LISTED_2026_12_31: dict[str, frozenset[int]] = {
    "0042": frozenset({1900}),
    "0090": frozenset({1830}),
    "0216": frozenset({900}),
    "0242": frozenset({645, 1900}),  # 12:15 only
    "0244": frozenset({830}),
    "0288": frozenset({700}),  # "7:00am No Mass"
    "0414": frozenset({800}),
    "0523": frozenset({1210}),
    "0674": frozenset({900}),
    "0882": frozenset({800}),
    "0885": frozenset({1210}),
    "1130": frozenset({830}),
    "1136": frozenset({800}),
    "1170": frozenset({1900}),
    "1285": frozenset({800}),
    "1286": frozenset({1900}),
    "13722": frozenset({900}),
    "1397": frozenset({1200}),
    "1445": frozenset({830}),
    "1485": frozenset({1730}),
    "1687": frozenset({730}),  # 8:00 that day, stored dated
    "1734": frozenset({1100}),
    "1736": frozenset({830}),
    "1759": frozenset({1200}),
    "1794": frozenset({628}),
    "1806": frozenset({830}),
    "1806-sjc": frozenset({1830}),
    "1841": frozenset({1830}),  # 6:45am stays
    "5493": frozenset({1130}),  # "NO SAINT ANN SHRINE MASS"; 9:00 stays
    "amherst": frozenset({1900}),  # "no 7:00 p.m. evening Mass tonight"
    "bearer": frozenset({800}),
    "our-lady-of-angels-cleveland-oh": frozenset({1800}),
    "our-lady-of-mount-carmel-wickliffe-oh": frozenset({700}),
    "our-lady-of-victory-tallmadge-oh": frozenset({830}),  # 4:00 at St. Matthew
    "saint-john-bosco-parma-heights-oh": frozenset({1900}),
    "shc": frozenset({845}),
    "st-mary-painesville-oh": frozenset({645}),
    "visitation-of-mary-parish-akron-oh": frozenset({800}),
}

DATE_EXCEPTIONS += tuple(
    DateException(pid, date(2026, 12, 31), "mass",
                  "not in the parish's Dec 31 listing", times=times)
    for pid, times in _NOT_LISTED_2026_12_31.items()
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
