"""Score utils/day_listing.py against the hand-read New Year's Eve answers.

    python -m studies.day_listing.run --label a [--only ID ...]
    python -m studies.day_listing.run --label a --score    # no API calls

truth.json was read off page images on 2026-12-30, before any model run. It
reads cached bulletins, calls OpenAI, and writes nothing to Notion.
"""
import argparse
import asyncio
import json
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv
from openai import AsyncOpenAI

from utils.day_listing import WeekListing, judge, read_week, render_pages
from utils.holidays import observances

HERE = Path(__file__).parent


def render(pid: str) -> list[str]:
    return render_pages((HERE / "cache" / f"{pid}.pdf").read_bytes())


async def collect(todo, truth, out: Path, args) -> None:
    client = AsyncOpenAI(timeout=900, max_retries=4)
    sem = asyncio.Semaphore(args.concurrency)
    start = date.fromisoformat(truth["week"])
    loop = asyncio.get_running_loop()
    with ProcessPoolExecutor(5) as pool:
        async def one(pid):
            async with sem:
                t = time.time()
                try:
                    pages = await loop.run_in_executor(pool, render, pid)
                    got, use = await read_week(
                        client, args.model, truth["parishes"][pid]["name"], start,
                        pages, args.tier)
                except Exception as e:
                    print("FAILED", pid, type(e).__name__, str(e)[:200], flush=True)
                    return
                (out / f"{pid}.json").write_text(json.dumps(dict(
                    listing=got.model_dump(), tokens=[use.prompt_tokens, use.completion_tokens],
                    seconds=round(time.time() - t)), indent=1, ensure_ascii=False))
        await asyncio.gather(*(one(p) for p in todo))


def other_days(truth, out: Path) -> None:
    """Every "off" on the week's ordinary days, for checking by hand."""
    start = date.fromisoformat(truth["week"])
    odd = {date.fromisoformat(truth["target"]), start + timedelta(5)}
    n = Counter()
    for pid, p in truth["parishes"].items():
        f = out / f"{pid}.json"
        if not f.exists() or p["group"] == "old_edition":
            continue
        listing = WeekListing(**json.loads(f.read_text())["listing"])
        for k in (0, 1, 2, 3, 6):
            d = start + timedelta(k)
            for v in judge(listing, p["usual"], d, odd):
                n[v.state] += 1
                if v.state == "off":
                    print("  ", f"{d:%a}", pid, v.time, v.why, sep=" | ")
    print(n)


def score(truth, out: Path) -> None:
    target = date.fromisoformat(truth["target"])
    start = date.fromisoformat(truth["week"])
    odd = set(observances(2026)) | set(observances(2027))
    odd = {d for d in odd if start <= d <= start + timedelta(6)}
    table, wrong, tok = Counter(), [], [0, 0]
    for pid, p in truth["parishes"].items():
        f = out / f"{pid}.json"
        if not f.exists():
            table[(p["group"], "-", "NOT RUN")] += 1
            continue
        raw = json.loads(f.read_text())
        tok = [a + b for a, b in zip(tok, raw["tokens"])]
        for v in judge(WeekListing(**raw["listing"]), p["usual"], target, odd):
            want = p["truth"][str(v.time)]
            table[(p["group"], want, v.state)] += 1
            if v.state != want:
                wrong.append((p["group"], pid, p["name"][:28], v.time, f"want {want} got {v.state}", v.why))
    print("(group, truth, verdict): Masses")
    for k, n in sorted(table.items(), key=str):
        print("  ", k, n)
    for w in sorted(wrong, key=str):
        print("  ", *w, sep=" | ")
    print("tokens in/out", tok, "| days ignored for completeness:", sorted(map(str, odd)))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--other-days", action="store_true")
    ap.add_argument("--model", default="gpt-5.2")
    ap.add_argument("--tier", default="flex")
    ap.add_argument("--concurrency", type=int, default=16)
    args = ap.parse_args()
    load_dotenv()
    truth = json.loads((HERE / "truth.json").read_text())
    out = HERE / "results" / args.label
    out.mkdir(parents=True, exist_ok=True)
    if args.other_days:
        other_days(truth, out)
        raise SystemExit
    if not args.score:
        todo = [p for p in (args.only or truth["parishes"]) if not (out / f"{p}.json").exists()]
        asyncio.run(collect(todo, truth, out, args))
    score(truth, out)
