"""Post-extraction cleanup of LLM output, run before anything is saved.

Everything here guards against a failure mode we have actually seen in
`export.json`, not a hypothetical one. Unambiguous fixes are applied and
reported as repairs; anything needing a judgement call is only flagged, so it
surfaces in the Notion `Issue Log` for manual triage.
"""

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Iterable

from definitions import VERIFIED_PERPETUAL_PARISHES
from utils.holidays import holy_day_of_dated_mass
from utils.monthly_recurrence import derive_ordinal
from utils.schedule_rules import occurs_on
from schemas import (
    AdorationTime,
    BulletinExtraction,
    ConfessionTime,
    DayOfWeek,
    MassTime,
    SiteInfo,
)

# Bogus end-of-slot values. 240 is the one the model reaches for when a slot
# ends at midnight — it appeared on 8 adoration slots across 5 parishes, every
# one of which said "until Midnight" or "overnight" in its own note. 2400 is
# the other spelling of the same mistake (currently rejected by the schema
# bound, so it only appears if that bound is ever loosened).
MIDNIGHT_SENTINELS = (240, 2400)

# A confession slot at or above this many minutes gets flagged for review. Set
# at two hours: it catches both known instances of the ampersand-as-range
# misread (3h45m at the Cathedral, 2h00m at St. Vincent de Paul Elyria) and
# accepts one standing false positive, St. Brendan's genuine 3-hour Saturday.
LONG_CONFESSION_MINUTES = 120

_APPOINTMENT_RE = re.compile(
    r"\b(appointment|call the (parish )?office|by request)\b", re.IGNORECASE
)
# A note that *leads* with appointment language describes an availability, not a
# scheduled slot. St. Columbkille prints "…and by appointment" as the tail of its
# Reconciliation sentence, and the model has turned that trailing clause into a
# slot of its own with an invented day and time.
_APPOINTMENT_ONLY_RE = re.compile(
    r"^\s*\(?\s*(and |or )?(by )?(appointment|arrangement)"
    r"|^\s*\(?\s*(please )?call the|^\s*\(?\s*(available )?(up)?on request",
    re.IGNORECASE,
)
# Only a note that *leads* with the cancellation describes its own entry.
# "Dedication of the Altar; no 9:00 AM Mass this day" is a real 11:00 Mass
# whose note happens to mention a different, cancelled one.
_CANCELLED_RE = re.compile(r"^\s*\(?\s*(no mass|mass cancel|cancelled)", re.IGNORECASE)

# A slot the parish has stopped holding, kept with the fact in its note:
# "Fourth Sunday of the month (currently suspended due to coronavirus)". A note
# does not stop a slot publishing, so the entry has to go. Present tense only -
# st-bernadette's "Thursday morning Mass to be discontinued starting Dec. 3"
# is a Mass that is still celebrated today.
_SUSPENDED_RE = re.compile(
    r"\b(?:currently|temporarily)\s+(?:suspended|discontinued|on\s+hiatus)\b"
    r"|\bsuspended\s+until\s+further\s+notice\b"
    r"|\b(?:is|are|has\s+been|have\s+been)\s+(?:suspended|discontinued)\b"
    r"|\bon\s+hiatus\b",
    re.IGNORECASE,
)
_VIGIL_RE = re.compile(r"\bvigil\b", re.IGNORECASE)
_CLOSED_RE = re.compile(r"\bclosed\b|\bnot available\b", re.IGNORECASE)
# An adoration chapel's "hours needing coverage" list is a staffing appeal, not
# its schedule — those are the hours it is *thinly attended*. St. Columbkille
# prints one, and the model has emitted its thirteen open hours as the adoration
# schedule, which advertises a perpetual chapel as adoring only at 4 AM Monday.
_COVERAGE_RE = re.compile(
    r"needing coverage|need(s|ed)? (an )?adorer|adorers? (are )?needed|"
    r"open hour|hour of need|hours? (still )?(open|available|to fill|uncovered)|"
    r"sign[- ]?up|commit(ment)? (to|for) (an )?hour|substitute",
    re.IGNORECASE,
)
# `notes` is published text - it renders in the app under the parish's own
# name. Anything about how the extraction went belongs in `extraction_notes`,
# which stays internal. St. Eugene shipped "Holy Day schedule lists 11:00 AM &
# 7:00 PM (day not specified); see extraction_notes." to end users.
_META_NOTE_RE = re.compile(
    r"extraction[_ ]notes?|\bsee notes?\b|per (the )?rules?\b|"
    r"(day|date|time|year|start|end|start time|end time)s?\s+"
    r"(is |are |was |were )?(not|never)\s+(explicitly\s+|clearly\s+)?"
    r"(specified|stated|given|provided|listed|indicated)|"
    r"not (explicitly |clearly )?(specified|stated|given|provided|listed) "
    r"(in|by) the bulletin|"
    r"\b(estimated|assumed|inferred|approximated|guessed)\b|"
    r"bulletin (does not|doesn't|never) (state|say|specify|list|give)|"
    r"see (the )?extraction|as extracted|per schema|\bLLM\b|"
    r"needs? confirmation|may need confirmation|unclear from the bulletin",
    re.IGNORECASE,
)
# Scrubbing works at two granularities so a note that is half useful keeps its
# useful half: parentheticals come off first (that is where the apology usually
# lives - "(start time estimated ~30 minutes after Mass)"), then whatever is
# left is split into sentences and clauses.
_NOTE_PAREN_RE = re.compile(r"\s*\([^()]*\)")
_NOTE_SEGMENT_RE = re.compile(r"[^.;]+[.;]?")
# For the cross-slot check below: the duplicated slot and the real remainder
# are usually joined by a comma ("…Thursday 7:00-8:00 PM, and by appointment"),
# so sentence-level segments would take the whole note. Deliberately does NOT
# split on "." - that shreds the abbreviations these notes are full of
# ("(Eng.)", "St. Vitus", "H.S. Mass").
_NOTE_CLAUSE_RE = re.compile(r"[^;,]+[;,]?")

# A URL is never publishable in a schedule note. A booking link ("or by
# appointment: koalendar.com/e/frjps") is the parish's scheduling tool, not
# part of its schedule; `notes` renders as plain text in the app, so it isn't
# even clickable - it is just a string of characters under a Mass time.
_URL_RE = re.compile(
    # An introducing connector goes with it, or "Register at <url>" would leave
    # "Register at for details".
    r"(?:\b(?:at|on|via|through|to|see|visit|register|book|sign\s*up)\s+)?"
    r"(?:(?:https?://|www\.)\S+"
    r"|\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*"
    r"\.(?:com|org|net|edu|gov|info|io|co|us|app|online)\b(?:/\S*)?)",
    re.IGNORECASE,
)
# Left behind once the URL is cut: "or by appointment:" or "register at".
_URL_DANGLE_RE = re.compile(
    r"[\s:;,\-–—]+$|\b(?:at|on|via|through|to|see|visit|register|book|sign\s*up)\s*$",
    re.IGNORECASE,
)

_NOTE_WEEKDAY_RE = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b", re.IGNORECASE
)
_NOTE_TIME_RE = re.compile(
    r"\b(\d{1,2})[:.](\d{2})\s*(a\.?m\.?|p\.?m\.?)?|\b(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)",
    re.IGNORECASE,
)
# How far after a weekday name a time may sit and still be describing it.
_NOTE_REF_WINDOW = 70
# "First Friday" names a monthly recurrence, not the day this note points at -
# without this, a note reading "the Thursday before the First Friday ... 19:00"
# also claims a reference to Friday 19:00.
_ORDINAL_BEFORE_RE = re.compile(
    r"\b(?:first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)\s+$",
    re.IGNORECASE,
)

# A "Holy Day of Obligation" line is a standing policy ("on Holy Days we offer
# 8:15, 11:15 and 6:45"), not a Mass that happens every week. With no date the
# extractor has to pick a weekday, and it picks one essentially at random - so
# the parish ends up advertising three phantom Masses every Thursday.
#
# A *civil* holiday line does the same thing and is worse, because it has no
# fixed weekday at all: St. Martin of Tours prints "Federal Holiday 9:00 a.m."
# and the extractor enumerated it across all seven days, with notes reading
# "when a federal holiday falls on Monday". That is seven phantom Masses from
# one policy line - the same shape, so it takes the same handling.
_HOLY_DAY_RE = re.compile(
    r"\bholy\s?day|\b(?:federal|legal|civic|national|public)\s+holiday",
    re.IGNORECASE,
)
# ...but a parish's standing Saturday vigil is often *also* its Holy Day vigil,
# and the note then says both ("Vigil Mass; Vigil of Holy Day", "Weekday Mass;
# Holy Day"). That entry is a real weekly Mass carrying an extra label, so it
# must survive. Only a note that describes the Mass as Holy-Day-only is safe to
# drop.
_WEEKDAYS = frozenset({"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"})
_ORDINARY_MASS_RE = re.compile(
    r"vigil mass|weekday mass|daily mass|sunday mass|weekend mass|"
    r"regular(ly scheduled)? mass|usual mass",
    re.IGNORECASE,
)
# ...unless the ordinary words are *governed by* the Holy Day modifier rather
# than standing on their own. Sacred Heart Chapel prints "Solemnity / Holy Day
# Mass - Vigil Mass 7:00 pm", and the note "Holy Day Vigil Mass" contains the
# substring "vigil mass" while describing no weekly vigil at all: the parish
# has no Thursday Mass, and it was publishing one every week. Word order is
# what separates the two - in the genuine double label the ordinary word comes
# first ("Vigil Mass; Vigil of Holy Day"), so only a Holy Day modifier
# *preceding* the ordinary phrase, within the same clause, disqualifies it.
_HOLY_DAY_QUALIFIED_RE = re.compile(
    r"\b(?:holy\s?day|solemnity)\b[^.;]{0,24}?\b"
    r"(?:vigil|weekday|daily|sunday|weekend|regular(?:ly scheduled)?|usual)\s+mass",
    re.IGNORECASE,
)


def _has_independent_ordinary_label(note: str) -> bool:
    """True when the note calls this an ordinary Mass in its own right."""
    return bool(_ORDINARY_MASS_RE.search(_HOLY_DAY_QUALIFIED_RE.sub(" ", note)))

# Adoration tied to a season or to the Triduum, which the schema cannot encode.
# `MassTime` has `mass_date` for a one-off; `AdorationTime` has nothing - so a
# Holy Thursday slot is stored as a recurring weekly Thursday and republished
# every Thursday of the year. Deliberately does NOT match "First Friday" or
# "First Saturday": those recur genuinely, and though the schema encodes them
# just as poorly, they are a different problem (a monthly slot published
# weekly), not stale data.
_SEASONAL_ADORATION_RE = re.compile(
    r"holy\s?thursday|good\s?friday|holy\s?saturday|maundy|triduum|holy\s?week|"
    r"easter\s?vigil|palm\s?sunday|(mass of the )?(lord.s|last)\s?supper|"
    r"\brepository\b|\blent(en)?\b|\badvent\b|ash\s?wednesday|"
    r"forty\s?hours|\b40\s?hours\b|corpus\s?christi|divine\s?mercy\s?sunday|"
    r"\bchristmas\b|\beaster\b",
    re.IGNORECASE,
)

# Markers that a dated Mass really is a one-off rather than the weekly Mass
# restated under a date heading.
_DISTINCT_MASS_RE = re.compile(
    r"\boutdoor\b|\bpark\b|\bfestival\b|\bpicnic\b|\bdedication\b|\bcentennial\b|"
    r"\banniversar|\bbishop\b|\bordination\b|\bjubilee\b|\bgraduation\b",
    re.IGNORECASE,
)

# Note keyword -> value for the structured `language` field. Ordered: first
# match wins, so bilingual/multi-language phrasings precede the singles.
LANGUAGE_KEYWORDS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"english\s*(&|and|/)\s*spanish", re.IGNORECASE), "English & Spanish"),
    (re.compile(r"english\s*(&|and|/)\s*italian", re.IGNORECASE), "English & Italian"),
    (re.compile(r"english\s*(&|and|/)\s*polish", re.IGNORECASE), "English & Polish"),
    (re.compile(r"\bbi-?lingual\b", re.IGNORECASE), "Bilingual"),
    (re.compile(r"\bspanish\b|\bespa\w*ol\b", re.IGNORECASE), "Spanish"),
    (re.compile(r"\bpolish\b", re.IGNORECASE), "Polish"),
    (re.compile(r"\blatin\b", re.IGNORECASE), "Latin"),
    (re.compile(r"\bslovenian\b", re.IGNORECASE), "Slovenian"),
    (re.compile(r"\bslovak\b", re.IGNORECASE), "Slovak"),
    (re.compile(r"\bcroatian\b", re.IGNORECASE), "Croatian"),
    (re.compile(r"\bhungarian\b", re.IGNORECASE), "Hungarian"),
    (re.compile(r"\bvietnamese\b", re.IGNORECASE), "Vietnamese"),
    (re.compile(r"\bkorean\b", re.IGNORECASE), "Korean"),
    (re.compile(r"\bitalian\b", re.IGNORECASE), "Italian"),
]


@dataclass
class SanitizeReport:
    """Findings split by who needs to act on them.

    `repairs` are unambiguous fixes already applied — informational, they go in
    the extraction log. `flags` need a human to look at the bulletin, so they
    become warnings and land in the Notion Issue Log.
    """

    repairs: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def repair(self, msg: str) -> None:
        self.repairs.append(msg)

    def flag(self, msg: str) -> None:
        self.flags.append(msg)

    def extend(self, other: "SanitizeReport", prefix: str = "") -> None:
        self.repairs.extend(prefix + m for m in other.repairs)
        self.flags.extend(prefix + m for m in other.flags)


def _merge_notes(*notes: str | None) -> str | None:
    """Join distinct notes with '; ', preserving order and dropping blanks.

    Distinct means per CLAUSE and ignoring case. Comparing whole notes let a
    merged note grow by one clause every time it met a differently-cased twin:
    `1905`'s "First Friday (only)" plus a stated "First Friday (ONLY)" became
    "First Friday (only); First Friday (ONLY)", then gained a third copy on the
    next `notion_fixes` pass, and `olg-m` published "or by appointment; Or by
    appointment". The first spelling wins.

    A note with nothing dropped is kept verbatim - never re-split and
    re-joined - because a single note may carry its own ';' ("celebrated in
    the Parish Center Chapel; when school is in session ...") and v2.5.21
    showed that normalising every note a pass merely reads damages them all.
    """
    seen: list[str] = []
    keys: set[str] = set()
    for n in notes:
        n = (n or "").strip()
        if not n:
            continue
        clauses = [c.strip() for c in n.split(";") if c.strip()]
        kept = []
        for c in clauses:
            if c.casefold() not in keys:
                keys.add(c.casefold())
                kept.append(c)
        if len(kept) == len(clauses):
            seen.append(n)
        elif kept:
            seen.append("; ".join(kept))
    return "; ".join(seen) or None


def _minutes_between(start: int, end: int) -> int:
    """Length of a same-day HHMM slot, in minutes."""
    return (end // 100 * 60 + end % 100) - (start // 100 * 60 + start % 100)


def _clean_ranges(
    items: list[ConfessionTime] | list[AdorationTime],
    label: str,
    report: SanitizeReport,
) -> list:
    """Normalize, deduplicate and merge a list of start/end slots.

    `end_time` is optional: None means the bulletin stated a start and no end.
    Every check below either skips those or handles them explicitly - a slot
    with no end has nothing to compare against.
    """
    cleaned: list = []

    for item in items:
        if item.end_time is not None and item.end_time in MIDNIGHT_SENTINELS:
            report.repair(
                f"{label}: repaired bogus end time {item.end_time} on "
                f"{item.day.value} -> midnight (00:00 next day)"
            )
            item.end_time = 0
            item.end_next_day = True

        # start == end == 0 is the model's way of saying "time not specified".
        # It reads downstream as a real midnight slot, so drop it. A genuinely
        # covered day is 00:00-00:00 with end_next_day set, and is kept.
        if item.start_time == 0 and item.end_time == 0 and not item.end_next_day:
            report.repair(
                f"{label}: dropped {item.day.value} slot with unspecified time"
                f"{' - ' + item.notes if item.notes else ''}"
            )
            continue

        # An end repeating the start is how the model used to say "no end
        # stated". That collides with a real 24-hour span (same endpoints,
        # end_next_day set), so normalize it to the unambiguous encoding.
        if (
            item.end_time == item.start_time
            and not item.end_next_day
            and item.start_time != 0
        ):
            report.repair(
                f"{label}: {item.day.value} {item.start_time:04d} repeats its start "
                "as its end - recorded as having no stated end time"
            )
            item.end_time = None

        # A slot that ends before it starts crosses midnight by definition.
        if (
            item.end_time is not None
            and item.end_time < item.start_time
            and not item.end_next_day
        ):
            report.repair(
                f"{label}: {item.day.value} {item.start_time:04d}-{item.end_time:04d} "
                "ends before it starts - marked as crossing midnight"
            )
            item.end_next_day = True

        cleaned.append(item)

    return _dedupe_ranges(cleaned, label, report)


def _dedupe_ranges(items: list, label: str, report: SanitizeReport) -> list:
    """Collapse exact duplicates, then fold appointment-style addenda in.

    Two slots at the same (day, start) that differ only by "also by appointment"
    are one slot with a longer note, not two slots.
    """
    by_key: dict[tuple, ConfessionTime | AdorationTime] = {}
    for item in items:
        # The date is part of the key: Holy Family Stow's four dated Advent
        # Wednesdays at 17:30-18:25 are four slots, not one.
        key = (item.day, item.start_time, item.end_time, item.end_next_day,
               getattr(item, "mass_date", None))
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
        else:
            existing.notes = _merge_notes(existing.notes, item.notes)
            report.repair(
                f"{label}: merged duplicate {item.day.value} "
                f"{item.start_time:04d} slot"
            )

    # Second pass: same (day, start), different end, one of them an
    # appointment-style addendum. Keep the widest window, merge the notes.
    by_start: dict[tuple, ConfessionTime | AdorationTime] = {}
    merged: list = []
    for item in by_key.values():
        key = (item.day, item.start_time, getattr(item, "mass_date", None))
        prev = by_start.get(key)
        if prev is None:
            by_start[key] = item
            merged.append(item)
            continue

        notes_pair = (prev.notes or "", item.notes or "")

        # Same (day, start), one with a stated end and one without. The
        # bulletin printed the same slot in two places — a schedule box giving
        # "5:00-5:25 pm" and a "this week" listing giving only "5:00 pm
        # Confession". The open-ended one adds nothing, so keep the end.
        if (prev.end_time is None) != (item.end_time is None):
            prev.notes = _merge_notes(*notes_pair)
            if prev.end_time is None:
                prev.end_time = item.end_time
                prev.end_next_day = item.end_next_day
            report.repair(
                f"{label}: merged open-ended duplicate of {item.day.value} "
                f"{item.start_time:04d} into the slot that states an end"
            )
            continue

        if any(_APPOINTMENT_RE.search(n) for n in notes_pair):
            prev.notes = _merge_notes(*notes_pair)
            # Keep the widest window. With one end unknown there is no widest,
            # so a stated end wins over None rather than being discarded by it.
            ends = [e for e in (prev.end_time, item.end_time) if e is not None]
            prev.end_time = max(ends) if ends else None
            report.repair(
                f"{label}: merged appointment addendum into {item.day.value} "
                f"{item.start_time:04d} slot"
            )
        else:
            merged.append(item)

    return merged


def _drop_suspended(items: list, label: str, report: SanitizeReport) -> list:
    """Drop slots whose own note says they are not currently held."""
    kept = []
    for item in items:
        if _SUSPENDED_RE.search(item.notes or ""):
            start = getattr(item, "time", None)
            if start is None:
                start = item.start_time
            report.repair(
                f"{label}: dropped suspended slot ({item.day.value} {start:04d} - {item.notes})"
            )
            continue
        kept.append(item)
    return kept


def _clean_masses(masses: list[MassTime], report: SanitizeReport) -> list[MassTime]:
    """Drop non-Masses, backfill language, dedupe, and flag suspicious entries."""
    kept: list[MassTime] = []

    for mass in masses:
        notes = mass.notes or ""

        # A cancellation is not a Mass. The model sometimes encodes "No Mass on
        # Friday" as a Mass entry whose note says it doesn't happen.
        if _CANCELLED_RE.search(notes):
            report.repair(
                f"mass: dropped cancellation encoded as a Mass "
                f"({mass.day.value} {mass.time:04d} - {notes})"
            )
            continue

        if mass.time == 0 and not re.search(r"midnight", notes, re.IGNORECASE):
            report.repair(
                f"mass: dropped {mass.day.value} 00:00 entry with no midnight-Mass "
                f"evidence{' - ' + notes if notes else ''}"
            )
            continue

        _move_midnight_mass(mass, report)

        # A dated Mass's `day` is its date's weekday, as for confessions
        # (`_align_dated_days`). The 12-05 run labelled 41 Christmas / New
        # Year entries with another year's weekdays ("Saturday" Dec 24 is
        # 2022's), and the app labels the Christmas card by `day`. Before
        # dedupe, whose key includes the day.
        if mass.mass_date is not None:
            weekday = DayOfWeek(mass.mass_date.strftime("%A"))
            if mass.day != weekday:
                report.repair(
                    f"mass: {mass.mass_date} {mass.time:04d} was labelled "
                    f"{mass.day.value} - set to {weekday.value}, the date's "
                    "weekday"
                )
                mass.day = weekday

        # Backfill the structured language field from the note.
        if not mass.language and notes:
            for pattern, language in LANGUAGE_KEYWORDS:
                if pattern.search(notes):
                    mass.language = language
                    report.repair(
                        f"mass: {mass.day.value} {mass.time:04d} language "
                        f"backfilled from notes -> {language}"
                    )
                    break

        # A vigil is by definition an evening Mass; a morning one is an AM/PM
        # flip. Not auto-repaired: the note may be referring to some *other*
        # Mass ("see Saturday Vigil at 4:30pm" on a Friday morning entry).
        if _VIGIL_RE.search(notes) and mass.time < 1200:
            report.flag(
                f"mass: {mass.day.value} {mass.time:04d} is described as a vigil "
                "but is a morning time - possible AM/PM error"
            )

        kept.append(mass)

    return _dedupe_masses(kept, report)


# Eves whose night Mass a bulletin dates by the evening it begins: "Thursday,
# December 24 ... Midnight". 00:00 on the 24th is the night of the 23rd, which
# no parish means. Only these two: on any other date nothing says which night
# a 00:00 belongs to.
_MIDNIGHT_EVES = {(12, 24), (12, 31)}


def _move_midnight_mass(mass: MassTime, report: "SanitizeReport") -> None:
    """Move a Midnight Mass dated Dec 24 (or Dec 31) at 00:00 to the next day.

    The 2026-11-28 run stored three Christmas Midnight Masses as 2026-12-24
    00:00 (`0242`, `1236`, `sfds-a`): a day early, and outside the app's
    Christmas window (`_is_christmas_mass`: Dec 24 from noon, or Dec 25), so
    the one Mass people look for that night was not on the Christmas card.
    `day` follows the date, since the app labels by `day` and matches on
    the date.
    """
    d = mass.mass_date
    if d is None or mass.time != 0 or (d.month, d.day) not in _MIDNIGHT_EVES:
        return
    moved = d + timedelta(days=1)
    report.repair(
        f"mass: Midnight Mass dated {d} 00:00 (the night before) -> {moved} "
        "00:00"
    )
    mass.mass_date = moved
    mass.day = DayOfWeek(moved.strftime("%A"))


def _is_christmas_mass(mass: MassTime) -> bool:
    """A dated Mass of Christmas: Dec 24 from noon (the vigil and the night),
    or any time on Dec 25. Dec 24 *morning* is an Advent weekday - a dated
    08:30 there really is the daily Mass restated, and stays droppable.
    Mirrors `isChristmasMass` in the app's lib/utils/christmas.dart."""
    d = mass.mass_date
    if d is None or d.month != 12:
        return False
    return d.day == 25 or (d.day == 24 and mass.time >= 1200)


def _dedupe_masses(masses: list[MassTime], report: SanitizeReport) -> list[MassTime]:
    """Collapse exact duplicates and dated Masses that restate a recurring one."""
    from utils.monthly_recurrence import derive_ordinal  # local: keeps import light

    def _includes(m: MassTime) -> bool:
        d = derive_ordinal(m.day.value, m.notes) if m.mass_date is None else None
        return bool(d) and "excluded_weeks" not in d

    by_key: dict[tuple, MassTime] = {}
    weekly_seen: set[tuple] = set()   # keys where a plain (non-monthly) entry exists
    monthly_seen: set[tuple] = set()  # keys where a monthly-inclusion entry exists
    # Each entry's OWN note, before merging rewrites the survivor's.
    plain_notes: dict[tuple, list[str]] = {}
    for mass in masses:
        key = (mass.day, mass.time, mass.language, mass.mass_date)
        if _includes(mass):
            monthly_seen.add(key)
        else:
            weekly_seen.add(key)
            if mass.notes:
                plain_notes.setdefault(key, []).append(mass.notes)
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = mass
        else:
            existing.notes = _merge_notes(existing.notes, mass.notes)
            report.repair(
                f"mass: merged duplicate {mass.day.value} {mass.time:04d} entry"
            )

    # A plain entry and a monthly-inclusion entry at the same slot is a weekly
    # Mass plus something added to it once a month - ss-c, 2026-10-03: the
    # masthead's Monday-Friday 6:30 pm and "1st Friday Mass & Benediction:
    # 6:30pm" merged into one Friday 18:30 whose note derived weeks_of_month
    # [1], hiding the weekly Mass three Fridays in four. The slot is weekly, so
    # the inclusion note goes. Exclusions ("Except on First Fridays") describe
    # the weekly slot correctly and are left alone.
    for key in weekly_seen & monthly_seen:
        mass = by_key[key]
        kept_notes = plain_notes.get(key, [])
        mass.notes = _merge_notes(*kept_notes) if kept_notes else None
        report.repair(
            f"mass: {mass.day.value} {mass.time:04d} is weekly - dropped the "
            "monthly note merged onto it (an addition to the weekly Mass, not "
            "its recurrence)"
        )

    result = list(by_key.values())
    # Each recurring slot with its monthly rule, if its note states one: a
    # dated Mass restates a slot only on a date the slot actually occurs.
    # 2026-12-12: `ss-c`'s First Saturday 09:30 dropped its St. Stephen feast
    # Mass, Saturday Dec 26 09:30, which is the fourth Saturday.
    recurring: dict[tuple, list] = {}
    for m in result:
        if m.mass_date is None:
            recurring.setdefault((m.day, m.time), []).append(
                derive_ordinal(m.day.value, m.notes)
            )

    # A dated Mass at the same day/time as a recurring one is only a real
    # one-off if something about it differs — a different venue, an outdoor
    # setting, a special celebration. Otherwise it is the weekly Mass restated
    # under a date heading, and the app would show it twice.
    #
    # Christmas is exempt (`_is_christmas_mass`): there the dated list IS the
    # day's schedule. The app shows a parish's Christmas Masses on their own
    # card and lets them displace its weekly Masses on Dec 25, so a Christmas
    # Day 08:30 dropped here for matching the weekly Friday 08:30 would vanish
    # from the app entirely rather than appear twice.
    #
    # So are Holy Days of obligation and their vigils (`holy_day_of_dated_mass`),
    # for a reason that only shows in a holiday week. 2026-12-05 (Immaculate
    # Conception): the model also emitted the Dec 8 Masses as weekly Tuesday
    # ones, this rule dropped each dated copy as their restatement, and then
    # the holiday hold rightly declined the weekly Tuesday change - so on five
    # rows the Holy Day Masses vanished from both lists. The dated copy is the
    # only one the hold lets through, so it has to survive here. Cost: a parish
    # whose daily 08:00 is also a Holy Day Mass lists it once more, as a dated
    # Mass in the app's Upcoming section - which is true.
    kept: list[MassTime] = []
    for mass in result:
        if (
            mass.mass_date is not None
            and any(
                occurs_on(rule, mass.mass_date)
                for rule in recurring.get((mass.day, mass.time), ())
            )
            and not _DISTINCT_MASS_RE.search(mass.notes or "")
            and not _is_christmas_mass(mass)
            and not holy_day_of_dated_mass(mass.mass_date, mass.time)
        ):
            report.repair(
                f"mass: dropped dated Mass {mass.mass_date} {mass.day.value} "
                f"{mass.time:04d} - restates the recurring weekly Mass"
            )
            continue
        kept.append(mass)

    return kept


def _check_adoration(
    site: SiteInfo, report: SanitizeReport, verified_perpetual: bool = False
) -> None:
    """Flag is_perpetual claims the schedule itself contradicts.

    `is_perpetual` means "24/7 chapel" and is independent of `times`. It is
    never auto-cleared: only the bulletin can settle it. Parishes listed in
    VERIFIED_PERPETUAL_PARISHES have been checked by hand and are exempt.
    """
    adoration = site.adoration
    if not adoration.is_perpetual or verified_perpetual:
        return

    if not adoration.times:
        report.flag(
            "adoration: flagged perpetual with no hours listed - verify it is "
            "really a 24/7 chapel"
        )
    elif any(_CLOSED_RE.search(t.notes or "") for t in adoration.times):
        report.flag(
            "adoration: flagged perpetual but a note describes closures - "
            "is_perpetual is probably wrong"
        )
    elif len(adoration.times) < 7:
        report.flag(
            f"adoration: flagged perpetual but only {len(adoration.times)} time "
            "slot(s) listed - verify"
        )


def _drop_coverage_hours(site: SiteInfo, report: SanitizeReport) -> None:
    """Drop adoration slots that are really a request for adorers.

    A perpetual chapel appealing for volunteers prints the hours it is thinly
    covered. Read as a schedule those hours invert the truth: a 24/7 chapel
    ends up advertising adoration *only* at 4 AM Monday and 10 AM Friday.

    Coverage hours are only safe to drop when we independently know when
    adoration actually happens, or when there is no schedule to lose:

    - a perpetual chapel — `is_perpetual` already says "always", so an
      enumerated hour is redundant;
    - a listing that also carries a covered day (`0->0` with `end_next_day`),
      which is how continuous multi-day adoration is encoded. St. Edward runs
      Thursday-Sunday and prints the hours it is short-handed *within* that
      span; the span is the schedule and the appeal is noise inside it;
    - a listing that is *entirely* coverage requests — the bulletin printed an
      appeal and no schedule at all.

    Anything else is left alone. A real schedule that annotates one hour
    "adorers needed for 3 PM" keeps every slot, because there the bulletin is
    telling us both when adoration happens and where it is short-handed.
    """
    adoration = site.adoration
    if not adoration.times:
        return

    coverage = [t for t in adoration.times if _COVERAGE_RE.search(t.notes or "")]
    if not coverage:
        return

    covered_day = any(
        t.start_time == 0 and t.end_time == 0 and t.end_next_day
        for t in adoration.times
    )
    if adoration.is_perpetual:
        keep = [t for t in adoration.times if t not in coverage]
        where = "at a perpetual chapel"
    elif covered_day:
        keep = [t for t in adoration.times if t not in coverage]
        where = "inside a continuously covered day"
    elif len(coverage) == len(adoration.times):
        keep = []
        where = "that were the entire adoration listing"
    else:
        return  # a real schedule with a shortfall noted on some hours

    dropped = len(adoration.times) - len(keep)
    adoration.times = keep
    report.repair(
        f"adoration: dropped {dropped} slot(s) {where} whose notes describe hours "
        "needing adorers - a staffing appeal, not the schedule"
    )


def _drop_clauses_where(
    note: str | None,
    drop,
    segment_re: re.Pattern = _NOTE_SEGMENT_RE,
) -> str | None:
    """Remove the parts of a note for which `drop(segment)` is true.

    Parentheticals are considered first, then sentences and clauses, because a
    note is usually a real fact with an aside bolted on in brackets. Returns
    None if nothing publishable survives.
    """
    if not note:
        return note

    text = _NOTE_PAREN_RE.sub(lambda m: "" if drop(m.group()) else m.group(), note)
    kept, dropped_any = [], text != note
    for seg in segment_re.findall(text):
        if not seg.strip(" .;,"):
            continue
        if drop(seg):
            dropped_any = True
        else:
            kept.append(seg.strip())

    # Reassembly normalises whitespace, so a note that loses nothing must be
    # returned verbatim - otherwise every note it merely inspects comes back
    # subtly rewritten ("Vigil Mass (Eng.)" -> "Vigil Mass (Eng. )").
    if not dropped_any:
        return note
    if not kept:
        return None
    out = re.sub(r"\s+", " ", " ".join(kept)).strip()
    # A surviving clause can start with the conjunction that joined it to the
    # one just removed ("…, and by appointment" -> "by appointment").
    out = re.sub(r"^(?:and|or|also|but)\s+", "", out, flags=re.IGNORECASE)
    return out.strip(" ;,-").rstrip(";,") or None


def _drop_clauses(note: str | None, pattern: re.Pattern) -> str | None:
    """Remove the parts of a note that match `pattern`, keeping the rest."""
    if not note or not pattern.search(note):
        return note
    return _drop_clauses_where(note, lambda seg: bool(pattern.search(seg)))


def _scrub_note(note: str | None) -> str | None:
    """Strip extraction commentary from a note, keeping the publishable part.

    "After Mass (start time estimated ~30 minutes after Mass)." keeps "After
    Mass". A note that is entirely commentary becomes None.
    """
    return _drop_clauses(note, _META_NOTE_RE)


def _strip_urls(note: str | None) -> str | None:
    """Remove any URL from a note, keeping the sentence it was bolted onto.

    "or by appointment: koalendar.com/e/frjps" -> "or by appointment".
    """
    if not note or not _URL_RE.search(note):
        return note
    out = _URL_RE.sub("", note)
    previous = None
    while previous != out:  # a trailing "at" can hide behind trailing punctuation
        previous = out
        out = _URL_DANGLE_RE.sub("", out.strip()).strip()
    out = re.sub(r"\s+", " ", out).strip(" ;,-–—:")
    return out or None


def _scrub_note_urls(site: SiteInfo, report: SanitizeReport) -> None:
    """Strip URLs from every published `notes` field."""
    stripped = 0
    for item in (
        list(site.mass_times)
        + list(site.confession_times)
        + list(site.adoration.times)
    ):
        cleaned = _strip_urls(item.notes)
        if cleaned != item.notes:
            item.notes = cleaned
            stripped += 1
    if stripped:
        report.repair(f"notes: removed a URL from {stripped} note(s)")


def _slot_refs(text: str) -> set[tuple[str, int]]:
    """(weekday, 24hr time) pairs a note names, e.g. "Thursday ... 19:00"."""
    refs: set[tuple[str, int]] = set()
    for day in _NOTE_WEEKDAY_RE.finditer(text):
        if _ORDINAL_BEFORE_RE.search(text[: day.start()]):
            continue
        window = text[day.end(): day.end() + _NOTE_REF_WINDOW]
        for m in _NOTE_TIME_RE.finditer(window):
            hour, minute, meridiem = (
                (int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower())
                if m.group(1)
                else (int(m.group(4)), 0, (m.group(5) or "").lower())
            )
            if meridiem.startswith("p") and hour < 12:
                hour += 12
            elif meridiem.startswith("a") and hour == 12:
                hour = 0
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                refs.add((day.group(1).capitalize(), hour * 100 + minute))
    return refs


def _drop_duplicate_slot_notes(entries: list, label: str, report: SanitizeReport) -> None:
    """Remove a clause that describes a slot which is already its own entry.

    St. Columbkille's bulletin prints one sentence covering two slots -
    "Saturday, 2:30-3:45 PM, the Thursday before the First Friday 7:00-8:00 PM
    and by appointment". The extractor correctly emits two slots (v2.5.4) but
    copies the whole sentence into each, so the Saturday card in the app
    describes a Thursday slot listed right above it.

    Guarded two ways, because a note naming another day is often legitimate
    context rather than a duplicate:

    - the clause must name a (day, time) that exists as *another* entry here,
      so an offering the parish only mentions in prose is never touched;
    - and it must NOT name this entry's own weekday. Our Lady of the Most Holy
      Rosary's covered-day adoration is noted "Continuation of Monday 9:00am -
      Tuesday 8:00am perpetual slot" on its Tuesday 00:00 entry: it names
      another slot, but it is explaining this one's overnight span.
    """
    slots = {
        (e.day.value, getattr(e, "time", None) or getattr(e, "start_time", None))
        for e in entries
    }
    changed = 0
    for entry in entries:
        if not entry.notes:
            continue
        own_time = getattr(entry, "time", None) or getattr(entry, "start_time", None)
        own_day = entry.day.value

        def drop(segment: str, _day=own_day, _time=own_time) -> bool:
            if re.search(rf"\b{_day}s?\b", segment, re.IGNORECASE):
                return False
            return any(
                ref in slots and ref != (_day, _time) for ref in _slot_refs(segment)
            )

        cleaned = _drop_clauses_where(entry.notes, drop, _NOTE_CLAUSE_RE)
        if cleaned != entry.notes:
            report.repair(
                f"{label}: {own_day} {own_time:04d} note described another "
                f"listed slot; removed that clause"
            )
            entry.notes = cleaned
            changed += 1


def _scrub_meta_notes(site: SiteInfo, report: SanitizeReport) -> None:
    """Remove extraction commentary from every published `notes` field.

    `notes` renders in the app beneath the parish's own name; `extraction_notes`
    is the internal channel and is never published. The prompt now says so, but
    a prompt rule is not enforcement - St. Eugene published "(day not
    specified); see extraction_notes." to end users for months.
    """
    scrubbed = 0
    for item in (
        list(site.mass_times)
        + list(site.confession_times)
        + list(site.adoration.times)
    ):
        cleaned = _scrub_note(item.notes)
        if cleaned != item.notes:
            item.notes = cleaned
            scrubbed += 1
    if scrubbed:
        report.repair(
            f"notes: scrubbed extraction commentary from {scrubbed} published "
            "note(s) - that text belongs in extraction_notes"
        )


def _drop_undated_holy_day_masses(
    masses: list[MassTime], report: SanitizeReport
) -> list[MassTime]:
    """Drop recurring Masses that are really the parish's Holy Day policy.

    Bulletins print a standing line - "Holy Days of Obligation: 8:15 am, 11:15
    am, 6:45 pm" - with no date, because the date changes every year. It is not
    a weekly Mass, but `mass_date` is the only way to say "one specific day",
    so an extractor that keeps the line has to invent a weekday for it. It
    picks one arbitrarily, and the parish then advertises three Masses every
    Thursday that nobody celebrates.

    Only *undated* entries are dropped. A Holy Day Mass that carries a
    `mass_date` is a real dated Mass (the Assumption on Aug 15) and is correct
    as-is - that is exactly what the extractor should be producing instead.
    """
    # Weekdays on which each time is offered as a plain recurring Mass. A Holy
    # Day entry landing on a time the parish already says it offers most
    # weekdays is very likely the daily Mass with the Holy Day label merged
    # onto it - `_dedupe_masses` merges on (day, time, language, mass_date) and
    # joins the notes, so the plain entry's empty note loses to the Holy Day
    # one and the only surviving evidence is the label. St. Eugene's Monday
    # 11:00 is exactly this: its own GPT log reads "merged duplicate Monday
    # 1100 entry", and dropping it would have deleted a real daily Mass.
    plain_weekdays: dict[int, set[str]] = {}
    plain_slots: set[tuple[str, int]] = set()
    for mass in masses:
        if mass.mass_date is None and not _HOLY_DAY_RE.search(mass.notes or ""):
            plain_slots.add((mass.day.value, mass.time))
            if mass.day.value in _WEEKDAYS:
                plain_weekdays.setdefault(mass.time, set()).add(mass.day.value)

    kept, dropped, ambiguous = [], [], []
    for mass in masses:
        note = mass.notes or ""
        if mass.mass_date is not None or not _HOLY_DAY_RE.search(note):
            kept.append(mass)
            continue

        if _has_independent_ordinary_label(note):
            # Doubles as a real weekly Mass - keep it, but say so, because the
            # extractor conflated two schedules into one entry.
            kept.append(mass)
            ambiguous.append((mass, "is labelled both a regular Mass and a Holy Day Mass"))
        elif (mass.day.value, mass.time) in plain_slots:
            # The plain daily Mass is still here as its own entry, so this is
            # just the Holy Day listing restating it. Drop the copy; the real
            # one survives untouched. (Only reachable before dedupe runs.)
            dropped.append(mass)
        elif len(plain_weekdays.get(mass.time, set()) - {mass.day.value}) >= 2:
            # Keeping it means calling it the daily Mass, so the Holy Day label
            # has to go with that decision - leaving it would publish "Holy Day
            # schedule lists 11:00 AM & 7:00 PM" under an ordinary Monday Mass.
            mass.notes = _drop_clauses(mass.notes, _HOLY_DAY_RE)
            kept.append(mass)
            ambiguous.append(
                (mass, "carries a Holy Day label but matches this parish's daily "
                       "Mass time on other weekdays, so it may be the daily Mass "
                       "with the label merged in")
            )
        else:
            dropped.append(mass)

    for mass, why in ambiguous:
        report.flag(
            f"mass: {mass.day.value} {mass.time:04d} {why}; kept as recurring. "
            "Confirm the parish really offers it every week"
        )

    if dropped:
        shown = ", ".join(f"{m.day.value} {m.time:04d}" for m in dropped)
        report.repair(
            f"mass: dropped {len(dropped)} undated Holy Day entr(y/ies) ({shown}) - "
            "a Holy Day schedule with no date is a standing policy, not a weekly "
            "Mass, and was being published on an arbitrary weekday"
        )
    return kept


def _drop_seasonal_adoration(site: SiteInfo, report: SanitizeReport) -> None:
    """Drop adoration slots that only happen in one season or on one feast.

    `AdorationTime` has no `mass_date` and no season field, so a Holy Thursday
    slot can only be stored as a recurring weekly Thursday - and is then
    republished every Thursday of the year. Nineteen parishes in the diocese
    were advertising their Holy Thursday 2026 adoration as their standing
    schedule, and because `UPDATE_ADORATION = False` no ordinary run would ever
    have corrected it.

    The guard matches `_drop_coverage_hours`: only drop when there is no real
    schedule to lose - a perpetual chapel, or a listing that is *entirely*
    seasonal. A mixed listing (a genuine weekly Holy Hour plus a Lenten extra)
    is flagged instead, because dropping into a live schedule on a note match
    is how a good slot gets deleted.
    """
    adoration = site.adoration
    if not adoration.times:
        return

    seasonal = [t for t in adoration.times if _SEASONAL_ADORATION_RE.search(t.notes or "")]
    if not seasonal:
        return

    if adoration.is_perpetual:
        where = "at a perpetual chapel"
    elif len(seasonal) == len(adoration.times):
        where = "that were the entire adoration listing"
    else:
        report.flag(
            f"adoration: {len(seasonal)} of {len(adoration.times)} slot(s) are "
            "described as seasonal or Triduum-only but sit alongside a real "
            "schedule - adoration has no way to encode a season, so these will "
            "publish year-round. Verify against the bulletin"
        )
        return

    adoration.times = [t for t in adoration.times if t not in seasonal]
    report.repair(
        f"adoration: dropped {len(seasonal)} seasonal/Triduum slot(s) {where} - "
        "adoration has no date or season encoding, so they were being published "
        "every week of the year"
    )


def _cross_check_mass_references(site: SiteInfo, report: SanitizeReport) -> None:
    """Flag confession/adoration notes that key off a Mass the site lacks.

    "Adoration one hour before the 8:00 AM Mass" on a day with no 8:00 AM Mass
    means either the Mass list is incomplete or another parish's block bled in
    from a shared bulletin.
    """
    mass_times = {(m.day, m.time) for m in site.mass_times}
    if not mass_times:
        return

    ref = re.compile(r"(\d{1,2})[:.](\d{2})\s*([ap])\.?m\.?\s+mass", re.IGNORECASE)
    slots: Iterable = [*site.confession_times, *site.adoration.times]
    for slot in slots:
        match = ref.search(slot.notes or "")
        if not match:
            continue
        hour, minute = int(match.group(1)), int(match.group(2))
        meridiem = match.group(3).lower()
        if meridiem == "p" and hour != 12:
            hour += 12
        elif meridiem == "a" and hour == 12:
            hour = 0
        if (slot.day, hour * 100 + minute) not in mass_times:
            report.flag(
                f"{slot.day.value} note references a {match.group(0)} that is not "
                "in this site's Mass list - missing Masses or cross-site bleed"
            )


def _fold_appointment_only(items: list, label: str, report: SanitizeReport) -> list:
    """Drop slots that are really just "…and by appointment", keeping the note.

    A bulletin's "Saturday 2:30-3:45 PM … and by appointment" is two facts: a
    scheduled window, and a standing availability with no day or time. When the
    model emits the availability as its own slot it has to invent both, so the
    entry is a fabricated time wearing a real note.

    Deliberately narrow: only a slot whose note *opens* with appointment
    language, that states no end, and that is not the only slot left. A real
    window annotated "or by appointment" keeps its stated end and is untouched.

    Standing slots only (v2.5.44). A dated penance service is neither a
    candidate nor a survivor, and does not count toward "not the only slot
    left": `0241`'s one standing slot is "Saturday 3:00 PM, or by appointment"
    with no end, and the first cut, counting its two dated Advent services,
    folded that real Saturday confession away into them.
    """
    standing = [i for i in items if getattr(i, "mass_date", None) is None]
    if len(standing) < 2:
        return items

    keep, folded = [], []
    for item in standing:
        if (
            item.end_time is None
            and item.notes
            and _APPOINTMENT_ONLY_RE.search(item.notes)
        ):
            folded.append(item)
        else:
            keep.append(item)

    if not keep:  # every slot looked like an addendum; trust the extraction
        return items

    for item in folded:
        for survivor in keep:
            survivor.notes = _merge_notes(survivor.notes, item.notes)
        report.repair(
            f"{label}: dropped {item.day.value} {item.start_time:04d} slot that was "
            f"only an appointment note - folded into the scheduled slots"
        )
    # Original order, so a no-op pass rewrites nothing.
    return [i for i in items if not any(i is f for f in folded)]


def _align_dated_days(items: list[ConfessionTime], report: SanitizeReport) -> None:
    """A dated confession's `day` is its date's weekday.

    The app labels an entry by `day` and decides whether it occurs by the
    date, so a mismatch shows "Tuesday" on a Wednesday service. The date is
    the stronger reading: a calendar cell or "Wed., Dec. 16" carries both, and
    the weekday is the half a model gets wrong.
    """
    for item in items:
        if item.mass_date is None:
            continue
        weekday = DayOfWeek(item.mass_date.strftime("%A"))
        if item.day != weekday:
            report.repair(
                f"confession: {item.mass_date} {item.start_time:04d} was labelled "
                f"{item.day.value} - set to {weekday.value}, the date's weekday"
            )
            item.day = weekday


# What makes a dated confession a real one-off rather than the standing slot
# printed under a date heading ("Saturday, December 5 ... 3:00 PM Confession").
_DISTINCT_CONFESSION_RE = re.compile(
    # Not "Advent": a same-window entry noted only with the season is the
    # standing slot in an Advent calendar.
    r"penance|communal|service|extra|additional|extended|"
    r"priests|confessors|day of|evening of|afternoon of|morning of",
    re.IGNORECASE,
)


def _drop_dated_restatements(
    items: list[ConfessionTime], report: SanitizeReport
) -> list[ConfessionTime]:
    """Drop a dated confession that is only the standing slot, dated.

    The confession side of `_dedupe_masses`' restatement rule. A parish
    calendar prints every Saturday's regular confession on its own date, so
    a model told to date one-offs dates those too, and the app would then
    show this Saturday's confession twice. A dated entry is kept when it
    starts at a different time from every weekly slot on that day, or its
    note names something more than the standing slot (a penance service,
    extra priests).

    The END does not count. A calendar cell usually prints only the start
    ("3:00 PM - Confession"), and the model then supplies an end of its own:
    `2492`'s Thursday-before-First-Friday came back as a dated Dec 31
    15:00-16:00 beside the standing 15:00-15:45 (2/2 runs). A genuinely
    longer window says so ("extended"), and is kept by the note.
    """
    standing = {(c.day, c.start_time) for c in items if c.mass_date is None}
    kept = []
    for item in items:
        if item.mass_date is not None and (item.day, item.start_time) in standing:
            if not _DISTINCT_CONFESSION_RE.search(item.notes or ""):
                report.repair(
                    f"confession: dropped dated {item.mass_date} {item.day.value} "
                    f"{item.start_time:04d} - restates the standing weekly slot"
                )
                continue
        kept.append(item)
    return kept


def _check_confession_spans(
    confessions: list[ConfessionTime], report: SanitizeReport
) -> None:
    """Flag confession windows long enough to suggest a misread time list.

    Parishes schedule confessions in short blocks, usually bracketing a Mass.
    A multi-hour window is occasionally real (a long Saturday afternoon), but
    it is also what "7:45 am & 11:30 am" turns into when the model reads an
    ampersand as a range — which is how the Cathedral of St. John came to
    advertise 3h45m of weekday confessions. Only the bulletin can tell the two
    apart, so this flags rather than repairs.
    """
    for item in confessions:
        # A dated entry is a penance service, and two hours is its normal
        # length; the misread-list failure this catches is a weekly shape.
        if item.end_time is None or item.end_next_day or item.mass_date:
            continue
        minutes = _minutes_between(item.start_time, item.end_time)
        if minutes < LONG_CONFESSION_MINUTES:
            continue
        report.flag(
            f"confession: {item.day.value} {item.start_time:04d}-{item.end_time:04d} "
            f"spans {minutes // 60}h{minutes % 60:02d}m - verify it is one window "
            "and not two separate times read as a range"
        )


def sanitize_extraction(
    extraction: BulletinExtraction, parish_id: str | None = None
) -> SanitizeReport:
    """Clean an extraction in place. Returns repairs made and issues to review.

    `parish_id` is only used to look up per-parish exemptions; omit it and
    every check applies.
    """
    combined = SanitizeReport()
    verified_perpetual = parish_id in VERIFIED_PERPETUAL_PARISHES

    for site in extraction.sites:
        prefix = f"[{site.site_name}] " if len(extraction.sites) > 1 else ""
        report = SanitizeReport()

        # Before _clean_masses, whose dedupe would otherwise merge a Holy Day
        # entry into the real Mass at the same (day, time) and leave the Holy
        # Day note as the only survivor - which is how 1734's genuine Monday
        # 11:00 daily Mass ended up labelled a Holy Day Mass.
        site.mass_times = _drop_suspended(site.mass_times, "mass", report)
        site.confession_times = _drop_suspended(site.confession_times, "confession", report)
        site.adoration.times = _drop_suspended(site.adoration.times, "adoration", report)
        site.mass_times = _drop_undated_holy_day_masses(site.mass_times, report)
        site.mass_times = _clean_masses(site.mass_times, report)
        # Before the dedupe, which keys on the day: two copies of one service
        # with different weekday labels would otherwise survive as two.
        _align_dated_days(site.confession_times, report)
        site.confession_times = _clean_ranges(
            site.confession_times, "confession", report
        )
        site.confession_times = _drop_dated_restatements(
            site.confession_times, report
        )
        site.confession_times = _fold_appointment_only(
            site.confession_times, "confession", report
        )
        _check_confession_spans(site.confession_times, report)
        site.adoration.times = _clean_ranges(site.adoration.times, "adoration", report)
        _drop_coverage_hours(site, report)
        _drop_seasonal_adoration(site, report)
        # Last of the content passes: it only rewrites `notes`, and the passes
        # above match on note text, so scrubbing earlier would hide a slot from
        # the check that is meant to catch it.
        _scrub_meta_notes(site, report)
        _scrub_note_urls(site, report)
        _drop_duplicate_slot_notes(site.mass_times, "mass", report)
        _drop_duplicate_slot_notes(site.confession_times, "confession", report)
        _drop_duplicate_slot_notes(site.adoration.times, "adoration", report)
        _check_adoration(site, report, verified_perpetual)
        _cross_check_mass_references(site, report)

        combined.extend(report, prefix)

    return combined
