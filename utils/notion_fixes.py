"""One-off repair pass over the Notion database.

Fixes the data problems found in the 2026-07 validation of `export.json`. Two
kinds of fix:

1. **Sanitizer replay** — runs `utils/sanitize.py` over the schedules already
   stored in Notion. The scraper now runs this on every extraction, but stored
   rows predate it, and `UPDATE_ADORATION = False` means adoration rows are
   never rewritten by a normal run. This script writes directly, bypassing the
   `UPDATE_*` locks in `database/notion.py` by design.

2. **Manual fixes** — per-record corrections that no general rule can derive
   (a dropped decimal point in a coordinate, a misspelled parish name, an
   AM/PM flip on a specific Mass).

Dry-run by default; pass --apply to write.

    python -m utils.notion_fixes            # show what would change
    python -m utils.notion_fixes --apply    # write it

Safe to re-run: every fix is idempotent, and a second pass reports no changes.
"""

import argparse
import asyncio
import json
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from notion_client import AsyncClient

from schemas import (
    AdorationSchedule,
    AdorationTime,
    BulletinExtraction,
    ConfessionTime,
    DayOfWeek,
    MassTime,
    SiteInfo,
)
from utils.sanitize import sanitize_extraction

try:
    from .notion_to_json import FullParishData, fetch_all_parishes
except ImportError:
    from notion_to_json import FullParishData, fetch_all_parishes


@dataclass
class ManualFix:
    """A correction that has to be stated, not derived.

    Every field is optional; only what's set gets written. `mass_time_fixes`
    maps (day, wrong_time) -> right_time so an AM/PM flip can be corrected
    without touching the rest of the schedule.
    """

    reason: str
    name: str | None = None
    lonlat: str | None = None
    address: str | None = None
    is_perpetual: bool | None = None
    mass_time_fixes: dict[tuple[str, int], int] = field(default_factory=dict)
    # (day, time) entries to remove outright. For a Mass the extractor invented
    # rather than mistimed — a feast heading read as its own celebration, a
    # neighbouring parish's Mass — where remapping the time would merge a
    # week-specific note into the recurring entry and repeat it forever.
    # Matched against the stored time, before mass_time_fixes runs. A
    # (day, time) key matches recurring entries only; (day, time, "YYYY-MM-DD")
    # matches the dated Mass on that date.
    drop_masses: set[tuple] = field(default_factory=set)
    # (day, time) -> replacement note, for a Mass whose time is right but whose
    # published note is wrong. `notes` is user-facing text, so a note welded
    # together by _dedupe_masses out of two contradictory labels is a defect
    # even when every time on the row is correct. None clears the note.
    mass_note_fixes: dict[tuple[str, int], str | None] = field(default_factory=dict)
    # Masses to add back. For a Mass the extractor *dropped* - the schedule is
    # right except that something is missing, so neither a remap (nothing to
    # remap from) nor a whole-list replacement (which would go stale the moment
    # the parish changed anything else) fits. The holiday-week displacement
    # class is the reason it exists: on a holiday week the day-by-day intentions
    # listing has no ordinary Mass on that weekday, so the model retracts a
    # standing Mass that is displaced for exactly one week.
    #
    # Idempotent for free - `_dedupe_masses` merges on
    # `(day, time, language, mass_date)`, so re-adding a Mass already present
    # collapses back to one entry. Applied after the remap, so an added Mass is
    # never itself remapped, and before the note fixes, so one can be relabelled.
    add_masses: list[MassTime] = field(default_factory=list)
    # (day, time) Masses whose `cancelled` flag is wrong. Before this existed
    # the only way to clear one was drop + add, which also threw away the
    # entry's notes, language and site_label. Clearing is the only direction:
    # a genuine cancellation is re-derived from the page every run, so it
    # never needs stating by hand - and stating one would outlive it.
    uncancel_masses: set[tuple[str, int]] = field(default_factory=set)
    # Replaces the STANDING confession slots. For a listing the extractor
    # misread structurally, where no per-time correction can express the fix
    # (one slot has to become two). Stored dated confessions (penance services,
    # v2.5.44) are kept, except on a date the stated list itself covers -
    # otherwise every one of these entries would erase the row's Advent
    # services on the next apply.
    confession_times: list[ConfessionTime] | None = None
    # Removes a dated confession: (day, start_time, "YYYY-MM-DD"). The only way
    # to delete one by hand, since `confession_times` no longer touches them.
    drop_confessions: set[tuple[str, int, str]] = field(default_factory=set)
    # Replaces the adoration slots outright. For a schedule the bulletin states
    # in prose ("Adoration is Thurs-Sun") while printing only a list of hours it
    # needs covered - there is nothing in the stored data to derive it from.
    adoration_times: list[AdorationTime] | None = None


# Keyed by ParishID, or by exact Name for rows whose ParishID is still empty.
#
# Retired 2026-08-21: the 1259 and st-vincent-de-paul-elyria-oh entries (both
# the v2.5.4 "&-as-range" confession misread) are gone. Both rows re-extracted
# on 2026-08-15 under the fixed prompt and the pipeline produced the corrected
# slots on its own, with better notes than the hand-stated ones - so keeping
# the fixes would have overwritten good live data with staler text.
MANUAL_FIXES: dict[str, ManualFix] = {
    "0689": ManualFix(
        reason="latitude lost its decimal point (41099421 -> 41.099421)",
        lonlat="-81.5669225,41.099421",
    ),
    "2224": ManualFix(
        reason="LonLat held two coordinate pairs concatenated; kept the first "
        "(E 83rd St, Cleveland), dropped the stray Canton-area pair",
        lonlat="-81.6292108,41.4950223",
    ),
    "1794": ManualFix(
        reason="the Saturday Vigil was recorded as 05:00; a vigil is an "
        "evening Mass. (Its Labor Day Monday 06:28 restoration was retired "
        "2026-09-12 - see the block below - but this one stays: the sanitizer "
        "only FLAGS a vigil at a morning time, so the extractor reproduces it). "
        "Confessions restored 2026-09-19: the run dropped the anchored "
        "'Thursday Before First Friday' slot, which its masthead prints right "
        "under the Saturday one - 'CONFESSION / Saturday | 3:30pm - 4:30pm / "
        "Thursday Before First Friday | 3:30 - 4:30pm'. This is one of the six "
        "rows v2.5.32 built `anchored_week` for, and it was deleted six days "
        "after that shipped. See the ORDINAL SLOTS block below",
        mass_time_fixes={("Saturday", 500): 1700},
        confession_times=[
            ConfessionTime(day=DayOfWeek.SATURDAY, start_time=1530, end_time=1630),
            ConfessionTime(
                day=DayOfWeek.THURSDAY,
                start_time=1530,
                end_time=1630,
                notes="Thursday before First Friday",
            ),
        ],
        # Retired 2026-10-31: the 10-10 Friday 09:00 drop + dated 10-16 add
        # (one week). The 10-31 run re-added a Friday 09:00 for Nov 6's First
        # Friday school Mass - correct for that week; left to self-heal.
        # 2026-11-21: it did NOT self-heal - the Thanksgiving hold froze
        # Friday and kept it. Masthead: "Monday - Friday | 6:28AM" only.
        # 2026-11-28: the 11-21 drop was the wrong shape. Dec 4 is the next
        # First Friday and prints "9:00am | Ian Schwarber" / "Friday, December
        # 4 Mass, 9am All Are Welcome!" - a monthly slot, as Nov 6 was. Stated
        # with its ordinal instead, so the export derives weeks_of_month [1].
        add_masses=[MassTime(day=DayOfWeek.FRIDAY, time=900,
                             notes="First Friday")],
        mass_note_fixes={("Friday", 900): "First Friday"},
    ),
    "sc-p": ManualFix(
        reason="Saturday Vigil recorded as 04:00; a vigil is an evening Mass. "
        "2026-11-28: 'extra confessions on Monday December 21st from 1-2 PM and "
        "7-8 PM in church and on Tuesday, December 22nd from 1-2 PM' published "
        "as three weekly slots (a confession has no date field)",
        mass_time_fixes={("Saturday", 400): 1600},
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1430, end_time=1545,
                           notes="and by appointment"),
            ConfessionTime(day="Thursday", start_time=1900, end_time=2000,
                           notes="Thursday before the First Friday of each "
                                 "month"),
        ],
    ),
    "1687": ManualFix(
        reason="Friday 08:30 note was two contradictory labels merged by "
        "_dedupe_masses - the masthead's generic 'Mon/Wed/Fri 8:30 am in the "
        "Marian Chapel' and the week's listing 'School Mass (Church)'. Verified "
        "against the 2026-08-30 bulletin: Friday 08:30 is the school Mass and it "
        "is in the Church, so the Marian Chapel half is masthead bleed",
        mass_note_fixes={("Friday", 830): "School Mass (in the Church)"},
        # 2026-10-03: "Eucharistic adoration Saturdays at 3:00 - 4:00 pm" published as a Mass.
        drop_masses={("Saturday", 1500)},
        # Retired 2026-12-19: the 2026-11-28 add of the five weekday 07:30s
        # (the 12-19 run re-extracted them) and the 2026-12-05 Christmas adds
        # (the 12-19 run extracted all five; the adds only merged a second
        # label onto each note).
    ),
    "0512": ManualFix(
        reason="Saturday 'Vigil Mass' recorded as 05:30; a vigil is an evening "
        "Mass and confession runs 16:00-17:00 right before it, so 17:30",
        mass_time_fixes={("Saturday", 530): 1730},
    ),
    # --- 2026-09-19 run: wrong writes, each verified against its own bulletin -
    #
    # All eight carried the `LIKELY WRONG WRITE` prefix or the fabrication
    # flag. Seven were wrong; the eighth (1532) was half right and only the
    # wrong half is repaired here. Retire an entry once a later run has
    # re-extracted that slot correctly.
    "0164": ManualFix(
        reason="2026-09-19 invented a Thursday Mass on a day the parish has "
        "none. Masthead: 'Mass Schedule: Mon, Tues, Wed & Fri 9:00am', and the "
        "week's listing under '9:00 AM WEEKDAY MASS September 21-25' names "
        "Monday, Tuesday, Wednesday, Friday and skips Thursday",
        drop_masses={("Thursday", 900)},
    ),
    "st-matthew-akron-oh": ManualFix(
        reason="2026-09-19 added a Sunday 08:00 that is WEDNESDAY's Mass. The "
        "'Masses & Services' listing is two columns and the text layer "
        "interleaves them; by block coordinates '8:00AM People of the Parish' "
        "sits under 'Wednesday, September 23'. The row held exactly its own "
        "four Masses (Sun 1030, Wed 0800, Fri 0800, Sat 1600) after the "
        "2026-09-12 repair, and Wed 0800 is still stored, so this is a "
        "duplicate on the wrong day",
        drop_masses={("Sunday", 800), ("Saturday", 545)},  # 05:45 = OLV's 5:45 pm vigil, flipped (2026-10-03)
    ),
    "our-lady-of-angels-cleveland-oh": ManualFix(
        reason="2026-09-19 added the SUMMER Wednesday Mass alongside the "
        "school-year one, so the row published both. Masthead: 'Wednesday: "
        "9:30am (during school year) / 6:00pm (during summer)'. It is "
        "September; the 09:30 is stored and correct. Not reproduced on a "
        "second extraction either",
        # 2026-10-31: + Tuesday 18:00 - in no masthead line ("Monday, Thursday
        # & Friday: 6:00 pm"), and the week's listing reads "TUESDAY, 3
        # NOVEMBER ... No Mass".
        drop_masses={("Wednesday", 1800), ("Tuesday", 1800),
                     # 2026-12-05: Saturday 07:00, 'not printed'; the model's
                     # own notes say no Saturday 7:00 am Mass exists.
                     ("Saturday", 700)},
        # 2026-12-19: the masthead's 'RECONCILIATION Saturday: 2:30pm-3:45pm,
        # Sunday at 8:30am & 10:30am, or by appointment' - the Sunday half
        # has never been extracted. No end is printed.
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1430, end_time=1545,
                           notes="Or by appointment"),
            ConfessionTime(day="Sunday", start_time=830),
            ConfessionTime(day="Sunday", start_time=1030),
        ],
    ),
    "st-vitus-cleveland-oh": ManualFix(
        reason="2026-09-19 moved the Saturday confession to 03:30-03:50 - a "
        "20-minute window in the small hours, and an AM flip on the stored "
        "15:30. This bulletin prints NO confession times at all (its only "
        "schedule block is 'MASSES FOR THE WEEK'), so there is nothing on the "
        "page that could have moved it. Restores the pre-run values verbatim",
        confession_times=[
            ConfessionTime(day=DayOfWeek.SATURDAY, start_time=1530, end_time=1550),
            ConfessionTime(day=DayOfWeek.SUNDAY, start_time=1000, end_time=1030),
        ],
    ),
    # --- RETIRED 2026-09-26: "1734" Thursday 11:00 cancelled flag. The run
    # re-derived it uncancelled under guard 5, as predicted.
    # --- 2026-09-19: the eleven diffs the re-extraction budget could not ----
    # reach. Verified by hand against each row's own bulletin. Five needed
    # nothing (`1494` already repaired, `1608` correct and carrying its
    # ordinal, `olg-m` self-corrected once the ranker fix gave it the right
    # bulletin, `immat-con-cle` and `13722` both correct removals). Two are
    # flagged and NOT repaired: `0042`, whose bulletin literally prints
    # "First Tuesday of the Month | 6:645 p.m." so neither 18:00 nor 18:45 can
    # be called right, and `1318`, where 08:00 vs 08:15 are both derived from
    # "after 7:30 am Mass" and a manual fix would only start a treadmill over
    # fifteen minutes. These four are real.
    "0244": ManualFix(
        reason="the run removed two weekday Masses its bulletin prints twice. "
        "Masthead: 'Tuesday, Wednesday, Friday: 8:30 am', and the week's "
        "listing repeats 'WEDNESDAY, SEPTEMBER 23 / 8:30 am' and 'FRIDAY, "
        "SEPTEMBER 25 / 8:30 am'. The row was left with Tuesday alone",
        # 2026-10-03: Monday 11:00 "11 am at West Park Health Center" - off-site,
        # not a parish Mass. 2026-10-31: the masthead now reads "Tuesday,
        # Thursday, Friday: 8:30 am" - Wednesday became Thursday - so the
        # stored Wednesday 08:30 (flagged cancelled off the listing's
        # "WEDNESDAY, NOVEMBER 4 No Mass") is not a standing Mass any more.
        drop_masses={("Monday", 1100), ("Wednesday", 830)},
        # Wed/Fri 08:30 add retired 2026-10-12: the run extracts both, and an
        # add would outlive a real cancellation (Friday 10-16 is "No Mass").
    ),
    "5217": ManualFix(
        reason="an ORDINAL slot deleted because this was not its week - the "
        "class described in the block below. The masthead prints 'First "
        "Saturday of the month: 8:30 a.m.' among the weekday Masses, and "
        "September's first Saturday was the 5th, so the 09-20 edition's "
        "listing has no 8:30 Saturday and the extractor dropped it. Restored "
        "with the note it needs: `derive_ordinal` reads it as "
        "weeks_of_month [1], so it publishes twelve times a year rather than "
        "fifty-two",
        add_masses=[
            MassTime(
                day=DayOfWeek.SATURDAY,
                time=830,
                notes="First Saturday of the month",
            ),
            # Retired 2026-10-12: the 09-26 Monday 12:15 cancelled restore
            # (one week only; the stored slot is uncancelled and present).
        ],
    ),
    "1236": ManualFix(
        reason="a ONE-OFF event's confession published as a weekly slot. The "
        "bulletin's Healing Mass flyer reads 'Saturday, Sept 26th / 8:00 am "
        "Confession & Adoration / 8:30 am Praise and Worship / 9:00 am Healing "
        "Mass and Anointing'. The 9:00 Mass was correctly captured as a DATED "
        "Mass for 2026-09-26; the 08:00 confession beside it was not, and went "
        "in as every Saturday. The masthead's real schedule is 'Confession / "
        "Wednesday Evening | 6:00 pm / Saturday | 3:00 pm - 4:00 pm or by "
        "appointment', both of which are stored and correct",
        # confession_times retired 2026-11-23: the September one-off is long
        # gone, and the restatement now fights a real change - "Beginning next
        # week, Confession will move from 6:00 PM to 5:30 PM, with Mass
        # remaining at 6:30 PM" (Advent schedule, from Nov 29).
        # 2026-10-31: Wednesday 09:00 is one week's extra intention ("Wednesday
        # November 4th 8:00am ... 9:00am Mark Joseph Beeson"); the masthead is
        # "Monday - Friday | 8:00 am / Wednesday | 6:30 pm / Saturday | 8:00 am".
        # 2026-11-28: that Wednesday 6:30 pm was AM-flipped to 06:30, and the
        # Christmas Midnight Mass was dated 2026-12-24 00:00 - the night of
        # the 23rd - so it would publish a day early and outside the app's
        # Christmas window (Dec 24 from noon, Dec 25).
        # 2026-12-05: 'Wednesdays of Advent' (Dec 9, 16, 23 dated, 17:30-18:25)
        # came back as a weekly slot too. Masthead: 'Confession / Wednesday
        # Evening | 6:00 pm / Saturday | 3:00 pm - 4:00 pm or by appointment'.
        # A stated list keeps the dated entries.
        confession_times=[
            ConfessionTime(day="Wednesday", start_time=1800),
            ConfessionTime(day="Saturday", start_time=1500, end_time=1600,
                           notes="or by appointment"),
        ],
        drop_masses={("Wednesday", 900), ("Wednesday", 630)},
        # The Midnight Mass move (12-24 00:00 -> 12-25) retired 2026-12-19:
        # v2.5.43 does it, and the add only merged a second label on.
        add_masses=[
            MassTime(day=DayOfWeek.WEDNESDAY, time=1830),
        ],
    ),
    "our-lady-of-victory-tallmadge-oh": ManualFix(
        reason="cluster bleed with St. Matthew, plus the confession's monthly "
        "rule. The shared bulletin's 'Schedule of Masses' is two interleaved "
        "columns and tags the partner's entries: Sunday prints '8:30 AM: "
        "Armando & Angelina Colella' and '10:30 AM: Mass at St. Matthew', so "
        "the SUNDAY 10:30 on this row is St. Matthew's - which holds it "
        "correctly - while OLV's own 08:30 was missing entirely, as was "
        "Thursday 08:30 ('John Mark Sedlock'). Saturday 17:45 is right (the "
        "4:00 PM that day is tagged 'Mass at Saint Matthew'), and Monday, "
        "Wednesday and Friday correctly have none. "
        "The confession is the v2.5.17 two-rule shape in the form that slips "
        "past the phrase counter, because the second clause elides the "
        "weekday: 'Saturdays, 9:00 to 9:30 AM / At Saint Matthew Parish on the "
        "first and third Saturdays. / At Our Lady of Victory on the second and "
        "fourth Saturdays.' Stored with no note at all, it published every "
        "week; the note below is only this parish's half, so `derive_ordinal` "
        "reads weeks_of_month [2, 4]",
        drop_masses={("Sunday", 1030)},
        # Saturday 17:45 added 2026-09-26: the run dropped it and Thursday
        # 08:30 again, budget-held and unverified. The 09-27 listing prints
        # both - "Thursday, October 1 ... 8:30 AM: KayLynn Tafini" and
        # "Saturday, October 3 ... 4:00 PM: 5:45 PM: Mass at Saint Matthew |
        # Roy & Jean Sibit", the same interleave, 5:45 being OLV's. TREADMILL.
        add_masses=[
            MassTime(day=DayOfWeek.SUNDAY, time=830),
            MassTime(day=DayOfWeek.THURSDAY, time=830),
            MassTime(day=DayOfWeek.SATURDAY, time=1745),
        ],
        confession_times=[
            ConfessionTime(
                day=DayOfWeek.SATURDAY,
                start_time=900,
                end_time=930,
                notes="At Our Lady of Victory on the second and fourth Saturdays.",
            )
        ],
    ),
    # --- 2026-09-26: the four Oberlin slots, now UNcancelled ---------------
    #
    # The 2026-09-19 entries here restored them with cancelled=True, and the
    # 09-26 run re-derived all four flags, so those entries are retired. But
    # the flags are now wrong: the page is still the 20 September edition
    # ("Father Trask will be away this week", listing "Monday, September 21 /
    # 8:45 am .. at St. Patrick .. NO MASS"), and the absence it describes
    # ended on the 27th. `CurrentBulletin.pdf` is undated, so the run could not
    # tell - guard 7 now can, because the listing's own dates fall outside the
    # week the run assumes.
    # 2026-11-23: the September uncancels for shc / shc-pat are retired (that
    # absence ended 09-27, and neither flag has been set since).
    "shc": ManualFix(
        reason="cluster bleed from the shared listing, 2026-11-21. 'Tuesday, "
        "November 24 / 8:00 am ... Nativity of the BVM ... S. Amherst / 9:00 "
        "am ... Our Lady, Queen of Peace ... Grafton' are intentions said at "
        "other parishes; Sacred Heart's own weekdays are Thu/Fri 8:45 'at SHO'. "
        "The Wednesday '5:30-6:20 pm Eucharistic Adoration & Confession' sits "
        "above '6:30 pm ... at SPW' - St. Patrick Wellington's, which shc-pat "
        "already holds",
        # 2026-12-19: the same two, on Wednesday ('Wednesday, December 16 /
        # 8:00 am ... S. Amherst / 9:00 am ... Grafton').
        drop_masses={("Tuesday", 800), ("Tuesday", 900),
                     ("Wednesday", 800), ("Wednesday", 900)},
        confession_times=[
            ConfessionTime(day="Friday", start_time=700, end_time=830,
                           notes="Eucharistic Adoration & Confession"),
        ],
    ),
    # --- 2026-09-19 audit of the chronically unreliable rows ----------------
    #
    # Six rows read against their own bulletins. `immat-con-cle`, `0512`,
    # `0512-peace` and `1687` came back CORRECT and get no entry; `0582` is an
    # image-only scan whose text layer is nothing but ad pages, so its
    # First-Friday adoration stored as weekly cannot be settled here and is
    # left alone (inert anyway - UPDATE_ADORATION = False). These three are the
    # repairs.
    "1088": ManualFix(
        reason="the Saturday confession was wrong at BOTH ends and the Monday "
        "one had just been deleted. Its schedule lives on an image-only back "
        "cover, which is why three consecutive editions grep clean and no "
        "text-layer check can ever see it; rendered and read, the 2026-09-20 "
        "page prints 'Reconciliation: Sat. 3-3:30PM | Mon. 5:15PM - 6:00PM'. "
        "So Saturday is a single 30-minute window, not the stored 1530-1730 - "
        "which means the standing 2h00m span flag on this row was a TRUE "
        "positive all along, though not the two-slots-read-as-a-range shape it "
        "warns about. The 2026-09-19 run's 'removed Monday 1715' was simply "
        "wrong. Everything else on the row matches the same page ('Holy Mass: "
        "Mon. 6:15PM | Tues., Wed., Fri. 11AM / Sat. 4pm | Sun. 8AM, 10AM, "
        "11:45AM', adoration 'Mondays 9:30AM - 6PM')",
        confession_times=[
            ConfessionTime(day=DayOfWeek.SATURDAY, start_time=1500, end_time=1530),
            ConfessionTime(day=DayOfWeek.MONDAY, start_time=1715, end_time=1800),
        ],
        # 2026-11-28: Christmas Day 11:00 dropped as a "restatement" of the
        # weekly Friday 11:00 - the case v2.5.42's _is_christmas_mass exists
        # for, but the run predates its push. Retired 2026-12-05 (stored).
    ),
    "1905-smo": ManualFix(
        reason="two errors, both settled by the masthead's own site tags. "
        "(1) The Friday 17:30 Mass is St. PATRICK's and is First-Friday-only: "
        "'Friday - 12:00pm (SMO)  First Friday (ONLY)- 5:30pm (STP)'. The "
        "stored entry's own site_label even reads '(STP)', so v2.5.30's label "
        "is pointing straight at the row it belongs on - it moves to `1905` "
        "below. (2) The Friday confession is printed as 'Friday  12:30pm "
        "(SMO)'; the stored 12:45 was DERIVED from 'After Noon Mass' when the "
        "bulletin prints BOTH times and contradicts itself, so the stored "
        "12:45 is left alone - see below",
        drop_masses={("Friday", 1730)},
        # The confession is deliberately NOT touched. The 2026-09-19 audit read
        # the masthead's "Friday  12:30pm (SMO)" and called the stored 12:45
        # wrong, but the SAME edition's week listing prints "12:45pm(SMO-C) |
        # Confessions after Noon Mass". Both are printed, they differ by
        # fifteen minutes, and nothing on the page ranks one over the other -
        # the v2.5.11 listing-beats-the-box rule is about which LITURGIES are
        # celebrated this week, not about arbitrating a time the bulletin
        # states twice. This is the `1532` typo situation: only the parish can
        # settle it, so it is flagged here rather than guessed at.
    ),
    # --- 2026-09-19: two monthly Masses that were parked in `events` --------
    #
    # `utils/promote_monthly_masses.py` now moves these into the schedule at
    # extraction time, but only on a future run. These two entries put them in
    # today, and each carries the ordinal in its `notes` so the export derives
    # weeks_of_month rather than publishing them every week. Both were verified
    # against the parish's own masthead.
    #
    # RETIRE BOTH once a run has promoted them - they will then be no-ops, and
    # an add_masses entry is the one verb that would outlive a real
    # cancellation.
    "ss-c": ManualFix(
        reason="the First Saturday Mass was in `events` only. Masthead: "
        "'1st Saturday Mass & Lecture: 9:30am'. Promoted rather than merged "
        "because the parish has no other Saturday morning Mass - unlike its "
        "'1st Friday Mass & Benediction: 6:30pm', which IS the ordinary "
        "Monday-Friday 6:30pm Mass with Benediction added and must stay "
        "weekly",
        add_masses=[
            MassTime(
                day=DayOfWeek.SATURDAY,
                time=930,
                notes="First Saturday Mass & Lecture",
            ),
            # 2026-11-21: the monthly German Mass deleted in an off week (the
            # worker read the 11-15 edition, a third Sunday).
            MassTime(
                day=DayOfWeek.SUNDAY,
                time=1100,
                language="German",
                notes="First Sunday of every month",
            ),
            # 2026-12-12: the worker read the 12-06 edition (the 12-13 file
            # went up at 16:46 UTC, after its 05:00 run). Its listing has the
            # Dec 9 Candlelight Mass at 7:00 AM Latin and the model swapped it
            # for the weekly Wednesday 6:30 PM, which both editions print.
            # Retire after 12-19.
            MassTime(day=DayOfWeek.WEDNESDAY, time=1830),
        ],
        # 2026-09-26: a Sunday 09:30 "Mass" noted 'Rosary'. The masthead is
        # "Saturday 5:00pm / Sunday 8:00am & 11:00am" and "Rosary - Sundays:
        # 9:00am". Not a Mass.
        # 2026-12-12: Wednesday 07:00 Latin is the one-off Dec 9 Candlelight
        # Mass, published weekly. Retire after 12-19.
        drop_masses={("Sunday", 930), ("Wednesday", 700)},
        # 2026-10-03: the masthead's Mon-Fri 6:30 pm and "1st Friday Mass & Benediction:
        # 6:30pm" merged into one Friday 18:30 whose note derived [1], hiding the
        # weekly Mass three Fridays in four. Fixed in the sanitizer the same day.
        mass_note_fixes={("Friday", 1830): None},
    ),
    # --- 2026-09-19: ORDINAL SLOTS deleted because this was not their week ----
    #
    # A monthly slot is legitimately absent from three bulletins in four, and
    # the extractor drops it on those three. Nothing holds it: a one-slot
    # removal is far under PARTIAL_RETRACTION_RATIO, so it is written. Three
    # rows lost one in this run alone, and `0882`'s First Friday Mass has been
    # flapping in and out for four consecutive snapshots.
    #
    # THESE ARE A TREADMILL, not a repair - restoring them does nothing about
    # the mechanism, and the same three will go again the next time their week
    # is not the covered one. The structural fix is the per-slot ledger in
    # docs/design/schedule-stability.md, which already has to hold a slot that
    # is absent for one week; an ordinal slot is the same thing on a longer
    # period. Until then, do not retire these.
    "23926": ManualFix(
        reason="2026-09-19 dropped the last-Wednesday confession. Bulletin: "
        "'Reconciliation / Saturday, 3:00-4:00 p.m. ... Last Wednesday of each "
        "month at 6:00 p.m.' The 18:00 carries weeks_of_month [-1] in the "
        "export",
        confession_times=[
            ConfessionTime(
                day=DayOfWeek.SATURDAY,
                start_time=1500,
                end_time=1600,
                notes="Confessions also available by appointment with a priest.",
            ),
            ConfessionTime(
                day=DayOfWeek.WEDNESDAY,
                start_time=1800,
                notes="Last Wednesday of each month; confessions also available "
                "by appointment with a priest.",
            ),
        ],
        # 2026-10-31: Saturday 07:30 "Weekday Mass" is "Saturday, October 31 /
        # 7:30 a.m. COR Men's Group". Masthead weekdays: Mon/Thu/Fri 7:30.
        drop_masses={("Saturday", 730)},
    ),
    # --- Retired 2026-09-12: the 2026-09-05 Labor Day displacement block ----
    #
    # Fifteen rows were repaired by hand after the Labor Day run published a
    # displaced weekday as the recurring one (twelve restorations and remaps,
    # plus 0244's invented Monday and 1088's 2027-dated Mass). Every one of
    # them was re-extracted correctly by the 2026-09-12 run, off a normal week
    # with no holiday in it, so the table is no longer describing anything the
    # pipeline gets wrong.
    #
    # They are removed rather than left inert because `add_masses` is the one
    # verb that can do harm by doing nothing new: it keeps restoring a Mass, so
    # it would outlive a genuine cancellation and quietly republish a Mass the
    # parish had stopped celebrating. The `mass_time_fixes` entries key on the
    # wrong stored time and would silently remap a future Monday 09:00 that was
    # real. Verified before removal (stored recurring Monday, 2026-09-12 run):
    # 1794 06:28, 0039 08:30, 0599 07:00, 1101 07:00, 1286 07:00, 1397 12:00,
    # 1733 08:30, 5493 11:30, st-mary-painesville 12:15, 0691 08:00, 1170
    # 08:30, st-matthias 08:30; 0244 and 1088 hold no Monday at all.
    #
    # 0036 is the exception and is retired for the opposite reason: the run
    # removed its Monday 08:00 and was RIGHT to. Its masthead reads "M, W |
    # 8:00 a.m. (at St. Joseph)", so that Mass is the cluster partner's and
    # belongs on 0138's row. The hand repair had restored a Mass to the wrong
    # parish.
    #
    # st-mary-painesville-oh's entry also recorded that its stored Monday 06:45
    # "was wrong and is correctly gone". That reading was mistaken - the
    # 2026-09-13 masthead splits the week "Monday, Tuesday & Thursday 6:45AM /
    # Monday, Wednesday & Friday 12:15PM", so Monday genuinely has both, and
    # the 2026-09-12 run restored the 06:45 on its own.
    #
    # The durable fix for the class is still docs/design/schedule-stability.md,
    # and it is still needed: the 2026-09-12 run produced four more instances
    # of the same shape with no holiday anywhere near them, off ordinary parish
    # life - see the "one-week cancellation" note at the end of this table.

    # --- 2026-09-12 run: wrong writes, each checked against its own bulletin -
    #
    # Method was the same as the Labor Day sweep: diff the recurring Masses and
    # confessions in notion_snapshot.json at e0db5cc (2026-09-10) against the
    # 2026-09-12 run, then read each changed slot off that row's own 2026-09-13
    # bulletin. 44 fields changed; these are the ones that changed wrongly.

    "0414": ManualFix(
        reason="the Sunday 08:30 Mass was republished as 08:00, which is the "
        "WEEKDAY time one line below it. The 2026-09-13 bulletin's LITURGY "
        "SCHEDULE block for Saint Ann Church reads Saturday 4:00PM / Sunday "
        "8:30AM / Sunday 11:30AM / M,T,W,F 8:00AM - the times print in a "
        "column below the day labels, so a column slip picks up the wrong one. "
        "Its Sunday 11:30 and the four weekday 08:00 Masses are right and are "
        "left alone. Flagged 'not reproduced on a second extraction' at the "
        "time, which was correct (2026-09-12)",
        mass_time_fixes={("Sunday", 800): 830},
    ),
    "olhc-lodi": ManualFix(
        reason="Lodi's Sunday Mass was republished on SATURDAY - a day slip, "
        "not a time one, so mass_time_fixes cannot express it. The 2026-09-13 "
        "masthead lists the Sunday Masses by site: '8:30 a.m. - Lodi Worship "
        "Site / 9:00 a.m. - Litchfield / 10:30 a.m. - Seville / 11:00 a.m. - "
        "Nova'. The stored Saturday vigils in this bulletin are 4:00pm Seville "
        "and 6:00pm Litchfield - Lodi has none, so the row was left publishing "
        "a Saturday morning Mass and no Sunday Mass at all. Its Monday 18:00 "
        "is right ('6:00 p.m. - Lodi Worship Site'). Flagged 'not reproduced' "
        "(2026-09-12)",
        drop_masses={("Saturday", 830)},
        add_masses=[MassTime(day=DayOfWeek.SUNDAY, time=830)],
        # 2026-11-28: 'Adoration/Confessions Wednesday, Dec. 2, 2026 - 5pm - 7pm
        # - Lodi' went in as a weekly Wednesday 17:00-19:00. The standing line
        # is 'First Monday of the Month After 6PM Daily Mass - Lodi Site'.
        confession_times=[
            ConfessionTime(day="Monday", start_time=1900,
                           notes="First Monday of the month; after 6PM Daily "
                                 "Mass"),
        ],
    ),
    "1494": ManualFix(
        reason="the second Saturday confession slot was republished at 16:00, "
        "which is when the Mass it is supposed to follow STARTS. The bulletin "
        "prints 'Confession | Saturday | 3:00pm - 3:45pm & after 4:00pm Mass', "
        "and the slot kept its own note saying 'After the 4:00pm Mass' while "
        "moving on top of it. The vigil is 4:00pm and a Sunday-obligation Mass "
        "runs about an hour, so the stated start is 17:00, open-ended - the "
        "bulletin gives no end. The 15:00-15:45 slot is transcribed exactly "
        "and is unchanged. Flagged 'removed Saturday 1700 (still printed in "
        "bulletin)' AND 'not reproduced', both correct (2026-09-12)",
        confession_times=[
            ConfessionTime(day=DayOfWeek.SATURDAY, start_time=1500, end_time=1545),
            ConfessionTime(
                day=DayOfWeek.SATURDAY,
                start_time=1700,
                end_time=None,
                notes="After the 4:00pm Mass; and by appointment",
            ),
        ],
    ),
    "1060": ManualFix(
        reason="the run replaced a real Saturday confession with a one-off "
        "event. The masthead's RECONCILIATION line reads 'Saturday | 3:00 p.m. "
        "or by appointment' and the week's calendar repeats '3:00pm "
        "Confessions | Church'; what replaced it, Wednesday 18:00-19:00 noted "
        "'During Family Friendly Holy Hour', is a DATED calendar item - "
        "'Family Friendly Holy Hour ... Wednesday, September 16, 2026 | 6-7 "
        "p.m. in the Church' - and a holy hour is not a standing confession "
        "slot. No end time is printed for the Saturday slot, so it stays open- "
        "ended. Flagged 'not reproduced' (2026-09-12)",
        confession_times=[
            ConfessionTime(
                day=DayOfWeek.SATURDAY,
                start_time=1500,
                end_time=None,
                notes="Or by appointment",
            ),
        ],
    ),
    # --- RETIRED 2026-09-26: "20822" Saturday 17:00. This entry was WRONG.
    # It rested on the 09-05/06 offering table counting 42 people at a
    # "Saturday 5:00 pm" Mass. The 09-19/20 table lists three Masses, not
    # four - "Sabado 7:00 pm | 105*", "Sunday 9:30 am | 110", "Domingo
    # 12:00 pm | 225" - and neither the masthead nor two weeks of listings
    # print a 5:00. The English vigil has ended; the run's removal was right.
    # --- RETIRED 2026-09-19: "0882" Friday 18:30 -----------------------------
    #
    # This entry was WRONG and had been deleting a real Mass. It was added on
    # 2026-09-12 reasoning that "there is no 6:30 of any kind in the document"
    # - true of that week's document, and true of three documents in four,
    # because the Mass is a FIRST FRIDAY Mass. Its two stored notes say so as a
    # matched pair, "First Fridays only" on the 18:30 and "Except on First
    # Fridays" on the 08:00, and the export derives weeks_of_month [1] and
    # excluded_weeks [1] from them.
    #
    # Settled by fetching the two First Friday editions (PO URLs are
    # date-constructed, so this costs one curl each). Both print it, and print
    # 08:00 on every other weekday:
    #
    #     20260802B:  Thursday, 8/6  8:00 AM   Friday,8/7  6:30 PM
    #     20260830B:  Thursday, 9/3  8:00 AM   Friday,9/4  6:30 PM
    #
    # The Mass had been flapping in and out of the row for four consecutive
    # snapshots, which is what this entry was doing to it.
    #
    # THE GENERAL LESSON, and it applies to the fabricated-time check itself:
    # a monthly slot is `recurring` but is printed about once a month, so on
    # the other three weeks `verify_times` sees a time the page never prints
    # and reports a fabrication. Before dropping anything that carries an
    # ordinal note, check an edition from the week it actually falls in.
    "1532": ManualFix(
        reason="the bulletin's WEEKDAY MASSES block prints 'Monday | 9:00am / "
        "Tuesday | 9:00am / Wednesday | 9:00am / Friday | 9:00pm' - the Friday "
        "PM is a typo, identified as one back in v2.5.19 and still uncorrected "
        "in the 2026-09-13 edition. The body settles it: 'On Friday, September "
        "18th at 9AM we will have an Anointing Mass'. The 2026-09-12 run "
        "transcribed the masthead literally and ADDED 21:00 beside the "
        "existing Friday 09:00, so the row published both. Dropping the 21:00 "
        "is the whole fix; rule 1 of prompt v3 (transcribe, never normalise) "
        "means the extractor will keep re-emitting it, so this is a treadmill "
        "until the parish corrects its own masthead. "
        "ALSO 2026-09-19: that run dropped Thursday AND Friday 09:00, and only "
        "Friday was wrong, so Friday is restored here. THURSDAY WAS RIGHT TO "
        "GO - the masthead lists Thursday 9:00am under MORNING PRAYER, not "
        "WEEKDAY MASSES, and the week's listing reads 'Sept. 24, 2026 | 9:00AM "
        "/ Weekday / Morning Prayer'. Friday is a real Mass with an intention "
        "('Sept. 25, 2026 | 9:00AM / Weekday / Elizabeth Goodrich')",
        drop_masses={("Friday", 2100), ("Thursday", 900)},  # Thu 9:00 is Morning Prayer (2026-10-03)
        add_masses=[MassTime(day=DayOfWeek.FRIDAY, time=900)],
    ),
    "0242": ManualFix(
        reason="a one-week substitution published as recurring. The masthead "
        "reads 'Daily Mass: 6:45 AM MTWThF / 8:30am Saturday / 12:15 PM MWF', "
        "so Wednesday is 06:45 and 12:15. The week's listing shows 'Wed Sept "
        "16 ... 6:45AM ... 8:30AM' - an 08:30 standing in for the 12:15 on one "
        "day - and the v2.5.11 rule (listing beats masthead) promoted it to "
        "weekly. The row kept its Wednesday 12:15, so this is an extra Mass "
        "rather than a swap, and its genuine Saturday 08:30 is untouched. "
        "Flagged 'not printed in bulletin - suspicious' AND 'not reproduced' "
        "(2026-09-12). "
        "ALSO 2026-09-19: the run dropped the First Saturday CONFESSION. "
        "Bulletin: 'SACRAMENT OF RECONCILIATION / Saturdays 4:00PM and 8:30AM "
        "first Saturdays of each month.' The 08:30 carries weeks_of_month [1] "
        "in the export, so it published correctly until this run. See the "
        "ORDINAL SLOTS note above - this half is a treadmill, the Wednesday "
        "drop is not",
        # Wednesday 08:30 drop retired 2026-10-12: the masthead changed to
        # "Daily Mass: 6:45 AM MTWThF / 8:30am Wednesday & Saturday / 12:15 PM
        # Monday & Friday", so 08:30 is now the standing Wednesday Mass and
        # the Wednesday 12:15 is gone (the run made both changes correctly).
        confession_times=[
            ConfessionTime(day=DayOfWeek.SATURDAY, start_time=1600),
            ConfessionTime(
                day=DayOfWeek.SATURDAY,
                start_time=830,
                notes="First Saturday of each month",
            ),
        ],
        # The 2026-11-28 Midnight Mass move retired 2026-12-19: v2.5.43 does
        # it, and the add only merged a second label on.
    ),
    "visitation-of-mary-parish-akron-oh": ManualFix(
        reason="two entries belonging to the OTHER parish in this shared "
        "bulletin. It prints two headed blocks: under 'Visitation of Mary', "
        "Saturday 4:00PM vigil, Sunday 10:30AM and weekdays 8:00AM; under "
        "'St. John the Baptist', Sunday 10:00AM and Thursday 5:30PM. The "
        "added Sunday 12:00 is in neither - the only noon in the document is "
        "'St. Anne's Guild meets ... at 12 NOON'. The Thursday 17:00-17:30 "
        "confession sits directly before SJB's Thursday 17:30 Mass and "
        "visitation-of-mary-parish-akron-oh-sjb already holds it identically; "
        "this row's own Thursday Mass is 08:00. Its Saturday 15:00-15:30 "
        "confession is unchanged and kept (2026-09-12). The Sunday 12:00 DROP "
        "was retired 2026-10-12: the masthead now prints 'Swahili Mass: 12:00 "
        "Noon Last Sunday of the Month only', and the run stored it with that "
        "note, which derives weeks_of_month [-1]",
        confession_times=[
            ConfessionTime(day=DayOfWeek.SATURDAY, start_time=1500, end_time=1530),
        ],
    ),
    "visitation-of-mary-parish-akron-oh-sjb": ManualFix(
        reason="St. John the Baptist's Sunday Mass is 10:00AM, which this row "
        "already holds; the added Sunday 14:00 is in no block of the "
        "2026-09-13 bulletin. Its own note gives it away - '2026 schedule (see "
        "specific dates)' is extraction commentary of the kind v2.5.11 says "
        "must never reach `notes`, and it is the tell that the model was "
        "reading a dated listing rather than a standing schedule. Its Thursday "
        "17:30 Mass and the 17:00-17:30 confession before it are correct and "
        "are left alone (2026-09-12)",
        drop_masses={("Sunday", 1400)},
        # Corrected 2026-09-26: the 14:00 is NOT fabricated. The masthead
        # prints "Vietnamese Sunday Mass Schedule 2026: 2:00PM on 1.11, 2.8,
        # 3.15, 4.12, 5.10, 6.14, 7.12, 8.16, 9.13, 10.11, 11.15 and 12.13" -
        # a list of dates, no ordinal, so it cannot be weeks_of_month and the
        # run published it weekly. Stated as the dated Masses still to come.
        add_masses=[
            MassTime(
                day=DayOfWeek.SUNDAY,
                time=1400,
                mass_date=d,
                language="Vietnamese",
                notes="Vietnamese Sunday Mass",
            )
            for d in ("2026-10-11", "2026-11-15", "2026-12-13")
        ],
    ),
    "1905": ManualFix(
        reason="the added Friday 12:45 confession is St. Mary of the "
        "Oaks's, not St. Patrick's. The bulletin tags every line with a site "
        "code: 'Friday 12:30pm (SMO)' in the masthead and '12:45pm(SMO-C) | "
        "Confessions after Noon Mass' in the week's listing are both SMO, "
        "which is the 1905-smo row and already holds them. St. Patrick's own "
        "confession is the listing's '4:50-5:20 (STP-R)', stored correctly as "
        "Monday 16:50-17:20. Flagged 'not printed in bulletin - suspicious' "
        "AND 'not reproduced' (2026-09-12)",
        confession_times=[
            ConfessionTime(day=DayOfWeek.MONDAY, start_time=1650, end_time=1720),
        ],
        # 2026-10-03: the First Friday 17:30 add is retired - v6 extracts it
        # itself ("First Friday only").
    ),
    # Retired 2026-09-12, same day it was written, by `site_label`.
    #
    # It existed because the Our Lady of Victory bleed was only visible in a
    # note the model rewrote every run: the SITE_EXCLUSIONS note rule dropped
    # four of OLV's Masses off this row on the scheduled run, and a
    # re-extraction of the SAME bulletin an hour later emitted them with no
    # note at all, so the rule saw nothing and the bleed came straight back
    # within the afternoon. Hence a hand-stated drop of every 08:30 on the row.
    #
    # `site_label` removes the reason for it. The bulletin tags those lines
    # "Mass at Our Lady of Victory" and the model now transcribes the tag into
    # a field of its own instead of composing prose about it, so the exclusion
    # matches something stable. Two consecutive live extractions dropped all
    # four, Sunday 08:30 included - the entry that no rule could previously
    # reach - and the row now holds exactly its own Wed/Fri 08:00, Sat 16:00
    # and Sun 10:30.
    #
    # If an unlabelled copy ever comes back, this is the treadmill to restore:
    #     drop_masses={("Sunday", 830), ("Tuesday", 830), ("Thursday", 830)}
    # St. Matthew has no 08:30 of its own, which is what made that safe.


    "1285": ManualFix(
        reason="stored adoration was the bulletin's 'adorers are needed' list - "
        "eight overnight coverage slots plus a lone Thursday. The bulletin says "
        "'Adoration is Thurs-Sun'; the other adoration lines on that page belong "
        "to the other parishes sharing the bulletin (confirmed by hand 2026-08-05)",
        adoration_times=[
            AdorationTime(day=day, start_time=0, end_time=0, end_next_day=True,
                          notes="Adoration runs continuously Thursday through Sunday")
            for day in ("Thursday", "Friday", "Saturday")
        ] + [
            AdorationTime(day="Sunday", start_time=0, end_time=None,
                          notes="Adoration runs continuously Thursday through "
                                "Sunday; the bulletin does not state when it ends")
        ],
    ),
    "0116": ManualFix(
        reason="app feedback 2026-10-02: the Adoration Chapel is exposed all "
        "week except across the weekend Masses - from after the last Sunday "
        "Mass (10:30) until the Saturday 4:30 pm Vigil. The bulletin names the "
        "chapel but prints no hours, so nothing in an extraction can state "
        "this. Replaces the only stored slot, Thursday Evening Prayer with "
        "Benediction, whose own note said it was not labelled adoration",
        adoration_times=[
            AdorationTime(day="Sunday", start_time=1130, end_time=0, end_next_day=True,
                          notes="After the 10:30 am Mass"),
        ] + [
            AdorationTime(day=day, start_time=0, end_time=0, end_next_day=True)
            for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
        ] + [
            AdorationTime(day="Saturday", start_time=0, end_time=1630,
                          notes="Until the 4:30 pm Vigil Mass"),
        ],
    ),
    # 0069 / 1548: NOT week-specific after all. First written for the
    # convocation week, but the 2026-10-10 run flagged the same three slots off
    # the same masthead, which both parishes print every week:
    #   Mass Schedule   St Therese   Ss. Peter and Paul
    #   Monday          6:30 pm      No Mass
    #   Thursday        8:30 am      No Mass
    #   Friday          No Mass      8:30 am
    # Each parish's empty cell sits beside the other's time. Uncancel only
    # clears a set flag, so these are a TREADMILL that has to be re-applied
    # after every run until the detector can tell a masthead from a dated
    # listing (both listings are dated - "Tuesday October 13th NO MASS"). A
    # real cancellation of one of these three slots would be cleared too;
    # check the dated listing before applying.
    # Retired 2026-10-12: 1639 (convocation-week chart; not re-flagged).
    "0069": ManualFix(
        reason="standing two-column masthead (St. Therese | Ss. Peter & Paul): "
        "'friday no mass 8:30 am' is St. Therese's empty cell beside this "
        "parish's Mass. Re-flagged 2026-10-10: standing, not one week",
        uncancel_masses={("Friday", 830)},
    ),
    "1548": ManualFix(
        reason="the same two-column masthead as 0069, other column: 'monday "
        "6:30 pm no mass', 'thursday 8:30 am no mass'. Re-flagged 2026-10-10: "
        "standing, not one week",
        uncancel_masses={("Monday", 1830), ("Thursday", 830)},
    ),
    # Retired 2026-10-03 (v2.5.37 triage): 0134 and 1704 (09-26 uncancels for
    # convocation notices a week early - this week those flags are TRUE);
    # 0042, our-lady-of-mount-carmel-wickliffe-oh, saint-albert-the-great-
    # north-royalton-oh (monthly confessions the old prompt refused - v6 now
    # extracts them with their ordinal); 1101 (a past dated Mass); scas-e (the
    # row now reads masses-en.html, which carries the schedule); 0085 (its
    # Saturday 07:30 restore was wrong - the 10-04 listing has none); olp-cle
    # (v6 extracts the Igbo last-Sunday Mass itself).
    # ---- 2026-10-31 run triage (All Saints Sunday / All Souls Monday) ----
    # Covers the 10-17, 10-24 and 10-31 runs, triaged together against each
    # row's 11-01 bulletin. NOT repaired, deliberately: All Souls evening
    # Masses published as a weekly Monday (0036, 0080, 0691, 5493, scas-e,
    # st-mary-cleveland-oh, 1137-svdp, our-lady-of-victory, and the two
    # *replaced* rows 1584 Mon 17:00 -> 19:00 and saint-john-bosco Mon 07:30 ->
    # 19:00), plus immat-con-cle's starred this-week-only times. Each is
    # exactly right for the coming week and should revert on the 11-07 run;
    # stating them here would only add entries to retire. CHECK after 11-07.
    # Retired 2026-11-23: 1733 (one-week Sunday uncancels), 1101 (a dated
    # 11-07 Mass, past), 1687's Sunday 11:30 uncancel (it would have cleared a
    # TRUE flag in the 12-06 week). Every All Souls Monday above reverted on
    # its own by 11-21, as predicted.
    # ---- 2026-11-21 run triage (Thanksgiving week; covered week 11-22..28) ----
    # Thursday and Friday were held. Entries marked RETIRE are one-week.
    "0077": ManualFix(
        reason="St. Hilary's and St. Victor's schedules bled in on 11-14 from "
        "the neighbour table under the masthead ('St.Hilary Mass Schedule / "
        "St.Victor Mass Schedule'); 11-21 removed most of them, but the "
        "Thanksgiving hold froze Thursday and Friday and kept the bleed there. "
        "Guardian Angels' own masthead: 'Saturday Vigil 5pm / Sunday 9am & 11am "
        "/ DAILY MASS Mon, Tues, Thurs, Fri 8am'. Wednesday 07:00 came back "
        "via the cancellation restore",
        drop_masses={("Thursday", 700), ("Friday", 700), ("Friday", 730),
                     ("Wednesday", 700)},
    ),
    # Retired 2026-11-30: 1831's Thursday 08:30 uncancel (the 12-03 listing
    # prints "Thursday, December 3 / No Mass", so it would clear a TRUE flag);
    # 5493's Mon/Tue/Wed 11:30 adds and Monday 18:30 drop (the 11-28 run kept
    # all three and emitted no Monday 18:30); 1855-clem's and st-mary-berea-
    # oh's dated Thanksgiving entries (past).
    "5493": ManualFix(
        reason="Thu/Fri 11:30 published CANCELLED for the week of Nov 29 off a "
        "STALE bulletin: the 11-28 run took the 11-22 edition (the 11-29 file "
        "went up Mon 11-30, 15:20 UTC), whose 'MASS: NO MASS' was Thanksgiving "
        "week's. Retired 2026-12-05. 2026-12-05: the four Saint Ann Shrine "
        "weekday 11:30s dropped on one draw ('NOT reproduced'); masthead "
        "'Weekdays: 9:00 am in church, 11:30 am in Saint Ann Shrine'. "
        "Tuesday's survived under the holiday hold. 2026-12-12: and then "
        "Tuesday's dropped too",
        add_masses=[MassTime(day=d, time=1130, notes="Saint Ann Shrine")
                    for d in (DayOfWeek.MONDAY, DayOfWeek.TUESDAY,
                              DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY,
                              DayOfWeek.FRIDAY)],
    ),
    "1855": ManualFix(
        reason="Saturday 08:15 is monthly, not gone: 'First Saturday • 8:15am "
        "at St. Luke'. Dropped in a week it does not fall in",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=815,
                             notes="First Saturday")],
        # 2026-12-05: Wednesday and Thursday 18:30 added (LIKELY WRONG WRITE).
        # The week prints 6:30pm only on Dec 7 (St. Luke, the Holy Day vigil)
        # and Dec 8 (St. James); Wed/Thu are 8:15/9:00 am.
        drop_masses={("Wednesday", 1830), ("Thursday", 1830)},
    ),
    # Retired 2026-11-30: "20822" Thursday 18:30 drop. It was WRONG - the
    # English masthead has no weekday evening Mass, but the Spanish one reads
    # "ESPAÑOL ... Miércoles, Jueves - 6:30pm", and the 11-28 run stored both.
    "sp-l": ManualFix(
        reason="the row has been reading 2020 bulletins since 2026-08-15. The "
        "page lists both '11-22-26.pdf' (link text 'November 22, 2026') and "
        "the 2020 archive's 'November_22_bulletin_8x11.pdf' (link text "
        "'November 22, 2020'); the year-less name parses to 2026-11-22 too, "
        "and 'bulletin' in it wins the tie (score 55 v 35). Nov 22 is a Sunday "
        "in both years. The 2026 masthead: 'Weekday Mass: Tue 8:00am, Fri "
        "12:00noon / Weekend Mass: Saturday Vigil 5:00pm, Sunday 9:00am / "
        "Confession: Saturday 4-4:30pm / Adoration: 2nd Monday of Month "
        "7-8:00pm / Morning Prayer: Mon, Wed 8:00am'. So Mon/Wed 08:00 are "
        "Morning Prayer, and the Friday noon 'No Mass' is 2020's - in 2026 "
        "'there will be NO Mass on Thanksgiving Day ... There will be Mass at "
        "Noon on Friday as usual'. A treadmill until the ranker is fixed. "
        "2026-11-30: fixed in v2.5.41 - the 11-28 run took '11-28-26.pdf' "
        "(the parish's name for the Nov 29 edition) and stored exactly the "
        "masthead, so the Mass drops and the uncancel are retired. The "
        "adoration stays: UPDATE_ADORATION = False means no run rewrites it",
        adoration_times=[
            AdorationTime(day="Monday", start_time=1900, end_time=2000,
                          notes="2nd Monday of the month"),
        ],
        # 2026-12-05: the cluster box (St. Edward Ashland, St. Stephen West
        # Salem, the Newman Center) came out as three more sites and the
        # blind-merge branch folded them in: 11 Masses and 3 confessions that
        # are not St. Peter's ('NOT reproduced'). sp-l is now in
        # SINGLE_SITE_PARISHES; this clears the one write. Masthead (image):
        # Tue 8:00am, Fri 12:00noon, Sat 5:00pm, Sun 9:00am; Confession
        # Saturday 4-4:30pm.
        drop_masses={("Monday", 800), ("Thursday", 800), ("Friday", 800),
                     ("Saturday", 1630), ("Saturday", 1600), ("Sunday", 830),
                     ("Sunday", 1100), ("Sunday", 1030), ("Sunday", 1630),
                     ("Wednesday", 1600), ("Wednesday", 1115)},
        confession_times=[ConfessionTime(day="Saturday", start_time=1600,
                                         end_time=1630)],
    ),
    "13722": ManualFix(
        reason="Advent confessions on specific dates published as weekly "
        "Wednesday slots: 'Confession will be available every Saturday in the "
        "church from 3:30 p.m. to 4:00 p.m., on these Wednesdays: December 2 "
        "and 9th from 5:15-6:15 ... and December 16th from 7-8 p.m.; and on "
        "Friday, December 18th'. A confession has no date field, so the dated "
        "ones cannot be published at all; the masthead is 'Confessions "
        "Saturday 3:30-4:00pm'",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1600),
        ],
        # 2026-12-05: Mon/Thu/Fri 09:00 dropped on one draw ('NOT
        # reproduced'). Masthead: 'WEEKDAY MASS Monday-Tuesday-Thursday-Friday
        # 9:00am (Chapel)', and the listing prints each.
        add_masses=[MassTime(day=d, time=900, notes="(Chapel)")
                    for d in (DayOfWeek.MONDAY, DayOfWeek.THURSDAY,
                              DayOfWeek.FRIDAY)],
    ),
    "1736": ManualFix(
        reason="Wednesday 19:30-20:30 is a one-off: 'St. Anselm / Wednesday, "
        "December 9 / EVENING OF CONFESSION / MASS: 7:00 / ... CONFESSION: "
        "7:30-8:30'. Masthead: 'Reconciliation / Saturday ... 2:30-3:30 p.m.* "
        "*Or by appointment'",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1430, end_time=1530,
                           notes="Or by appointment"),
        ],
    ),
    "0241": ManualFix(
        reason="Saturday 14:30-15:30 and Wednesday 18:30-20:00 were added "
        "'not printed in bulletin' (reproduced); neither appears in the text "
        "layer, and the masthead reads 'RECONCILIATION / Saturdays at 3:00 PM "
        "in the church, or by appointment' - no end, so 15:00-16:00 invents "
        "one. Most likely an Advent graphic, the same week 13722/1736/1485 "
        "published theirs",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500,
                           notes="or by appointment"),
        ],
    ),
    "29182": ManualFix(
        reason="cluster bleed, locked in by the partial-retraction guard. The "
        "10-17 run (NOT reproduced) replaced St. Mary Akron's Sunday 9:00 / "
        "1:00 with St. BERNARD's schedule (Sun 10/12/8pm, Mon-Fri 12:10, Sat "
        "4:30 - cf. 22544's masthead), and the 10-24 and 10-31 runs, which "
        "extracted the right two Masses, were both HELD because correcting it "
        "drops 9 of 9 stored slots. The bulletin: 'Mass Times / Sunday Mass "
        "9:00 a.m., 1:00 p.m.' and 'SACRAMENT OF RECONCILIATION / At St. "
        "Bernard ... / At St. Mary / Sunday 12:40-1:00 p.m.'",
        drop_masses={("Sunday", 1000), ("Sunday", 1200), ("Sunday", 2000),
                     ("Saturday", 1630)}
        | {(d, 1210) for d in ("Monday", "Tuesday", "Wednesday", "Thursday",
                               "Friday")},
        add_masses=[MassTime(day=DayOfWeek.SUNDAY, time=900),
                    MassTime(day=DayOfWeek.SUNDAY, time=1300)],
        confession_times=[ConfessionTime(day="Sunday", start_time=1240,
                                         end_time=1300)],
    ),
    "0090": ManualFix(
        reason="Saturday 09:00 published weekly; it is the First Saturday Mass "
        "('Saturday, November 7th / 8:20 AM First Saturday Devotion - Church / "
        "9:00 AM Mass'). The masthead's weekdays are Mon-Fri only. Noted so "
        "the export derives weeks_of_month [1]",
        mass_note_fixes={("Saturday", 900): "First Saturday Mass"},
    ),
    "st-jerome-cleveland-oh": ManualFix(
        reason="Saturday 08:30 published weekly; the listing reads 'Saturday, "
        "November 7 ... Weekday, First Saturday / 8:30 a.m.', and the Saturday "
        "before it (Oct 31) has only the 4:00 p.m. vigil",
        mass_note_fixes={("Saturday", 830): "First Saturday"},
        # 2026-12-05: 'Holy Hour Schedule December 9: St. Jerome 6:30pm
        # Confessions 7pm Holy Hour' - 'weekly rather than once a month
        # ALTERNATING' between the two churches, so it is not weekly here.
        # Dated; the standing line is 'Saturday before Mass ~ 3:00 to 3:30'.
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1530,
                           notes="Before Mass"),
            # The dated Dec 9 entry retired 2026-12-19 (past; the 12-19
            # block states Dec 23).
        ],
    ),
    "0342": ManualFix(
        reason="Wednesday 19:00 is in no masthead line ('Saturdays (vigil) "
        "4:00PM / Sundays 11:00AM / Mondays & Thursdays: 8:00AM'); St. "
        "Jerome's shared listing has '7:00 p.m. Holy Hour, Holy Redeemer'",
        drop_masses={("Wednesday", 1900)},
    ),
    "1714": ManualFix(
        reason="Sunday 08:30 in no masthead line ('Sunday 9:00 am | 11:00 am'); "
        "added 10-24, NOT reproduced. 2026-11-28: Divine Word's whole schedule "
        "bled in from the 'Our Cluster Parish: Divine Word ... Mass Times "
        "Saturday Vigil 4:30 p / Sunday 8:30 a and 11:00 a / Daily Mass M-F "
        "8:30 a / Confessions Saturdays 3:30-4:15 p' box - St. Noel's own "
        "masthead is 'Daily Mass Monday, Tuesday, Wednesday, and Friday 8:30 am "
        "[ No Mass on Thursday ]' and 'reconciliation Saturday 3:30-4:30 pm'",
        drop_masses={("Sunday", 830), ("Saturday", 1630), ("Thursday", 830)},
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1630),
        ],
    ),
    "1352": ManualFix(
        reason="Sunday 15:30 'Married in Christ Mass' published weekly. The "
        "masthead (image-only, read off page 1) is 'Saturday 4:30pm Vigil / "
        "Sunday 9:00am, 11:00am / Monday thru Friday 8:30am'; added 10-24, NOT "
        "reproduced",
        drop_masses={("Sunday", 1530)},
    ),
    "our-lady-of-mount-carmel-wickliffe-oh": ManualFix(
        reason="Friday 12:45 is 'FRIDAY, November 6 FIRST FRIDAY ... School "
        "Mass, C - 12:45 p.m.' on the parish calendar; the masthead's Friday "
        "is 7:00 a.m. (Chapel) only. 2026-11-28: it is MONTHLY, not spurious - "
        "'FRIDAY, December 4 ... First Friday Confessions ... School Mass, C - "
        "12:45 p.m.' again. Was a drop; now stated with its ordinal so the "
        "export derives weeks_of_month [1]",
        mass_note_fixes={("Friday", 1245): "First Friday school Mass (Church)"},
        # 2026-12-05: the Dec 7 evening Mass ('MONDAY, December 7 ... 7:00
        # p.m.') is the Holy Day vigil, published as a weekly Monday 19:00; and
        # the Dec 8 7 pm Mass ('7AM & 7PM Masses in the Church') was lost - its
        # weekly twin went in, the hold froze Tuesday, the dated copy had been
        # dropped as its restatement. Dated adds inert after 12-08.
        drop_masses={("Monday", 1900)},
        add_masses=[
            MassTime(day=DayOfWeek.FRIDAY, time=1245,
                     notes="First Friday school Mass (Church)"),
            MassTime(day=DayOfWeek.MONDAY, time=1900, mass_date="2026-12-07",
                     notes="Vigil of the Immaculate Conception"),
            MassTime(day=DayOfWeek.TUESDAY, time=1900, mass_date="2026-12-08",
                     notes="Immaculate Conception (Holy Day of Obligation)"),
        ],
    ),
    "st-mary-cleveland-oh": ManualFix(
        reason="Wednesday 12:00 is one week's extra intention ('Wednesday: "
        "(11/4) ... 7:45 a.m. ... 12:00 noon Deceased members of the Slovenska "
        "Pristava Pensioners'); every other weekday is 7:45 only",
        # Retired 2026-11-30: the 11-21 mis-dated Thanksgiving drop + add.
        # 2026-12-05: Monday 19:00 is the Holy Day vigil ('Monday: (12/7) ...
        # 7:00 p.m.'), published weekly; the Dec 8 Masses ('8:00 a.m. ...
        # 7:30 p.m.') were lost - dropped as restatements of weekly copies the
        # holiday hold then declined. Dated adds inert after 12-08.
        drop_masses={("Wednesday", 1200), ("Monday", 1900)},
        add_masses=[
            MassTime(day=DayOfWeek.MONDAY, time=1900, mass_date="2026-12-07",
                     notes="Vigil of the Immaculate Conception"),
            MassTime(day=DayOfWeek.TUESDAY, time=800, mass_date="2026-12-08",
                     notes="Immaculate Conception"),
            MassTime(day=DayOfWeek.TUESDAY, time=1930, mass_date="2026-12-08",
                     notes="Immaculate Conception"),
        ],
    ),
    "0674": ManualFix(
        reason="Tuesday 08:45 dropped on 10-17 and never re-extracted, though "
        "the masthead reads 'MON, WED & THURS 9:00a / TUES, 8:45a at VASJ "
        "Chapel' and the 11-03 listing prints '8:45am | For the People of OLL "
        "and VASJ (VASJ)'. SUSPENDED 2026-12-12: 'TUESDAY MASSES ARE AT 9AM "
        "AT OLL UNTIL JANUARY 12', and the run extracted that by itself. "
        "Restore the add (or retire it, if the run gets it) after Jan 12",
        # add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=845,
        #                      notes="At VASJ Chapel")],
    ),
    "1094": ManualFix(
        reason="the First Friday 19:00 (stored 10-12 with note 'First "
        "Friday'; neighbour table 'St. Bede: M-W & F 9 am (7 pm 1 Fri)') was "
        "dropped on 10-31, when Nov 6's First Friday is the dated All Souls "
        "Remembrance Mass at the same hour (monthly-dropped)",
        add_masses=[MassTime(day=DayOfWeek.FRIDAY, time=1900,
                             notes="First Friday")],
    ),
    "amherst": ManualFix(
        reason="Thursday 20:00-20:30 'After the 7:00 p.m. Mass' duplicates the "
        "masthead's 'Thursday - Individual Reconciliation 7:30 - 8:30 P.M.' "
        "(the listing: 'Confessions to follow Mass until 8:30 p.m.'). LIKELY "
        "WRONG WRITE",
        confession_times=[
            ConfessionTime(day="Thursday", start_time=1930, end_time=2030,
                           notes="Individual Reconciliation"),
            ConfessionTime(day="Saturday", start_time=1100, end_time=1200,
                           notes="Individual Reconciliation"),
        ],
        # 2026-11-28: Friday 09:00 dropped on one draw (LIKELY WRONG WRITE).
        # Masthead 'Mass: Monday, Friday 9:00 A.M. - St. Joseph Parish', and
        # the listing prints 'FRIDAY, DECEMBER 4th - Mass at St. Joseph Parish
        # 9:00 a.m.'. RETIRE once a run re-extracts it.
        add_masses=[MassTime(day=DayOfWeek.FRIDAY, time=900,
                             site_label="St. Joseph Parish")],
    ),
    # ---- 2026-11-28 run triage (Advent I; covered week 11-29..12-05) ----
    # Three classes dominate. (1) Advent/Christmas-week confessions printed
    # with DATES went in as weekly slots - a confession has no date field, so
    # they cannot be published at all; each row is restated to its standing
    # schedule. (2) Christmas/Holy Day dated Masses lost because v2.5.42 was
    # committed but not pushed when the run started. (3) Ordinary wrong writes.
    # NOT repaired, deliberately: the Thursday Dec 3 one-week times at 1101,
    # 1772, 1608, 22544, 0083 (each is what the listing prints for THIS week,
    # and reverts next run), immat-con-cle's novena week ('no morning Masses
    # this week'), 1137's Thursday moving to St. Patrick in the listing, and
    # the cluster's genuine Advent changes (0042, 21865, sfds-a - 'Beginning
    # this Sunday, our parish cluster will implement the following updates').
    "1170": ManualFix(
        reason="(1) 'NURSING HOME MASSES / 1ST THURSDAY, 10:00 MADISON HEALTH "
        "CARE / 2ND THURSDAY, 11:00 CARDINAL WOODS / 3 THURSDAY, 2:00PM ARCOLA "
        "CREEK' published as three Thursday Masses at the church; they are said "
        "at the homes. (2) Two 'Special Advent confession time' slots published "
        "weekly; the masthead is 'Saturday 3:00-3:45pm and 7:30pm-8:00pm / "
        "Sunday 9:45-10:45am'. (3) Seven Christmas / Mary, Mother of God dated "
        "Masses stored 11-21 and lost because the run predates v2.5.42's "
        "carry-forward. RETIRE the dated adds after 01-01",
        drop_masses={("Thursday", 1000), ("Thursday", 1100), ("Thursday", 1400)},
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1545),
            ConfessionTime(day="Saturday", start_time=1930, end_time=2000),
            ConfessionTime(day="Sunday", start_time=945, end_time=1045),
        ],
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=t, mass_date="2026-12-24",
                     notes="Christmas Eve") for t in (1600, 2000)
        ] + [
            MassTime(day=DayOfWeek.FRIDAY, time=t, mass_date="2026-12-25",
                     notes="Christmas Day") for t in (900, 1100)
        ] + [
            MassTime(day=DayOfWeek.THURSDAY, time=1600, mass_date="2026-12-31",
                     notes="Holy Day of Obligation Vigil (Mary, Mother of God)"),
        ] + [
            MassTime(day=DayOfWeek.FRIDAY, time=t, mass_date="2027-01-01",
                     notes="Holy Day of Obligation (Mary, Mother of God)")
            for t in (900, 1100)
        ],
    ),
    "1733": ManualFix(
        reason="Christmas published as a weekly schedule: Wednesday 17:00 "
        "'Christmas Eve; New Year's Eve', 18:00 and 22:00 'Christmas Eve', and "
        "Thursday 10:00 'Christmas Day; New Year's Day' - on the wrong weekdays "
        "too (Dec 24 is a Thursday). Plus 'Individual Confession' / 'Communal "
        "Penance Service' slots that are one-off Advent dates. LIKELY WRONG "
        "WRITE; the Christmas page is an image, so no dated Masses are stated",
        drop_masses={("Wednesday", 1700), ("Wednesday", 1800),
                     ("Wednesday", 2200), ("Thursday", 1000)},
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1600, end_time=1630,
                           notes="Or by appointment"),
        ],
    ),
    "0884": ManualFix(
        reason="'Additional Christmas week confessions' on Dec 21, 22 and 23 "
        "published as six weekly Mon-Wed slots (LIKELY WRONG WRITE); standing "
        "schedule 'Confessions Saturdays 3:30-4:15 p'. Christmas Day 08:30 "
        "was dropped as a restatement of the weekly Friday 08:30 - v2.5.42's "
        "case. The add was retired 2026-12-05 (stored, carried)",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1615,
                           notes="Or by appointment"),
        ],
    ),
    "40500": ManualFix(
        reason="the run read the 11-22 edition (the 11-29 file went up Mon "
        "11-30) and published its Advent table - 'December 15, 2026 communal "
        "penance service', 'December 19 ... (or until finished)', 'December "
        "23' - as weekly slots, plus 'Before each Mass by request' anchored to "
        "three Sunday Masses, which is an availability statement, not a time",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1630),
        ],
    ),
    "holy-family-parma-oh": ManualFix(
        reason="'Dec. 21 & 23' and 'Dec. 22' Christmas-week confessions "
        "published as weekly Mon/Tue/Wed slots",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1615),
        ],
    ),
    "st-vincent-de-paul-elyria-oh": ManualFix(
        reason="'Advent Confessions: ... Tuesday, Decembeer 22nd, at 5 pm at "
        "St. Vincent de Paul' published as a weekly Tuesday 17:00",
        confession_times=[
            ConfessionTime(day="Sunday", start_time=900,
                           notes="After the 8 AM Mass"),
            ConfessionTime(day="Sunday", start_time=1100,
                           notes="After the 10 AM Mass"),
        ],
    ),
    "st-vincent-de-paul-elyria-oh-sfxc": ManualFix(
        reason="'Advent Confessions: Monday, December 21st, at 6pm at St. "
        "Frances Cabrini' published as a weekly Monday 18:00",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1530),
        ],
        # 2026-12-05: Wednesday 18:00 ('NOT reproduced') - the only 6:00 pm on
        # a Wednesday is 'ALTAR SERVER TRAINING AT 6:00PM'.
        drop_masses={("Wednesday", 1800)},
    ),
    "1776": ManualFix(
        reason="Wednesday 08:30 published as a CANCELLED weekly Mass off "
        "'Wednesday, December 2 / No Mass'. St. Mark has no Wednesday Mass to "
        "cancel - its weekdays are Mon/Tue/Thu 08:30 (Tuesday also '6:45am "
        "Mass @ St. Mel')",
        drop_masses={("Wednesday", 830),
                     # 2026-12-05: 'Monday Vigil, Dec 7, 7:00pm @ St. Mark',
                     # the Holy Day vigil, published weekly. Its dated copy
                     # is stored.
                     ("Monday", 1900)},
    ),
    "1101": ManualFix(
        reason="Sunday 13:00 is '1:00pm Spanish Mass @ St. Agnes in Orrville' "
        "- sa-o's Mass, back again (dropped by hand 2026-09-19 too). LIKELY "
        "WRONG WRITE",
        # 2026-12-12: + 'Monday 9:30am Mass at The Avenue nursing home' and
        # 'Friday 10:00 Mass—Wayne County Care Center' - off-site, rotating;
        # printed again 12-19 ('9:30am Mass at Wayne Manor nursing home').
        drop_masses={("Sunday", 1300), ("Monday", 930), ("Friday", 1000)},
        # 2026-12-05: the First Saturday 08:30 dropped in a week it does not
        # fall in (monthly-dropped); 'still printed' matched a meeting.
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=830,
                             notes="First Saturday Mass")],
    ),
    "1241": ManualFix(
        reason="the Dec 7 vigil and Dec 8 Holy Day Masses, stored 11-21, lost "
        "because the run predates v2.5.42's carry-forward. RETIRE after 12-08",
        add_masses=[
            MassTime(day=DayOfWeek.MONDAY, time=1900, mass_date="2026-12-07",
                     notes="Vigil Mass (Immaculate Conception)"),
            MassTime(day=DayOfWeek.TUESDAY, time=1900, mass_date="2026-12-08",
                     notes="Immaculate Conception of the Blessed Virgin Mary"),
            # 2026-12-05 (rendered p.2 and p.7; the PDF is rasterised): the
            # 'Advent "Rorate" Candlelight Mass, 6:30 p.m.' is Friday Dec 11
            # only, and went in as a weekly Friday 06:30.
            MassTime(day=DayOfWeek.FRIDAY, time=1830, mass_date="2026-12-11",
                     notes='Advent "Rorate" Candlelight Mass for Our Lady'),
        ],
        drop_masses={("Friday", 630)},
        # 2026-12-05: 'Preparing the Way' lists Reconciliation on Mon Dec 14
        # 7 pm, Tue Dec 15 11 am, Wed Dec 16 3:30 pm - stored as three weekly
        # slots. The standing one is Saturday 3:30 pm.
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, notes="Reconciliation"),
            # The three dated Advent services retired 2026-12-19 (past).
        ],
    ),
    # st-mary-hudson-oh's Christmas Day add retired 2026-12-05: stored, and
    # carried by v2.5.42.
    # ---- 2026-10-10 run triage (Columbus Day week) ----
    "0138": ManualFix(
        reason="'Tuesday 6:00 - 6:45 PM (at Holy Spirit Parish)' is the partner "
        "parish's confession - 0036 holds it identically. St. Joseph's own "
        "lines are the anchored Wednesday and Saturday 3-4. 2026-10-31: "
        "Saturday 09:00 is 'Saturday 10/31: Weekday 9:00 Intentions of All "
        "Souls', a one-off - the masthead has no Saturday morning Mass and the "
        "10-25 edition lists none",
        drop_masses={("Saturday", 900)},
        confession_times=[
            ConfessionTime(day="Wednesday", start_time=845, end_time=930,
                           notes="Wednesday before First Friday only"),
            ConfessionTime(day="Saturday", start_time=1500, end_time=1600,
                           notes="In the confessional"),
        ],
    ),
    "0512-peace": ManualFix(
        reason="St. Andrew's Thursday 8:30-9:30 confession copied onto Prince of "
        "Peace; the shared bulletin gives Prince of Peace Saturday 2:30-3:30 "
        "only (LIKELY WRONG WRITE, not reproduced)",
        confession_times=[ConfessionTime(day="Saturday", start_time=1430,
                                         end_time=1530)],
        # 2026-12-05: 'PoP 7:00 PM Jerry McAvinew' on Monday Dec 7 is the Holy
        # Day vigil, published weekly.
        drop_masses={("Monday", 1900)},
        add_masses=[MassTime(day=DayOfWeek.MONDAY, time=1900,
                             mass_date="2026-12-07",
                             notes="Vigil of the Immaculate Conception")],
    ),
    "olhc-nova": ManualFix(
        reason="'ROSARY / First Saturday of the Month, 9:00 a.m. Litchfield and "
        "Nova Worship Sites' published as a Mass (2026-10-10)",
        drop_masses={("Saturday", 900)},
        # 2026-11-28: the Dec 8 Holy Day Mass, stored 11-14, lost because the
        # 11-28 run predates v2.5.42's carry-forward. RETIRE after 12-08.
        add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=1800,
                             mass_date="2026-12-08",
                             notes="Feast of the Immaculate Conception")],
    ),
    "21865": ManualFix(
        reason="Tuesday 13:30 is 'Residents of GreenView Senior Assisted Living "
        "(Mass at GreenView Senior Assisted Living)' - off-site, not a public "
        "parish Mass; Saturday 18:30 appears nowhere (vigil is 4:30). The new "
        "Wednesday 11:30 is real: 'A weekly Wednesday 11:30 a.m. Mass has been "
        "added to the schedule' (2026-10-10)",
        drop_masses={("Tuesday", 1330), ("Saturday", 1830)},
    ),
    # Retired 2026-10-31: 40500 (bulletin moved on to 10-25 and the run now
    # extracts Mon-Thu 07:00 by itself), 1584 and 1900 (one-week Friday
    # substitutions dated 10-16; long past).
    # ---- 2026-10-03 run triage (v2.5.37 prompt's first live run) ----
    "0875": ManualFix(
        reason="vigil flipped to 04:30 (masthead 'Saturday: 8:00 am (Latin N.O.) & "
        "4:30 pm'), and a Saturday 06:30 confession the bulletin never prints "
        "('Saturdays: 8:45 am & 3:00 pm')",
        mass_time_fixes={("Saturday", 430): 1630},
        confession_times=[
            ConfessionTime(day=d, start_time=830)
            for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
        ] + [
            ConfessionTime(day="Saturday", start_time=845),
            ConfessionTime(day="Saturday", start_time=1500),
            # 2026-11-28 called this a new weekly slot; 2026-12-13 corrected:
            # it is SEASONAL - "Every year during Advent and Lent ... I offer
            # Confessions on Sundays from 10 to 10:45 am" (20261129B). Drop
            # it after Christmas, restore it for Lent.
            ConfessionTime(day="Sunday", start_time=1000, end_time=1045,
                           notes="During Advent and Lent"),
        ] + [
            # 2026-11-28 called these dated one-offs; 2026-12-13 corrected:
            # a standing monthly schedule. The First Friday calendars of
            # 20260830B and 20260927B list "5:50am / 7:30am / 8:30am / 8:00pm
            # Confessions - Church", and 20261101B says "our regular schedule
            # of First Friday activities ... four times for Confessions". 8:30
            # is the weekday slot above. v2.5.49 keeps these between First
            # Fridays.
            ConfessionTime(day="Friday", start_time=t, notes="First Friday")
            for t in (550, 730, 2000)
        ],
    ),
    "1286": ManualFix(
        reason="Wednesday 19:00 is 'Liturgy of the Word w/Communion Service'; "
        "Saturday 11:00 is the dated 'Sat Oct 10 11:00pm HS Candlelight Mass' "
        "published weekly at the wrong half of the day",
        drop_masses={("Wednesday", 1900), ("Saturday", 1100)},
        # 2026-11-21: confessions bled from the cluster's 'Reconciliation
        # Times' table (Sat 3:30-4 / Fri 4-5 / Wed 7-7:30 / ... one column per
        # parish) between 11-07 and 11-14, unguarded because adds never are.
        # The 11-21 run extracted the right single slot and was HELD as a
        # 2-of-3 retraction, and the Thanksgiving hold froze the Friday too.
        # St. Gabriel's own line: 'The sacrament of Reconciliation is
        # celebrated every Saturday from 3:45 - 4:30pm, or by appointment'.
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1545, end_time=1630,
                           notes="or by appointment"),
        ],
        # 2026-11-28: three Christmas Day Masses ('Sunday schedule') dropped as
        # restatements of the weekly SUNDAY 07:30/09:30/11:30 - the model gave
        # them day=Sunday with mass_date 12-25. v2.5.42 keeps Dec 25 Masses;
        # the run predates its push. Retired 2026-12-05 (stored, carried).
        # 2026-12-05: Wednesday 07:00 dropped on one draw (LIKELY WRONG
        # WRITE); the listing prints 'Wednesday - Dec. 9 ... 7:00am|Jeanne
        # Callahan'. Its Sunday 19:00 confession was in no line.
        add_masses=[MassTime(day=DayOfWeek.WEDNESDAY, time=700)],
    ),
    "22544": ManualFix(
        reason="a weekly Sunday 12:00-14:00 confession built from the FIRST FRIDAY "
        "line ('despues de misa de 12 p.m. hasta las 2 p.m.'), plus an invented "
        "end on the first-Sunday slot. Restated as stored before the run",
        confession_times=[
            ConfessionTime(day="Wednesday", start_time=1810, end_time=1910,
                           notes="And by appointment"),
            ConfessionTime(day="Saturday", start_time=1500, end_time=1600,
                           notes="And by appointment"),
            ConfessionTime(day="Sunday", start_time=1130,
                           notes="First Sunday of the month, before noon Mass; and by appointment"),
            ConfessionTime(day="Sunday", start_time=1300,
                           notes="First Sunday of the month, after noon Mass; and by appointment"),
            ConfessionTime(day="Friday", start_time=1100,
                           notes="Every 1st Friday; and by appointment"),
        ],
        # 2026-12-05 (LIKELY WRONG WRITE, fabrication flag): Sunday 09:00 and
        # 13:00 are St. Mary's ('Mass Intentions - St. Mary ... 9:00 am ...
        # 1:00 pm', row 29182); Monday 18:15 'Immaculate Conception
        # (Obligatory)' is in no line; Monday 12:10 is printed ('Monday
        # December 7, 2026 12:10 pm'). Thursday reverted to the stored 09:30
        # - the image masthead cannot be read and the change was not
        # reproduced.
        drop_masses={("Sunday", 900), ("Sunday", 1300), ("Monday", 1815),
                     ("Thursday", 1210)},
        add_masses=[MassTime(day=DayOfWeek.MONDAY, time=1210),
                    MassTime(day=DayOfWeek.THURSDAY, time=930)],
    ),
    "1841": ManualFix(
        reason="the Oct 19-22 parish mission's evening confessions published as a "
        "weekly Mon-Thu schedule. Restated as stored before the run",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1630),
            ConfessionTime(day="Sunday", start_time=900, end_time=1000),
            ConfessionTime(day="Sunday", start_time=1130, end_time=1230),
        ] + [
            ConfessionTime(day=d, start_time=1800, end_time=1820)
            for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
        ],
    ),
    "st-martin-of-tours-maple-heights-oh": ManualFix(
        reason="masthead 'Mon. - Sat. 7:30 a.m.'; the run moved Wed/Thu/Fri to "
        "06:30 (LIKELY WRONG WRITE, not reproduced)",
        mass_time_fixes={("Wednesday", 630): 730, ("Thursday", 630): 730,
                         ("Friday", 630): 730},
    ),
    # Retired 2026-10-12: st-mary-cleveland-oh (the temporary 8:00 ended Oct 9;
    # the 10-10 run stored Mon-Sat 07:45 only).
    "saint-agnes-elyria-oh": ManualFix(
        reason="'9:00 am - at St. Mary' - the sister parish's Masses (cluster "
        "bleed), not reproduced",
        # Retired 2026-11-30: the dated 11-26 / 11-27 bleed keys (past).
        drop_masses={("Thursday", 900), ("Friday", 900), ("Saturday", 900)},
        # Retired 2026-10-31: the 10-10 confession restatement (Sat 15:30-
        # 16:15) was WRONG. "RECONCILIATION: Saturdays from 3:30PM-4:15PM"
        # sits in St. MARY's contact block (www.stmaryelyria.org); St.
        # Agnes's own activities list reads "Saturday, November 7 / 3:00 PM
        # Confession / 3:30 PM Rosary / 4:00 PM Vigil Mass" - so the stored
        # open-ended Saturday 15:00 was right, and is what the run keeps.
    ),
    "st-paul-akron-oh": ManualFix(
        reason="'9:00am First Saturday Mass and Devotions' re-filed as a dated "
        "one-off; it is a monthly slot (monthly-dropped)",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=900,
                             notes="First Saturday Mass and Devotions")],
        # 2026-10-10: a Sunday 16:30 in no masthead line (Sat 4:30 vigil; Sun
        # 8:00, 10:30), not reproduced on a second extraction.
        drop_masses={("Sunday", 1630)},
    ),
    "37345": ManualFix(
        reason="the sensory-friendly Mass is 'at noon on the second Sunday of each "
        "month' (v2.5.19); this week's listing names only Oct 11, so the run "
        "published it weekly",
        mass_note_fixes={("Sunday", 1200): "Sensory Mass (in the Chapel), second "
                                           "Sunday of each month"},
        # 2026-10-10: dropped in an off week (monthly-dropped); restored with
        # the note, which derives weeks_of_month [2].
        add_masses=[MassTime(day=DayOfWeek.SUNDAY, time=1200,
                             notes="Sensory Mass (in the Chapel), second Sunday "
                                   "of each month")],
    ),
    "0599": ManualFix(
        reason="Saturday 07:00 is in no part of the masthead ('Mon, Tue, Fri 7:00 "
        "& 9:30 am / Wed & Thurs 7:00 am'); not reproduced",
        drop_masses={("Saturday", 700)},
    ),
    "1130": ManualFix(
        reason="Monday 17:30 'Exposition' published as a Mass",
        drop_masses={("Monday", 1730)},
    ),
    "olg-m": ManualFix(
        reason="no longer a 24/7 chapel (confirmed with the parish 2026-10-02). "
        "Masthead, unchanged 08-02 through 09-27: 'Perpetual Monday 9:00 am to "
        "Tuesday at 8:00 am / Daily Tuesday-Thursday: 9:00 am-4:00 pm / Friday: "
        "9:00 am-2:00 pm'. Stored Wednesday ended 19:00, bled from the office-"
        "hours line beneath it ('Evenings ... Wed: 5:00-7:00 pm'), and the "
        "Monday span was split at midnight with 'perpetual' in its published "
        "note. UPDATE_ADORATION = False, so no run would ever correct it",
        adoration_times=[
            AdorationTime(day="Monday", start_time=900, end_time=800,
                          end_next_day=True, notes="Monday 9:00 am to Tuesday 8:00 am"),
        ] + [
            AdorationTime(day=day, start_time=900, end_time=1600)
            for day in ("Tuesday", "Wednesday", "Thursday")
        ] + [
            AdorationTime(day="Friday", start_time=900, end_time=1400),
        ],
        # 2026-10-03: the run dropped the masthead's "Saturday: 9:00 am" confession.
        confession_times=[
            ConfessionTime(day="Saturday", start_time=900),
            ConfessionTime(day="Saturday", start_time=1530, end_time=1615,
                           notes="Or by appointment"),
            ConfessionTime(day="Tuesday", start_time=1830, end_time=1930,
                           notes="1st Tuesday of each month; or by appointment"),
        ],
        # 2026-11-21: Wednesday 08:30 and 12:00 added on one draw (LIKELY
        # WRONG WRITE: not printed, NOT reproduced). The 11-22 listing has
        # 'Wednesday, November 25 ... 7:00am Mass' and nothing else.
        drop_masses={("Wednesday", 830), ("Wednesday", 1200)},
    ),
    "2492": ManualFix(
        reason="perpetual chapel carrying one stale slot - a Holy Thursday "
        "one-off ('Adoration in church until Midnight after the Mass of the "
        "Lord's Supper') stored as a recurring weekly Thursday, so it "
        "advertised 7pm-midnight every Thursday of the year (confirmed by hand "
        "2026-08-05). 2026-11-28: the Advent/Christmas-week confession table "
        "('Sunday, December 20 ... Monday, December 21 ... Thursday, December "
        "31') went in as nine weekly slots (NOT reproduced); the standing "
        "schedule is Saturday 3:00-3:45 and 5:00-5:30 plus 'Thursday before "
        "First Friday 3:00-3:45 pm'",
        adoration_times=[],
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1545),
            ConfessionTime(day="Saturday", start_time=1700, end_time=1730),
            ConfessionTime(day="Thursday", start_time=1500, end_time=1545,
                           notes="Thursday before First Friday"),
        ],
    ),
    "sfds-a": ManualFix(
        reason="the extraction is correct and reproducible - the bulletin's "
        "masthead states 'Adoration / Monday: 7:00-8:00 a.m., 6:00-10:00 p.m., "
        "Tuesday-Friday: 7:00 a.m.-10:00 p.m. (breaking for Masses)' and every "
        "run returns exactly that. It is stated here only because "
        "UPDATE_ADORATION = False means no ordinary run will ever write it. "
        "Re-check against the masthead if the parish changes its hours - this "
        "entry will keep restoring these times (read from the 2026-08-30 "
        "bulletin)",
        adoration_times=[
            AdorationTime(day="Monday", start_time=700, end_time=800),
            AdorationTime(day="Monday", start_time=1800, end_time=2200),
        ] + [
            AdorationTime(day=day, start_time=700, end_time=2200,
                          notes="Breaking for Masses")
            for day in ("Tuesday", "Wednesday", "Thursday", "Friday")
        ],
        # 2026-10-10: the Wednesday school Mass was dropped on one draw ("NOT
        # reproduced"); the listing prints "WEDNESDAY, OCTOBER 14 ... 9:00
        # a.m. School Mass". A treadmill like any add - and it would outlive
        # the school year if the parish stops it.
        add_masses=[MassTime(day=DayOfWeek.WEDNESDAY, time=900,
                             notes="School Mass"),
                    # 2026-11-28: Midnight Mass ('Thursday, December 24, Vigil
                    # - 4:00 p.m. ... 6:00 p.m. Midnight') moved from 12-25
                    # 00:00 to 12-24 00:00. (The Dec 7 5:30 vigil it also
                    # lost is the new weekly Monday 5:30, so it needs no
                    # dated entry.) The Midnight add was retired 2026-12-05
                    # (stored, carried).
                    ],
        drop_masses={("Thursday", 0, "2026-12-24")},
        # 2026-12-12 and 2026-12-19: the new Monday 5:30 pm Mass AM-flipped
        # to 05:30 two runs running (masthead 'Monday: 5:30 p.m.').
        mass_time_fixes={("Monday", 530): 1730},
    ),
    "1259": ManualFix(
        reason="the Cathedral is the hardest row in the database and its errors "
        "are fabrication rather than misreading - see cathedral-1259 notes in "
        "CLAUDE.md. Against the 2026-08-30 bulletin, whose masthead reads "
        "'Saturday: 4:30 pm (Sunday Vigil) / 6:00 pm (Sunday Vigil at Immaculate "
        "Conception) / Sunday: 8:30, 11:00 am; 5:30 pm / Monday-Friday in the "
        "Chapel: 7:15 am, 12:00 pm' and 'Confessions ... Saturday: 3:00-4:00 pm': "
        "(1) a Sunday 10:30 Mass that appears NOWHERE in the document, standing "
        "in for the real 11:00 - the parish's live-streamed principal Mass, which "
        "was missing entirely; (2) Sunday 15:30 for the stated 5:30 pm; (3) the "
        "Oratory of the Immaculate Conception's 18:00 vigil folded inline (it "
        "belongs to immat-con-cle, and SITE_EXCLUSIONS cannot catch it because "
        "the model emitted no Oratory site to exclude), carrying a fabricated "
        "'(in the Chapel)' note - the chapel is a weekday space; (4) Saturday "
        "confession starting 15:30 against a stated 3:00 pm. Verified against "
        "the bulletin text layer 2026-08-30",
        mass_time_fixes={
            ("Sunday", 1030): 1100,
            ("Sunday", 1530): 1730,
        },
        # 1800 is the Oratory's vigil. 1600 was last year's shape of the same
        # recurring bug (a feast heading read as its own celebration) and is
        # inert this week - kept because the spurious 15th Mass has taken a
        # different form three weeks running, and an unmatched drop costs
        # nothing.
        # ("Saturday", 430) added 2026-09-19: a second Saturday Mass that is
        # the 16:30 vigil duplicated off a typo in the bulletin's OWN listing -
        # "SATURDAY, 19 SEPTEMBER 2026 ... 4:30 am People of the Cathedral
        # Parish", where the masthead says "4:30 pm (Sunday Vigil)" and the
        # following Saturday prints a bare "4:30". Prompt v3 rule 1 says
        # transcribe rather than normalise, so the extractor is right to copy
        # it and it has to be corrected here - the same shape as 1532's
        # "Friday | 9:00pm". Dropped rather than remapped: the correct 16:30 is
        # already stored, so a remap would merge a second entry onto it.
        drop_masses={
            ("Saturday", 1800), ("Saturday", 1600), ("Saturday", 430),
            # 2026-09-26: the same Oratory vigil in its other v2.5.10 shape -
            # "6:00 pm (Sunday Vigil at Immaculate Conception)" relocated to
            # Sunday and flipped to AM, noted "Sunday Vigil".
            ("Sunday", 600),
            # 2026-10-10: the 11:00 split into a fabricated 10:30 (remapped
            # above) AND 11:30 - "11:30" is printed only as a confession time.
            ("Sunday", 1130),
        },
        # 2026-09-26: the run dropped Mon-Thu 07:15 and flagged Friday's as
        # cancelled, off a notice about the priests' convocation a week later
        # ("On Wednesday, Thursday, & Friday of that week [Oct 7-9], there will
        # be no 7:15 am Mass"). This week's listing prints 7:15 with an
        # intention beside it on all five days. Guard 7 now refuses the flag;
        # the four drops are the extractor applying the same notice.
        # Retired 2026-10-03: the convocation week arrived and the run flagged
        # Wed/Thu/Fri 07:15 cancelled correctly, with Mon/Tue 07:15 present. The
        # add was redundant and the uncancel would have cleared a TRUE flag.
        # Only the Saturday start is wrong, but there is no per-slot confession
        # remap, so the full masthead listing is stated. Stable enough to state:
        # these times have not moved through the whole renovation.
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1600),
            ConfessionTime(day="Wednesday", start_time=1700, end_time=1725,
                           notes="Confession in the Chapel"),
        ] + [
            ConfessionTime(day=day, start_time=start, end_time=None)
            for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
            for start in (745, 1130)
        ],
        # 2026-11-28: Friday 07:15 shows CANCELLED for the week of Nov 29, a
        # flag carried from the Thanksgiving week: the run's Mass write was
        # HELD (11 of 14 dropped), and the partial-retraction guard keeps the
        # stored entries flags and all. The 12-04 listing prints '7:15
        # Christopher Miller'. Uncancel retired 2026-12-05.
        # 2026-12-05: Mass Times HELD (8 of 14 dropped, the listing prints all
        # of them - correct hold), which also kept the Dec 7 vigil out: '7:00
        # pm Vigil Mass: Immaculate Conception in Cathedral'. Tue 07:15/12:00
        # are the standing weekday Masses. Inert after 12-07.
        add_masses=[MassTime(day=DayOfWeek.MONDAY, time=1900,
                             mass_date="2026-12-07",
                             notes="Vigil Mass: Immaculate Conception (in the Cathedral)")],
    ),
    "sc-c": ManualFix(
        reason="stored adoration was Lent-only, published year-round. The single "
        "Sunday 12:30-13:00 slot's own note reads 'Sundays in Lent; includes "
        "Gorzkie Zale' - and 'Exact times not explicitly stated; estimated as "
        "immediately following Mass', so the end was invented too. Adoration has "
        "no seasonal encoding (no mass_date equivalent), so the schedule cannot "
        "be stated correctly; an empty adoration is closer to the truth than one "
        "advertising a Lenten devotion on an August Sunday. UPDATE_ADORATION is "
        "False, so no normal run would ever correct it (2026-08-21)",
        adoration_times=[],
        # 2026-11-28: Tuesday 19:00 is the Dec 8 Holy Day Mass ('December 8th -
        # IMMACULATE CONCEPTION ... Holy Day Mass at 7PM') published weekly.
        # Image-only bulletin, read off page 2: 'one weekly, bi-lingual,
        # English-Polish Mass on Sundays at 11:30 AM'. The dated add is
        # inert after 12-08.
        drop_masses={("Tuesday", 1900)},
        add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=1900,
                             mass_date="2026-12-08",
                             notes="Immaculate Conception (Holy Day)")],
    ),
    "1071-MIC": ManualFix(
        reason="three of four adoration slots were Lent-only, published "
        "year-round: Mon/Wed/Fri 7-8am 'with Fr. Anthony; offered ... until "
        "Easter Day'. Easter 2026 has passed, so they advertise a devotion "
        "that ended in April. The sanitizer flags rather than drops a seasonal "
        "slot sitting alongside a real one, which is right in general - here "
        "the notes state the end themselves, so it can be stated. The Thursday "
        "17:00-19:00 slot is the genuine year-round adoration and is kept "
        "(2026-08-24)",
        adoration_times=[
            AdorationTime(day="Thursday", start_time=1700, end_time=1900),
        ],
    ),
    "st-mel-cleveland-oh": ManualFix(
        reason="stored confession was St. Mark's, not St. Mel's - one Saturday "
        "15:00-16:00 slot whose own note reads 'Saturdays @ St. Mark'. St. Mel "
        "and St. Mark are a cluster; each bulletin prints the combined "
        "schedule. The 2026-08-10 extraction already had this right - it put "
        "the confession in the St. Mark site, which SINGLE_SITE_PARISHES then "
        "correctly filtered out, leaving the St. Mel site with zero "
        "confessions. It could not be written back because save_extraction() "
        "only writes a non-empty list, so the wrong value from an earlier run "
        "survived every correct run since. Pastor confirmed no confessions are "
        "heard at St. Mel (2026-08-21)",
        confession_times=[],
    ),
    # Four rows from the 2026-08-29 run's retraction warnings. In every case
    # the fresh extraction correctly returned NO confessions and the stored
    # value is the wrong one being kept - the v2.5.8 St. Mel shape, where
    # save_extraction() never writes an empty list so a bad value outlives
    # every correct run after it. Each was checked against the bulletin.
    "0582": ManualFix(
        reason="the bulletin's entire Confessions entry reads 'Please ask a "
        "priest before or after Mass' - an availability statement with no "
        "times at all (read off the 2026-08-30 cover, which is an image; the "
        "text layer is nothing but the ad pages). The four stored slots "
        "(Sun 08:00, Sun 18:00, Tue 09:00, Thu 09:00, all noted 'Please ask a "
        "priest before or after Mass') were manufactured by anchoring that "
        "clause to Mass times, and to times this parish does not even use - "
        "its Masses are Sun 09:00/17:00 and Tue/Thu 08:30. _fold_appointment_"
        "only() misses it because the note does not open with appointment "
        "language (2026-08-30)",
        confession_times=[],
    ),
    "0414-sp": ManualFix(
        reason="St. Philomena has no confessions of its own. The shared "
        "Communion of Saints bulletin states 'Reconciliation: Saturday 3pm, "
        "the first Wednesday of each month at 7pm IN ST. ANN CHURCH, and any "
        "time upon request' - both slots belong to the St. Ann row (0414), "
        "which holds them correctly. The stored slot even carries the note "
        "'St. Ann Church' (2026-08-30)",
        confession_times=[],
    ),
    "1855-james": ManualFix(
        reason="St. James has no confessions of its own. The shared bulletin "
        "lists 'Confessions: Saturday 3:00-4:00pm at St. Luke / Saturday "
        "3:00-3:30pm at St. Clement' - the two stored slots are those, with "
        "their own notes saying 'at St. Luke' and 'at St. Clement'. Both "
        "belong to 1855 and 1855-clem, which hold them (2026-08-30)",
        confession_times=[],
    ),
    "our-lady-help-of-christians-litchfield-oh": ManualFix(
        reason="the stored confession is the Lodi worship site's, and says so "
        "itself: 'First Monday of the month; after 6:00PM Mass (listed as Lodi "
        "Site in bulletin)'. The bulletin's schedule puts the Monday 6:00 pm "
        "Mass at Lodi, and olhc-lodi already holds this slot. No confession "
        "time is printed for Litchfield anywhere in the bulletin (2026-08-30). "
        "2026-10-10: 'ROSARY / First Saturday of the Month, 9:00 a.m. "
        "Litchfield and Nova Worship Sites' published as a Mass on both rows",
        confession_times=[],
        drop_masses={("Saturday", 900)},
        # 2026-12-05: First Friday 19:00 dropped in a week it does not fall
        # in; the bulletin prints 'FIRST FRIDAY OF THE MONTH ... Mass at 7:00
        # p.m. Litchfield Worship Site'.
        add_masses=[MassTime(day=DayOfWeek.FRIDAY, time=1900,
                             notes="First Friday of the month")],
    ),
    "sem-c": ManualFix(
        reason="the single stored confession is Lent-only published in "
        "August: its own note reads 'In preparation for Easter; before Sunday "
        "Mass', and the end time was invented on top of that ('also said to be "
        "available even during Stations of the Cross'). Same class as sc-c's "
        "Lenten adoration in v2.5.8. The current bulletin page contains no "
        "confession language at all (2026-08-30)",
        confession_times=[],
        # 2026-11-28: Sunday 11:00 dropped (LIKELY WRONG WRITE). It had been
        # stored with the one-week note 'Transferred to St. Elizabeth'; the
        # page now lists 'MASS SCHEDULE & INTENTIONS FOR ST. EMERIC CHURCH ...
        # November 29 Sunday 11:00 AM'. RETIRE once a run re-extracts it.
        add_masses=[MassTime(day=DayOfWeek.SUNDAY, time=1100)],
    ),
    "1823": ManualFix(
        reason="the bulletin says 'Thursdays no Mass / no hay misa los "
        "jueves', but the row published two Thursday Masses. Both come from "
        "the undated Holy Day policy line ('Solemnity/Holy Day Mass: Vigil "
        "Mass 7:00 pm; Holy Day 9:30 am'): the 07:00 is that 7:00 PM vigil, "
        "AM/PM-flipped, and the 09:30 is the Holy Day morning Mass landed on "
        "the one weekday with no Mass. The sanitizer now drops the 07:00 on "
        "its own (its 'Holy Day Vigil Mass' note no longer reads as a weekly "
        "vigil), but the 09:30 carries no note at all, so nothing can catch "
        "it. Weekday Masses are Mon/Tue/Fri 09:30 and Wed 18:00 (2026-08-30). "
        "THURSDAY 09:30 UN-DROPPED 2026-10-12: the 10-11 masthead now reads "
        "'Monday | 9:30 am ... Thursday | 9:30 am I Jueves / Friday | 9:30 am' "
        "- the parish added a Thursday Mass",
        drop_masses={("Thursday", 700)},
        # 2026-11-28: Friday 09:30 replaced by 18:00 (reproduced). The 18:00s
        # on Thu/Fri are the Novena Guadalupana ('jueves 3 6:00 p.m.'), which
        # runs to Dec 12 and is left alone; the masthead still reads 'Friday /
        # Viernes 9:30am'. RETIRE once a run re-extracts it.
        add_masses=[MassTime(day=DayOfWeek.FRIDAY, time=930)],
    ),
    "ss-cosmas-damian-twinsburg-oh": ManualFix(
        reason="flagged perpetual, but every note says the chapel closes "
        "overnight 7pm-9am",
        is_perpetual=False,
    ),
    # This row has no ParishID yet, so it is matched by name.
    "Saint Elizabeth of Hungry, Cleveland": ManualFix(
        reason="parish name misspelled; Street Address held the ZIP (44104), "
        "which is already in Zip Code - blanked rather than guessed",
        name="Saint Elizabeth of Hungary, Cleveland",
        address="",
    ),

    # --- 2026-09-26 -------------------------------------------------------
    #
    # Every entry below was read against its own 2026-09-27 bulletin. The
    # bulletin's week contains October 2-3, so it is First Friday / First
    # Saturday week, and a notice for the Oct 6-9 priests' convocation ran
    # through a large share of the diocese. Both shaped this block.

    # Standing Masses the run dropped, each printed in its own week's listing.
    "0290": ManualFix(
        reason="the Saturday vigil dropped; flagged 'not reproduced'. The "
        "bulletin is image-only, and its Mass Intentions page prints "
        "'Saturday, October 3 ... 5:00pm | James J. Cooke' beside the Sunday "
        "9:00 and 11:30",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=1700, notes="Vigil Mass")],
    ),
    "0691": ManualFix(
        reason="Saturday 08:00 dropped, budget-held. The listing prints it on "
        "both Saturdays it spans: 'SATURDAY, SEPTEMBER 26TH ... 8:00 am Mass "
        "Ernest C. Odell' and 'SATURDAY, OCTOBER 3RD ... 8:00 am Mass Dec'd. "
        "of the Fonda Family'",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=800)],
    ),
    "0882": ManualFix(
        reason="Friday 08:00 dropped because this is First Friday week - "
        "'Friday,10/2 | 6:30 PM' replaces it, exactly as the stored pair of "
        "notes says ('First Fridays only' on 18:30, 'Except on First Fridays' "
        "on 08:00). Restored with its note so it keeps excluded_weeks [1]. "
        "The mirror image of the 2026-09-19 retirement above",
        add_masses=[
            MassTime(day=DayOfWeek.FRIDAY, time=800, notes="Except on First Fridays"),
        ],
        # Retired 2026-10-31: the 10-10 Sunday 13:00 drop + dated 10-18
        # Swahili add (one week; the 10-24 run removed the weekly 13:00 itself).
    ),

    # Ordinal confessions the extractor REFUSED. Its own notes say why:
    # "the schema does not support monthly confession frequency", "not
    # emitted as a weekly confession slot because it is monthly". That is the
    # v2.5.33 item 5 prompt gap reaching confessions - weeks_of_month has
    # published these correctly since v2.5.17. TREADMILL until the prompt
    # says so; 22544 hit it too and was held by the partial-retraction guard.
    # 1794's Thursday-before-First-Friday confession went for the second time
    # in two weeks, in the one week it actually falls - the existing 1794
    # entry above restores it. 2492's came back on its own.

    # Retired 2026-10-12: the 09-26 convocation uncancels for 1170 and
    # st-mary-of-the-falls-olmsted-falls-oh. The latter had become harmful:
    # "No Daily Mass October 12-16 and October 19-23" is TRUE for the 10-10
    # run's week, which flagged Mon/Tue/Wed/Fri correctly, and this entry
    # would have cleared the Friday.

    # One-offs and schedule changes published as the standing schedule.
    "1485": ManualFix(
        reason="the Wednesday 16:30-18:00 reconciliation is MONTHLY, not "
        "weekly - and as of the 11-01 edition the bulletin finally says which "
        "week: 'Monthly Reconciliation / Wednesday, November 4 ... 4:30 pm - "
        "6:00 pm. Many priests will be available' and 'this Wednesday - the "
        "first Wednesday of the month'. (The 10-03 entry dropped it as an "
        "event box because no ordinal was printed.) Stated with the ordinal so "
        "the export derives weeks_of_month [1]; the standing slot is '6:00 pm "
        "Weekly Sacrament of Reconciliation' on Thursday",
        confession_times=[
            ConfessionTime(day="Thursday", start_time=1800,
                           notes="Weekly Sacrament of Reconciliation (Church)"),
            ConfessionTime(day="Wednesday", start_time=1630, end_time=1800,
                           notes="First Wednesday of the month (Monthly "
                                 "Reconciliation, many priests available)"),
        ],
        # Retired 2026-10-31: the 10-10 Saturday 17:00 drop + dated 10-17
        # Grotto Mass add (one week).
        # 2026-11-28: four non-Masses published as weekly Masses (LIKELY WRONG
        # WRITE): '7:00 pm Advent XLT Night in the Church' (adoration), and
        # 'Monday ... 5:30 pm Prayer Service in the Chapel', 'Tuesday ... 8:15
        # am Prayer Service in the Church', the same on Thursday. The bogus
        # Tuesday 08:15 then made the sanitizer drop the real Dec 8 08:15 Holy
        # Day Mass as a "restatement"; restored.
        drop_masses={("Sunday", 1900), ("Monday", 1730), ("Tuesday", 815),
                     ("Thursday", 815)},
        add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=815,
                             mass_date="2026-12-08",
                             notes="Immaculate Conception (Holy Day)")],
    ),
    "st-bernadette-westlake-oh": ManualFix(
        reason="the vigil moves 5:00 -> 4:00 from October 3 ('Starting "
        "October 3, 2026, the Vigil Mass will permanently be at 4:00PM') and "
        "the run stored that correctly, but (1) confession moves with it - "
        "'Confession will move to 3:00-3:45PM' - and was left at 16:00-16:45, "
        "on top of the new vigil; (2) a Saturday 09:30-10:00 confession "
        "appears nowhere - the First Saturday line is '8:00AM Mass; "
        "Exposition of the Blessed Sacrament and Confession', one week only; "
        "(3) the old 5:00 vigil went in as a dated Mass on 2026-09-27, a "
        "Sunday",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1545,
                           notes="Also available by appointment"),
        ],
        # Matches only the mis-dated entry: the recurring vigil is now 16:00.
        drop_masses={("Saturday", 1700)},
        # 2026-11-28: 'CHRISTMAS SCHEDULE TIMES FOR CONFESSION ... Tuesday,
        # December 15th 4:00-5:00PM ...' went in as weekly Tue/Wed slots (the
        # confession_times above already restates the standing one), and
        # Christmas Day 09:00 was dropped as a restatement of the weekly Friday
        # 09:00 - v2.5.42's case. Add retired 2026-12-05 (stored, carried).
        # App feedback #33, 2026-12-02, from the parish: "we have adoration the
        # 1st-4th Tuesday of the month from 4:30 PM - 9:30 PM. not every
        # Tuesday." New from Dec 1; the 11-29 bulletin says "every Tuesday
        # evening" but staffs it "four times per month" with First-Fourth
        # Tuesday intentions. UPDATE_ADORATION = False kept it out of the row
        # entirely. The First Friday note drops its stale "(May 1, 2026)".
        adoration_times=[
            AdorationTime(day="Tuesday", start_time=1630, end_time=2130,
                          notes="1st, 2nd, 3rd & 4th Tuesdays of the month"),
            AdorationTime(day="Friday", start_time=1000, end_time=1700,
                          notes="First Friday; Benediction at 5:00 PM"),
        ],
    ),

    # --- 2026-09-12: the one-week cancellation class, DELIBERATELY not here --
    #
    # Four rows lost a standing weekday Mass to a cancellation that lasts one
    # week (or two), by exactly the Labor Day mechanism with no holiday in it:
    # the v2.5.11 rule says the day-by-day intentions listing beats the
    # standing schedule box, and on these weeks the listing prints the standing
    # time with "NO MASS" written beside it.
    #
    #   shc / shc-pat  "Father Trask will be away the next two weeks so there
    #                  will not be any weekday Masses, Adoration or Confession
    #                  during that time at either parish." The listing prints
    #                  Mon 8:45 (St. Patrick), Wed 6:30pm (St. Patrick), Thu
    #                  8:45 and Fri 8:45 (Sacred Heart), each "NO MASS". All
    #                  four retracted; both rows now publish weekends only.
    #   0134           masthead "Monday, Tuesday, Friday: 7:30 AM"; listing
    #                  "TUESDAY, 9/15 ... 7:30 AM No Morning Mass".
    #   1831           masthead "Monday - Friday 8:30 a.m."; listing
    #                  "Thursday, September 17 ... No Mass".
    #
    # They are NOT repaired here, and the reason is the same one that retired
    # the Labor Day block above: `add_masses` keeps restoring a Mass forever,
    # so using it against a cancellation that is real *right now* would have
    # the app advertising Masses nobody is celebrating - for two weeks at
    # Oberlin. Under-publishing for a week is the cheaper error, and all four
    # self-heal as soon as the listing prints the Mass again, which is the
    # "dropped" shape from the Labor Day triage.
    #
    # What this class actually needs is memory, not a table: a per-slot ledger
    # with hysteresis (docs/design/schedule-stability.md), where a slot missing
    # once is held rather than dropped. Note the cheap partial that would catch
    # three of these four without one - the bulletins print the time AND the
    # words "NO MASS" on the same line, so a listing entry that names a time
    # next to a cancellation is a one-week suspension of a standing slot, not
    # evidence that the slot is gone. The holiday calendar cannot see any of
    # this; none of these weeks contains a holiday.

    # ---- 2026-12-05 run triage (Immaculate Conception week) ----
    "0036": ManualFix(
        reason="Monday and Wednesday 08:00 'Mass at St. Joseph Church' are St. "
        "Joseph Avon Lake's (0138, which holds them). The masthead prints "
        "'8:30 a.m. (Chapel) / 8:00 a.m. (at St. Joseph)'. Inline, so "
        "SINGLE_SITE_PARISHES cannot see it; SITE_EXCLUSIONS now has a note "
        "rule for it, and this clears the one write",
        drop_masses={("Monday", 800), ("Wednesday", 800)},
    ),
    "0134": ManualFix(
        reason="Monday 19:00 is the Holy Day vigil ('Mon 12/7 7:00 PM "
        "Immaculate Conception Vigil'), published weekly. Its dated copy is "
        "stored; the Monday 07:30 cancellation beside it is right",
        drop_masses={("Monday", 1900)},
    ),
    "29676": ManualFix(
        reason="the Dec 7 Holy Day vigil ('Immaculate Conception Dec. 7, 7:00 "
        "pm') REPLACED the weekly Monday 17:30 (reproduced). The masthead is "
        "an image; Monday 17:30 is the stored standing Mass and the bulletin "
        "names it ('Serra meets the third Monday ... for 5:30 pm Mass'). "
        "Dated adds inert after 12-08",
        drop_masses={("Monday", 1900)},
        add_masses=[
            MassTime(day=DayOfWeek.MONDAY, time=1730),
            MassTime(day=DayOfWeek.MONDAY, time=1900, mass_date="2026-12-07",
                     notes="Vigil of the Immaculate Conception"),
        ],
    ),
    "0571": ManualFix(
        reason="Thursday 16:30 is in no line: masthead 'Mon., Tues., Thurs. & "
        "Fri. 8AM'. The only 4:30 PM on a weekday is Monday Dec 7's 'Vigil "
        "for The Immaculate Conception'",
        drop_masses={("Thursday", 1630)},
        add_masses=[MassTime(day=DayOfWeek.MONDAY, time=1630,
                             mass_date="2026-12-07",
                             notes="Vigil of the Immaculate Conception")],
    ),
    "1806": ManualFix(
        reason="LIKELY WRONG WRITE. Masthead: 'Monday | 11:30 am / Tuesday | "
        "8:30 am / Wednesday | 11:30 am / Thursday | 8:30 am / Friday | 11:30 "
        "am / Saturday | 8:30 am'. Monday 18:30 is the Dec 7 Holy Day vigil "
        "and Thursday 09:00 one week's listing ('Thursday, December 10 9:00 "
        "AM'). The Dec 8 11:30 is the Holy Day's extra Mass. Dated adds inert "
        "after 12-08",
        drop_masses={("Monday", 1830), ("Thursday", 900)},
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=830),
            MassTime(day=DayOfWeek.MONDAY, time=1830, mass_date="2026-12-07",
                     notes="Vigil of the Immaculate Conception"),
            MassTime(day=DayOfWeek.TUESDAY, time=1130, mass_date="2026-12-08",
                     notes="Immaculate Conception"),
        ],
    ),
    "20812": ManualFix(
        reason="the run read the 11-29 edition. Its December calendar (p.3, "
        "image) prints 'Wed 16: 4:30-7:00 Reconciliation' and 'Sat 19: 2:30pm "
        "Reconciliation' - one-offs, stored as a weekly Wednesday 16:30-19:00. "
        "Masthead: 'Confession: Saturday 3-3:45pm'",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1500, end_time=1545),
            ConfessionTime(day="Wednesday", start_time=1630, end_time=1900,
                           mass_date="2026-12-16", notes="Advent Reconciliation"),
            ConfessionTime(day="Saturday", start_time=1430,
                           mass_date="2026-12-19", notes="Reconciliation"),
        ],
    ),
    "saint-john-bosco-parma-heights-oh": ManualFix(
        reason="(1) The Dec 8 Masses: 'no anticipated Vigil Mass on December "
        "7th, we have three options on December 8th' - the masthead's 'Tuesday: "
        "7:30 am, 12:00 pm & 7:00 pm' this week. 12:00 and 19:00 were lost: "
        "dropped as restatements of weekly copies the holiday hold then "
        "declined. (2) 'Advent Confession Schedule ... Saturday, December 19 ~ "
        "1:00 - 3:35 pm' stored as a weekly Saturday slot (the 2h35m flag). "
        "Standing: 'Every Thursday at 6:00 and every Saturday from 3:00 to "
        "3:45 pm'. Dated adds inert after 12-19",
        add_masses=[
            MassTime(day=DayOfWeek.TUESDAY, time=t, mass_date="2026-12-08",
                     notes="Immaculate Conception") for t in (1200, 1900)
        ],
        confession_times=[
            ConfessionTime(day="Thursday", start_time=1800),
            ConfessionTime(day="Saturday", start_time=1500, end_time=1545),
            ConfessionTime(day="Saturday", start_time=1300, end_time=1535,
                           mass_date="2026-12-19",
                           notes="Advent confession schedule"),
        ],
    ),
    "shc-pat": ManualFix(
        reason="Wednesday confession end read as 06:15 (next morning); the "
        "shared listing prints '5:30-6:20 pm ... Eucharistic Adoration & "
        "Confession'",
        confession_times=[ConfessionTime(day="Wednesday", start_time=1730,
                                         end_time=1820,
                                         notes="During Eucharistic Adoration")],
    ),
    "saint-agnes-elyria-oh-ola": ManualFix(
        reason="Thursday 09:00 dropped, budget-held; the listing prints "
        "'Thursday, Dec. 10 ... 9:00AM - Jim Stang'",
        add_masses=[MassTime(day=DayOfWeek.THURSDAY, time=900)],
    ),
    "st-mary-painesville-oh": ManualFix(
        reason="Saturday 19:00 ('NOT reproduced') is the Novenario a la Virgen "
        "de Guadalupe ('a las 7:00 PM ... en el Centro Guadalupano'), not a "
        "Mass",
        drop_masses={("Saturday", 1900)},
    ),
    "0288": ManualFix(
        reason="Friday 16:00, Friday 22:00 and Saturday 09:30 ('NOT "
        "reproduced') are in no line of the image masthead: 'Monday 8:00am / "
        "Tuesday 8:00am / Wednesday 8:10am / Thursday 7:00am / Saturday "
        "8:30am / Saturday Vigil 4:00pm / Sunday 8:30am & 11:00am'. The dated "
        "Dec 12 04:00 is the standing 4:00 pm vigil, AM-flipped",
        drop_masses={("Friday", 1600), ("Friday", 2200), ("Saturday", 930),
                     ("Saturday", 400, "2026-12-12")},
    ),
    "1445": ManualFix(
        reason="the 2nd-Sunday 17:00 Mass is 'moved to 12/15 @5:30pm' this "
        "month. The run dropped the weekly entry (right for Dec 13, so not "
        "restored yet - restore it at the 12-12 triage) and never emitted the "
        "moved one. Inert after 12-15",
        add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=1730,
                             mass_date="2026-12-15",
                             notes="Second Sunday Mass, moved from Dec 13")],
    ),
    "0054": ManualFix(
        reason="the Dec 8 evening Mass ('TUESDAY, DECEMBER 8 ... 8:00AM ... "
        "5:30PM People of the Parish') was never emitted; 08:00 is the "
        "standing Tuesday Mass. Inert after 12-08",
        add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=1730,
                             mass_date="2026-12-08",
                             notes="Immaculate Conception")],
    ),
    "15918": ManualFix(
        reason="2026-12-12: Wednesday 18:30 is '6:30 pm Teaching Mass (WS)' - "
        "a teaching Mass (not sacramental; no Eucharist), back on 12-19. "
        "2026-12-13: the Spanish Mass, lost since 11-14 - the calendar prints "
        "'7:00 pm Spanish Mass (WS)' on Oct 24, Nov 14 and Nov 28 (2nd and 4th "
        "Saturdays; Dec 12, Guadalupe, not). v2.5.49 kept it on 12-19",
        drop_masses={("Wednesday", 1830)},
        add_masses=[
            MassTime(day="Saturday", time=1900, language="Spanish",
                     notes="Spanish Mass, 2nd & 4th Saturday"),
        ],
    ),
    "sbar-c": ManualFix(
        reason="2026-12-19: Webpage row; the page's TEXT masthead is the old "
        "schedule. The bulletin images on the same page (Dec 13 edition): "
        "'NEW SCHEDULE OF HOLY MASSES EFFECTIVE NOVEMBER 28/29' - St. Barbara "
        "Saturday 4:30 pm English, Sunday 11:00 am Polish; the listing prints "
        "'9:00 a.m. - NO MASS' on Dec 13 and Dec 20. Confession 'Saturday "
        "3:45-4:15 pm', First Friday 5:00-5:45 pm, no Sunday slot. Retire if "
        "the page text is ever updated",
        drop_masses={("Sunday", 900)},
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1545, end_time=1615),
            ConfessionTime(day="Friday", start_time=1700, end_time=1745,
                           notes="First Friday of the month"),
        ],
    ),
}


def _merge_fixes(base: dict[str, ManualFix], extra: dict[str, ManualFix]) -> None:
    """Fold a run's triage block into MANUAL_FIXES.

    A dict literal silently keeps only the last of two equal keys, so a
    second entry for a parish that already has one would erase it. Merging
    instead lets each run's repairs live in one block that can be retired as
    a unit. Sets are unioned, dicts updated, lists extended (a stated
    confession list is appended to, since it already replaces the standing
    slots), and a scalar is taken from the block when it states one.
    """
    for pid, fix in extra.items():
        old = base.get(pid)
        if old is None:
            base[pid] = fix
            continue
        old.reason = f"{old.reason} | {fix.reason}"
        for name in ("name", "lonlat", "address", "is_perpetual"):
            if getattr(fix, name) is not None:
                setattr(old, name, getattr(fix, name))
        old.mass_time_fixes.update(fix.mass_time_fixes)
        old.drop_masses |= fix.drop_masses
        old.mass_note_fixes.update(fix.mass_note_fixes)
        old.add_masses.extend(fix.add_masses)
        old.uncancel_masses |= fix.uncancel_masses
        old.drop_confessions |= fix.drop_confessions
        if fix.confession_times is not None:
            old.confession_times = (old.confession_times or []) + fix.confession_times
        if fix.adoration_times is not None:
            old.adoration_times = fix.adoration_times


# ---- 2026-12-19 run triage (Advent IV) -----------------------------------
#
# First run started by the home worker (dispatched 06:40 local, 11:40 UTC).
# Christmas week: Thursday and Friday held on 38 rows. Merged into
# MANUAL_FIXES by `_merge_fixes`, so parishes that already have an entry keep
# it. Retire the whole block at the 12-26 triage except where noted (37345:
# retire at 12-26 anyway; 0886: revisit in January; 0674: after Jan 12).
#
# The 12-12 block is retired. Carried here: what the 12-19 run got wrong
# again (1259 weekday Masses, 1286, shc-pat, 0882). Moved to standing
# entries: 15918, sfds-a's Monday, 1101's nursing homes, 5493's Tuesday.
_TRIAGE_2026_12_19: dict[str, ManualFix] = {
    "1259": ManualFix(
        reason="2026-12-19: Mon/Tue/Wed 07:15 and 12:00 all dropped (LIKELY "
        "WRONG WRITE; 12-12 lost the noons too). Masthead 'Monday - Friday in "
        "the Chapel: 7:15 am, 12:00 pm'. The run missed 'Christmas Mass at "
        "Night 10:00 pm', and invented a 12:30 confession on Dec 21-23",
        add_masses=[MassTime(day=d, time=t,
                             notes="In 1404 Chapel" if t == 715 else None)
                    for d in (DayOfWeek.MONDAY, DayOfWeek.TUESDAY,
                              DayOfWeek.WEDNESDAY)
                    for t in (715, 1200)]
        + [MassTime(day=DayOfWeek.THURSDAY, time=2200, mass_date="2026-12-24",
                    notes="Christmas Mass at Night")],
        drop_confessions={("Monday", 1230, "2026-12-21"),
                          ("Tuesday", 1230, "2026-12-22"),
                          ("Wednesday", 1230, "2026-12-23")},
    ),
    "0085": ManualFix(
        reason="2026-12-19: Tuesday and Saturday 07:30 dropped (LIKELY WRONG "
        "WRITE); masthead 'Weekdays: 7:30am Croatian'",
        add_masses=[MassTime(day=d, time=730, language="Croatian",
                             notes="Weekdays")
                    for d in (DayOfWeek.TUESDAY, DayOfWeek.SATURDAY)],
    ),
    "29676": ManualFix(
        reason="2026-12-19 (stale 12-13 edition): Wednesday 17:30 added ('NOT "
        "reproduced'); the listing prints 'Wednesday, December 16 - No Mass' "
        "and no snapshot has a Wednesday Mass",
        drop_masses={("Wednesday", 1730)},
    ),
    "st-mary-berea-oh": ManualFix(
        reason="2026-12-19: the Saturday 4:00 pm vigil published as Sunday "
        "16:00 - the listing prints it under 'Sunday December 20 ... 4:00pm'",
        drop_masses={("Sunday", 1600)},
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=1600,
                             notes="Vigil Mass")],
    ),
    "shc": ManualFix(
        reason="2026-12-19: CurrentBulletin.pdf is still the 12-13 edition. "
        "Christmas from the parish site (shoj.cc, Christmas Masses image): "
        "Sacred Heart Dec 24 10:00 pm, Dec 25 10:00 am, Jan 1 10:00 am",
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=2200, mass_date="2026-12-24",
                     notes="Christmas Eve"),
            MassTime(day=DayOfWeek.FRIDAY, time=1000, mass_date="2026-12-25",
                     notes="Christmas Day"),
            MassTime(day=DayOfWeek.FRIDAY, time=1000, mass_date="2027-01-01",
                     notes="Solemnity of Mary, Mother of God"),
        ],
    ),
    "shc-pat": ManualFix(
        reason="2026-12-19 (stale 12-13 edition, as on 12-12): Monday 08:45 "
        "moved to 18:30 again. Christmas from the parish site: St. Patrick "
        "Dec 24 4:00 pm and Dec 31 4:00 pm; the stored Dec 25 / Jan 1 10:00 "
        "are Sacred Heart's (the other column)",
        drop_masses={("Monday", 1830), ("Friday", 1000, "2026-12-25"),
                     ("Friday", 1000, "2027-01-01")},
        add_masses=[
            MassTime(day=DayOfWeek.MONDAY, time=845),
            MassTime(day=DayOfWeek.THURSDAY, time=1600, mass_date="2026-12-24",
                     notes="Christmas Eve"),
        ],
    ),
    "scy-perry": ManualFix(
        reason="2026-12-19: Webpage row; Christmas and the Advent confessions "
        "are an image on the page ('Christmas Schedule')",
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=1530, mass_date="2026-12-24",
                     notes="Christmas Eve"),
            MassTime(day=DayOfWeek.THURSDAY, time=1700, mass_date="2026-12-24",
                     notes="Christmas Eve Children's Mass"),
            MassTime(day=DayOfWeek.FRIDAY, time=0, mass_date="2026-12-25",
                     notes="Midnight Mass (outside in the Grotto)"),
            MassTime(day=DayOfWeek.FRIDAY, time=1000, mass_date="2026-12-25",
                     notes="Christmas Day"),
        ],
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1600, end_time=1645),
            ConfessionTime(day="Monday", start_time=900, end_time=930,
                           mass_date="2026-12-21"),
            ConfessionTime(day="Tuesday", start_time=900, end_time=930,
                           mass_date="2026-12-22"),
            ConfessionTime(day="Tuesday", start_time=1730, end_time=1800,
                           mass_date="2026-12-22"),
            ConfessionTime(day="Tuesday", start_time=1830, end_time=1930,
                           mass_date="2026-12-22", notes="After Vespers"),
            ConfessionTime(day="Wednesday", start_time=1800, end_time=1900,
                           mass_date="2026-12-23"),
            ConfessionTime(day="Thursday", start_time=1100, end_time=1200,
                           mass_date="2026-12-24"),
        ],
    ),
    "scas-e": ManualFix(
        reason="2026-12-19: Webpage row; Christmas is in the site's events "
        "calendar only",
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=1600, mass_date="2026-12-24",
                     language="English", notes="Christmas Eve"),
            MassTime(day=DayOfWeek.THURSDAY, time=2200, mass_date="2026-12-24",
                     language="Bilingual", notes="Christmas Eve"),
            MassTime(day=DayOfWeek.FRIDAY, time=1000, mass_date="2026-12-25",
                     language="Bilingual", notes="Christmas Day"),
        ],
    ),
    "sbar-c": ManualFix(
        reason="2026-12-19: Christmas, from the Dec 13 bulletin images",
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=1600, mass_date="2026-12-24",
                     language="English", notes="Christmas Eve"),
            MassTime(day=DayOfWeek.THURSDAY, time=2200, mass_date="2026-12-24",
                     language="English", notes="Christmas Eve"),
            MassTime(day=DayOfWeek.FRIDAY, time=900, mass_date="2026-12-25",
                     language="English", notes="Christmas Day"),
            MassTime(day=DayOfWeek.FRIDAY, time=1100, mass_date="2026-12-25",
                     language="Polish", notes="Christmas Day"),
            MassTime(day=DayOfWeek.THURSDAY, time=1600, mass_date="2026-12-31",
                     language="English", notes="New Year's Eve"),
            MassTime(day=DayOfWeek.FRIDAY, time=900, mass_date="2027-01-01",
                     language="English", notes="New Year's Day"),
            MassTime(day=DayOfWeek.FRIDAY, time=1000, mass_date="2027-01-01",
                     language="Polish", notes="New Year's Day"),
        ],
    ),
    "5493": ManualFix(
        reason="2026-12-19 (stale 12-13 edition): Christmas Eve '4:00 pm "
        "(Vigil Mass)' stored as 04:00. 2026-12-12: the Monday 18:00 "
        "confession dropped in the Advent Penance Service week; 'NO Monday "
        "evening Confession in January' confirms it is standing - drop it "
        "for January at the 12-26 triage",
        drop_masses={("Thursday", 400, "2026-12-24")},
        add_masses=[MassTime(day=DayOfWeek.THURSDAY, time=1600,
                             mass_date="2026-12-24", notes="Christmas Eve "
                             "Vigil Mass")],
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1615,
                           notes="in church; or by appointment"),
            ConfessionTime(day="Monday", start_time=1800, end_time=1830),
        ],
    ),
    "20822": ManualFix(
        reason="2026-12-19: the New Year's Eve Mass ('Thursday, December 31 "
        "4:00 pm Bilingual') was never emitted. Wednesday 18:30 Spanish was "
        "dropped and Thursday's held: the 12-20 masthead no longer prints "
        "'Miércoles, Jueves - 6:30pm'. Settle both at 12-26",
        add_masses=[MassTime(day=DayOfWeek.THURSDAY, time=1600,
                             mass_date="2026-12-31", language="Bilingual",
                             notes="Solemnity of Mary (Vigil)")],
    ),
    "1101": ManualFix(
        reason="2026-12-19: Christmas-week confessions stored as weekly ('Monday "
        "11:00am / 6:30pm Confessions', 'Wednesday 10:30am / 6:30pm', "
        "'Thursday 8:00am'); standing is Sunday 9:00 and Saturday 3:00",
        confession_times=[
            ConfessionTime(day="Sunday", start_time=900),
            ConfessionTime(day="Saturday", start_time=1500),
        ] + [
            ConfessionTime(day=d, start_time=t, mass_date=md)
            for d, t, md in (("Monday", 1100, "2026-12-21"),
                             ("Monday", 1830, "2026-12-21"),
                             ("Wednesday", 1030, "2026-12-23"),
                             ("Wednesday", 1830, "2026-12-23"),
                             ("Thursday", 800, "2026-12-24"))
        ],
    ),
    "23926": ManualFix(
        reason="2026-12-19: 'individual confessions' on Mon Dec 21 4-5 pm and "
        "Tue Dec 22 10-11 am stored weekly; Thursday 07:30 noted 'No 7:30 "
        "a.m. Mass on December 24'",
        confession_times=[
            ConfessionTime(day="Monday", start_time=1600, end_time=1700,
                           mass_date="2026-12-21",
                           notes="Individual confessions"),
            ConfessionTime(day="Tuesday", start_time=1000, end_time=1100,
                           mass_date="2026-12-22",
                           notes="Individual confessions"),
        ],
        mass_note_fixes={("Thursday", 730): None},
    ),
    "1776": ManualFix(
        reason="2026-12-19: the hold kept Thursday/Friday, and the run's dated "
        "Christmas Masses went with them: 'Christmas Eve 4:30 pm', 'Christmas "
        "Day 8:30 am'",
        add_masses=[
            MassTime(day=DayOfWeek.THURSDAY, time=1630, mass_date="2026-12-24",
                     notes="Christmas Eve"),
            MassTime(day=DayOfWeek.FRIDAY, time=830, mass_date="2026-12-25",
                     notes="Christmas Day"),
        ],
    ),
    "st-matthew-akron-oh": ManualFix(
        reason="2026-12-19: the Saturday 4:00 pm vigil emitted only as a "
        "dated Dec 26 copy",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=1600,
                             notes="Vigil Mass")],
    ),
    "st-jerome-cleveland-oh": ManualFix(
        reason="2026-12-19: Wednesday 18:30 confession is 'December 23: St. "
        "Jerome 6:30pm Confessions' - alternating with Holy Redeemer (0342)",
        confession_times=[
            ConfessionTime(day="Wednesday", start_time=1830,
                           mass_date="2026-12-23",
                           notes="Confessions before the Holy Hour"),
        ],
    ),
    "1286": ManualFix(
        reason="2026-12-19: Saturday 08:30 dropped again (12-12 too); the "
        "listing prints it",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=830)],
    ),
    "bearer-mission": ManualFix(
        reason="2026-12-19 (image masthead): St. Lucy has Saturday 6:30 pm "
        "and Sunday 10:30 am only; Tuesday 20:00 is not St. Lucy's",
        drop_masses={("Tuesday", 2000)},
    ),
    "0882": ManualFix(
        reason="2026-12-12 and 12-19: Sunday 13:00 is in the Dec 20 listing "
        "only (stored dated)",
        drop_masses={("Sunday", 1300)},
    ),
    "0290": ManualFix(
        reason="2026-12-19 (image masthead 'Saturday | 3:30pm - 4:30pm'): the "
        "run stored 13:30-16:30. St. Brendan's 3-hour window was the known "
        "long-span false positive; this edition prints one hour",
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1530, end_time=1630,
                           notes="Or by appointment"),
        ],
    ),
    "22544": ManualFix(
        reason="2026-12-19: a Christmas Eve Mass at 02:40, printed nowhere",
        drop_masses={("Thursday", 240, "2026-12-24")},
    ),
    "1060": ManualFix(
        reason="2026-12-19: Sunday 08:30 and 12:00 are Christmas Day's times, "
        "read across a two-column listing; Sunday is 7:30, 9:30 and 5:30",
        drop_masses={("Sunday", 830), ("Sunday", 1200)},
    ),
    "1810": ManualFix(
        reason="2026-12-19: Wednesday 09:00 dropped - Christmas week has no "
        "weekday Mass, the 12-13 edition prints 'Weekday Mass 9:00 AM' on "
        "Dec 16. The Friday 17:00 'Until 2:30 PM' confession is the MARRIAGE "
        "line ('Fridays at 5:00 PM, Saturdays until 2:30 PM')",
        add_masses=[MassTime(day=DayOfWeek.WEDNESDAY, time=900)],
        confession_times=[
            ConfessionTime(day="Saturday", start_time=1615, end_time=1645,
                           notes="Before Mass"),
        ],
    ),
    "1236": ManualFix(
        reason="2026-12-19: a Thursday Dec 24 5:30-6:25 confession that is the "
        "'Wednesdays of Advent' box, jumbled under a Thursday header",
        drop_confessions={("Thursday", 1730, "2026-12-24")},
    ),
    "holy-family-parma-oh": ManualFix(
        reason="2026-12-19: a Thursday Dec 24 5-7 pm confession - the calendar "
        "has nothing on Dec 24; it is Tuesday Dec 22's",
        drop_confessions={("Thursday", 1700, "2026-12-24")},
    ),
    "0414": ManualFix(
        reason="2026-12-19: '12/31 Mass at 5:30PM (CHP)' is St. Philomena's "
        "(0414-sp holds it); the Dec 21 Advent Penance Service stored as a "
        "Mass as well as a confession",
        drop_masses={("Thursday", 1730, "2026-12-31"),
                     ("Monday", 1900, "2026-12-21")},
    ),
    "0674": ManualFix(
        reason="2026-12-19: Tuesday 09:00 dropped (reproduced, wrong): "
        "'TUESDAY MASSES ARE AT 9AM AT OLL UNTIL JANUARY 12'. After Jan 12 it "
        "is 8:45 at VASJ again (the standing entry's suspended add)",
        add_masses=[MassTime(day=DayOfWeek.TUESDAY, time=900,
                             notes="At OLL until January 12")],
    ),
    "0131": ManualFix(
        reason="2026-12-19: '6:00am misa de Aguinaldo' under Sunday Dec 20 "
        "stored weekly. The pastor's letter: Noche Buena '5 p.m. bilingüe ... "
        "10 p.m. en español', Navidad 'una sola misa a las 10 a.m.' - the "
        "6:30 pm entries are the intentions grid's template",
        drop_masses={("Sunday", 600), ("Thursday", 1830, "2026-12-24"),
                     ("Friday", 1830, "2026-12-25")},
        add_masses=[MassTime(day=DayOfWeek.SUNDAY, time=600,
                             mass_date="2026-12-20", language="Spanish",
                             notes="Misa de Aguinaldo")],
    ),
    "saint-agnes-elyria-oh": ManualFix(
        reason="2026-12-19: 'Wednesday, December 23rd 9:30am at St. Agnes' "
        "stored weekly as well as dated; St. Agnes has no standing confession "
        "('Reconciliation: All Saturdays: 3:30 - 4:15pm at St. Mary')",
        confession_times=[],
    ),
    "saint-agnes-elyria-oh-ola": ManualFix(
        reason="2026-12-19: Saturday 09:00 dropped; the St. Mary listing "
        "prints it Dec 19 and Dec 26",
        add_masses=[MassTime(day=DayOfWeek.SATURDAY, time=900)],
    ),
    # Carried from the 12-12 block.
    "0886": ManualFix(
        reason="2026-12-12: Thursday 08:15 is 'Beginning in 2027 our Tuesday "
        "weekday Mass will move to Thursdays at 8:15 am' - not yet; Wednesday "
        "07:00 is the masthead's 'Wednesday 7:00pm' AM-flipped. Revisit the "
        "Thursday in January",
        drop_masses={("Thursday", 815), ("Wednesday", 700)},
        add_masses=[MassTime(day=DayOfWeek.WEDNESDAY, time=1900)],
    ),
    "37345": ManualFix(
        reason="2026-12-12: the schedule that starts January 2nd (Mon/Thu/Fri "
        "8:30, Tue 6:30 pm) published now. Retire at the 12-26 triage, when it "
        "becomes true",
        drop_masses={("Tuesday", 1830)},
        mass_note_fixes={("Monday", 830): None, ("Thursday", 830): None,
                         ("Friday", 830): None},
    ),
}
_merge_fixes(MANUAL_FIXES, _TRIAGE_2026_12_19)


def _dated(day: str, when: str, *times: int, notes: str | None = None,
           language: str | None = None) -> list[MassTime]:
    return [MassTime(day=day, time=t, mass_date=when, notes=notes,
                     language=language) for t in times]


# 2026-12-19: Christmas / New Year schedules for the hand-maintained rows
# (Manual / Unsupported, never scraped), read off each parish's own site by
# hand. Dated adds retire themselves once their date passes (v2.5.47), so the
# block can be deleted after Jan 1 - except st-anne, which is standing.
_HAND_ROWS_CHRISTMAS_2026: dict[str, ManualFix] = {
    "st-anne-rittman-oh": ManualFix(
        reason="2026-12-19: no scheduled Masses since 2025-09-01 (stsppc.org "
        "St. Anne page: 'regularly scheduled Masses will no longer be held at "
        "St. Anne Church'). STANDING - the row stays until the user decides",
        drop_masses={("Saturday", 1800)},
    ),
    "st-peter-cleveland-oh": ManualFix(
        reason="2026-12-19: stpetercleveland.org Christmas schedule 2026-2027 "
        "(no Christmas Day or Jan 1 Mass listed)",
        add_masses=_dated("Thursday", "2026-12-24", 1600,
                          notes="Christmas Mass in the Night")
        + _dated("Thursday", "2026-12-31", 1600,
                 notes="Mary, Mother of God (Holy Day)"),
    ),
    "st-mary-lorain-oh": ManualFix(
        reason="2026-12-19: lorainstmarychurch.org 'Holiday Mass Schedule' "
        "(page edited 2026-12-18)",
        add_masses=_dated("Thursday", "2026-12-24", 1630, 2100,
                          notes="Christmas Eve")
        + _dated("Friday", "2026-12-25", 1000, notes="Christmas Day")
        + _dated("Thursday", "2026-12-31", 1630, notes="New Year's Eve")
        + _dated("Friday", "2027-01-01", 1000, notes="New Year's Day"),
    ),
    "st-elizabeth-of-hungary-cleveland-oh": ManualFix(
        reason="2026-12-19: stelizabethcleveland.org Dec 13 2026 post, 'Mass "
        "schedule for Christmas - New Year'; St. Emeric's lines left off",
        add_masses=_dated("Thursday", "2026-12-24", 1700, notes="Christmas Eve",
                          language="English")
        + _dated("Friday", "2026-12-25", 900, notes="Christmas Day",
                 language="English")
        + _dated("Friday", "2027-01-01", 900, notes="Mary, Mother of God",
                 language="English"),
    ),
    "immaculate-heart-of-mary-cleveland-oh": ManualFix(
        reason="2026-12-19: immaculateheartchurch.org/events.html Christmas "
        "table (IHM column; St. Barbara's lines left off)",
        add_masses=_dated("Thursday", "2026-12-24", 1600,
                          notes="Christmas Vigil", language="English")
        + _dated("Thursday", "2026-12-24", 2200, notes="Christmas Vigil",
                 language="Polish")
        + _dated("Friday", "2026-12-25", 900, notes="Christmas",
                 language="Bilingual")
        + _dated("Thursday", "2026-12-31", 1600, notes="New Year Vigil",
                 language="English")
        + _dated("Friday", "2027-01-01", 900, notes="New Year's Day",
                 language="Bilingual"),
        confession_times=[ConfessionTime(
            day="Monday", start_time=1730, end_time=1900,
            mass_date="2026-12-21",
            notes="Last opportunity for Advent confession; English and Polish",
        )],
    ),
    "st-barnabas-roman-catholic-parish-northfield-oh": ManualFix(
        reason="2026-12-19, first Discover Mass run (12/20 bulletin). Its "
        "Solemnity of Mary graphic prints Dec 31 4:00 pm, Jan 1 8:30 am, and "
        "10:00 am at OLG, which is olg-m's Mass. Dropped: Dec 24 7:00 am "
        "('*Mass at OLG', dated, so SITE_EXCLUSIONS cannot see it) and Dec 30 "
        "7:00 pm 'Vigil Mass', which the bulletin never prints. The hand-"
        "entered Christmas schedule from the morning is now extracted or "
        "carried, so it is no longer stated here",
        drop_masses={("Thursday", 700, "2026-12-24"),
                     ("Wednesday", 1900, "2026-12-30")},
    ),
    "sak-cle": ManualFix(
        reason="2026-12-19: Dec 13 2026 bulletin (clekcc.org). Dec 31 is "
        "printed 오전 11시 (11 AM) - published as printed",
        add_masses=_dated("Thursday", "2026-12-24", 2000,
                          notes="Christmas Night Mass", language="Korean")
        + _dated("Friday", "2026-12-25", 1100, notes="Christmas Day Mass",
                 language="Korean")
        + _dated("Thursday", "2026-12-31", 1100, notes="Year-end Mass",
                 language="Korean")
        + _dated("Friday", "2027-01-01", 1100,
                 notes="Mary, Mother of God (Holy Day)", language="Korean"),
    ),
    "sfa-gm": ManualFix(
        reason="2026-12-19: UNCONFIRMED for 2026 - the 'Christmas Mass Times' "
        "graphic posted 2026-12-16 prints 2025's weekdays ('Wednesday, "
        "December 24') and matches the 2025-12-21 bulletin exactly. User to "
        "check against the bulletin. Jan 1 not added (2025 source only)",
        add_masses=_dated("Thursday", "2026-12-24", 1600, 1800, 2200,
                          notes="Christmas Eve")
        + _dated("Friday", "2026-12-25", 800, 1000, 1200,
                 notes="Christmas Day"),
    ),
}
_merge_fixes(MANUAL_FIXES, _HAND_ROWS_CHRISTMAS_2026)


# ---- App feedback, 2026-12-23 --------------------------------------------
#
# Standing entries, not a run's triage: do not retire them with one. No run
# writes adoration (UPDATE_ADORATION = False).
_APP_FEEDBACK_2026_12: dict[str, ManualFix] = {
    "1101": ManualFix(
        reason="app feedback #32: adoration runs overnight. The listing prints "
        "'Tuesday 9:00am Adoration opens' and 'Wednesday 8:30pm Adoration "
        "Closes, Night Prayer' (9 of 10 bulletins checked, Sep-Dec; 9:00pm "
        "only in the 12-20 one); it was stored as Tuesday 9:00am-9:00pm",
        adoration_times=[
            AdorationTime(day="Tuesday", start_time=900, end_time=0,
                          end_next_day=True, notes="Continues overnight"),
            AdorationTime(day="Wednesday", start_time=0, end_time=2030,
                          notes="Closes with Night Prayer"),
        ],
    ),
    "1855-james": ManualFix(
        reason="app feedback #36 follow-up: the second-Tuesday slot is St. "
        "Luke's (its own note said 'at St. Luke'), and 1855 already has it",
        adoration_times=[],
    ),
    "1806": ManualFix(
        reason="app feedback #34/#35: perpetual adoration chapel. Not in the "
        "bulletin; published as perpetual with no further detail (user "
        "decision 2026-12-23)",
        is_perpetual=True,
        adoration_times=[],
    ),
}
_merge_fixes(MANUAL_FIXES, _APP_FEEDBACK_2026_12)


def _to_site(parish: FullParishData) -> SiteInfo:
    """Rebuild the typed schedule objects from the JSON stored in Notion.

    Rows written before `end_next_day` existed simply lack the key, and the
    model default (False) is then corrected by the sanitizer.
    """
    return SiteInfo(
        site_name=parish.name,
        mass_times=[MassTime(**m) for m in parish.mass_times],
        confession_times=[ConfessionTime(**c) for c in parish.confessions],
        adoration=AdorationSchedule(
            is_perpetual=bool(parish.adoration.get("is_perpetual", False)),
            times=[AdorationTime(**a) for a in parish.adoration.get("times", [])],
        ),
    )


def _dump_masses(site: SiteInfo) -> str:
    return json.dumps([m.model_dump(mode="json") for m in site.mass_times])


def _dump_confessions(site: SiteInfo) -> str:
    return json.dumps([c.model_dump(mode="json") for c in site.confession_times])


def _dump_adoration(site: SiteInfo) -> str:
    return json.dumps(site.adoration.model_dump(mode="json"))


# Notion's 2000-character cap is per BLOCK, not per property, and this script
# wrote a single block - so any repair to a row whose schedule JSON exceeds it
# failed with "rich_text[0].text.content.length should be <= 2000" and the row
# was left unrepaired while the summary still counted it. Found 2026-09-19 on
# 1259, whose Mass Times are 2010 characters; its confession repair had gone
# through on the same pass because that field is shorter, which is what made
# it look like a success. This is the v2.5.1 rule, which database/notion.py
# has followed since but this file never did. Readers join every block, so the
# value round-trips exactly.
_NOTION_BLOCK_CHARS = 2000


def _text(value: str) -> dict:
    if not value:
        return {"rich_text": []}
    return {
        "rich_text": [
            {"text": {"content": value[i : i + _NOTION_BLOCK_CHARS]}}
            for i in range(0, len(value), _NOTION_BLOCK_CHARS)
        ]
    }


def plan_fixes(parish: FullParishData) -> tuple[dict[str, Any], list[str]]:
    """Work out what to change for one parish.

    Returns (Notion properties to write, human-readable descriptions).
    """
    properties: dict[str, Any] = {}
    notes: list[str] = []

    try:
        # Two independent copies: one stays pristine as the comparison
        # baseline, the other is what every fix mutates.
        original = _to_site(parish)
        site = _to_site(parish)
    except Exception as e:  # malformed stored JSON - report, never guess
        return {}, [f"SKIPPED: stored schedule JSON could not be parsed ({e})"]

    before = (
        _dump_masses(original),
        _dump_confessions(original),
        _dump_adoration(original),
    )

    manual = MANUAL_FIXES.get(parish.parish_id) or MANUAL_FIXES.get(parish.name)

    # Drops run first, so a dropped entry is matched on its stored time and
    # never picked up by a remapping below.
    if manual and manual.drop_masses:
        kept = []
        for mass in site.mass_times:
            # A (day, time) key drops only the RECURRING entry. A dated Mass
            # at the same slot is a different fact - 1532's and 0164's
            # Thursday 09:00 drops (invented weekly Masses) were deleting each
            # parish's dated Thanksgiving 09:00 along with them. To drop a
            # dated Mass, name its date: (day, time, "YYYY-MM-DD").
            if mass.mass_date is None:
                hit = (mass.day.value, mass.time) in manual.drop_masses
            else:
                hit = (mass.day.value, mass.time,
                       mass.mass_date.isoformat()) in manual.drop_masses
            if hit:
                notes.append(
                    f"mass: dropped {mass.day.value} {mass.time:04d} "
                    f"({manual.reason})"
                )
            else:
                kept.append(mass)
        site.mass_times = kept

    # Manual Mass-time corrections run before the sanitizer, so a repaired
    # vigil is deduplicated against the rest of the schedule normally.
    if manual and manual.mass_time_fixes:
        for mass in site.mass_times:
            new_time = manual.mass_time_fixes.get((mass.day.value, mass.time))
            if new_time is not None:
                notes.append(
                    f"mass: {mass.day.value} {mass.time:04d} -> {new_time:04d} "
                    f"({manual.reason})"
                )
                mass.time = new_time

    # Restorations run after the remap (so they are not themselves remapped)
    # and before the note fixes (so a restored Mass can be relabelled).
    if manual and manual.add_masses:
        for mass in manual.add_masses:
            # A dated add whose date has passed is inert: the export drops past
            # dated Masses, and re-adding one only clutters the row. So these
            # entries retire themselves instead of waiting for a triage.
            if mass.mass_date is not None and mass.mass_date < date.today():
                continue
            notes.append(
                f"mass: added {mass.day.value} {mass.time:04d} "
                f"({manual.reason})"
            )
            site.mass_times.append(mass.model_copy(deep=True))

    if manual and manual.uncancel_masses:
        for mass in site.mass_times:
            key = (mass.day.value, mass.time)
            if key in manual.uncancel_masses and mass.cancelled:
                notes.append(
                    f"mass: {mass.day.value} {mass.time:04d} cancelled -> "
                    f"False ({manual.reason})"
                )
                mass.cancelled = False

    # Note corrections run after the time remap, so a fix can be keyed to the
    # corrected time rather than the stored one.
    if manual and manual.mass_note_fixes:
        for mass in site.mass_times:
            key = (mass.day.value, mass.time)
            if key in manual.mass_note_fixes:
                new_note = manual.mass_note_fixes[key]
                if mass.notes != new_note:
                    notes.append(
                        f"mass: {mass.day.value} {mass.time:04d} note "
                        f"{mass.notes!r} -> {new_note!r} ({manual.reason})"
                    )
                    mass.notes = new_note

    if manual and manual.drop_confessions:
        kept = []
        for c in site.confession_times:
            if c.mass_date is not None and (
                c.day.value, c.start_time, c.mass_date.isoformat()
            ) in manual.drop_confessions:
                notes.append(
                    f"confession: dropped dated {c.mass_date} {c.day.value} "
                    f"{c.start_time:04d} ({manual.reason})"
                )
                continue
            kept.append(c)
        site.confession_times = kept

    if manual and manual.confession_times is not None:
        stated = [t.model_copy(deep=True) for t in manual.confession_times]
        stated_dates = {t.mass_date for t in stated if t.mass_date is not None}
        dated = [
            c for c in site.confession_times
            if c.mass_date is not None and c.mass_date not in stated_dates
        ]
        notes.append(
            f"confession: replaced {len(site.confession_times) - len(dated)} "
            f"stored slot(s) with {len(stated)} stated slot(s), kept "
            f"{len(dated)} dated ({manual.reason})"
        )
        site.confession_times = stated + dated

    # Stated before the sanitizer runs, so the replacement is validated and
    # deduplicated on the same path as anything the extractor produced.
    if manual and manual.adoration_times is not None:
        notes.append(
            f"adoration: replaced {len(site.adoration.times)} stored slot(s) with "
            f"{len(manual.adoration_times)} stated slot(s) ({manual.reason})"
        )
        site.adoration.times = [t.model_copy(deep=True) for t in manual.adoration_times]

    if manual and manual.is_perpetual is not None:
        if site.adoration.is_perpetual != manual.is_perpetual:
            notes.append(
                f"adoration: is_perpetual {site.adoration.is_perpetual} -> "
                f"{manual.is_perpetual} ({manual.reason})"
            )
            site.adoration.is_perpetual = manual.is_perpetual

    report = sanitize_extraction(BulletinExtraction(sites=[site]), parish.parish_id)
    after = (_dump_masses(site), _dump_confessions(site), _dump_adoration(site))

    notes.extend(report.repairs)
    # Flags are judgement calls; surface them but change nothing.
    notes.extend(f"(flagged, not changed) {f}" for f in report.flags)

    if after[0] != before[0]:
        properties["Mass Times"] = _text(after[0])
    if after[1] != before[1]:
        properties["Confessions"] = _text(after[1])
    if after[2] != before[2]:
        properties["Adoration"] = _text(after[2])

    if manual:
        if manual.lonlat is not None and manual.lonlat != (parish.lonlat or ""):
            notes.append(f"LonLat: {parish.lonlat!r} -> {manual.lonlat!r} ({manual.reason})")
            properties["LonLat"] = _text(manual.lonlat)
        if manual.name is not None and manual.name != parish.name:
            notes.append(f"Name: {parish.name!r} -> {manual.name!r} ({manual.reason})")
            properties["Name"] = {"title": [{"text": {"content": manual.name}}]}
        if manual.address is not None and manual.address != (parish.address or ""):
            notes.append(
                f"Street Address: {parish.address!r} -> {manual.address!r} "
                f"({manual.reason})"
            )
            properties["Street Address"] = _text(manual.address)

    return properties, notes


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="write changes (default: dry run)"
    )
    parser.add_argument(
        "--parish", action="append", metavar="PARISH_ID",
        help="only this ParishID (repeatable); default is every row",
    )
    args = parser.parse_args()

    client = AsyncClient(auth=os.environ["NOTION_API_KEY"])
    parishes = await fetch_all_parishes(client, os.environ["PARISH_DB_ID"])
    print(f"Fetched {len(parishes)} parishes\n")

    changed = flagged = written = 0

    if args.parish:
        parishes = [p for p in parishes if p.parish_id in set(args.parish)]

    for parish in parishes:
        properties, notes = plan_fixes(parish)
        if not notes:
            continue

        label = parish.parish_id or "(no id)"
        print(f"--- [{label}] {parish.name}")
        for note in notes:
            marker = " " if note.startswith("(flagged") else "*"
            print(f"  {marker} {note}")

        if properties:
            changed += 1
            fields = ", ".join(sorted(properties))
            print(f"  -> writes: {fields}")
            if args.apply:
                await client.pages.update(page_id=parish.notion_id, properties=properties)
                await asyncio.sleep(0.4)  # Notion allows ~3 req/sec
                written += 1
        else:
            flagged += 1
        print()

    print("=" * 60)
    if args.apply:
        print(f"Wrote {written} parishes. {flagged} more have flags needing review.")
    else:
        print(
            f"DRY RUN: {changed} parishes would be written, "
            f"{flagged} more have flags needing review."
        )
        print("Re-run with --apply to write.")


if __name__ == "__main__":
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    asyncio.run(main())
