"""Holiday-week check: which usual Masses does the bulletin leave out?

Runs inside `process_parish` only when the covered week contains a holiday or
eve (`displaced_weekdays`), on the same downloaded bytes, using
utils/day_listing.py. REPORT ONLY: it never changes a schedule, and a failure
here never fails the parish.

Results go to the row's `GPT Logs` as `HOLIDAY CHECK {json}` lines, so rows
processed by the home worker are covered as well as Actions' own.

    python -m utils.holiday_check           # print the report
    python -m utils.holiday_check --post    # and send it to NOTIFY_WEBHOOK_URL

The report compares each verdict with what the app will show and lists only
the disagreements and the unknowns.
"""

import argparse
import asyncio
import json
import logging
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta

from utils.bulletin_week import run_week
from utils.day_listing import WeekListing, judge, read_week, render_pages
from utils.holidays import (
    displaced_weekdays, observances, replaced_by_holiday_mass,
)
from utils.monthly_recurrence import derive_ordinal
from utils.schedule_rules import occurs_on

logger = logging.getLogger(__name__)

TAG = "HOLIDAY CHECK "
_pool: ProcessPoolExecutor | None = None


async def _render(pdf_bytes: bytes) -> list[str]:
    """In a separate process: PyMuPDF is not thread-safe, and the compressor
    may be using it in a thread at the same moment."""
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(2, mp_context=multiprocessing.get_context("spawn"))
    return await asyncio.get_running_loop().run_in_executor(
        _pool, render_pages, pdf_bytes)


async def read_all(client, model: str, names: dict[str, str], start: date,
                   pdf_bytes: bytes) -> dict[str, WeekListing | str]:
    """{parish id: its listing, or the error text}. Never raises."""
    try:
        pages = await _render(pdf_bytes)
    except Exception as e:
        return {pid: f"could not render: {e}" for pid in names}

    async def one(name: str):
        try:
            return (await read_week(client, model, name, start, pages))[0]
        except Exception as e:
            return f"{type(e).__name__}: {str(e)[:200]}"

    got = await asyncio.gather(*(one(n) for n in names.values()))
    return dict(zip(names, got))


def usual_week(masses: list[dict], start: date) -> dict[str, list[int]]:
    """{iso date: standing Mass times that fall on it}."""
    out = {}
    for n in range(7):
        d = start + timedelta(n)
        day = f"{d:%A}"
        out[d.isoformat()] = sorted({
            m["time"] for m in masses
            if m.get("day") == day and not m.get("mass_date")
            and m.get("time") is not None
            and occurs_on(derive_ordinal(day, m.get("notes")) or {}, d)
        })
    return out


def records(pid: str, name: str, listing: WeekListing | str, stored: list[dict],
            new: list[dict], start: date, end: date) -> list[str]:
    """The `GPT Logs` lines for one parish.

    `stored` is the schedule before this run, `new` this run's entries (dated
    Masses and `cancelled` flags come from these).
    """
    base = {"id": pid, "name": name, "week": start.isoformat()}
    if isinstance(listing, str):
        return [TAG + json.dumps({**base, "error": listing}, ensure_ascii=False)]
    odd = {d for y in {start.year, end.year} for d in observances(y)
           if start <= d <= end}
    days = displaced_weekdays(start, end)
    usual = usual_week(stored, start)
    hidden = {(m["day"], m["time"]) for m in new
              if m.get("cancelled") and not m.get("mass_date")}
    hidden |= set(replaced_by_holiday_mass(
        [m for m in stored if not m.get("mass_date")]
        + [m for m in stored + new if m.get("mass_date")], start, end, pid))
    out = []
    for iso in usual:
        d = date.fromisoformat(iso)
        if f"{d:%A}" not in days:
            continue
        for v in judge(listing, usual, d, odd):
            out.append(TAG + json.dumps({
                **base, "date": iso, "time": v.time, "state": v.state,
                "why": v.why[:200], "shown": (f"{d:%A}", v.time) not in hidden,
            }, ensure_ascii=False))
    return out or [TAG + json.dumps({**base, "none": True}, ensure_ascii=False)]


def _clock(t: int) -> str:
    return f"{(t // 100 - 1) % 12 + 1}:{t % 100:02d} {'AM' if t < 1200 else 'PM'}"


def build_report(rows: list[tuple[str, str]], week: str) -> list[str]:
    """Report lines from [(GPT Logs text, bulletin link)]; [] if nothing ran."""
    seen, links = {}, {}
    for log, link in rows:
        for line in log.splitlines():
            if not line.startswith(TAG):
                continue
            try:
                r = json.loads(line[len(TAG):])
            except json.JSONDecodeError:
                continue
            if r.get("week") == week:
                seen[(r["id"], r.get("date"), r.get("time"))] = r
                links[r["id"]] = link
    if not seen:
        return []
    rs = sorted(seen.values(), key=lambda r: (r.get("date") or "", r["name"]))
    masses = [r for r in rs if "state" in r]
    gone = [r for r in masses if r["state"] == "off" and r["shown"]]
    wrong = [r for r in masses if r["state"] == "on" and not r["shown"]]
    check = [r for r in masses if r["state"] == "unknown" and r["shown"]]
    failed = [r for r in rs if "error" in r]
    agree = len(masses) - len(gone) - len(wrong) - len(check)

    def slot(r):
        return f"{r['name']} (`{r['id']}`), {date.fromisoformat(r['date']):%a %b %-d} {_clock(r['time'])}"

    out = [f"**Holiday Mass check, week of {week}** (testing: nothing was changed)",
           f"{len({r['id'] for r in rs})} parishes, {len(masses)} usual Masses: "
           f"{len(gone)} look cancelled, {len(wrong)} hidden but printed, "
           f"{len(check)} need a look, {agree} fine."]
    for title, group, detail in (
        ("Shown in the app, but the bulletin leaves them out", gone, True),
        ("Hidden in the app, but the bulletin prints them", wrong, True),
        ("Could not tell - check the bulletin", check, False),
    ):
        if group:
            out += ["", f"__{title} ({len(group)})__"]
            for r in group:
                out.append(f"• {slot(r)}" + (f" - {r['why'][:110]}" if detail else "")
                           + (f" <{links[r['id']]}>" if links[r["id"]] else ""))
    if failed:
        out += ["", f"__Not checked ({len(failed)})__"]
        out += [f"• {r['name']} (`{r['id']}`): {r['error'][:80]}" for r in failed]
    return out


def chunks(lines: list[str], limit: int = 1800) -> list[str]:
    """Discord takes 2000 characters a message; split between lines."""
    out, cur = [], ""
    for line in lines:
        line = line[:limit]
        if cur and len(cur) + len(line) + 1 > limit:
            out.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    return out + ([cur] if cur.strip() else [])


async def _main(args) -> int:
    from notion_client import AsyncClient
    from utils.check_issues import post_webhook

    client = AsyncClient(auth=os.environ["NOTION_API_KEY"])
    rows, cursor = [], None
    while True:
        r = await client.databases.query(
            database_id=os.environ["PARISH_DB_ID"],
            **({"start_cursor": cursor} if cursor else {}))
        for page in r["results"]:
            p = page["properties"]
            log = "".join(b["plain_text"] for b in p["GPT Logs"]["rich_text"])
            rows.append((log, p["Link to latest bulletin"]["url"] or ""))
        if not r.get("has_more"):
            break
        cursor = r["next_cursor"]

    week = args.week or run_week(date.today())[0].isoformat()
    lines = build_report(rows, week)
    if not lines:
        print(f"No holiday check for the week of {week}; nothing to report.")
        return 0
    text = "\n".join(lines)
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as f:
            f.write(text.replace("\n", "  \n") + "\n")
    if args.post:
        for part in chunks(lines):
            await post_webhook(os.environ["NOTIFY_WEBHOOK_URL"], part)
            await asyncio.sleep(1)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--post", action="store_true")
    ap.add_argument("--week", help="Sunday of the week, YYYY-MM-DD")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    sys.exit(asyncio.run(_main(a)))
