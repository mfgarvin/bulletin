"""Which of a parish's usual Masses are missing from ONE day's own listing?

The cancellation detector (`utils/cancellations.py`) needs a "no Mass" phrase.
On New Year's Eve and days like it most parishes just leave the Mass out, and
about half keep it, so neither a phrase search nor a blanket rule works. This
asks the model a narrower question - transcribe what each list prints, per
date - and leaves the comparison with the standing schedule to code.

A Mass is only called absent when the list that omits it is a day-by-day MASS
list that prints this parish's usual Masses on that week's ordinary days.
Bulletins routinely carry an events calendar that omits daily Mass, and some
are last week's edition; both must come out "unknown", never "off".

REPORT ONLY. Nothing here writes to Notion or the export.
"""

import base64
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Optional

import fitz
from pydantic import BaseModel, Field

RENDER_DPI = 130
MAX_PAGES = 16

PROMPT = """You are shown the pages of one Catholic parish bulletin. Transcribe what it prints about Masses for each date in the week given. Do not interpret, complete or correct anything.

Report every separate place on the pages that names Masses for any of those dates, as its own entry in `lists`, with its kind:
- mass_list: a day-by-day list of Masses or Mass intentions for the week
- events_calendar: a day-by-day list of parish events, rooms or meetings
- notice: an announcement, letter or box about particular days, such as a holiday Mass schedule
- ministers: a roster of lectors, servers or other ministers
- standing_schedule: the parish's regular weekly schedule, which names weekdays ("Monday-Friday 8:00am", "Thursday 7:00pm") but no calendar dates. Always use this kind for it, wherever it is printed, and never mix its times into another list.

For each list, give one entry in `days` for every date in the week that the list has a heading or line for, even if no Mass is printed there. Under it, `masses` holds each Mass printed for that date in that list.
- time: 24-hour HHMM exactly as printed. If it prints "8:30pm", write 2030 even if that looks like a mistake. If no am/pm is printed, use the obvious one.
- quote: the printed words of that line, short.
- elsewhere: null if the Mass is at the parish named in the question. If the page says it is at a DIFFERENT church or parish, that church's name.
- Only Masses. Leave out confessions, rosaries, adoration, prayer services, communion services and meetings.
- no_mass: the printed words, if the list says there is no Mass (or no particular Mass) that date; otherwise null.

If the bulletin prints nothing for these dates, return an empty `lists`."""


class PrintedMass(BaseModel):
    time: int
    quote: str
    elsewhere: Optional[str] = None


class PrintedDay(BaseModel):
    date: str = Field(description="YYYY-MM-DD")
    masses: list[PrintedMass]
    no_mass: Optional[str] = None


class PrintedList(BaseModel):
    kind: Literal["mass_list", "events_calendar", "notice", "ministers",
                  "standing_schedule"]
    page: int
    days: list[PrintedDay]


class WeekListing(BaseModel):
    lists: list[PrintedList]


_NO_MASS_RE = re.compile(r"\bno\b[^.;]{0,40}\bmass", re.I)


def _says_no_mass(day: "PrintedDay") -> bool:
    """The model has put a feast's title in `no_mass`; the words must say it."""
    return bool(day.no_mass and _NO_MASS_RE.search(day.no_mass))


def _minutes(time: int) -> int:
    return time // 100 * 60 + time % 100


def _names_time(words: str, time: int) -> bool:
    """Does this "no Mass" statement print this clock time?"""
    hour, minute = divmod(time, 100)
    return re.search(
        rf"(?<!\d){(hour - 1) % 12 + 1}(:{minute:02d}{'|' if not minute else ''})(?![:\d])",
        words) is not None


@dataclass(frozen=True)
class Verdict:
    time: int
    state: str  # "on", "off" or "unknown"
    why: str


def render_pages(pdf_bytes: bytes) -> list[str]:
    """Pages as data URLs. Pictures, not the PDF: a text layer can be out of
    reading order (st-basil-the-g's swaps Thursday and Friday)."""
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return [
            "data:image/jpeg;base64," + base64.b64encode(
                doc[i].get_pixmap(dpi=RENDER_DPI).tobytes("jpg", jpg_quality=80)
            ).decode()
            for i in range(min(len(doc), MAX_PAGES))
        ]


async def read_week(client, model: str, name: str, start: date, pages: list[str],
                    service_tier: str = "flex"):
    """Returns (WeekListing, usage). `start` is the Sunday of the week."""
    week = ", ".join(
        f"{d:%A} {d.isoformat()}" for d in (start + timedelta(n) for n in range(7))
    )
    content = [{"type": "text", "text": f"Parish: {name}\nDates: {week}"}]
    for n, url in enumerate(pages, 1):
        content.append({"type": "text", "text": f"Page {n}"})
        content.append({"type": "image_url", "image_url": {"url": url, "detail": "high"}})
    r = await client.beta.chat.completions.parse(
        model=model, service_tier=service_tier, response_format=WeekListing,
        messages=[{"role": "system", "content": PROMPT},
                  {"role": "user", "content": content}],
    )
    parsed = r.choices[0].message.parsed
    if parsed is None:
        raise RuntimeError("no parsed content")
    return parsed, r.usage


def judge(listing: WeekListing, usual: dict[str, list[int]], target: date,
          unusual: set[date]) -> list[Verdict]:
    """One verdict per usual Mass on `target`.

    `usual`: {iso date: start times} for the whole week. `unusual`: the week's
    holidays and eves, which say nothing about whether a list is complete.
    """
    iso = target.isoformat()
    # The regular schedule is what is being tested, so it is not evidence.
    lists = [x for x in listing.lists if x.kind != "standing_schedule"]
    printed: dict[int, str] = {}
    no_mass: list[str] = []
    for lst in lists:
        for day in lst.days:
            if day.date != iso:
                continue
            for m in day.masses:
                if _NO_MASS_RE.search(m.quote):  # "7:00am No Mass"
                    no_mass.append(m.quote)
                elif not m.elsewhere:
                    printed.setdefault(m.time, m.quote)
            if _says_no_mass(day):
                no_mass.append(day.no_mass)

    # Is there a Mass list that covers the day and is otherwise complete?
    trusted, reason = False, "no day-by-day Mass list covers the date"
    for lst in lists:
        if lst.kind != "mass_list":
            continue
        days = {d.date: d for d in lst.days}
        if iso not in days or not (days[iso].masses or _says_no_mass(days[iso])):
            continue
        hit = total = 0
        for d, times in usual.items():
            if d not in days or d == iso or date.fromisoformat(d) in unusual:
                continue
            seen = {m.time for m in days[d].masses if not m.elsewhere}
            total += len(times)
            # A list that says "No Mass" for a day accounts for that day too.
            hit += len(times) if _says_no_mass(days[d]) else sum(t in seen for t in times)
        if hit >= 2 and hit * 2 >= total:
            trusted, reason = True, f"p{lst.page} Mass list ({hit}/{total} usual Masses on ordinary days)"
            break
        reason = f"p{lst.page} Mass list matches only {hit}/{total} usual Masses on ordinary days"

    out = []
    for t in usual.get(iso, []):
        flipped = (t + 1200) % 2400
        named = next((w for w in no_mass if _names_time(w, t)), None)
        if named and t not in printed:
            out.append(Verdict(t, "off", f"says '{named}'"))
        elif t in printed:
            out.append(Verdict(t, "on", f"printed: {printed[t]}"))
        elif flipped in printed and flipped not in usual[iso]:
            out.append(Verdict(t, "on", f"printed with am/pm flipped: {printed[flipped]}"))
        elif target.weekday() == 5 and t >= 1600:
            # Often printed under Sunday's heading (0242).
            out.append(Verdict(t, "unknown", "Saturday vigil not under Saturday"))
        elif near := next((p for p in printed if abs(_minutes(p) - _minutes(t)) <= 15), None):
            out.append(Verdict(t, "unknown", f"prints {near:04d}: a time change?"))
        elif trusted:
            said = f"; says '{no_mass[0]}'" if no_mass else ""
            out.append(Verdict(t, "off", f"absent from {reason}{said}"))
        elif no_mass and not printed:
            out.append(Verdict(t, "off", f"says '{no_mass[0]}'"))
        else:
            out.append(Verdict(t, "unknown", reason))
    return out
