# Fixlog

One row per repair applied after a Saturday run, kept so the *shape* of the
repairs can be read across weeks rather than one run at a time. The changelog in
CLAUDE.md records what was built; this records what kept breaking.

**Why a separate file.** Each week's triage answers "is this row right?" — a
question about one parish. The question that decides what to build next is "what
keeps being wrong?", and nothing in the repo could answer it: `MANUAL_FIXES`
shows only what is *currently* stated (retired entries vanish), the run logs are
in Actions and age out, and `notion_snapshot.json` records values without
reasons. A repair's reason is the thing worth keeping and the thing nothing kept.

## How to append

After triaging a run, add a row per repaired field to the table below and
recount the tallies. Keep the categories stable — a new one is only worth
opening when a cause genuinely doesn't fit, since the point is comparability.
One row per **field** on a parish, not per slot: `0342` losing three of St.
Jerome's Masses in one write is one row.

`resolution` says which mechanism absorbed it, and is the column that matters
most, because it separates *fixed* from *patched*:

| resolution | meaning |
|---|---|
| `structural` | a rule now prevents it — `definitions.py`, sanitizer, a guard |
| `manual` | a `MANUAL_FIXES` entry; inert once the extractor agrees |
| `treadmill` | a `MANUAL_FIXES` entry the extractor is expected to undo |
| `held` | a guard declined the write; nothing repaired, nothing lost |
| `deferred` | known wrong, deliberately not repaired — reason in the notes |

## Categories

| category | what it means |
|---|---|
| `cluster-bleed` | another parish's or site's schedule published on this row |
| `one-week-cancellation` | a standing slot retracted because the listing suspended it for one week |
| `holiday-displacement` | `one-week-cancellation` where a public holiday is the cause, so the calendar can see it coming |
| `dated-as-recurring` | a one-off or seasonal event published weekly |
| `monthly-as-weekly` | a genuine monthly-ordinal slot published weekly |
| `layout-slip` | the right document, the wrong cell — a time taken from an adjacent row or column |
| `fabrication` | a time that appears nowhere in the document |
| `bulletin-typo` | the source is wrong and the extractor transcribed it faithfully |
| `masthead-incomplete` | the standing schedule box omits a Mass the rest of the bulletin evidences |
| `note-defect` | times correct, published `notes` wrong |
| `publisher-broken` | the bulletin could not be fetched, or the wrong one was |
| `wrong-week` | a notice about another week applied to this one (opened 2026-09-26) |
| `monthly-dropped` | a genuine monthly-ordinal slot deleted, or never emitted (opened 2026-09-26) |
| `noise-drop` | a standing slot lost on one draw; flagged "not reproduced" or budget-held, and written anyway (opened 2026-09-26) |
| `non-mass-as-mass` | a devotion or service published as a Mass (opened 2026-09-26) |

---

## 2026-12-30 (between runs): usual Masses left out of the Dec 31 listing

Found from St. Albert the Great, then a survey of the 12-27 bulletins. All are
one-date entries in `utils/date_exceptions.py` (resolution `manual`; they lapse
by themselves), read off the page. No run warned about any of them.

- 39 parishes' usual Thursday Mass on Dec 31: the list is
  `_NOT_LISTED_2026_12_31`, plus `saint-albert-the-great-north-royalton-oh`.
- `1905` Jan 1 17:30 ("only Mass of the day" at St. Malachi) and `1841` Jan 2
  06:45 ("NO 6:45am Mass").
- `0242`: dated Dec 31 12:15 added in Notion.
- St. Albert's adoration: closed from noon Dec 31 through Jan 1. Other parishes'
  adoration changes were seen and left alone (user decision).
- Not a fault, though the text layer says so: `st-basil-the-g`, whose Thursday
  and Friday blocks come out swapped in text.

What keeps breaking: a listing that OMITS a Mass, with no "no Mass" to find.
v2.5.52's holiday check is the first thing that looks for it.

## 2026-12-26 (Holy Family; Dec 31 and Jan 1 in the covered week)

Dispatched by the worker at 11:40:02 UTC, done in 22m29s, export chained. 156
parishes, 0 failed. Thursday and Friday were held on 43 rows. 61 rows written
by `notion_fixes`; the second pass was a no-op. Repairs are in
`_TRIAGE_2026_12_26`; the 12-19 block is retired (`0085`, `0674`, `1236`,
`1259`, `1286` carried).

**Two rules had their first live run and both worked.** v2.5.46: the Jan 1
Masses landed dated and no Dec 31 vigil went weekly. v2.5.50: Jan 1 cancels 120
ordinary Friday slots on 110 rows (72 were projected on 12-19; more rows have a
Jan 1 schedule now). Dec 31 Masses on 141 rows, Jan 1 on 159.

**Freshness.** 139 parishes got the 12-27 edition. `2452` and `29676` are still
on 12-13; `40500`, `sa-o`, `sc-p`, `sfds-a`, `20812`, `st-vitus`,
`immat-con-cle`, `sem-c`, `ss-c`, `olp-cle` are on 12-20. Neither `sc-p`
nor `29676` prints a New Year's schedule in the edition we have. Re-checked 12-27:
`immat-con-cle`, `ss-c`, `sfds-a` and `st-vitus` have since posted 12-27; the
first three match their rows.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `22544` | Mass | weekly Thu 09:30 -> 12:10; dropped dated 01-01 09:30 | holiday-displacement | 9:30 was the THANKSGIVING time. **The 12-05 triage locked it in by hand** ("reverted to the stored 09:30"), so it published for a month. Listings of Nov 19, Dec 17 and Dec 31 print 12:10. The Jan 1 9:30 is St. Mary's | manual (bad entry removed) |
| `1259` | Mass | uncancelled Wed/Thu 12:00 | one-week-cancellation | "No morning Mass" was applied to noon | structural (guard 10) |
| `1311` | Mass | uncancelled Sun 09:00 | wrong-week | a notice about Sunday January 17, its date too far from the phrase for guard 7 | manual |
| `0069`, `1548` | Mass | uncancelled Fri 08:30; Mon 18:30, Thu 08:30 | layout-slip | the two-column masthead, as always | treadmill |
| `1286` | Mass | Mon 09:30 -> 07:00; + dated 12-28 09:30, 12-31 17:00, 01-01 09:30 | holiday-displacement | the *replaced* shape; Monday was not a held day | manual |
| `1687` | Mass | weekly Mon-Wed 08:00 -> dated Dec 28-31 | dated-as-recurring | the Christmas-break time | manual |
| `0131` | Mass | dropped weekly Sun 06:00 | dated-as-recurring | Misa de Aguinaldo, left in the intentions grid. 12-31 19:00 and 01-01 10:00 are right (pastor's letter, 12-20 edition) | manual |
| `1494`, `1352` | Mass | dropped 12-31 20:30 (both), 01-01 23:30; + 12-31 16:00 / 16:30, 01-01 11:30 | layout-slip | am/pm slips in the New Year listing | manual |
| `saint-agnes-elyria-oh-ola` | Mass | Sat 04:30 -> 16:30 | layout-slip | AM flip | manual |
| `1772`, `40500` | Mass | Mon 08:45 -> 08:30; Mon-Wed 08:00 -> 07:00 | noise-drop | the listing prints the old times; `40500`'s masthead says 8:00 and has been wrong since at least September | manual |
| `0085`, `0674`, `1776`, `sfds-a` | Mass | restored Tue/Sat 07:30; Tue 09:00 (until Jan 12); Tue 08:30; Wed 09:00 | noise-drop | standing Masses absent from a holiday-week listing | treadmill |
| `1776`, `0290`, `2452`, `scas-e` | Mass | + dated 12-31 19:00 and 01-01 08:30; 12-31 17:00; 01-01 10:00; 12-31 17:00 and 01-01 10:00 | - | printed, never stored. `scas-e` is on the site's events calendar only | manual |
| `st-vitus-cleveland-oh` | Mass | + dated 12-31 16:00, 01-01 10:00 and 12:00 (applied 12-27) | - | its 12-27 edition went up after the run | manual |
| `ss-c` | Mass | two Sat 09:30 entries -> one (applied 12-27) | - | the standing add did not merge with a run's Latin-tagged copy | manual (standing) |
| `0090` | Mass | restored "First Saturday Mass" 09:00 | monthly-dropped | emitted as a dated Jan 2 copy only | manual |
| `0069`, `0164`, `0920` | Mass | dropped dated 12-31 16:30, 12-31 09:00, 12-30 16:00 | non-mass-as-mass / layout-slip | confessions; a "9:00 AM" column header; the vigil on the wrong day | manual |
| `1736`, `1130`, `st-jerome-cleveland-oh` | Mass | dropped Tue 08:30, Mon 17:30, Tue 08:00 | non-mass-as-mass | Morning Prayer; Exposition; an entry noted "No morning Mass" | manual |
| `st-mel-cleveland-oh`, `st-barnabas-roman-catholic-parish-northfield-oh`, `shc` | Mass, Conf | dropped St. Mark's 12-26/12-27 Masses and Saturday confession; OLG's 01-01 10:00; Tue 08:00/09:00 | cluster-bleed | the first two rows' `site_label` names the other church. **Dated entries escape `SITE_EXCLUSIONS`**: second run for St. Barnabas | manual |
| `1905-smo` | Mass | weekly Sun 16:30 -> dated 01-03 | dated-as-recurring | "FAMILY MASS - Jan. 3rd - SMO, 4:30pm"; December's was at 10:00am | manual |
| `visitation-of-mary-parish-akron-oh-sjb`, `our-lady-of-angels-cleveland-oh`, `sbar-c` | Mass | dropped Vietnamese Sun 14:00, summer Wed 18:00, Sun 09:00 | - | standing entries re-applied | treadmill |
| `20822` | Mass | dropped Thu 18:30 Spanish | - | gone from the 12-20 and 12-27 mastheads; it survived only under the hold. Closes the 12-19 item | manual |
| `1236`, `0920` | Conf | restored Wed 18:00; Tue 18:00-18:30 | noise-drop | both in the masthead, stored since August | manual |
| `st-paul-akron-oh`, `0875` | Conf | Sat 08:00 and Sat 07:30 -> First Saturday | monthly-as-weekly | Jan 2 is the first Saturday | manual |
| `0875` | Conf | dropped Sun 10:00 | - | Advent is over; restore for Lent | manual (standing) |
| `holy-family-parma-oh`, `20812` | Conf | dropped weekly Mon/Wed 09:00; Sat 14:30 | dated-as-recurring | Dec 21/23 and Dec 19 one-offs | manual |
| `olhc-lodi`, `our-lady-help-of-christians-litchfield-oh`, `1494`, `sbar-c` | Conf | Mon 18:30 -> 19:00; dropped Lodi's; 16:00 -> 17:00; dropped Sun 10:15 | - | standing entries re-applied | treadmill |
| `5493` | Mass | - | one-week-cancellation | "NO SAINT ANN SHRINE MASS" on Dec 31 is not matched, so Thu 11:30 shows as held. Loosening the pattern would cancel the 9:00 too | deferred |
| `0582` | Mass | - | one-week-cancellation | image listing "TUES. DEC. 28 NO MASS"; the detector needs text | deferred |
| `1810` | Mass | Wed 09:00 left dropped | - | printed for Dec 16 only; no weekday Mass in the masthead | - |

Next week (01-02): `1494` loses Sunday 18:00 and Mon-Thu 08:30 ("beginning next
weekend, January 3rd") - expect the partial-retraction hold; `5493` "NO Monday
evening Confession in January"; `0886` Tuesday 08:15 moves to Thursday; `37345`
Tuesday becomes 18:30; delete `0674`'s entry after Jan 12; delete
`_HAND_ROWS_CHRISTMAS_2026` except `st-anne`.

## 2026-12-19 (Advent IV; Christmas week) - the first run the home worker started

**The dispatch worked.** The worker ran its own three parishes at 05:00 local,
then dispatched `gh-actions.yml` at 06:40 local, and the run started at 11:40:02
UTC. Runtime 44m24s, and the export and issue check chained off it as usual.
154 parishes, 1 failed (`sc-l`: the page still answers 403), 52 warned. The
covered week 12-20..12-26 put the holiday hold on Thursday (Christmas Eve) and
Friday (Christmas): 143 parishes processed a bulletin covering it, and 38 rows
had a weekday frozen. 66 rows written by `notion_fixes`, then a second pass
was a no-op. Repairs are in `_TRIAGE_2026_12_19`. The 12-12 block is retired:
its standing items moved into standing entries (`15918`, `sfds-a` Monday,
`1101` nursing homes, `5493` Tuesday), and the rest are carried in the new
block.

**Freshness.** 136 parishes got the 12-20 edition. Ten Actions parishes got
12-13 because their 12-20 file was not up yet: `st-vitus`, `29676`, `5493`,
`37345`, `2452`, `40500`, `sa-o`, `30803`, `immat-con-cle`, `15918`. The
eCatholic ones still answered 403 at 14:30 UTC. On the worker, `ss-c` got
12-13 as it always does, `st-basil-the-g` got 12-20 and `olp-cle` got 12-13.
`shc`'s `CurrentBulletin.pdf` is still the 12-13 edition (Last-Modified Dec
14). Its Christmas schedule came from the parish website instead.

**v2.5.49's first live run** kept 9 monthly slots on 8 rows: First Saturday
Masses on `0090`, `1101`, `1855` x3 and `st-paul-akron-oh`, `23926`'s First
Saturday Mass and last-Wednesday confession, and `15918`'s 2nd/4th Saturday
Spanish Mass (stale edition, so the covered week was 12-13..12-19). It removed
none in error.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `1259` | Mass | restored Mon/Tue/Wed 07:15 and 12:00; + dated 12-24 22:00 "Christmas Mass at Night" | noise-drop | LIKELY WRONG WRITE; the masthead prints Mon-Fri 7:15 and 12:00. The noons dropped two weeks running | treadmill |
| `1259` | Conf | dropped dated 12:30 on Dec 21-23 | fabrication | the Christmas-week extra confessors are 10:30-11:30; 12:30 is printed nowhere | manual |
| `0085`, `0691`, `saint-agnes-elyria-oh-ola`, `1286`, `1810`, `0674` | Mass | restored Tue/Sat 07:30 Croatian; Sat 08:00; Sat 09:00; Sat 08:30; Wed 09:00; Tue 09:00 | noise-drop | each printed in the listing or masthead. `0674`'s drop reproduced and was still wrong ("TUESDAY MASSES ARE AT 9AM AT OLL UNTIL JANUARY 12"); `1810`'s Christmas-week edition has no weekday Mass, but the 12-13 edition prints Wednesday 9:00 | treadmill |
| `olg-m` | Conf | restored Sat 09:00 | noise-drop | masthead "Saturday: 9:00am & 3:30-4:15pm" (standing entry) | treadmill |
| `1236` | Conf | restored weekly Wed 18:00; dropped a dated 12-24 17:30-18:25 | layout-slip | the "Wednesdays of Advent" box, jumbled under a Thursday header | manual |
| `holy-family-parma-oh` | Conf | weekly Mon/Wed 09:00-10:00 dropped (already dated); dated 12-24 17:00-19:00 dropped | dated-as-recurring | Christmas-week calendar entries; the 12-24 one is Tuesday Dec 22's | manual |
| `1101`, `1170`, `23926`, `saint-agnes-elyria-oh` | Conf | Christmas-week extras stored weekly made dated or dropped (1101: Mon 11:00/18:30, Wed 10:30/18:30, Thu 08:00; 1170: Mon 09:00; 23926: Mon 16:00, Tue 10:00; St. Agnes: Wed 09:30, which has no standing slot) | dated-as-recurring | v2.5.44 dates them only when the model does | manual |
| `st-jerome-cleveland-oh` | Conf | weekly Wed 18:30 -> dated 12-23 | dated-as-recurring | "December 23: St. Jerome 6:30pm Confessions" alternates with `0342` | manual |
| `0131` | Mass | weekly Sun 06:00 -> dated 12-20 "Misa de Aguinaldo"; dropped dated 12-24 and 12-25 18:30 | dated-as-recurring | the pastor's letter: Noche Buena 5 pm and 10 pm, Navidad "una sola misa a las 10 a.m."; the 6:30 pm entries come from the intentions grid's template. The run was right to drop Tue 18:30 | manual |
| `20822` | Mass | + dated 12-31 16:00 Bilingual | — | never emitted | manual |
| `20822` | Mass | Wed 18:30 Spanish dropped, Thu held | — | the 12-20 masthead no longer prints "Miércoles, Jueves - 6:30pm" | deferred (12-26) |
| `1776` | Mass | + dated 12-24 16:30, 12-25 08:30 | — | the partial-retraction hold was right (4 of 5 recurring dropped), but **it held the dated Christmas Masses too** - the second time, after `1687` on 12-05. Writing the new dated entries when the recurring half is held would cover both | manual |
| `scy-perry`, `scas-e`, `sbar-c` | Mass + Conf | Christmas Masses (and scy-perry's six Advent confessions) added as dated entries | publisher-broken | Webpage rows whose Christmas schedule is an image or a calendar widget the scraper never sees | manual |
| `sbar-c` | Mass, Conf | dropped Sun 09:00; confessions restated as Sat 15:45-16:15 and First Friday 17:00-17:45 | publisher-broken | the page's text masthead is the old schedule. The bulletin images on the same page say "NEW SCHEDULE OF HOLY MASSES EFFECTIVE NOVEMBER 28/29" and print "9:00 a.m. - NO MASS" | manual (standing entry) |
| `shc` | Mass | dropped Wed 08:00 / 09:00; + Christmas 12-24 22:00, 12-25 10:00, 01-01 10:00 | cluster-bleed | the Tuesday bleed from the shared listing, now on Wednesday (standing entry widened). Christmas came from shoj.cc because the PDF is still 12-13 | manual |
| `shc-pat` | Mass | Mon 18:30 -> 08:45 again; dropped Sacred Heart's 12-25 and 01-01 10:00; + 12-24 16:00 | publisher-broken | stale `CurrentBulletin.pdf` (as on 12-12); the Christmas image has two columns | manual |
| `29676` | Mass | dropped Wed 17:30 | dated-as-recurring | stale 12-13 edition: "Wednesday, December 16 - No Mass"; no snapshot has a Wednesday Mass | manual |
| `5493` | Mass | dated 12-24 04:00 -> 16:00 | layout-slip | "4:00 pm (Vigil Mass)" AM-flipped. Stale 12-13 edition | manual |
| `sfds-a` | Mass | Mon 05:30 -> 17:30 | layout-slip | second week running | manual (now standing) |
| `22544` | Mass | dropped dated 12-24 02:40 | fabrication | printed nowhere | manual |
| `st-mary-berea-oh` | Mass | Sun 16:00 -> Sat 16:00 vigil | layout-slip | the listing prints the vigil under "Sunday December 20 ... 4:00pm" | manual |
| `1060` | Mass | dropped Sun 08:30, 12:00 | layout-slip | Christmas Day's times, read across a two-column listing | manual |
| `st-matthew-akron-oh` | Mass | restored weekly Sat 16:00 | — | emitted only as a dated Dec 26 copy | manual |
| `bearer-mission` | Mass | dropped Tue 20:00 | fabrication | image masthead: St. Lucy is Sat 6:30 pm and Sun 10:30 am only | manual |
| `0414` | Mass | dropped dated 12-31 17:30 and the 12-21 Penance Service "Mass" | cluster-bleed | "12/31 Mass at 5:30PM (CHP)" is St. Philomena's (`0414-sp` holds it) | manual |
| `0882`, `15918` | Mass | dropped Sun 13:00; Wed 18:30 "Teaching Mass" | dated-as-recurring / non-mass-as-mass | both back from the same editions as 12-12 | manual (15918 standing) |
| `our-lady-of-angels-cleveland-oh` | Mass, Conf | dropped Tue 18:00 (cancelled) and the summer Wed 18:00; + Sun 08:30 / 10:30 confessions | masthead-incomplete | the masthead's "Sunday at 8:30am & 10:30am" confessions have never been extracted | treadmill |
| `0290` | Conf | Sat 13:30-16:30 -> 15:30-16:30 | layout-slip | image masthead "Saturday \| 3:30pm - 4:30pm" | manual |
| `23926` | Mass | cleared Thu 07:30 note "No 7:30 a.m. Mass on December 24" | note-defect | a one-week cancellation written into a weekly note | manual |
| `1687`, `0242`, `1236` | Mass | retired the standing Christmas adds | — | the run extracted them itself, and the adds only merged a second label onto each note ("Christmas Eve Vigil Mass; Christmas Eve") | retired |
| `immat-con-cle`, `1142`, `1241`, `ss-c`, `26778`, `1485`, `1823`, `29182`, `1759`, `sc-c` | | left as written | — | **the run was right**: IC's "Vigil of the Nativity. Mass at 7:30am"; 1142 and 1241 per their image mastheads; ss-c's "Holy Hour, Confession and Benediction — Wednesdays: 7:00pm"; 26778's extra confessions are at St. Mary's | — |
| `st-barnabas-roman-catholic-parish-northfield-oh` (was `0509`) | Mass | moved from hand-maintained to Discover Mass (ParishID is the DM slug); new `SITE_EXCLUSIONS` rule drops the weekday Masses tagged "*Mass at OLG"; dropped dated 12-24 07:00 (OLG's, and dated so the rule cannot see it) and 12-30 19:00 "Vigil Mass" | cluster-bleed / fabrication | the Solemnity of Mary graphic prints Dec 31 4:00 pm, Jan 1 8:30 am, and 10:00 am at OLG; no Dec 30 Mass anywhere. The standing `0509` hand-fix is retired | structural + manual |

Next week (12-26, covering Dec 27-Jan 2; Thursday Dec 31 and Friday Jan 1
held): `1259` prints "Weekdays, Dec. 28-30: No morning Mass or Confessions",
`20822` Wednesday/Thursday Spanish, retire `37345` and `5493`'s Monday
confession ("NO Monday evening Confession in January"), and `0875`'s Advent
Sunday confession after Christmas.

## 2026-12-12 (Advent III) - the scheduled run fired 15h36 late

**No scheduled run on 12-12 itself.** At 01:37 UTC on 12-13 none of the three
schedules (processor, freshness watcher, export cron) had a run record, and
there was no GitHub incident. **Correction, 12-13:** they were not dropped.
The processor fired at 02:13 UTC (+15h36), the export at 05:40 (+15h10) and
the watcher at 06:49 (+13h42). The watcher was too late to warn of anything.
The delay had been climbing (+6h04, +7h07, +7h46, +8h17 over the previous four
Saturdays). Dispatched by hand on 12-13 01:37 UTC. Runner date 12-13, so all
173 stamps were moved back to 12-12 afterwards; otherwise the 12-19 run would
have skipped every row (cutoff 12-13, strict `<`). 154 parishes, 2 failed
(`sc-l` 403; `st-basil-the-g` 409 from Actions, and the worker did not refresh
it either), 51 warned. 72 rows written by `notion_fixes`, then a second pass
was a no-op. Repairs are in one `_TRIAGE_2026_12_12` block, merged into
`MANUAL_FIXES`. Retire it at the 12-19 triage.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `ss-c` | Mass | dropped Wed 07:00 Latin; restored Wed 18:30 + First Saturday 09:30 | dated-as-recurring | **the 05:00 worker always reads last week's issue**: St. Stephen uploads Sat ~16:50 UTC (12-05 16:52, 12-12 16:46). The 12-06 listing's Dec 9 Candlelight Mass replaced the weekly Wednesday | manual |
| `ss-c` | Mass | the replay kept the dated Dec 26 09:30 St. Stephen feast Mass | — | the restatement rule dropped it against the First Saturday 09:30 | structural (sanitizer, below) |
| `1259` | Mass | restored Mon/Wed/Thu/Fri 12:00 | noise-drop | LIKELY WRONG WRITE; masthead and listing print all five | manual |
| `5493`, `13722`, `1776`, `1286` | Mass | restored weekday Masses (5493 all five Shrine 11:30s; 13722 Mon/Tue/Thu/Fri 09:00; 1776 Tue 08:30; 1286 Sat 08:30) | noise-drop | 5493 and 13722 again (third week running) | treadmill |
| `0090` | Mass | restored First Saturday 09:00 | monthly-dropped | not its week | manual |
| `1101` | Mass | dropped Mon 09:30, Fri 10:00 | cluster-bleed | nursing-home Masses ("Mass at The Avenue nursing home", "Wayne County Care Center") | manual |
| `0886` | Mass | dropped Thu 08:15, Wed 07:00; restored Wed 19:00 | dated-as-recurring | "Beginning in 2027 our Tuesday weekday Mass will move to Thursdays"; Wednesday 7 pm AM-flipped | manual (revisit in January) |
| `37345` | Mass | dropped Tue 18:30; cleared "Starting January 2" notes on Mon/Thu/Fri 08:30 | dated-as-recurring | the Jan 2 schedule published now | manual (retire 12-26) |
| `0674` | Mass | standing Tue 08:45 add SUSPENDED; the run's Tue 09:00 kept | — | "TUESDAY MASSES ARE AT 9AM AT OLL UNTIL JANUARY 12" (the run was right) | deferred (restore after Jan 12) |
| `0164`, `1639`, `0216`, `2452`, `1855-clem`, `0131` | Mass | dropped Tue 18:30, Tue 09:15, Sat 14:00, Fri 09:00, Thu 09:00, Mon 18:30 | dated-as-recurring | a one-week listing entry (0164's is the Holy Day grid column carried over) or a time the masthead lacks | manual |
| `21865`, `0882`, `1608` | Mass | weekly Sat 18:30 Korean / Sun 13:00 / Thu 10:00 made dated (12-19, 12-20, 12-17) | dated-as-recurring | each in one week's listing only; 0882's "Swahili" appears nowhere | manual |
| `sfds-a`, `saint-agnes-elyria-oh-ola` | Mass | Mon 05:30 -> 17:30; Sat 04:30 -> 16:30 | layout-slip | AM/PM flips | manual |
| `visitation-of-mary-parish-akron-oh` | Mass | Sun 16:00 -> 12:00 | layout-slip | "Swahili Mass: 12:00 Noon Last Sunday of the Month only" | manual |
| `shc-pat` | Mass | Mon 18:30 / Tue 08:45 -> Mon 08:45 / Wed 18:30 | publisher-broken | `CurrentBulletin.pdf` still the Dec 6 (Holy Day week) edition | manual |
| `1130` | Mass | Sun 09:30 language Polish; + dated 12-24 16:00 | — | image-only; the run dropped one of three Christmas Eve Masses (read off p.2) | manual |
| `15918` | Mass | dropped Wed 18:30 | non-mass-as-mass | "Teaching Mass (not sacramental; no Eucharist)" | manual |
| `st-basil-the-g` | Conf | weekly Mon 18:30-20:00 -> dated 12-14 18:30, open end | dated-as-recurring | saved by the late cron run (02:13 UTC). "6:30pm + Advent Evening Prayer- Adoration-Confession" is under MONDAY, DECEMBER 14; the 11-29 issue has it under Nov 30 only, none on Dec 7. The end was invented. Its 12-12 409s: Bluehost mod_security, intermittent (409 to the worker at 05:00 ET and to Actions at 20:37 ET, 200 to Actions 36 min later) | manual; 406/409 now trigger the browser-TLS retry |
| `0342` | Adoration + Conf | weekly Wed 19:00 Holy Hour emptied; dated 12-16 18:30 confession dropped | dated-as-recurring | the December Holy Hours are dated and alternate with St. Jerome (Dec 16/30 here); adoration has no date field (sc-c rule). The 12-16 confession's own note said "no confessions this date" | manual |
| `15918` | Mass | restored Sat 19:00 Spanish Mass, 2nd & 4th Saturday | monthly-dropped | lost since 11-14 unnoticed; found by the v2.5.49 replay. Calendar prints "7:00 pm Spanish Mass (WS)" Oct 24, Nov 14, Nov 28 | manual (standing entry) |
| `0875` | Conf | restored First Friday 05:50/07:30/20:00; Sunday 10:00 noted Advent and Lent, end 10:45 | monthly-dropped | the 11-28 entry called these dated one-offs and the Sunday slot weekly - both wrong ("our regular schedule of First Friday activities ... four times for Confessions"; "Every year during Advent and Lent ... Sundays from 10 to 10:45 am"). A whole-list standing entry that would have deleted them on every apply | manual (standing entry); drop Sunday after Christmas |
| (all) | Mass + Conf | monthly slots kept through their off weeks | monthly-dropped | the six ordinal restorations above, every week since September | **structural, v2.5.49** |
| `5493`, `saint-albert-the-great-north-royalton-oh`, `13722`, `0242` | Conf | 5493 Mon 18:00 restored; saint-albert's unprinted Sat 13:30-15:30 dropped; 13722 Wed and 0242 Wed (communal penance) made dated 12-16 | dated-as-recurring | | manual |
| `immat-con-cle`, `1823`, `21865` Wed 11:30, `our-lady-of-angels` Dec 24, `st-paul-akron-oh` Sun conf, `saint-agnes-elyria-oh` Sat conf | | left as written | — | **the run was right**: IC is "Monday-Thursday: 7:30am" (the stored 18:30s were wrong); 1823's masthead changed; "The 11:30 a.m. Wednesday Mass ... has been discontinued"; Christmas Eve is 4 and 8 pm | — |

Also: `sem-c` held correctly (6 of 7 dropped; its webpage is the Dec 6 post).
`1445`'s 2nd-Sunday 17:00 came back by itself, so the deferred restore is not
needed.

## 2026-12-05 (Advent II; Immaculate Conception week)

154 parishes, 1 failed (`sc-l`: its bulletin page answers 403), 74 warned.
Fired 18:54 UTC (+8h17). Covered week 12-06..12-12, with the holiday hold on
Tuesday Dec 8 for 23 rows. 70 rows written by `notion_fixes`, 40 of them only
for the day-label repair below; second pass a no-op.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `0134`, `1776`, `29676`, `st-mary-cleveland-oh`, `our-lady-of-mount-carmel-wickliffe-oh`, `0512-peace`, `1806`, `0571` | Mass | dropped the weekly Mon 19:00 (1806 Mon 18:30, 0571 Thu 16:30); dated 12-07 vigil added where missing; `29676` Mon 17:30 restored (the vigil **replaced** it) | dated-as-recurring | **the Dec 7 IC vigil published as a weekly Monday Mass.** Monday is not the held weekday, so nothing stopped it | manual (dated adds inert after 12-08) |
| `st-mary-cleveland-oh`, `saint-john-bosco-parma-heights-oh`, `our-lady-of-mount-carmel-wickliffe-oh`, `0054`, `1806` | Mass | dated Dec 8 Masses added (st-mary 08:00/19:30, john-bosco 12:00/19:00, OLMC 19:00, 0054 17:30, 1806 11:30) | — | **IC Masses lost**: the model emitted a weekly Tuesday twin, the dated copy was dropped as its restatement, then the hold declined the weekly one | manual (inert after 12-08) |
| `1259`, `1687` | Mass | `1259` + dated 12-07 19:00 vigil; `1687` + Christmas Eve 16:00/18:30/22:30 and Christmas Day 10:00/11:30 | — | the partial-retraction hold was right (1687's 12-06 edition is a centennial packet with no schedule; 1259's listing prints all 14) but it holds the dated Masses with the recurring ones | manual |
| 58 rows (`0164`, `0242`, `0678`, `1286`, `1639`, `30803`, `37345`, `ss-c`, `sfxc`, ...) | Mass | 40 dated Masses relabelled to their date's weekday (e.g. "Saturday" Dec 24 -> Thursday, which is 2022's weekday) | — | the model labels Christmas / New Year by another year's calendar; the app labels the card by `day` | structural (sanitizer, below) |
| `0036` | Mass | dropped Mon/Wed 08:00 | cluster-bleed | St. Joseph's (`0138`), copied inline "Mass at St. Joseph Church" | structural (`SITE_EXCLUSIONS` note rule) |
| `sp-l` | Mass, Conf | dropped 11 Masses, conf restated to Sat 16:00-16:30 | cluster-bleed | the St. Edward / St. Stephen / Newman Center box came out as three sites, folded in by the blind merge | structural (`SINGLE_SITE_PARISHES`) |
| `22544` | Mass | dropped Sun 09:00/13:00, Mon 18:15, Thu 12:10; restored Mon 12:10, Thu 09:30 | cluster-bleed | St. Mary's (`29182`) intentions; an invented IC Mass; Thursday not reproduced, image masthead | manual |
| `1855` | Mass | dropped Wed/Thu 18:30 | dated-as-recurring | the Dec 7/8 6:30 pm Masses spread to other weekdays (LIKELY WRONG WRITE) | manual |
| `1241` | Mass, Conf | weekly Fri 06:30 -> dated 12-11 18:30 Rorate Mass; Mon/Tue/Wed Advent confessions -> dated 12-14/15/16 | dated-as-recurring | rasterised PDF, read off rendered pages | manual |
| `20812`, `saint-john-bosco-parma-heights-oh`, `1236`, `st-jerome-cleveland-oh` | Conf | Advent / holy-hour one-offs, stored weekly, made dated; standing slots restated | dated-as-recurring | v2.5.44 dates them only when the model does; here it did not | treadmill |
| `0288` | Mass | dropped Fri 16:00/22:00, Sat 09:30, dated 12-12 04:00 | fabrication | none in the image masthead; the 04:00 is the 4:00 pm vigil AM-flipped | manual |
| `5493`, `13722`, `1286`, `saint-agnes-elyria-oh-ola` | Mass | restored weekday Masses (5493 Mon/Wed/Thu/Fri 11:30; 13722 Mon/Thu/Fri 09:00; 1286 Wed 07:00; OLA Thu 09:00) | noise-drop | NOT reproduced or budget-held, all printed | manual |
| `1101`, `our-lady-help-of-christians-litchfield-oh` | Mass | restored First Saturday 08:30 / First Friday 19:00 | monthly-dropped | dropped in a week they do not fall in | manual |
| `sfxc`, `st-mary-painesville-oh`, `our-lady-of-angels-cleveland-oh` | Mass | dropped Wed 18:00 (altar server training), Sat 19:00 (Guadalupe novena), Sat 07:00 | non-mass-as-mass | | manual |
| `1445` | Mass | added dated 12-15 17:30 | monthly-dropped | the 2nd-Sunday Mass "moved to 12/15 @5:30pm"; the weekly-ordinal slot was correctly absent for Dec 13 | deferred (restore Sun 17:00 at the 12-12 triage) |
| `shc-pat` | Conf | Wed 17:30-06:15 -> 17:30-18:20 | publisher-broken | `shc` read its stale `CurrentBulletin.pdf` | manual |
| standing entries (`0875`, `1485`, `1494`, `1794`, `olg-m`, `st-paul-akron-oh`, `visitation-*-sjb`, `1130`, ...) | | re-applied | | the treadmill as usual | treadmill |
| `immat-con-cle` | Mass | — | wrong-week | Wed 07:30 is a one-week substitution (Dec 9) | deferred (self-heals) |
| `sc-l` | — | — | publisher-broken | 403 on the bulletin page | deferred |

**Retired:** the Christmas Day adds on `1088`, `1286`, `0884`,
`st-bernadette-westlake-oh` and `st-mary-hudson-oh`, the `sfds-a` Midnight add,
and the `1259` and `5493` uncancels. All of these Masses are stored, and v2.5.42
carries them. The 11-28 IC adds (`1241`, `olhc-nova`) stay until after 12-08.

### What this run says

1. **A Holy Day near a standing weekday Mass is the new main source of
   damage**, and it shows up in two forms. (a) The eve gets published as a
   weekly Mass (8 rows). The hold freezes only the holiday's own weekday, not
   the day before. (b) The holiday's own Masses are lost (5 rows). The
   restatement rule in `_dedupe_masses` drops a dated Mass at a weekly twin's
   (day, time) *before* the hold decides that twin. 74 Dec 7/8 Masses were
   dropped that way. Most of those drops were harmless, because the twin was
   real. They caused the 29 "no Mass extracted for IC" warnings. **Christmas
   is already exempt (v2.5.42). Dec 31 / Jan 1 is not**, and Jan 1 is a
   Friday. The fix is to exempt obligation dates and their eves from the
   restatement drop, as Christmas already is, and to hold the eve's weekday as
   well. It needs to be in before the 12-26 run.
2. **The weekday of a dated Mass is not trustworthy.** 40 of the 12-05 run's
   Christmas and New Year Masses had another year's weekday. The sanitizer now
   sets `day` from `mass_date`, the same as v2.5.44 does for confessions. It
   runs before dedupe, so it can only merge, never split, and the replay merged
   less than before (46 v 51).
3. **Stale editions again:** 11-29 for `20822`, `40500`, `sc-c`, `sa-o`,
   `saint-albert`, `15918` and `20812`, and 11-22 for `2452`, which at 13 days
   is under the 14-day threshold. `20812`'s URL carries "-11-29" and was still
   logged "undated URL", which is a parser gap.
4. **The replay drops dated IC Masses whose weekly twin came back through the
   hold** (`1286`, `0131`, `13722`, `immat-con-cle`, ...; 8 before any of
   today's entries). This is harmless through Dec 8, because the same time
   shows either way. It is the same rule as item 1.

## 2026-12-02 (app feedback #33)

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `st-bernadette-westlake-oh` | Ador | added Tue 16:30-21:30 "1st, 2nd, 3rd & 4th Tuesdays" (`weeks_of_month [1,2,3,4]`); First Friday note lost its stale "(May 1, 2026)" | missing / monthly-as-weekly | new from Dec 1 and never stored (`UPDATE_ADORATION = False`). The parish wrote in: "1st-4th Tuesday ... not every Tuesday". Its bulletin says "every Tuesday" but staffs it "four times per month", so `events_summary` still says weekly | manual (durable: adoration is never rewritten by a run) |

## 2026-12-01 (out of band - dated-confession backfill, v2.5.44)

Each enabled parish's current bulletin (the 11-29 editions) was run through the
production path read-only, and only the dated confessions it gave were appended
to `Confessions`. Standing slots and `GPT Timestamp` were not touched.
**88 dated confessions on 34 rows.** Exported the same day.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| 33 rows (`2492`, `0884`, `0875`, `0138`, `0920`/`1608`, `sc-p`, `holy-family-parma-oh`, `40500`, `13722`, `st-mary-hudson-oh`, ...) | Conf | appended 84 dated entries: penance services, Christmas-week extra confessions, Advent series | dated-as-recurring | the backlog v2.5.44 exists for, which would otherwise have waited for the 12-05 run | structural |
| `1236` | Conf | weekly "Wednesdays of Advent (Dec 2, 9, 16 & 23)" -> four dated Wednesdays | dated-as-recurring | the weekly copy blocked the backfill as a "restatement" | structural |
| `holy-family-parma-oh` | Conf | Dec 22 18:00-19:00 -> 17:00-19:00 | — | script-font insert misread, on every run | manual |
| `0884`, `immat-con-cle`, `1485`, `1639` | — | excluded | cluster-bleed / fabrication | St. Noel's service; Christmas confessions derived from a rule rather than printed, one on the wrong night; services found nowhere in text-rich bulletins | deferred |

**Shape worth knowing:** when the model makes a dated series weekly AND also
emits the dated copies, the restatement rule keeps the weekly slot and drops
the right answer (`1236`). It is right when the weekly slot is real
(`st-mary-hudson-oh`, whose masthead prints "Monday 6:30-7:30pm" and whose
Advent list repeats it on Nov 30 and Dec 21). Only the masthead can tell the
two apart.

## 2026-11-28 (Advent I; triaged 2026-11-30, applied 2026-12-01)

155 parishes, 0 failed, 63 warned. Fired 18:23 UTC (+7h46). Covered week
11-29..12-05. **Ran without v2.5.42**: it was committed 11-24 and never
pushed, so there was no dated-Mass carry-forward and no Christmas dedupe guard.
Pushed 12-01 (`0629a5f`). 55 rows written by `notion_fixes`; second pass a
no-op.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `1170`, `1241`, `olhc-nova` | Mass | restored dated Masses: 1170 Dec 24 16:00/20:00, Dec 25 09:00/11:00, Dec 31 16:00, Jan 1 09:00/11:00; 1241 Dec 7 19:00 vigil + Dec 8 19:00; olhc-nova Dec 8 18:00 | — | **v2.5.42 not deployed**: a dated Mass lived only as long as the bulletin kept printing it | manual (RETIRE after 12-05) |
| `1286`, `1088`, `0884`, `st-bernadette-westlake-oh`, `st-mary-hudson-oh` | Mass | restored Christmas Day Masses (1286 07:30/09:30/11:30; others one each) | — | **v2.5.42 not deployed**: dropped as restatements of the weekly Friday (Dec 25 is a Friday) | manual (RETIRE after 12-05) |
| `sc-c`, `1485` | Mass | weekly Tue 19:00 / Tue 08:15 -> dated 12-08 | dated-as-recurring | Immaculate Conception Masses published weekly | manual |
| `0242`, `1236`, `sfds-a` | Mass | Midnight Mass 12-24 00:00 -> 12-25 00:00 | — | dated by the evening it begins: a day early, and outside the app's Christmas window | structural (v2.5.43) |
| `2492`, `0884`, `40500`, `holy-family-parma-oh`, `st-bernadette-westlake-oh`, `sc-p`, `1170`, `1733`, `st-vincent-de-paul-elyria-oh`, `-sfxc`, `olhc-lodi` | Conf | restated to the standing schedule (2492 12 -> 3 slots, 40500 8 -> 1, 0884 7 -> 1) | dated-as-recurring | **Advent / Christmas-week confessions printed with their dates, stored as weekly slots** - `ConfessionTime` has no date. 30 dated slots on 7 rows, plus seasonal ones | treadmill (until dated confessions: `docs/notes/HANDOFF-dated-confessions.md`) |
| `1733` | Mass | dropped Wed 17:00/18:00/22:00, Thu 10:00 | dated-as-recurring | Christmas Eve / Christmas Day / New Year's published as a weekly schedule, on the wrong weekdays | manual |
| `1170` | Mass | dropped Thu 10:00/11:00/14:00 | dated-as-recurring | 1st/2nd/3rd-Thursday nursing-home Masses, said at the homes | manual |
| `1687` | Mass | restored Mon-Fri 07:30 | noise-drop | all five lost on one draw (LIKELY WRONG WRITE; 5 of 12 is under the retraction ratio) | manual |
| `1714` | Mass, Conf | dropped Sat 16:30, Sun 08:30, Thu 08:30; conf Sat 15:30-16:30 | cluster-bleed | Divine Word's schedule | manual |
| `1485` | Mass | dropped Sun 19:00, Mon 17:30, Tue/Thu 08:15 | non-mass-as-mass | prayer services | manual |
| `1101` | Mass | dropped Sun 13:00 | cluster-bleed | sa-o's Spanish Mass "@ St. Agnes in Orrville", back again (also 09-19) | treadmill |
| `1236` | Mass | Wed 06:30 -> 18:30 | — | AM/PM flip | manual |
| `amherst`, `sem-c`, `1823` | Mass | restored Fri 09:00; Sun 11:00; Fri 09:30 | noise-drop | one-draw drops; 1823's Thu/Fri 18:00 Novena Guadalupana (to Dec 12) left alone | manual |
| `1776` | Mass | dropped Wed 08:30 | — | a cancelled Wednesday Mass invented from "Wednesday, December 2 / No Mass"; St. Mark has no Wednesday Mass | manual |
| `5493` | Mass | uncancel Thu/Fri 11:30 | wrong-week | the run took the 11-22 edition (11-29 went up Mon 11-30); its Thanksgiving-week "NO MASS" applied to Advent I | manual (one week) |
| `1259` | Mass | uncancel Fri 07:15 | wrong-week | the partial-retraction hold kept a stale `cancelled` flag - v2.5.41 cleared it for the holiday hold only | manual |
| `1794`, OLMC | Mass | 11-21 Friday drops -> First Friday adds (monthly) | monthly-dropped | **our 11-21 drops were wrong**: Dec 4 prints both again; they are First Friday school Masses | manual |
| `0875` | Conf | standing entry + Sun 10:00 | — | a real new weekly slot ("starting Today, November 29 Sundays at 10am"); the standing restatement would have wiped it. Its other six new slots are dated | manual |
| `0069`, `1548`, `37345`, `0674`, `0882`, `st-paul-akron-oh`, OLA, OLV, `0138`, `0241`, `13722`, `shc`, `22544`, `olg-m`, `st-vitus`, `1494`, `ss-c`, `1905`, `23926`, `29182`, visitation x2, `1259` conf | various | standing entries re-applied | treadmill | most were broken again by this run; the confession ones also strip dated Advent slots | treadmill |
| `20822` (11-21 Thu drop), `1831`, `1855-clem`, `st-mary-berea-oh`, `sp-l` Mass parts, dated Thanksgiving keys | — | **retired** | — | 20822's drop was WRONG (Spanish masthead "Miércoles, Jueves - 6:30pm"); sp-l now takes `11-28-26.pdf` (v2.5.41 verified live) | — |
| `1101`, `1772`, `1608`, `22544`, `0083` (Thu Dec 3), `immat-con-cle`, `1137` Thu | — | — | one-week-cancellation | right for THIS week (time shifts, novena week, site move); self-heal | deferred |

**What this run says:**
1. **A commit is not a deploy.** v2.5.42's whole purpose was this week, and
   it sat unpushed for four days. 20 dated Masses on 10 rows were lost or
   dropped. Nothing in the run can tell that it is executing old code.
2. **Dated confessions are now the largest single class**, and they grow every
   week until Christmas. This repair is a stopgap: the next run re-adds them,
   because they ARE printed, just with dates the schema cannot hold.
3. **Real changes:** a diocesan initiative (Bp. Malesic) adds weekday evening
   Masses and confessions from Advent. `0042`, `21865`, `sfds-a` and `0886`
   changed correctly.
4. Checklist: the Thanksgiving export rule lapsed (no holiday cancellations in
   the export); `1831`, `sfds-a`, `immat-con-cle` self-healed; six rows got
   the 11-22 edition because they uploaded late, not because of a scraper bug.

## 2026-11-21 (Thanksgiving week; triaged 2026-11-23)

155 parishes, 1 failed (OLHC: Discover Mass "Request error", and DM was still
timing out from a residential IP on 11-23), 40 warned. Covered week 11-22..28
for 147 bulletins, so Thursday and Friday were held: 34 rows frozen. 46 rows
written by `notion_fixes`; second pass a no-op. The 11-07 and 11-14 runs were
not triaged separately; their damage is in the rows below where it survived.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `sp-l` | Mass, Adoration | Mon/Wed 08:00 dropped; Fri 12:00 uncancelled; adoration -> 2nd Monday 19-20 | publisher-broken | **serving 2020 bulletins since 08-15**: `November_22_bulletin_8x11.pdf` (link text "November 22, 2020") parses to 2026-11-22 and beats the real `11-22-26.pdf` on the "bulletin" keyword, 55 v 35 | treadmill (until the ranker reads the link text's year) |
| `0077` | Mass | dropped Wed 0700, Thu 0700, Fri 0700/0730 | cluster-bleed | St. Hilary/St. Victor schedules bled in on 11-14; 11-21 removed most, and the Thanksgiving hold kept the Thu/Fri remainder | manual |
| `1831` | Mass | uncancel Thu 0830 | — | the hold restored the stored Thursday with the 11-14 week's `cancelled` still on it; Thanksgiving is one 8:30 Mass | manual (one week) |
| `5493` | Mass | dropped Mon 1830; restored Mon/Tue/Wed 1130 | fabrication / noise-drop | Mon 18:30 built from the Advent confession line; Shrine Masses dropped on one draw (NOT reproduced) | manual |
| `st-mary-cleveland-oh` | Mass | Thanksgiving 09:00 re-dated 11-25 -> 11-26 | — | the bulletin's own date slip; app would have shown it on the Wednesday | manual (one week) |
| `1855-clem` | Mass | added dated 11-26 0900 | holiday-displacement | *replaced* shape: emitted as a weekly Thursday 09:00, the hold declined it, no dated Mass left | manual (one week) |
| `1855`, `ss-c` | Mass | restored Sat 0815 "First Saturday"; Sun 1100 German "First Sunday" | monthly-dropped | off-week deletions | treadmill |
| `20822`, `olg-m`, `shc` | Mass | dropped Thu 1830; Wed 0830/1200; Tue 0800/0900 | dated-as-recurring / noise / cluster-bleed | one week's intention; a NOT-reproduced draw; Amherst/Grafton intentions in the shared listing | manual |
| `1794` | Mass | dropped Fri 0900 | dated-as-recurring | Nov 6 First Friday school Mass never reverted, then the hold froze Friday | manual |
| `13722`, `1736`, `1485`, `0241` | Conf | restated to the masthead | dated-as-recurring | **Advent penance services published as weekly slots** (Dec 2/9/16 Wednesdays, Dec 9 evening, Dec 12/16) | manual |
| `1286` | Conf | Sat 1545-1630 only | cluster-bleed | the cluster's "Reconciliation Times" table bled in 11-07/11-14; the correct 11-21 extraction was HELD as a 2-of-3 retraction | manual |
| `shc` | Conf | Fri 0700-0830 only | cluster-bleed | Wednesday's slot is St. Patrick Wellington's (shc-pat holds it) | manual |
| `29182`, `23926`, `22544`, `1494`, `st-mel`, `1259`, OLMC, `saint-agnes`, OLA, `0069`, `1548`, `1532`, `0674`, `37345`, `st-paul-akron-oh`, `1130`, `0875`, `1060`, `1088`, `amherst`, `1905`, visitation x2, OLV, `1687`, `0512` | various | standing entries re-applied | treadmill | 29182 is the St. Bernard bleed AGAIN (an expansion, never held); 23926's invented Sunday confessions locked in by the retraction guard | treadmill |
| `1733`, `1101`, `1687` (Sun 11:30 uncancel), `shc`/`shc-pat` (Sept uncancels), `1236` (Sept confession restatement) | — | **retired** | — | one-week entries past their week; 1236's now fought a real Advent change (Wed confession 18:00 -> 17:30 from Nov 29) | structural |
| `1831` Tue, `immat-con-cle` Wed, `sfds-a` Tue, `0886` Sat conf | — | — | one-week-cancellation | the run is right for THIS week (funeral; special 7:00; Tue 7:30; confession moves to Sat 9-10 from 11-28); self-heals 11-28 | deferred |
| `0241` (image section), `1241`, OLA conf, `st-vincent-de-paul-elyria-oh` conf | — | — | — | unverifiable (image layer; DM unreachable) | deferred |

**Thanksgiving, measured.** 105 rows publish a dated 11-26 Mass (95 of them at
9:00); 4 rows a Wednesday-evening vigil. Errors: `sp-l` (a 2020 bulletin - the
year guard dropped its "2020-11-26" Mass, and was right: 2026 has *no*
Thanksgiving Mass), `st-mary-cleveland-oh` (dated the Wednesday), `1855-clem`
(lost). The hold caught the *replaced* shape on 5 rows (`1137`, `1137-svdp`,
`saint-john-bosco`, `1855-clem`/`-james`, `olg-m`) and the *dropped* shape on
~20. **The gap is the other half of the day:** 73 rows still publish their
standing Thursday Mass, uncancelled, beside the dated Thanksgiving one. In 16 of
17 bulletins with a readable listing the Thanksgiving header prints ONLY the
holiday Mass (`1318` is the exception, with both 7:30 and 9:00), and the run's
own notes say so ("instead of the usual 8:45am", "no 8:00am Mass that
morning"). Only 6 Thursday slots carry `cancelled`. The detector keys on a "no
Mass" phrase; a listing that simply prints a different time has none.

**Two mechanism findings:**
1. `_splice_held_weekdays` restores stored entries **with their old
   `cancelled` flag** - last week's cancellation carried into this week
   (`1831`). Clear the flag on restore.
2. `drop_masses` matched dated Masses too, so `1532`'s and `0164`'s Thursday
   09:00 drops would have deleted their Thanksgiving Masses on apply. Fixed in
   `notion_fixes`: a (day, time) key is recurring-only; name a date to drop a
   dated one.

**Also:** the partial-retraction guard locked in a bad unguarded write twice
more (`1286`, `23926`), and the holiday hold did the same for `0077` - every
guard that "protects stored" protects stored bleed. Discover Mass unreachable
(OLHC failed; 11 DM rows unverifiable today). Freshness: 93 PO on 11-22;
`20822` on 11-15 (no newer upload); `2452` 27 days and `sc-p` 20 days stale
(warned); `ss-c` and `olp-cle` a week behind (worker runs before they upload).

## 2026-10-17, 10-24, 10-31 (All Saints Sunday / All Souls Monday; triaged together 2026-10-31)

Three runs untriaged, 155 parishes each, 0 failed. Warned: 36, 34, **148** -
the last is 145 false "Holy Day with no dated Mass" warnings (All Saints fell
on a Sunday). Diffed the net drift since the 10-12 repair snapshot rather than
each run, and checked every changed row against its 11-01 bulletin. 41 rows
written by `notion_fixes`; second pass a no-op. Two code fixes (holidays.py).

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| (145 rows) | Issues | — | — | the inverse Holy Day check fired on a Holy Day falling on a Sunday, where the Sunday Masses ARE the feast's | structural (`obligations_in` skips Sunday, Christmas apart) |
| `0036`, `0080`, `0691`, `5493`, `scas-e`, `st-mary-cleveland-oh`, `1137-svdp`, OLV | Mass | — | holiday-displacement | All Souls evening Mass published as a weekly Monday | deferred (right for Nov 2; should revert 11-07) / structural for future years (All Souls now holds Monday) |
| `1584`, `saint-john-bosco` | Mass | — | holiday-displacement | *replaced*: Mon 17:00 / 07:30 -> 19:00 | deferred, same; CHECK 11-07 |
| `1286`, `0674` (Mon), `immat-con-cle` | Mass | — | holiday-displacement | Monday Mass displaced by All Souls / starred this-week times | deferred, same |
| `29182` | Mass, Conf | St. Bernard's 10 Masses + 4 confessions -> Sun 0900/1300, conf Sun 1240-1300 | cluster-bleed | 10-17 write NOT reproduced; the partial-retraction guard then HELD the correct 10-24 and 10-31 extractions (9 of 9 dropped) | manual |
| `1733` | Mass | uncancel Sun 0900/1100 | wrong-week | text layer puts day headers AFTER their entries, so Monday's "No Morning Mass" read as Sunday's | manual (one week) |
| `1687` | Mass | uncancel Sun 1130 | wrong-week | "no 11:30 am Mass offered that day" = Sunday Dec 6; guard 7 missed the date ~250 chars back | manual (one week) |
| `0090`, `st-jerome-cleveland-oh` | Mass | Sat note -> "First Saturday" | monthly-as-weekly | First Saturday Mass published weekly | manual |
| `1101` | Mass | Sat 0830 -> dated 11-07 | dated-as-recurring | "Saturday, Nov. 7 / 8:30 am First Friday Mass" - neither rule readable | manual |
| `1094` | Mass | restored Fri 1900 "First Friday" | monthly-dropped | its First Friday became a dated memorial Mass this week | treadmill |
| `0674` | Mass | restored Tue 0845 | noise-drop | dropped 10-17, not re-extracted in two runs; masthead and listing both print it | manual |
| `0138`, `0342`, `1236`, `1352`, `1714`, `23926`, OLMC, `st-mary-cleveland-oh`, OLA | Mass | dropped Sat 0900 / Wed 1900 / Wed 0900 / Sun 1530 / Sun 0830 / Sat 0730 / Fri 1245 / Wed 1200 / Tue 1800 | dated-as-recurring / non-mass-as-mass | one-off intentions, a Holy Hour, a men's group, a First Friday school Mass, a "Married in Christ Mass" | manual |
| `0244` | Mass | dropped Wed 0830 | — | the parish moved Wednesday to Thursday (masthead "Tuesday, Thursday, Friday") | manual |
| `amherst` | Conf | dropped Thu 2000 duplicate | layout-slip | listing's "to follow Mass until 8:30" beside the masthead's 7:30-8:30 | manual |
| `1485` | Conf | KEEP Wed 1630-1800, first Wednesday | — | the bulletin now prints the ordinal; the 10-03 entry would have dropped a correct slot | manual (entry rewritten) |
| `saint-agnes-elyria-oh` | Conf | 10-10 restatement RETIRED | cluster-bleed | the "3:30-4:15" was St. Mary's contact block; St. Agnes's own line is "3:00 PM Confession" | structural |
| `1259`, `st-mel`, `0138`, `23926`, `22544`, `1532`, `37345`, `1130`, OLV, `sfds-a`, `0512`, `1905`, SJB, `0069`, `1548` | various | standing entries re-applied | treadmill | regressed during the three runs | treadmill |
| `1584`, `1900`, `40500`, `1794`/`0882`/`1485` (10-10 parts) | — | **retired** | — | one-week dated substitutions, long past; 40500 now extracts Mon-Thu 07:00 itself | structural |
| `1137`/`1137-svdp`, `1855`, `1241`, `1810`, `0131` | — | — | — | image-only or ambiguous (0131's listing prints Mon/Tue 6:30 the masthead lacks) | deferred |
| `sem-c` | Mass | — | publisher-broken | Webpage post carries no schedule (only the sidebar does); guard held all three runs, correctly | held |

**Cancellation flags this week:** 17 live, 13 true (`0240` x3, `20812` x2,
Olmsted Falls x2, `0886`, `0116` conf, `1831`, `0244`). False: `1733` x2 and
`1687` (above), and the standing `0069`/`1548` masthead. Missed: `1733` Mon
08:30 (same header-order layout).

**Freshness:** 104 PO on 11-01; eCatholic `15918`, `22544`, `2452`, `29182`,
`40500` on 10-25 and `20822` on 10-18 (no newer upload). Self-Hosted `sc-c` and
`sa-o` on 10-18 - re-ranked live, nothing newer on either page. `20812` caught
up (`november-1.pdf`) after a month stuck on 09-27.

**The finding worth keeping:** the partial-retraction guard protects whatever
is stored, including a wrong write that went in unguarded. Adds are never held,
so a bleed that *expands* a row (29182: 2 Masses -> 10) writes freely, and
every later correct extraction is then a large removal and is held. The row
cannot self-heal. A stored value that was itself written by a NOT-reproduced
run is weaker evidence than the guard assumes.

## 2026-10-10 (Columbus Day week; triaged 2026-10-12)

155 parishes, 0 failed, 46 warned. 36 rows written by `notion_fixes`, 9
entries retired or narrowed. Columbus Day held 7 Mondays, all of them benign
noise. The convocation week healed itself (`0083`, `scas-e`, `1137-svdp`,
`1101`, `1572` got their weekday Masses back). Every warning was checked against
its own bulletin text.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `0882` | Mass | Sun 1300 -> dated 10-18 (Swahili) | dated-as-recurring | one week's listing "Sunday,10/18 ... 1:00 PM ... Swahili Mass" | manual |
| `1584` | Mass | Fri 0830 -> dated 10-16 | dated-as-recurring | "This Friday ... 8:30 a.m. instead of 9:30" | manual |
| `1794` | Mass | Fri 0900 -> dated 10-16 | dated-as-recurring | "Fall School Mass, 9am" | manual |
| `1485` | Mass | Sat 1700 -> dated 10-17 | dated-as-recurring | harvest festival "Mass at the Grotto at 5 pm" | manual |
| `1900` | Mass | Fri 1800 -> dated 10-16 | dated-as-recurring | the week's 6:00 kept beside the masthead's 5:30 "pending clarification" (its own notes) | manual |
| `21865` | Mass | dropped Tue 1330, Sat 1830 | fabrication / non-mass-as-mass | assisted-living Mass; an 18:30 printed nowhere. The new Wed 11:30 is real | manual |
| `40500` | Mass | Mon-Thu 0800 -> 0700 | layout-slip | masthead 8:00 added beside the listing's 7:00 (bulletin still 10-04) | manual |
| `olhc` + `olhc-nova` | Mass | dropped Sat 0900 | non-mass-as-mass | "ROSARY / First Saturday of the Month, 9:00 a.m." | manual |
| `0138` | Conf | dropped Tue 1800 | cluster-bleed | "(at Holy Spirit Parish)" - `0036` holds it | manual |
| `0512-peace` | Conf | dropped Thu 0830 | cluster-bleed | St. Andrew's slot, LIKELY WRONG WRITE | manual |
| `saint-agnes-elyria-oh` | Conf | Sat 1500 open -> 1530-1615 | — | run extracted none; the STORED value was wrong (the v2.5.8 shape) | manual |
| `1259` | Mass | Sun 1030/1130 -> 1100; Sat 1800 dropped | fabrication / cluster-bleed | the classic three, again | treadmill |
| `37345`, `st-paul-akron-oh` | Mass | restored Sun 1200 / Sat 0900; st-paul Sun 1630 dropped | monthly-dropped / fabrication | off-week ordinals deleted again | treadmill |
| `sfds-a`, `0691`, `olg-m`, `1494` | Mass / Conf | restored Wed 0900, Sat 0800, Sat 0900 conf, Sat 1700 conf | noise-drop | still printed this week | treadmill |
| `1532`, OLA, `visitation-sjb`, `23926`, `0069`, `1548` | various | standing entries re-applied | treadmill | 1532's Friday 9:00pm typo (sixth time); OLA's summer Mass; Vietnamese date list; invented last-Sunday confessions; the two-column masthead false cancellations | treadmill |
| `st-mary-of-the-falls`, `1170`, `1639`, `st-mary-cleveland-oh`, `5217` (Mon 12:15) | — | **retired** | — | week-specific; the falls entry would have cleared a TRUE flag (Oct 12-16 no daily Mass) | structural |
| `0242` (Wed 0830), `1823` (Thu 0930), `visitation` (Sun 1200), `0244` (Wed/Fri adds) | — | **retired** | — | the parish changed its schedule: 0242's masthead now has Wed 8:30 and Mon/Fri 12:15; 1823 added a Thursday Mass; Visitation prints a last-Sunday Swahili noon Mass. Each entry was deleting a real Mass | structural |
| `immat-con-cle` | Mass | — | wrong-week | still the 10-04 bulletin (10-11 uploaded Sunday 04:24 UTC), and the 10-11 one says Mon-Wed 7:00 again, so the stored 7:00 is closer to right this week | deferred |
| `1088`, `1241`, `1810`, `sc-c` | — | — | — | image-only bulletins; changes unverifiable (1241's was a return to baseline) | deferred |

**The v2.5.39 day path in an ordinary week:** 20 cancellation flags, 17 true.
The 3 false ones are `0069` Fri / `1548` Mon+Thu, the same two-column masthead
as v2.5.36 - so it is **standing**, not week-specific, and the uncancel
entries are now a weekly treadmill. One miss: `1831`'s "Tuesday, October 13
No 8:30 a.m. Mass due to funeral" (the time sits between "No" and "Mass").

**Freshness:** 102 PO/eCatholic on 10-11, 7 on 10-04 (parish uploads after the
run). Self-Hosted: `ss-c`, `olp-cle`, `immat-con-cle` uploaded after the run
(last-modified 17:18, 18:00 Sat; 04:24 Sun). `sc-c` and `sa-o` are a week behind
too. `20812` is on 09-27 because the parish has posted nothing newer. `shc`'s
`CurrentBulletin.pdf` is still the 10-04 edition.

**Schedules that changed:** three parishes changed their schedules this
month, and each one had a standing `MANUAL_FIXES` entry deleting the new Mass.
A `drop_masses` entry is only true while the parish's schedule stays the same,
and nothing re-checks it. Re-read the masthead whenever a drop entry fires
against a slot the run "reproduced".

## 2026-10-03 (v2.5.37 prompt's first live run; convocation week)

155 parishes, 0 failed, 46 warned. 29 rows repaired, 7 entries retired, 6
false cancellations cleared post-run. Freshness clean except `40500` (20 days,
parish not posting). Two code fixes (v2.5.38).

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `ss-c` | Mass | Fri 1830 note cleared | note-defect | masthead Mon-Fri 6:30 + "1st Friday Mass & Benediction: 6:30pm" MERGED by `_dedupe_masses`; merged note derived `[1]` and hid the weekly Mass 3 Fridays in 4 | structural (sanitizer) |
| `1905` | Mass | — | note-defect | its First Friday restate would have merged into "First Friday only; First Friday (ONLY)", which the parser refused as two subjects -> weekly | structural (parser) |
| `0875` | Mass, Conf | Sat 0430 -> 1630; dropped Sat 0630 conf | layout-slip | vigil AM/PM flip; invented confession | manual |
| `st-martin-of-tours-…` | Mass | Wed/Thu/Fri 0630 -> 0730 | fabrication | "LIKELY WRONG WRITE", not reproduced | manual |
| `1532` | Mass | Fri 2100 -> 0900; dropped Thu 0900 | bulletin-typo / non-mass-as-mass | **fifth** recurrence of the masthead typo, plus "Morning Prayer" | treadmill |
| `1687`, `1130`, `1286` | Mass | dropped Sat 1500 / Mon 1730 / Wed 1900 | non-mass-as-mass | Adoration, Exposition, Communion Service | manual |
| `1286` | Mass | dropped Sat 1100 | dated-as-recurring | the dated "11:00pm HS Candlelight Mass" at the wrong half of the day | manual |
| `1841` | Conf | Mon-Thu 1730 dropped | dated-as-recurring | Oct 19-22 parish mission | manual |
| `22544` | Conf | Sun 1200-1400 dropped | layout-slip | the First FRIDAY line put on Sunday | manual |
| `1259` | Conf | ends removed | fabrication | v6 invented 15/30-min ends on "7:45 am & 11:30 am" | treadmill (existing entry) |
| `st-mary-cleveland-oh` | Mass | dropped Mon-Sat 0800 | dated-as-recurring | the temporary 8:00 (to Oct 9) added beside the standing 7:45. **Retire after 10-10** | manual |
| `saint-agnes-elyria-oh` | Mass | dropped Thu/Fri/Sat 0900 | cluster-bleed | "9:00 am - at St. Mary" | manual |
| `st-paul-akron-oh` | Mass | restored Sat 0900 First Saturday | monthly-dropped | re-filed as a dated one-off | manual |
| `37345` | Mass | Sun 1200 noted "second Sunday of each month" | monthly-dropped | listing names only Oct 11 | manual |
| `olg-m`, `1494`, `0691` | Conf / Mass | restored Sat 0900 conf / Sat 1700 conf / Sat 0800 Mass | noise-drop | still printed, budget-held | manual / treadmill |
| `0244`, `0599` | Mass | dropped Mon 1100 / Sat 0700 | fabrication | West Park Health Center (off-site) / in no masthead line | manual |
| `visitation-…` x2, `st-mel`, `st-bernadette`, `our-lady-of-angels`, `our-lady-of-victory`, `st-matthew-akron-oh`, `1485`, `1088` | various | standing entries re-applied | treadmill | the same defects as 09-12 to 09-26, back again | treadmill |
| `0134`, `1704`, `1101`, `scas-e`, `0085`, `olp-cle`, `0042`, `our-lady-of-mount-carmel`, `saint-albert` | — | **entries retired** | — | uncancels that would have cleared TRUE convocation flags; restores v6 now produces itself (all three monthly confessions, the Igbo Mass); `0085`'s Saturday restore was wrong | structural |
| `0083`, `scas-e`, `1137` | Mass | — | one-week-cancellation | convocation removals the day path still cannot see (`0083` image-only; the others print no dated phrase) | deferred (self-heals 10-10) |
| `immat-con-cle` | Mass, Conf | — | — | "Mass times THIS WEEK: Mon-Thu 7:00am" (canon on retreat) written as standing | deferred (flips back) |
| `1639`, `0069`, `1548` | Mass | 6 cancellations cleared | wrong-week | layout false positives (v2.5.36) | manual |
| 20 rows (`0036`, `0042`, `0077`, `0090`, `0216`, `0342`, `0670`, `1071`, `1071-MIC`, `1101`, `1285`, `1397`, `1414`, `1572`, `1639`, `1714`, `1831`, `29676`, `saint-john-bosco`, `ss-cosmas-damian`) | Mass | 29 slots flagged `cancelled`, 5 restored as `cancelled` | one-week-cancellation | the v2.5.39 day path replayed retroactively over the cached 10-04 bulletins (pre-run snapshot for restores; the six known false positives and `2492`'s stale 09-27 cache excluded). Cancelled slots 39 -> 72 | structural (replay) |

**Prompt (v6) verdict**, from the slot diff against the 10-02 snapshot and the
adoration capture A/B (09-26 old prompt vs today):
monthly confessions are no longer refused (0042, OLMC, saint-albert kept their
ordinals unaided; 3 treadmills retired), the Igbo and Syro-Malabar Masses
extracted with ordinals, `0138`'s "Wednesday before First Friday" derives,
`1259` keeps its noon Masses on a convocation bulletin. Adoration capture: 167
-> 176 slots, ordinal 10 -> 15, no parish lost all adoration, OLA's 1st/3rd
Monday Holy Hour captured. Weak spots: `1259`'s novenas captured as adoration;
monthly-dropped still 2 rows (`st-paul-akron`, `37345`); seasonal "(during
summer)" still leaked once (OLA); invented confession ends at `1259`;
`visitation-sjb` folds a printed date list into one weekly slot (third time).

---

## 2026-10-02 (out of band - app feedback and the faulty-bulletin review)

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `0116` | Adoration | Thursday Evening Prayer -> Sun 11:30 to Sat 16:30, covered days between | masthead-incomplete | app feedback: the chapel is exposed all week except across the weekend Masses. The bulletin names the chapel and prints no hours | manual |
| `0509` | Mass | weekend replaced (Sat 16:30; Sun 08:00/09:30/11:00/17:30, in the gym); six weekday Masses dropped | cluster-bleed | app feedback. Weekday Masses are at OLG Macedonia, which `olg-m` already publishes. Hand-maintained row | manual |
| `olg-m` | Adoration | restated to the masthead; out of `VERIFIED_PERPETUAL_PARISHES` | layout-slip | no longer 24/7; stored Wednesday ran to 19:00 off the office-hours line | manual |
| `sa-o`, `sc-p`, `sc-l`, `20812`, `hs-gh` | bulletin | — | publisher-broken | v2.5.35 scraper fixes; `20812` moved to Self-Hosted | structural |

## 2026-09-26

154 parishes, 0 failed, 47 warned. 33 rows repaired (32 by the table, plus
`1905`'s note once `_merge_notes` was fixed), 9 left deliberately. Freshness
clean: 140 on the 2026-09-27 edition; `20812` 20 days stale, `40500` 13.

The bulletins' week holds **October 2-3, First Friday and First Saturday**, and
most of them carried a notice for the **Oct 6-9 priests' convocation**. Those
two facts explain most of this list.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `1704`, `0134`, `1170`, `st-mary-of-the-falls-…` | Mass | `cancelled` cleared (6 slots) | wrong-week | convocation notices for Oct 6-9 ("FRIDAY, Oct 9 — 8:30 a.m. No Mass") flagged this week's Masses. `1170` lost a **Sunday** | structural (guard 7) |
| `1259` | Mass | Mon–Thu 0715 restored, Fri 0715 `cancelled` cleared | wrong-week | same notice ("On Wednesday, Thursday, & Friday of that week, there will be no 7:15 am Mass"). The detector flagged Friday, and the extractor applied it to the other four days | structural (flag) / manual (drops) |
| `1259` | Mass | Sun 1030 → 1100, dropped Sun 0600 | fabrication | the v2.5.10 pair came back together: an invented 10:30, and the IC 6:00 pm vigil moved to Sunday AM | treadmill |
| `shc`, `shc-pat` | Mass | `cancelled` cleared (4 slots); 09-19 entries retired | wrong-week | the undated `CurrentBulletin.pdf` is still the 20 September edition. Fr. Trask's absence ended on the 27th | structural (guard 7) |
| `our-lady-of-mount-carmel-…`, `0042`, `saint-albert-…` | Conf | ordinal slot restored | monthly-dropped | **the extractor refused them**: "the schema does not support monthly confession frequency". This is v2.5.33 item 5 reaching confessions | treadmill |
| `1794` | Conf | Thursday-before-First-Friday restored | monthly-dropped | lost for the second time in two weeks, this time in the one week it actually happens | treadmill |
| `0882` | Mass | restored Fri 0800 "Except on First Fridays" | monthly-dropped | First Friday week, so the listing prints 6:30 PM in its place | treadmill |
| `22544` | Conf | — | monthly-dropped | the same refusal, 3 of 5 slots | held |
| `5217` | Mass | Mon 1215 restored as `cancelled` | one-week-cancellation | listing moves it to 11:30. No phrase sits beside a 12:15, so the detector cannot see it. **Retire after 10-03** | manual |
| `0085` | Mass | restored Sat 0730 Croatian | masthead-incomplete | masthead says "Weekdays: 7:30am"; listing prints Saturday 7:30 with intentions | manual |
| `0290`, `0691` | Mass | restored Sat 1700 / Sat 0800 | noise-drop | "not reproduced" and budget-held respectively. Both written anyway, and both printed in the listing | manual |
| `our-lady-of-victory-…` | Mass | restored Sat 1745 (Thu 0830 via existing entry) | cluster-bleed | the two-column interleave with St. Matthew. Both slots were dropped again one week after the repair | treadmill |
| `1101` | Mass | Mon 1900 → dated 2026-09-28 | dated-as-recurring | "Mass of Compassion", one entry in the listing | manual |
| `visitation-…-sjb` | Mass | Sun 1400 → 3 dated Masses | dated-as-recurring | **09-12 called this a fabrication, which was wrong.** The masthead gives a list of 2026 dates for the Vietnamese Mass, with no ordinal | manual |
| `1485` | Conf | dropped Wed 1630-1800 | dated-as-recurring | the parish's periodic "Many priests available" service. Same row as the v2.5.18 monthly item | manual |
| `st-bernadette-…` | Conf, Mass | Sat conf 1600-1645 → 1500-1545; dropped 0930 conf and a vigil dated to a Sunday | dated-as-recurring | the vigil moved to 4:00 from Oct 3 and the extractor caught that, but not "Confession will move to 3:00-3:45PM" | manual |
| `ss-c` | Mass | dropped Sun 0930 "Rosary" | non-mass-as-mass | "Rosary — Sundays: 9:00am" | manual |
| `scas-e` | Mass | added Sun 1100 Lithuanian, Mon/Tue/Thu 0730; cleared Fri 0730's "First Friday" note | publisher-broken | the configured page (`bulletin-en.html`) has no Mass schedule; `masses-en.html` does. The row had never carried weekday Masses | manual |
| `1532` | Mass | Fri 2100 → 0900 | bulletin-typo | **fourth** recurrence | treadmill |
| `1905` | Mass | note "First Friday (only); First Friday (ONLY)" → "First Friday (only)" | note-defect | `_merge_notes` deduped case-sensitively, so each `notion_fixes` pass added one more copy | structural |
| `20822` | Mass | **09-12 entry retired**; the run's removal of Sat 1700 stands | masthead-incomplete | the 09-19/20 offering table lists three Masses, not four. The English vigil has ended, so 09-12's repair was wrong | structural |
| `our-lady-help-of-christians-…` | all | — | publisher-broken | **Discover Mass serves St. Christopher's (stchrisindy.org) bulletin from OLHC's own page.** Nothing matched a site, so nothing was written; all four rows are a week stale | deferred |
| `20812` | all | — | publisher-broken | stopped uploading to eCatholic after 09-06. The parish now posts one article per week (`ststephen.ws/article/september-27-2026`) with a `stephen-west-salem-9-27.pdf` filename that does not parse. Self-Hosted currently picks the 8-30 file | deferred |
| `1137` / `1137-svdp` | Mass | — | — | Thursday 08:30 moved from SVdP to STP in the listing, after two weeks at SVdP. Can't tell yet whether that's a one-off or the new schedule | deferred |
| `0523` | Mass | — | dated-as-recurring | a new 6:00 pm vigil "(begins Oct. 17, 2026)" is already publishing. Its note says so; it will be true in three weeks | deferred |
| `st-mary-cleveland-oh`, `sem-c`, `our-lady-of-angels-cleveland-oh` (conf) | — | — | — | partial-retraction guard held; each hold was correct | held |

**Cancellation detector, before and after guard 7**, swept over 146 live
bulletins: 13 hits became 5. All 8 removed were false and all 5 kept are real
(`0240` Mon/Wed/Fri, `2492` Fri 0830, `our-lady-of-angels` Mon 1800). **`0240`
has printed "No Mass" at 8:30 Mon/Wed/Fri for three consecutive weeks** — at
some point that stops being a cancellation and is the schedule.

---

## 2026-09-12

154 parishes, 152 succeeded, 44 fields written. 13 rows repaired, 4 left
deliberately, 2 download failures. Bulletin freshness clean (135 on the
2026-09-13 edition, 11 on 09-06, 1 monthly).

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `0342` | Mass | dropped Sun 0900, Wed 0830, Fri 0830 | cluster-bleed | both worship sites named "… (Holy Redeemer Roman Catholic Parish)", so the `SINGLE_SITE_PARISHES` name filter scored them equally and merged St. Jerome's schedule onto Holy Redeemer's address | structural |
| `st-matthew-akron-oh` | Mass | dropped Sun/Tue/Thu 0830 | cluster-bleed | Our Lady of Victory's Masses copied inline; the note naming OLV is present in some runs and absent in others | treadmill |
| `1905` | Conf | replaced with Mon 1650–1720 | cluster-bleed | St. Mary of the Oaks's Friday 12:45 confession put on St. Patrick's row; the bulletin site-codes every line (`SMO` / `STP`) | manual |
| `visitation-of-mary-parish-akron-oh` | Conf | dropped Thu 1700 | cluster-bleed | St. John the Baptist's pre-Mass confession; the `-sjb` row already holds it | manual |
| `our-lady-help-of-christians-litchfield-oh` | Conf | cleared | cluster-bleed | Lodi's slot, note says so itself; **third recurrence** of an existing entry | treadmill |
| `olhc-lodi` | Mass | Sat 0830 → Sun 0830 | layout-slip | masthead lists Sunday Masses by site; Lodi's 8:30 landed on Saturday, leaving the row with no Sunday Mass | manual |
| `0414` | Mass | Sun 0800 → 0830 | layout-slip | times print in a column under the day labels; picked up the weekday 8:00 one line down | manual |
| `1494` | Conf | Sat 1600 → 1700 | layout-slip | "after 4:00pm Mass" placed *at* 16:00, on top of the Mass it follows | manual |
| `1060` | Conf | Wed 1800 → Sat 1500 | dated-as-recurring | a dated "Family Friendly Holy Hour" replaced the standing Saturday confession | manual |
| `0242` | Mass | dropped Wed 0830 | dated-as-recurring | a one-week 08:30 substituting for the 12:15 promoted to weekly | manual |
| `visitation-…-sjb` | Mass | dropped Sun 1400 | fabrication | in no block of the bulletin; its own note read "2026 schedule (see specific dates)" | manual |
| `visitation-of-mary-parish-akron-oh` | Mass | dropped Sun 1200 | fabrication | only noon in the document is a guild meeting | manual |
| `0882` | Mass | dropped Fri 1830 | fabrication | no 6:30 of any kind in the document; caught by the v2.5.14 check | manual |
| `0582` | Conf | cleared (4 slots) | fabrication | image-only bulletin; the whole Confessions entry is "Please ask a priest before or after Mass", anchored to times the parish doesn't use. **Third recurrence** | treadmill |
| `1532` | Mass | dropped Fri 2100 | bulletin-typo | masthead prints "Friday \| 9:00pm" among 9:00am weekdays; the body says 9AM. Known since v2.5.19, still uncorrected at source | treadmill |
| `20822` | Mass | added Sat 1700 | masthead-incomplete | English vigil absent from the masthead *and* this week's listing, but the offering table counts 42 people at it | manual |
| `1687` | Mass | note relabelled | note-defect | `_merge_notes` welding a generic masthead label to a specific weekly one. **Second recurrence** | treadmill |
| `shc`, `shc-pat` | Mass | — | one-week-cancellation | "Father Trask will be away the next two weeks"; listing prints 4 standing times each marked NO MASS, all retracted. Both rows left publishing weekends only | deferred |
| `0134` | Mass | — | one-week-cancellation | masthead Mon/Tue/Fri 7:30; listing "TUESDAY 9/15 — 7:30 AM No Morning Mass" | deferred |
| `1831` | Mass | — | one-week-cancellation | masthead Mon–Fri 8:30; listing "Thursday, September 17 — No Mass" | deferred |
| `st-jerome-cleveland-oh` | Mass | — | one-week-cancellation | extraction dropped Wed/Fri/Sat 0830; partial-retraction guard declined the write | held |
| `our-lady-of-angels-cleveland-oh` | Conf | — | — | dropped 2 of 3 stored slots; partial-retraction guard declined the write | held |
| `sh-n` -> `40500` | all | row re-keyed and re-run | publisher-broken | misclassified as `Webpage`. The site dropped `.html` paths *and* moved the schedule off that page; it was really **eCatholic site 40500** the whole time. Fixed by renaming the ParishID to `40500` and setting the publisher to eCatholic, since `ECatholicSource` builds its path from the ParishID. 3 weeks stale when found; nothing in the pipeline raised it — a human noticed | structural |
| `scas-e` | — | — | publisher-broken | empty "Request error" from Actions; page returns 200 from a residential connection | deferred |

Deliberately **not** repaired: the four `one-week-cancellation` rows. `add_masses`
restores a Mass forever, so using it against a suspension that is real right now
would advertise Masses nobody is celebrating — for two weeks at Oberlin. All
four self-heal when the listing prints the Mass again.

Also retired this run: the whole 2026-09-05 Labor Day block (15 entries, every
one re-extracted correctly off a normal week), and `st-matthew-akron-oh`'s
treadmill, which `site_label` made unnecessary within the same afternoon.

### Shipped in response (v2.5.30)

| trend | what shipped | still open |
|---|---|---|
| `one-week-cancellation` | `cancelled` on the schedule models and in `export.json`; `utils/cancellations.py` sets it from the page. Replay: 5 restorations over the 13 rows that lost a Mass, exactly the 5 correct ones, 0 false | `1831`'s shape - its listing prints "No Mass" with **no time beside it**, so there is nothing to key on. Needs the ledger |
| `cluster-bleed` | `site_label` - the printed location tag, transcribed verbatim - matched by `SITE_EXCLUSIONS` alongside notes | the prompt change has had no wide study; 11 cached bulletins is not 50 x 5 |
| budget spent in arrival order | `LARGE_DIFF_RESERVE`: 15 of the 40 re-extractions drawable only by diffs of 3+ slots | not a true global sort; concurrency makes that a restructure |
| labels unreliable alone | the conjunction now prefixes `LIKELY WRONG WRITE - ` | — |

Two categories got nothing and are the next candidates: `layout-slip` (3 rows -
a time taken from an adjacent column or row, which `site_label` does not
address) and `monthly-as-weekly`, which is still export-time only, so the
mapboard renders those slots weekly and a removal like `1094`'s First Friday
loses the Mass entirely rather than demoting it.

### Cancellation survey — week of 2026-09-13

First week this was measurable. 150 rows with a usable text layer, scanned
against their own live bulletins (`utils/cancellations.py`). Eight cancelled
slots across six parishes; none of it reached the data, because the detector
shipped after the 09-12 run.

| parish | slot | why | in the data? |
|---|---|---|---|
| `0240` Transfiguration | Mon/Wed/Fri 08:30 | "8:30 a.m. No Mass" x3 | Mass still published, unflagged |
| `shc` Sacred Heart Oberlin | Thu/Fri 08:45 | priest away two weeks | **dropped** 09-12 |
| `shc-pat` St. Patrick | Mon 08:45, Wed 18:30 | same | **dropped** 09-12 |
| `0134` St. Victor | Tue 07:30 | "No Morning Mass" | **dropped** 09-12 |
| `1548` St. Therese | Sun 10:30 | moved to noon, centennial | Mass still published, unflagged |
| `our-lady-of-victory` | Sat 09:00 confession | "No confessions this week!" | still published, unflagged |

**The two failure modes are opposite and both live.** Three rows still publish
a Mass that is not happening; three rows have lost a Mass that still exists.

**The already-dropped ones do not self-heal when the detector runs.**
`restore_cancelled_slots` computes `dropped = stored − produced`, so a slot
that left `stored` last week is invisible to it. The flag can only describe a
slot that survived into the ledger. That is the sharpest argument yet for
`docs/design/schedule-stability.md`: hysteresis would have kept all five in
`stored`, and the detector would then have labelled them correctly.

## 2026-09-05 (backfilled)

Labor Day. 62 of 152 parishes (41%) warned against a predicted 35–50, and the
excess was one class. Reconstructed from the retired `MANUAL_FIXES` block and
`docs/notes/2026-09-09-labor-day-monday-sweep.md`; 20 Mondays changed, 15 wrongly.

| parish | field | change applied | category | cause | resolution |
|---|---|---|---|---|---|
| `0691`, `1170`, `st-matthias-…` | Mass | Mon 0900 → 0800 / 0830 / 0830 | holiday-displacement | *replaced* — the holiday time published as the recurring one. Does not self-heal | manual |
| `0036`, `0039`, `0599`, `1101`, `1286`, `1397`, `1733`, `1794`, `st-mary-painesville-oh` | Mass | Monday restored | holiday-displacement | *dropped* — listing had no ordinary Monday Mass | manual |
| `5493` | Mass | restored Mon 1130 | holiday-displacement | *dropped*, second-Mass variant — the row kept a Monday and read as healthy | manual |
| `0244` | Mass | dropped Mon 1100 | holiday-displacement | *invented* — a Monday Mass on a day the parish has none | manual |
| `1088` | Mass | dropped the 2027-09-07 entry | fabrication | year typo; a dated Mass publishes until its date passes, so it would have advertised for 12 months | structural (v2.5.27 window guard) |

---

## Trends

Two runs is not a trend line, and the 09-05 row set is a holiday week, so it is
not a fair sample of an ordinary one. What it can already say:

**1. One cause dominates both runs, and the holiday was incidental to it.**
15 rows on 09-05 and 6 on 09-12 are the same mechanism: the v2.5.11 rule (the
day-by-day intentions listing beats the standing schedule box) meeting a week in
which the listing is *not* representative. Labor Day made it visible; priest
absence, a feast substitution and a school Mass produced it again with no holiday
anywhere near. **`utils/holidays.py` can only ever see the calendar-visible
subset**, so the holiday hold shipped in v2.5.26 is a partial fix by
construction, not by tuning — which is the argument for the per-slot ledger in
`docs/design/schedule-stability.md` moving ahead of anything else queued.

Worth noting the cheap partial nobody has built: in 3 of the 4 rows left deferred
this week, the bulletin **prints the time and the words "NO MASS" on the same
line**. A listing entry naming a time next to a cancellation is a one-week
suspension of a standing slot, and it is deterministic to detect. The sanitizer
already has `_CANCELLED_RE` for the *opposite* problem (a cancellation emitted as
a Mass); it has nothing for this one, and the schema is why — see trend 3.

**2. Cluster bleed is the second cause and it is not converging.** 5 rows this
week, and 3 of the 5 are **recurrences of entries that already exist**
(`olhc-litchfield`, `0582`, and `st-matthew` within the same afternoon). Every
mechanism built for it so far keys on something the model rewrites each run — a
site name, or a note. `0342` is the encouraging counter-example: its site name
reliably contains "jerome", so a `SITE_EXCLUSIONS` rule closed it for good and
that row is marked `structural`. **The rule that predicts which is which: bleed
is fixable structurally when the discriminator is in the bulletin's own layout
(a site heading, a site code like `SMO`/`STP`), and a treadmill when it is only
in prose the model paraphrases.**

**3. Two open defects are schema gaps, not extraction gaps.** `one-week-
cancellation` has no encoding — `MassTime` offers "every week" (`mass_date` null)
or "one specific day", and there is no way to say *"weekly, except this week"*.
So a correct extractor has only two legal outputs for "Monday 8:45 — NO MASS" and
both lose the slot. `monthly-as-weekly` is the same shape one level up and was
answered at export time (v2.5.17) rather than in the schema, which is why the
mapboard still renders those slots weekly. Neither is reachable by prompt work.

**4. Nothing surfaces a row that has been failing for weeks.** `sh-n` sat in
`Error` for three consecutive Saturdays, publishing a schedule that was also
*wrong* (Mon-Fri 08:00 against the parish's actual Mon-Thu 07:00), and the only
reason it came up was a human reading the failure list. `Error` setting
`invite_feedback` (v2.5.25) tells the *app*; it tells nobody who can fix it.
`check-freshness.yml` already owns a webhook and an independent cron.

**5. The verification labels earned their keep this week, when read as a pair.**
Every repair keyed on a *changed* value carried at least one flag, and where both
fired — "still printed in bulletin" **and** "not reproduced" — the run was wrong
every time (`1494`, `1060`, `0414`). Neither label alone was reliable: `0342`'s
three "not printed in bulletin — suspicious" additions were printed verbatim and
correct. **Both labels agreeing is the signal; either alone is a prompt to look.**

### Recount each run

| | 09-05 | 09-12 |
|---|---|---|
| fields written | ~44 Mass diffs | 44 |
| rows repaired | 15 | 13 |
| `structural` | 1 | 1 |
| `treadmill` | 0 | 5 |
| `deferred` | 0 | 6 |
| `held` by a guard | 0 | 2 |
