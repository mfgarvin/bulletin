"""Keep a standing slot that the bulletin says is cancelled this week.

The failure this exists for is the largest single category of damage the
pipeline produces, and the holiday calendar can only see part of it.

v2.5.11 told the extractor that when the standing schedule box and the
day-by-day intentions listing disagree, the listing wins - which is right,
because the box states policy across the year and the listing states what is
actually celebrated this week. But on a week where a Mass is *suspended*, the
listing does not say "this Mass does not exist"; it prints the Mass's own time
with NO MASS written beside it:

    8:45 am .. at St. Patrick .................. NO MASS
    7:30 AM  No Morning Mass
    Thursday, September 17    No Mass
    11:30 am Mass: no Mass (Saint Ann Shrine)

The model reads that correctly, concludes there is no Mass, and omits the slot.
The pipeline then writes a schedule with a standing Mass permanently missing.
v2.5.26 handles the subset where a public holiday is the cause, by freezing the
displaced weekday. The 2026-09-12 run produced four more rows with no holiday
anywhere near them - two parishes whose priest was away for a fortnight, a
feast-day substitution, and a school Mass - so the calendar was never the
general answer.

**The bulletin states it directly, and for every cause.** So rather than infer
from a calendar, read the page: a stored slot that the new extraction dropped,
whose own time is still printed next to its own weekday AND next to a
cancellation phrase, is suspended - not retracted. It is restored with
`cancelled=True`, which is what the export and the app read.

Three properties worth stating, because each is a deliberate limit:

- **It only ever restores what was already stored.** Nothing here invents a
  slot, and a slot the parish has genuinely dropped disappears normally - the
  cancellation phrase has to be there, next to that slot's own time.
- **The flag re-derives every run and therefore expires by itself.** Next
  week's bulletin prints the Mass normally, the extraction emits it, and it is
  written with `cancelled` back at its default False. Nothing has to remember
  to clear it.
- **It refuses rather than guesses.** An unverifiable bulletin (an image-only
  scan) restores nothing, exactly as the v2.5.14 gate refuses to make absence
  claims about a document it cannot read.

**Four guards, and three of them were written by a diocese-wide sweep**
(2026-09-13, 150 rows with a usable text layer, run against that week's live
bulletins). The first cut passed a 13-row replay and still produced **7 false
positives out of 15 hits** at full scale. None of the three failures were
reachable at 13 rows, which is the argument for sweeping before trusting
anything that writes:

1. `no` matched inside a word. `5493` prints "8:30 am Mass: +Mark **Balza-no**
   10:30 am Mass" - the tail of a surname, a time and the word Mass, which read
   as "no 10:30 am mass" and cancelled three Sunday Masses at a parish that had
   cancelled nothing. Fixed with a word boundary.
2. A phrase naming a time was applied to slots at other times. `olp-cle`'s
   "there is no 5:30pm Mass" cancelled its Sunday 09:00 and 11:00. Now a time
   inside the phrase must match the slot (`_same_time`).
3. A standing exclusion read as a cancellation. `1714`'s masthead is "Daily
   Mass Monday, Tuesday, Wednesday, and Friday - 8:30 am [ no Mass on Thursday
   ]", and `1311`'s is "Tuesday & Friday - 9 am; no Mass on Monday, Wednesday &
   Thursday morning" - both describe a schedule that has never included those
   days, and both cancelled the Friday Mass printed beside them. Now a day
   named after the phrase must be the slot's own day.

Guard 3 requires the connector "on"/"for" and that is load-bearing: making it
optional swings the rule too far and rejects real cancellations, because in a
day-by-day listing the text after the phrase is simply the *next* entry.
`0240` prints "8:30 a.m. No Mass / Wednesday, September 16 ... 8:30 a.m. No
Mass", and an optional connector reads Wednesday as the day Monday's
cancellation applies to. A day qualifies a cancellation only when the sentence
says it does.

After all four: **8 hits across 150 rows, 0 false positives**, and every true
positive from the 13-row replay retained.

**Known limit.** A cancellation that names its day and then restates the time
afterwards - "no Mass on Thursday, September 17 at 8:30 am" - is refused,
because the intervening day label trips rule 2. Both shapes bulletins actually
use are handled ("no 8:30 Mass on Thursday" puts the time inside the phrase;
the listing form puts the day first), so this is a miss in the safe direction.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Optional

from schemas import SiteInfo
from utils.verify_changes import (
    Pairings,
    _CONTEXT_CHARS,
    _stored_confession_slots,
    _stored_mass_slots,
    _DAY_ABBREV,
)
from utils.verify_times import (
    MIN_TEXT_CHARS,
    _extract_text,
    _normalize,
    _renderings,
)

logger = logging.getLogger(__name__)

# The cancellation phrase sits on the same printed line as the time, but that
# line can be long - "8:45 am .. at St. Patrick .................. NO MASS" is
# about 50 characters end to end, and leader dots are common in these listings.
# Wider than _CONTEXT_CHARS for that reason; the weekday still has to be within
# the tighter window, so this does not loosen which slot we are talking about.
_CANCEL_CONTEXT_CHARS = 90

# How far back to look for the day header a time sits under. Much wider than
# the adjacency window, and that is not a loosening: the discrimination in rule
# 1 comes from taking the NEAREST preceding label, not from how far away it is,
# and every negative case below still fails on "nearest" alone. Searching too
# short a span is what actually breaks it - a real listing separates the header
# from the time with the day's readings, so `0134` prints "TUESDAY, 9/15: Our
# Lady of Sorrows (1 Cor 12:12-14 ... Jn 19:25-27) 7:30 AM No Morning Mass",
# about 110 characters, and a 90-character window finds no header at all and
# then falls through to the *following* day.
_DAY_SCOPE_CHARS = 400

# Deliberately narrow. "Cancelled" on its own is not accepted, because parish
# bulletins cancel picnics and meetings far more often than Masses, and a
# window this size will happily contain one. The phrase has to name the
# liturgy: "no (morning|evening|...) mass", "mass is cancelled", "no
# confessions". Spanish included because the bilingual bulletins print both
# ("Thursdays no Mass / no hay misa los jueves").
_CONFESSION_WORD_RE = re.compile(r"confession", re.IGNORECASE)

_CANCELLATION_RE = re.compile(
    r"""
      \b no \s* (?P<t1> \d{1,2} [:.]? \d{0,2} \s* (?:am|pm)? )? \s*
         (?: public | morning | evening | daily | weekday )? \s*
         (?: mass(?:es)? | confession(?:s)? | liturg\w+ )
    | (?: mass(?:es)? | confession(?:s)? ) \s+
         (?: is | are | will \s+ be | has \s+ been | have \s+ been ) \s+ cancell?ed
    | \b no \s+ hay \s+ misa
    | misa \s+ cancelada
    """,
    re.IGNORECASE | re.VERBOSE,
)

# A phrase may name the day it applies to right after itself - "no Mass on
# Thursday". That is a STANDING exclusion in a masthead, not a cancellation of
# whatever time happens to sit near it, and it is how 1714 ("Monday, Tuesday,
# Wednesday, and Friday - 8:30 am [ no Mass on Thursday ]") and 1311 ("Tuesday
# & Friday - 9 am; no Mass on Monday, Wednesday & Thursday morning") both
# attached Thursday's absence to a Friday Mass.
# "on"/"for" is REQUIRED, and that is the whole point of the pattern. Without
# it the tail simply runs into the NEXT entry of a day-by-day listing - 0240
# prints "8:30 a.m. no Mass / Wednesday, September 16 ... 8:30 a.m. no Mass",
# so an optional connector reads Wednesday as the day Monday's cancellation
# applies to and rejects a real one. A day only qualifies a cancellation when
# the sentence says it does.
_APPLIES_TO_RE = re.compile(r"\s*(?:on|for)\s+(?P<days>[^.;!?]{0,60})", re.IGNORECASE)

# The same shape as _APPLIES_TO_RE, for the case where what follows the phrase
# is a list of HOLIDAYS rather than weekdays: 1734's masthead prints
#
#     Monday - Thursday: 11:00 a.m.
#     Holy Days: 11:00 a.m. & 7:00 p.m.
#     No weekday Mass/ Memorial Day, 4th of July, or Labor Day
#
# which is a year-round policy - the parish suspends its weekday Mass on three
# civil holidays - and it published St. Eugene's Thursday 11:00 as cancelled in
# the 2026-09-19 run. Every one of the four guards above passes it: "Holy Days"
# is not a weekday label so nothing separates the phrase from the time, and the
# tail names no weekday at all, so guard 4 has nothing to test.
#
# The connector is optional here, and unlike guard 4 that is safe. Guard 4
# needs "on"/"for" because in a day-by-day listing the text after the phrase is
# simply the next entry - but an entry of such a listing always opens with a
# WEEKDAY, never with "Memorial Day". So a holiday name sitting right after a
# cancellation can only be qualifying it.
#
# Written from the vernacular rather than imported from utils/holidays.py: a
# bulletin prints "4th of July", not "Independence Day", and "New Year's", not
# "New Year's Day". The calendar's job is to know which dates these fall on,
# which is not the question here.
_HOLIDAY_NAME_RE = re.compile(
    r"""\b(?:
          (?:memorial | labor | labour | presidents?'? | veterans?'? | columbus
             | independence | thanksgiving | new \s+ year'?s? ) \s+ day
        | \d{1,2} (?:st|nd|rd|th)? \s+ of \s+ july
        | (?: fourth | 4th ) \s+ of \s+ july
        | thanksgiving | christmas | easter | new \s+ year'?s?
        | martin \s+ luther \s+ king
        )\b""",
    re.IGNORECASE | re.VERBOSE,
)
_HOLIDAY_TAIL_RE = re.compile(r"\s*(?:on|for)?\s*[^.;!?]{0,60}", re.IGNORECASE)


# A clock time, as distinct from the scripture citations these listings are
# full of. "9:00 am" and "6:30pm" must match; "lk 8:19-21", "1 cor 15:35-37",
# "ps 119:1" and "mt 20:1-16a" must not - hence a two-digit minute that is not
# followed by another digit or a hyphen, and nothing word-like in front.
_CLOCK_RE = re.compile(r"(?<![\w:.-])(\d{1,2})[:.](\d{2})(?![\d-])")


def _preceding_clock(text: str, start: int, window: int) -> Optional[str]:
    """The last clock time printed before `start`, if one is close enough."""
    hits = list(_CLOCK_RE.finditer(text, max(0, start - window), start))
    return hits[-1].group(0) if hits else None


def _qualified_by_holiday(tail: str) -> bool:
    """Is this tail a list of holidays rather than a day this week?

    Asks which comes FIRST, not merely which is present, and that is not
    fussiness - a 60-character window reaches past the end of a short masthead
    line. 1734's tail is "/ memorial day, 4 of july, or labor day th
    saturdays: 4:00 p", picking up the Confessions line printed underneath, so
    a plain "names no weekday" test never fires on the one case it was written
    for. Whichever kind of name the sentence reaches first is the one
    qualifying the phrase.
    """
    holiday = _HOLIDAY_NAME_RE.search(tail)
    if not holiday:
        return False
    weekday = _ANY_DAY_RE.search(tail)
    return weekday is None or holiday.start() < weekday.start()


# Plurals are not optional polish: a masthead says "Thursdays no Mass" and a
# listing says "Thursday, September 17", and both have to register as the same
# day boundary. Over-matching here (a bare "sun" or "fri" in prose) costs a
# miss, never a wrong restore, because an unexpected day label only ever makes
# this stricter.
_ANY_DAY_RE = re.compile(
    r"\b(sun|mon|tues?|wed(?:nes)?|thur?s?|fri|satur?)(?:day)?s?\b\.?",
    re.IGNORECASE,
)


def _same_time(stated: str, time: int) -> bool:
    """Does a time written inside a cancellation phrase mean this slot?

    Compared on the printed digits rather than by parsing to 24-hour, because
    the phrase rarely says am/pm and a bulletin writes the same Mass as "5:30",
    "5:30pm" and "17:30" in different places. Hour-and-minute equality modulo
    12 is the honest test; being wrong here only costs a missed cancellation.
    """
    digits = re.sub(r"[^\d]", "", stated)
    if not digits:
        return True
    if len(digits) <= 2:
        hh, mm = int(digits), 0
    else:
        hh, mm = int(digits[:-2]), int(digits[-2:])
    return (hh % 12, mm) == ((time // 100) % 12, time % 100)


# Calendar dates as a bulletin prints them, for guard 7. Three shapes only:
#
#     "friday, oct 9"   "october 2nd"   "oct. 6th"       month name, then day
#     "28 september 2026"                                day, then month name
#     "10/9", "9/28/26", "9-28-2026"                     numeric
#
# The numeric form is deliberately narrow. A slash reads as a date on its own,
# but a HYPHEN only counts with a four-digit year after it: these listings are
# full of scripture citations ("ps 17:1bcd, 2-3, 6-7") and "2-3" is not
# February 3rd. Missing a date here costs nothing - no date found means the
# guard does not apply, which is exactly the behaviour before it existed.
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun",
         "jul", "aug", "sep", "oct", "nov", "dec")
    )
}
_DATE_RE = re.compile(
    r"""
      \b (?P<mon1> jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec ) [a-z]* \.? ,? \s*
         (?P<day1> \d{1,2} ) (?: st|nd|rd|th )? (?!\d)
    | (?<![\d:]) (?P<day2> \d{1,2} ) (?: st|nd|rd|th )? \s+
         (?P<mon2> jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec ) [a-z]* \b
    | (?<![\d/:.]) (?P<mon3> \d{1,2} ) / (?P<day3> \d{1,2} ) (?: / \d{2,4} )? (?![\d/])
    | (?<![\d/:.-]) (?P<mon4> \d{1,2} ) - (?P<day4> \d{1,2} ) - \d{4} (?!\d)
    """,
    re.IGNORECASE | re.VERBOSE,
)

# How far either side of a cancellation phrase to look for the date it is
# about. Backward is wide for the same reason _DAY_SCOPE_CHARS is: a listing
# prints the date in the day header and the day's readings sit between it and
# the time - `2492` puts ~115 characters of scripture between "friday, october
# 2" and "*** no 8:30 am mass". Forward is short, and stops at the next day
# label, because after the phrase comes the NEXT entry and its date is not ours.
_DATE_BACK_CHARS = 200
_DATE_AHEAD_CHARS = 60


def _to_date(match: re.Match, week: tuple[date, date]) -> Optional[date]:
    """The calendar date a _DATE_RE match names, in the year nearest `week`."""
    g = match.groupdict()
    if g["mon1"]:
        month, day = _MONTHS[g["mon1"][:3].lower()], int(g["day1"])
    elif g["mon2"]:
        month, day = _MONTHS[g["mon2"][:3].lower()], int(g["day2"])
    elif g["mon3"]:
        month, day = int(g["mon3"]), int(g["day3"])
    else:
        month, day = int(g["mon4"]), int(g["day4"])
    # No year is printed as often as not, and December's bulletin talks about
    # January. Take whichever year puts the date closest to the covered week.
    candidates = []
    for year in (week[0].year - 1, week[0].year, week[0].year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            continue
    if not candidates:
        return None
    return min(candidates, key=lambda d: abs((d - week[0]).days))


def _governing_date(
    text: str, start: int, end: int, week: tuple[date, date]
) -> Optional[date]:
    """The date a cancellation phrase at text[start:end] is about, if printed.

    The nearest date on either side, where "after" is cut off at the next day
    label - that is where the next entry of a listing starts.
    """
    best: Optional[tuple[int, date]] = None
    for m in _DATE_RE.finditer(text, max(0, start - _DATE_BACK_CHARS), start):
        d = _to_date(m, week)
        if d is not None:
            best = (start - m.end(), d)  # later matches are nearer: overwrite

    stop = end + _DATE_AHEAD_CHARS
    boundary = _ANY_DAY_RE.search(text, end, stop)
    if boundary:
        stop = boundary.start()
    ahead = _DATE_RE.search(text, end, stop)
    if ahead:
        d = _to_date(ahead, week)
        if d is not None and (best is None or ahead.start() - end < best[0]):
            best = (ahead.start() - end, d)
    return best[1] if best else None


# "No morning Mass" says nothing about noon. Guard 10, from 2026-12-26: the
# Cathedral (1259) suspended its 7:15 for Christmas week ("No morning Mass") and
# printed the 12:00 with an intention beside it, and both days' noon Masses were
# flagged. Noon counts as neither morning nor evening.
_PART_OF_DAY_RE = re.compile(r"\b(morning|evening)\b", re.IGNORECASE)


def _wrong_part_of_day(phrase: str, time: int) -> bool:
    """Does the phrase name a part of the day this slot is not in?"""
    m = _PART_OF_DAY_RE.search(phrase)
    if not m:
        return False
    return time >= 1200 if m.group(1).lower() == "morning" else time < 1600


# How far before a time-less phrase its day label may sit. Tighter than
# _DAY_SCOPE_CHARS on purpose: the time path can afford a wide window because
# the slot's own digits pin the entry down; here the label is the only anchor.
_DAY_PHRASE_CHARS = 160

# A dated day header prints its date right after the weekday: "Thursday,
# October 8", "Wed 10/07", "FRIDAY, 9 OCTOBER 2026". Anything further away is
# some other date on the page.
_LABEL_DATE_CHARS = 20

# "no weekday Masses at Holy Name: Wednesday, October 7th, Thursday ..." - a
# colon introduces the days the phrase applies to. Short lead-in, no sentence
# break before the colon, so a listing's next entry is never read as a target.
# The lead-in excludes digits and the colon must not be followed by one: the
# first cut matched the colon INSIDE the next entry's clock time ("saturday,
# october 10 3:30pm") and read that entry's days as the phrase's targets.
_COLON_LIST_RE = re.compile(r"[^.;:!?\d]{0,40}:(?!\d)\s*(?P<days>[^.;!?]{0,90})", re.IGNORECASE)


def _cancelled_by_day(
    time: int,
    day: str,
    text: str,
    week: tuple[date, date],
    kind: Optional[str],
) -> Optional[str]:
    """A dated, time-less cancellation of this slot's whole weekday.

    The time path below requires the slot's own time beside the phrase, and the
    convocation week (2026-10-04) showed what that misses: most listings print
    the day, not the hour -

        wednesday, october 7th, our lady ... no mass     saint-john-bosco
        thursday, october 8 no mass                      1831
        friday, oct. 9 *no mass (priests at convocation)* 1101

    so every one of those Masses was retracted instead of flagged. A phrase
    naming no time, scoped to this weekday, covers all of that day's Masses.

    The DATE is what makes that safe and it is mandatory: the phrase must
    govern a date inside the covered week that falls on this weekday. A
    masthead's standing "Thursday: no Mass" carries no date and stays a
    standing exclusion (guard 3); next week's notice fails guard 7; a date on
    another weekday fails guard 8. A clock time between the label and the
    phrase means the phrase annotates THAT time, which is the time path's
    business - the 0069/1548 two-column masthead ("monday 6:30 pm no mass")
    is exactly that shape and must not reach here.

    Communion services are deliberately not read as cancellations ("Instead,
    Liturgy of the Word with Holy Communion ..."). Only an explicit phrase.
    """
    abbrev = _DAY_ABBREV.get(day)
    if not abbrev:
        return None
    own = re.compile(rf"^({day.lower()}|{abbrev})", re.IGNORECASE)

    for hit in _CANCELLATION_RE.finditer(text):
        if hit.group("t1"):
            continue  # names a time: the time path decides it
        if _wrong_part_of_day(hit.group(0), time):
            continue  # guard 10

        # Guard 9: the sacrament must match.
        if kind is not None:
            confession = bool(_CONFESSION_WORD_RE.search(hit.group(0)))
            if confession != (kind == "Confession"):
                continue

        # Which day is it about? Days named right after it win - "no Mass on
        # Friday", or a list behind a colon: 0691 printed "there will be an 8
        # am weekday Mass on Tuesday, October 6th. There will be no weekday
        # Masses at Holy Name: Wednesday, October 7th, Thursday ... Friday",
        # and the nearest label before that phrase is the Tuesday that DOES
        # have Mass. Otherwise, the nearest day label before it.
        tail = _APPLIES_TO_RE.match(text, hit.end()) or _COLON_LIST_RE.match(text, hit.end())
        named = list(_ANY_DAY_RE.finditer(tail.group("days"))) if tail else []
        if named:
            if not any(own.match(d.group(0)) for d in named):
                continue  # guard 4: it names some other day
        else:
            lo = max(0, hit.start() - _DAY_PHRASE_CHARS)
            labels = list(_ANY_DAY_RE.finditer(text, lo, hit.start()))
            if not labels or not own.match(labels[-1].group(0)):
                continue
            label = labels[-1]
            # A time between the label and the phrase owns the phrase.
            if _CLOCK_RE.search(text, label.end(), hit.start()):
                continue
            # The label must be a DATED day header - "Thursday, October 8",
            # "Wed 10/07" - on this weekday, in this week. 1759's listing heads
            # each entry with its liturgical title, so the nearest "weekday" to
            # "St. Bruno, priest no Mass" was the "Sunday" of "27th Sunday in
            # Ordinary Time", and the masthead's October 4 dated it: both
            # Sunday Masses were cancelled beside their own intentions.
            dated = _DATE_RE.search(text, label.end(), label.end() + _LABEL_DATE_CHARS)
            when = _to_date(dated, week) if dated else None
            if when is None or when.strftime("%A") != day or not week[0] <= when <= week[1]:
                continue

        # Guard 5: a holiday-qualified phrase is a standing policy line.
        holiday_tail = _HOLIDAY_TAIL_RE.match(text, hit.end())
        if holiday_tail and _qualified_by_holiday(holiday_tail.group(0)):
            continue

        # Guards 7 + 8, mandatory here: a date in the week, on this weekday.
        about = _governing_date(text, hit.start(), hit.end(), week)
        if about is None or not week[0] <= about <= week[1]:
            continue
        if about.strftime("%A") != day:
            continue

        return hit.group(0).strip()
    return None


def _cancelled_near(
    time: int,
    day: str,
    text: str,
    week: Optional[tuple[date, date]] = None,
    kind: Optional[str] = None,
) -> Optional[str]:
    """Is this slot's own time printed beside a cancellation for its own day?

    Returns the matched phrase (for the log) or None.

    Distance alone is not enough here, and v2.5.29 already established why:
    "(still printed in bulletin)" was worth 4-true/3-false precisely because a
    window of characters around a time catches whatever else the column
    happens to print. Requiring the entry's own weekday inside that window
    fixed most of it but not all - the residual case named there is
    `immat-con-cle`'s "monday-thursday: 7:30am friday: 6:30pm", where the right
    weekday IS in the window and `friday:` intervenes.

    A wrong answer costs more here than it does for a label, because this one
    writes: restoring a slot the parish has actually dropped would republish it
    AND mark it cancelled. So this does the day *scoping* v2.5.29 deferred:

    1. A time belongs to the nearest weekday label BEFORE it - that is how a
       day-by-day listing is printed. That label must be this slot's own day.
       (If nothing precedes it, the first label after it must be, which covers
       a masthead line like "7:30 AM Monday, Tuesday, Friday".)
    2. The cancellation phrase must not be separated from the time by ANY
       weekday label, its own included. A day label starts a new entry, so a
       phrase on the far side of one describes a different day.

    Rule 2 is what rejects "Tuesday 7:30 AM No Morning Mass / Thursday 7:30 AM
    Fr. Smith" when asked about Thursday: the cancellation sits before the
    Thursday header, so it is Tuesday's. Rule 1 alone lets that through.
    """
    abbrev = _DAY_ABBREV.get(day)
    if not abbrev:
        return None
    own = re.compile(rf"^({day.lower()}|{abbrev})", re.IGNORECASE)

    for pattern in _renderings(time):
        for match in re.finditer(pattern, text):
            lo = max(0, match.start() - _CANCEL_CONTEXT_CHARS)
            hi = match.end() + _CANCEL_CONTEXT_CHARS

            # (1) whose entry is this time in?
            scope_lo = max(0, match.start() - _DAY_SCOPE_CHARS)
            before = list(_ANY_DAY_RE.finditer(text, scope_lo, match.start()))
            if before:
                if not own.match(before[-1].group(0)):
                    continue
            else:
                after = _ANY_DAY_RE.search(text, match.end(), hi)
                if not after or not own.match(after.group(0)):
                    continue

            # (2) a cancellation with no day boundary between it and the time
            for hit in _CANCELLATION_RE.finditer(text, lo, hi):
                if hit.end() <= match.start():
                    gap = (hit.end(), match.start())
                elif hit.start() >= match.end():
                    gap = (match.end(), hit.start())
                else:
                    gap = (match.start(), match.start())
                if _ANY_DAY_RE.search(text, *gap):
                    continue

                # (3) if the phrase names a TIME, it must be this slot's time.
                # "there is no 5:30pm Mass" says nothing about the 9:00 - and
                # olp-cle's Labor Day notice cancelled two Sunday Masses that
                # were never in question, because the digits went unchecked.
                if _wrong_part_of_day(hit.group(0), time):
                    continue  # guard 10

                stated = hit.group("t1")
                if stated and not _same_time(stated, time):
                    continue

                # (4) if the phrase names a DAY right after itself, it must be
                # this slot's day. A masthead's "no Mass on Thursday" is the
                # standing schedule, not a cancellation of the Friday Mass
                # printed beside it.
                tail = _APPLIES_TO_RE.match(text, hit.end())
                if tail:
                    named = list(_ANY_DAY_RE.finditer(tail.group("days")))
                    if named and not any(own.match(d.group(0)) for d in named):
                        continue

                # (5) if the phrase is qualified by HOLIDAYS and by no weekday
                # at all, it is a standing policy line - "No weekday Mass /
                # Memorial Day, 4th of July, or Labor Day" - and says nothing
                # about this week. Checked only when no weekday is named, so
                # guard 4 still decides "no Mass on Monday, Labor Day".
                #
                # This does refuse a genuine dated cancellation written as
                # "Monday 8:30 No Mass - Labor Day", and that is the cheap
                # side: a holiday weekday is already frozen by the v2.5.26
                # hold, so the slot survives either way.
                holiday_tail = _HOLIDAY_TAIL_RE.match(text, hit.end())
                if holiday_tail and _qualified_by_holiday(holiday_tail.group(0)):
                    continue

                # (6) a phrase that names no time of its own belongs to the
                # NEAREST time, not to every time in the day's block. A
                # listing annotates a time by following it:
                #
                #     9:00 am no mass   11:00 am +John Lenehan
                #     8:00 a.m. no mass   5:00 p.m. Lukanc & Ojnik Families
                #
                # Guards 1 and 2 both pass for the 11:00 and the 5:00 pm -
                # same weekday, no day label in between - so without this the
                # phrase cancels a Mass printed with an intention beside it.
                # This is guard 1's "nearest label" logic applied to times.
                #
                # Only when the phrase states no time itself; when it does,
                # guard 3 has already settled it exactly. And only looking
                # BACKWARD, because the annotation follows its time - `shc`
                # prints "8:45 am .. at St. Patrick ......... NO MASS", which
                # is why the window is the full _CANCEL_CONTEXT_CHARS.
                if not stated:
                    owner = _preceding_clock(
                        text, hit.start(), _CANCEL_CONTEXT_CHARS
                    )
                    if owner and not _same_time(owner, time):
                        continue

                # (7) if the phrase is about a DATE, that date must fall in
                # the week this bulletin covers. A bulletin announces future
                # cancellations as readily as it prints this week's, and the
                # 2026-09-26 run proved it at scale: the diocesan priests'
                # convocation (Oct 6-9) put 5 false flags out of 7 on the
                # bulletins for the week BEFORE it -
                #
                #     1704   "friday, oct 9 - 8:30 a.m. no mass"
                #     0134   "fri 10/9 7:30 am no morning mass"
                #     1259   "...through friday, oct. 9th. on wednesday,
                #             thursday, & friday of that week, there will be
                #             no 7:15 am mass"
                #     1170   "convocation is oct 6-9th. there will be no
                #             masses that week"
                #     olmsted "*no daily mass october 7"
                #
                # while the two true ones printed a date inside the week
                # ("friday, october 2", "monday, 28 september 2026"). Every
                # other guard passes all five: the weekday, the time and the
                # phrase are all right - only the week is wrong.
                #
                # No printed date means no claim, so undated phrases behave as
                # before; and `week` is None when the caller has no week at
                # all. The undated-source case is covered by `run_week`, which
                # errs towards refusing - a missed cancellation, the cheap side.
                if week is not None:
                    about = _governing_date(text, hit.start(), hit.end(), week)
                    if about is not None and not week[0] <= about <= week[1]:
                        continue
                    # (8) ...and on this slot's own weekday. Guard 7 asks only
                    # whether the date is in the week, so a masthead's
                    # "Wed. & Fri.: 7:00am *No Daily Mass October 7"
                    # (st-mary-of-the-falls, week of 2026-10-04) cancelled
                    # the Friday too - October 7 is a Wednesday, and the
                    # listing below prints "Friday, October 9: 7:00 a.m."
                    # with an intention beside it. Guard 1 cannot see this:
                    # "Fri." is the nearest label before the time.
                    if about is not None and about.strftime("%A") != day:
                        continue

                # (9) the phrase must be about this slot's sacrament. The
                # pattern accepts either word for either kind, so on the
                # 2026-10-04 sweep "no confessions" cancelled three MASSES
                # (0054, 1142, 5217) - a confession notice printed beside a
                # weekday Mass time. `kind` is None only for ad-hoc callers.
                if kind is not None:
                    confession = bool(_CONFESSION_WORD_RE.search(hit.group(0)))
                    if confession != (kind == "Confession"):
                        continue

                return hit.group(0).strip()

    # No phrase sat beside this slot's own time. A listing that cancels the
    # whole day without printing the hour is the second, dated path.
    if week is not None:
        return _cancelled_by_day(time, day, text, week, kind)
    return None


def _restore(
    site: SiteInfo,
    stored_rows: list[dict],
    dropped: set[tuple[str, int]],
    text: str,
    kind: str,
    model,
    day_key: str,
    time_key: str,
    week: Optional[tuple[date, date]] = None,
) -> list[str]:
    """Put back each dropped slot the page shows as cancelled this week."""
    notes = []
    # Recurring rows only: a dated entry at the same day and time (a Christmas
    # Mass, a penance service) is not the standing slot being suspended.
    by_slot = {
        (r.get(day_key), r.get(time_key)): r
        for r in stored_rows
        if r.get("mass_date") is None
    }
    for day, time in sorted(dropped):
        row = by_slot.get((day, time))
        if row is None:
            continue
        phrase = _cancelled_near(time, day, text, week, kind)
        if not phrase:
            continue
        restored = row.copy()
        restored["cancelled"] = True
        try:
            entry = model(**restored)
        except Exception as e:  # a stored row that no longer validates
            logger.warning("could not restore cancelled %s %s: %s", day, time, e)
            continue
        if kind == "Mass":
            site.mass_times.append(entry)
        else:
            site.confession_times.append(entry)
        notes.append(
            f"{kind} {day} {time:04d} kept as CANCELLED this week - the "
            f"bulletin prints this time beside {phrase!r}, so it is suspended "
            f"rather than dropped from the standing schedule"
        )
    return notes


def _mark_kept(
    entries, text, kind: str, time_attr: str,
    week: Optional[tuple[date, date]] = None,
) -> list[str]:
    """Flag a slot the extraction KEPT that the bulletin says is off this week.

    This is the common half and it was missed in the first cut, which only
    looked at slots the extraction had dropped. Whether the model drops a
    cancelled Mass or keeps it is not something the parish controls and not
    something we can predict - of the eight cancelled slots in the week of
    2026-09-13, it dropped five and kept three, and the three it kept
    (`0240` x3, `1548`, `our-lady-of-victory`) would have published as though
    nothing had happened.

    Needs no stored value, so it also works on a parish's first extraction.
    """
    notes = []
    for e in entries:
        if getattr(e, "mass_date", None) is not None or e.cancelled:
            continue
        time = getattr(e, time_attr)
        phrase = _cancelled_near(time, e.day.value, text, week, kind)
        if phrase:
            e.cancelled = True
            notes.append(
                f"{kind} {e.day.value} {time:04d} marked CANCELLED this week - "
                f"the bulletin prints this time beside {phrase!r}"
            )
    return notes


def mark_cancelled_slots(
    pairings: Pairings,
    stored: dict[str, tuple[Optional[list[dict]], Optional[list[dict]]]],
    source_bytes: bytes,
    content_type: str = "pdf",
    text: Optional[str] = None,
    week: Optional[tuple[date, date]] = None,
) -> list[str]:
    """Mark every standing slot the page says is not being celebrated this week.

    Two halves, because the extractor handles a cancellation both ways:

    - a slot it **kept** is flagged in place (`_mark_kept`);
    - a slot it **dropped** is restored and flagged (`_restore`), so a
      suspension cannot read as a retraction.

    `week` is the (start, end) the bulletin covers. A cancellation that names a
    date outside it is refused (guard 7); None skips that guard.

    Mutates the sites in `pairings` - the same objects the save step writes -
    and returns one note per slot for `GPT Logs`.

    Adoration is not covered. `UPDATE_ADORATION = False` means a run never
    writes it, so there is nothing here to preserve; the field exists on
    AdorationTime so a `notion_fixes` entry can state one.
    """
    from schemas import ConfessionTime, MassTime  # local: avoids a cycle

    if text is None:
        text = _normalize(_extract_text(source_bytes, content_type))

    # Deliberately NOT gated on `_text_is_verifiable`, and the distinction is
    # the whole reason this is safe.
    #
    # That gate (v2.5.14) governs *absence* claims: "this time is not printed"
    # is meaningless on a bulletin whose schedule block is a scan, so a
    # document has to prove its text layer carries the schedule before the run
    # is allowed to say a time is missing. This check makes the opposite kind
    # of claim - it asserts that a cancellation phrase IS printed next to this
    # slot's own time - and a positive find is self-verifying. An image-only
    # bulletin simply matches nothing and marks nothing.
    #
    # Applying the gate here would also invert it. Its hit rate is measured
    # over the Masses the extraction KEPT, and a parish that just lost most of
    # its weekday Masses has few left: Sacred Heart Oberlin came out of the
    # 2026-09-12 run with two, under the 5-time minimum, so the one row most
    # damaged by this failure would have been the one row ineligible for the
    # repair. Only a real text layer is required.
    if len(text) < MIN_TEXT_CHARS:
        return []

    notes: list[str] = []
    for pid, site in pairings.items():
        notes += _mark_kept(site.mass_times, text, "Mass", "time", week)
        notes += _mark_kept(
            site.confession_times, text, "Confession", "start_time", week
        )

        if pid not in stored:
            continue
        stored_masses, stored_confessions = stored[pid]
        if stored_masses:
            dropped = _stored_mass_slots(stored_masses) - {
                (m.day.value, m.time) for m in site.mass_times if m.mass_date is None
            }
            if dropped:
                notes += _restore(
                    site, stored_masses, dropped, text, "Mass",
                    MassTime, "day", "time", week,
                )
        if stored_confessions:
            dropped = _stored_confession_slots(stored_confessions) - {
                (c.day.value, c.start_time)
                for c in site.confession_times
                if c.mass_date is None
            }
            if dropped:
                notes += _restore(
                    site, stored_confessions, dropped, text, "Confession",
                    ConfessionTime, "day", "start_time", week,
                )
    return notes


# Previous name, from when this only handled the dropped half.
restore_cancelled_slots = mark_cancelled_slots
