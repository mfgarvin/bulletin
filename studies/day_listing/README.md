# Day-listing study (2026-12-30)

Can we catch a usual Mass that a holiday listing silently leaves out?
`utils/day_listing.py` has the model transcribe each list, per date, from page
images; code compares that with the standing schedule. Report only.

`truth.json`: 100 parishes, week of 2026-12-27, target Thursday Dec 31. Read off
the pages before any model run: 38 dropped a usual Mass, 49 kept it, 7 are last
week's edition ("unknown" is the only right answer), 6 are unclear (unscored).

| | runs a / b (first prompt) | runs c / d (final) |
|---|---|---|
| missing Masses caught (of 39) | 28 / 31 | 35 / 34 |
| missing, wrongly "on" | 7 / 4 | 0 / 0 |
| kept Masses wrongly "off" (of 54) | 0 / 0 | 0 / 0 |
| old edition not "unknown" (of 7) | 0 / 2 | 0 / 0 |

The prompt and rules were fixed between b and c using these same parishes, so
the c / d catch rate is IN-SAMPLE. The other days of the week were not used for
that: of 16 "off" verdicts there, 14 were right on the page, 1 was a vigil
printed under Sunday (0242), 1 a 10-minute time change (0288). Both now come out
"unknown". They need a fresh holiday to confirm.

About 17k input tokens per bulletin on gpt-5.2.
