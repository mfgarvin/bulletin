"""Parish bulletin processor - async CLI entrypoint."""

import argparse
import asyncio
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from typing import cast

from openai import AsyncOpenAI

from database import NotionClient
from definitions import SINGLE_SITE_PARISHES, SITE_EXCLUSIONS, SITE_MAPPINGS
from extractor import BulletinExtractor, ExtractionMethod
from schemas import AdorationSchedule, BulletinExtraction, ParishRecord, SiteInfo
from sources import get_source_for_publisher
from utils import adoration_capture
from utils.log_context import set_parish_context
from utils.sanitize import sanitize_extraction
from utils.promote_monthly_masses import promote_monthly_masses
from utils.verify_times import verify_times_against_source
from utils.bulletin_week import (
    covered_week,
    implausible_dated_masses,
    staleness_warning,
)
from utils.holidays import displaced_weekdays, obligations_in
from utils.content_fingerprint import compare as compare_content
from utils.cancellations import mark_cancelled_slots
from utils import holiday_check
from utils.verify_changes import verify_schedule_changes

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def match_sites_to_parishes(
    sites: list[SiteInfo],
    parishes: list[ParishRecord],
    bulletin_group_id: str,
) -> list[tuple[SiteInfo, ParishRecord | None]]:
    """Match extracted sites to parish records using explicit mappings.

    Uses SITE_MAPPINGS from definitions.py to match site names to parish IDs.
    Returns list of (site, matched_parish) tuples. matched_parish is None if no match.
    """
    mappings = SITE_MAPPINGS.get(bulletin_group_id, {})
    parish_by_id = {p.parish_id: p for p in parishes}

    results: list[tuple[SiteInfo, ParishRecord | None]] = []
    for site in sites:
        site_lower = site.site_name.lower()
        matched: ParishRecord | None = None
        for pattern, parish_id in mappings.items():
            if pattern in site_lower:
                matched = parish_by_id.get(parish_id)
                break
        results.append((site, matched))
    return results


def filter_and_merge_matching_sites(sites: list[SiteInfo], parish_name: str) -> SiteInfo:
    """Filter to sites matching the parish name, then merge them.

    Used when a parish is in SINGLE_SITE_PARISHES to:
    1. Filter out unrelated parishes from a shared bulletin
    2. Merge multiple locations of the same parish (e.g., Church + Chapel)

    Example: For "St. Mary Parish", keeps "St. Mary - Church" and "St. Mary - Chapel"
    but discards "St. Joseph Mission", then merges the St. Mary sites into one.
    """
    if not sites:
        return SiteInfo(site_name=parish_name)

    if len(sites) == 1:
        return sites[0]

    stop_words = {
        "st", "saint", "our", "lady", "of", "the", "parish",
        "church", "catholic", "roman", "mission", "chapel", "oh",
    }

    words = re.findall(r"[a-zA-Z]+", parish_name.lower())
    distinctive = [w for w in words if w not in stop_words and len(w) > 2]
    parish_words = list(dict.fromkeys(distinctive))

    # Score each site by how many distinctive words match
    scored_sites = []
    for site in sites:
        site_name_lower = site.site_name.lower()
        score = sum(1 for word in parish_words if word in site_name_lower)
        scored_sites.append((score, site))

    # Find the best score and keep all sites with that score
    best_score = max(score for score, _ in scored_sites)
    matching_sites = [site for score, site in scored_sites if score == best_score]

    # If only one match, return it directly
    if len(matching_sites) == 1:
        return matching_sites[0]

    return merge_sites(matching_sites, parish_name)


def merge_sites(sites: list[SiteInfo], site_name: str) -> SiteInfo:
    """Merge multiple sites into one, combining all schedules.

    Address info is taken from the first site.
    """
    base = sites[0]
    all_masses = []
    all_confessions = []
    all_adoration_times = []
    is_perpetual = False

    for site in sites:
        all_masses.extend(site.mass_times)
        all_confessions.extend(site.confession_times)
        all_adoration_times.extend(site.adoration.times)
        if site.adoration.is_perpetual:
            is_perpetual = True

    return SiteInfo(
        site_name=site_name,
        address=base.address,
        city=base.city,
        state=base.state,
        zipcode=base.zipcode,
        mass_times=all_masses,
        confession_times=all_confessions,
        adoration=AdorationSchedule(times=all_adoration_times, is_perpetual=is_perpetual),
    )


def _apply_site_exclusions(
    extraction: BulletinExtraction, parish_id: str
) -> str | None:
    """Drop sites — and inline Masses — that belong to a different parish's row.

    Runs before any collapse, so an excluded site can never be merged in.
    Ignored if it would drop every site — an empty schedule saved over a good
    one is worse than the bleed it was meant to prevent.

    The model does not always split the other parish out as a site: about half
    the time it copies the Mass inline instead, with the other parish's name in
    the note — the Cathedral's masthead literally prints "Saturday: 6:00 pm
    (Sunday Vigil at Immaculate Conception)", so from the page's point of view
    that Mass IS the Cathedral's. The product decision (IC's row owns it) is
    ours, so after the site pass, a *recurring* Mass on a kept site whose note
    matches a rule's `note_match` is dropped too. Notes get their own pattern
    and guard rather than reusing the site-name ones: notes rarely spell the
    full site name ("Sunday Vigil at Immaculate Conception", no "Oratory of
    the"), and they mention the parish's own chapel incidentally, which would
    trip a site-name `unless` term. Dated Masses are never touched — a Holy
    Day note naming the excluded parish's *feast* is this parish's own Mass.
    """
    rules = SITE_EXCLUSIONS.get(parish_id)
    if not rules or not extraction.sites:
        return None

    def _matches(text: str, match_key: str, unless_key: str) -> bool:
        for rule in rules:
            pattern = rule.get(match_key)
            if not pattern or pattern not in text:
                continue
            if any(term in text for term in rule.get(unless_key, ())):
                continue  # a guard term means this is our own, not theirs
            return True
        return False

    def excluded(name: str) -> bool:
        return _matches(name, "match", "unless")

    def note_excluded(note: str) -> bool:
        return _matches(note, "note_match", "note_unless")

    def label_excluded(label: str) -> bool:
        """Same patterns, tested against the transcribed `site_label`.

        The note rule was always the weaker half, and 2026-09-12 measured how
        weak: it dropped four of Our Lady of Victory's Masses off St. Matthew's
        row on the scheduled run, and a re-extraction of the same bulletin the
        same afternoon emitted them with no note at all, so the rule saw
        nothing and the bleed came straight back. A note is prose the model
        composes; `site_label` is a tag it copies, and copying is the one thing
        prompt v3's rule 1 already governs.

        The rule's own note patterns are reused rather than given a separate
        pair. A label is strictly more specific than a note - it is the tag and
        nothing else - so a pattern written to be safe against surrounding
        prose is safe here too, and `note_unless` only ever makes it more
        conservative.
        """
        return _matches(label, "note_match", "note_unless")

    kept, dropped = [], []
    for site in extraction.sites:
        if excluded((site.site_name or "").lower()):
            dropped.append(site.site_name)
        else:
            kept.append(site)

    if not kept:
        return (
            f"Site exclusion for '{parish_id}' matched every site {dropped} - "
            f"ignored rather than saving an empty schedule"
        )
    extraction.sites = kept

    dropped_masses = []
    for site in extraction.sites:
        drops = [
            m for m in site.mass_times
            if m.mass_date is None
            and (
                note_excluded((m.notes or "").lower())
                or label_excluded((m.site_label or "").lower())
            )
        ]
        if not drops or len(drops) == len(site.mass_times):
            # A full match is not bleed - isolated bleed is one or two entries -
            # and blanking a whole schedule over a note pattern is worse.
            continue
        dropped_masses += [
            f"{m.day.value} {m.time:04d} '{m.site_label or m.notes}'" for m in drops
        ]
        site.mass_times = [m for m in site.mass_times if m not in drops]

    notes = []
    if dropped:
        notes.append(
            f"Excluded {len(dropped)} site(s) {dropped} - another parish's row owns them"
        )
    if dropped_masses:
        notes.append(
            f"Excluded {len(dropped_masses)} Mass(es) noted at an excluded site: "
            + "; ".join(dropped_masses)
        )
    return "; ".join(notes) if notes else None


def collapse_sites(
    extraction: BulletinExtraction,
    parish_id: str,
    parish_name: str,
    group_size: int,
) -> str | None:
    """Collapse an extraction to a single site when there is one destination row.

    Mutates ``extraction.sites`` in place. Returns a log line describing the
    collapse, or None if nothing was collapsed.

    Sites listed in SITE_EXCLUSIONS are dropped first, so a site owned by
    another parish's row is never merged in by either branch below.

    Two cases land here:
     - parish is in SINGLE_SITE_PARISHES: a shared bulletin lists other
       parishes too, so filter to the sites belonging to this one.
     - the bulletin group has exactly one parish: every extracted site
       belongs to it, so merge them all. The LLM routinely splits a
       bulletin into a main campus plus a chapel or summer-pavilion
       "site"; without this they fall into the multi-site matcher,
       find no SITE_MAPPINGS entry, match nothing, and the parish
       silently saves an empty schedule.
    """
    notes: list[str] = []

    excluded = _apply_site_exclusions(extraction, parish_id)
    if excluded:
        notes.append(excluded)

    if len(extraction.sites) > 1 and (
        parish_id in SINGLE_SITE_PARISHES or group_size == 1
    ):
        site_names = [s.site_name for s in extraction.sites]
        if parish_id in SINGLE_SITE_PARISHES:
            merged = filter_and_merge_matching_sites(extraction.sites, parish_name)
        else:
            merged = merge_sites(extraction.sites, parish_name)
        extraction.sites = [merged]
        notes.append(
            f"Collapsed {len(site_names)} sites {site_names} → '{merged.site_name}'"
        )

    return "; ".join(notes) if notes else None


def _pair_sites(
    extraction: BulletinExtraction,
    parish: ParishRecord,
    group_parishes: list[ParishRecord],
) -> dict[str, SiteInfo]:
    """parish_id -> the (possibly merged) site the save step would give it.

    Mirrors the pairing logic of step 4 in `process_parish` without mutating
    the extraction, so change verification can compare exactly what would be
    written — for both the first extraction and the reproducibility re-run.
    Read-only: drift from the save path only mis-scopes a warning, never data.
    """
    if len(extraction.sites) == 1 and len(group_parishes) == 1:
        return {parish.parish_id: extraction.sites[0]}

    by_parish: dict[str, list[SiteInfo]] = {}
    names: dict[str, str] = {}
    for site, matched in match_sites_to_parishes(
        extraction.sites, group_parishes, parish.bulletin_group_id
    ):
        if matched:
            by_parish.setdefault(matched.parish_id, []).append(site)
            names[matched.parish_id] = matched.name

    return {
        pid: sites[0] if len(sites) == 1 else merge_sites(sites, names[pid])
        for pid, sites in by_parish.items()
    }


@dataclass
class ProcessResult:
    """Result of processing a parish."""
    parish_id: str
    parish_name: str
    success: bool
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    # Weekdays frozen because the covered week held a holiday. Deliberately not
    # a warning - a displaced weekday disagreeing with the standing schedule is
    # what a holiday week looks like - but the run should still say how much it
    # declined, in one line rather than one per parish.
    held: dict[str, str] = field(default_factory=dict)
    # How many schedule fields were actually spliced. `held` only says the week
    # contained a holiday; on most rows nothing differed on that weekday and
    # nothing was frozen, so the two counts must not be conflated.
    held_applied: int = 0


async def process_parish(
    parish: ParishRecord,
    extractor: BulletinExtractor,
    db: NotionClient,
    dry_run: bool = False,
) -> ProcessResult:
    """Process a single parish bulletin. Returns ProcessResult with details.

    For multi-site parishes (bulletin_group_id set), this will:
    1. Download the bulletin once from the primary parish
    2. Extract all sites from the bulletin
    3. Match and save each site to its corresponding parish record
    """
    parish_id = parish.parish_id
    parish_name = parish.name
    publisher = parish.publisher

    # Set context for logging across all async calls
    set_parish_context(parish_id, parish_name)
    log_entries: list[str] = []
    warnings: list[str] = []
    listing_task: asyncio.Task | None = None

    def log(msg: str):
        logger.info(f"[{parish_id}] {parish_name} - {msg}")
        log_entries.append(msg)

    def warn(msg: str):
        logger.warning(f"[{parish_id}] {parish_name} - {msg}")
        log_entries.append(f"WARNING: {msg}")
        warnings.append(msg)

    try:
        # Skip secondary sites - they'll be processed when primary is processed
        if parish.is_secondary_site:
            log(f"Skipping secondary site (primary: {parish.bulletin_group_id})")
            return ProcessResult(parish_id, parish_name, success=True)

        # Skip unsupported publishers
        if not publisher or publisher == "Other":
            return ProcessResult(parish_id, parish_name, success=False, error=f"Unsupported publisher: {publisher!r}")

        # Get all parishes in this bulletin group (for multi-site matching)
        group_parishes: list[ParishRecord] = []
        if parish.bulletin_group_id:
            group_parishes = await db.get_bulletin_group(parish.bulletin_group_id)
            if len(group_parishes) > 1:
                log(f"Multi-site bulletin group: {len(group_parishes)} parishes")
        if not group_parishes:
            group_parishes = [parish]

        # 1. Download bulletin
        source = get_source_for_publisher(publisher)
        log(f"Downloading from {source.name}...")

        # Rate limit delay if needed
        if source.rate_limit_delay > 0:
            log(f"Waiting {source.rate_limit_delay}s (rate limit)...")
            await asyncio.sleep(source.rate_limit_delay)

        result = await source.download(parish_id, bulletin_url=parish.bulletin_url)
        if not result.success:
            return ProcessResult(parish_id, parish_name, success=False, error=f"Download failed: {result.error}")

        dated = (
            f", dated {result.bulletin_date.isoformat()}"
            if result.bulletin_date
            else ", undated URL"
        )
        log(
            f"Downloaded bulletin ({len(result.pdf_bytes)} bytes, "
            f"type={result.content_type}{dated})"
        )

        # A successful download has never meant a *current* bulletin - see
        # CLAUDE.md's Bulletin Freshness section, where all four instances were
        # found by accident rather than by the pipeline. This is the first
        # automatic check. Silent for sources whose URL carries no date.
        stale = staleness_warning(result.bulletin_date, parish_id)
        if stale:
            warn(stale)

        # Which weekdays this bulletin's week cannot be trusted on. On a
        # holiday week the day-by-day listing has no ordinary Mass on the
        # displaced weekday, so the extraction retracts or replaces a standing
        # Mass that is gone for one week; the save step keeps the stored
        # entries for that weekday and takes everything else, dated Masses
        # included. See utils/holidays.py.
        (week_start, week_end), exact = covered_week(result.bulletin_date)
        held_weekdays = displaced_weekdays(week_start, week_end)
        if held_weekdays:
            named = ", ".join(f"{d} ({o})" for d, o in sorted(held_weekdays.items()))
            log(
                f"Covered week {week_start}..{week_end}"
                f"{'' if exact else ' (assumed - undated source)'} contains "
                f"{named}; recurring changes on those weekdays are held"
            )

            # Report-only: what does the bulletin print for those days? Read
            # alongside the extraction, judged once the schedule is known.
            if result.content_type == "pdf" and extractor.method == "direct_pdf":
                listing_task = asyncio.create_task(holiday_check.read_all(
                    extractor.client, extractor.model,
                    {p.parish_id: p.name for p in group_parishes},
                    week_start, result.pdf_bytes,
                ))
            else:
                log(holiday_check.TAG + json.dumps({
                    "id": parish_id, "name": parish_name,
                    "week": week_start.isoformat(), "error": "no PDF bulletin",
                }))

        # A parish website has no edition and no date, so `bulletin_date` is
        # None for these rows and always will be. Fingerprinting the extracted
        # text answers what the date was standing in for - whether the page
        # changed since last week - and, when it has not, says how long it has
        # said the same thing. See utils/content_fingerprint.
        content_fingerprint: str | None = None
        if publisher == "Webpage" and result.pdf_bytes:
            content_fingerprint, note, collapsed = compare_content(
                await db.get_content_fingerprint(parish_id), result.pdf_bytes
            )
            log(note)
            if collapsed:
                warn(collapsed)

        # 2. Extract (single LLM call)
        log("Extracting information...")
        extraction: BulletinExtraction = await extractor.extract(
            result.pdf_bytes, content_type=result.content_type
        )

        # Collapse to a single site when there is only one destination row.
        collapsed = collapse_sites(
            extraction, parish_id, parish_name, len(group_parishes)
        )
        if collapsed:
            log(collapsed)

        # A monthly Mass the prompt routed into `events` is invisible - nothing
        # exports that field to the app. Move it into the schedule, where
        # `weeks_of_month` can carry the rule. Runs BEFORE the sanitizer so a
        # promoted Mass is validated and deduped on the same path as anything
        # the extractor produced.
        for msg in promote_monthly_masses(extraction, parish_id):
            log(msg)

        # Clean up known LLM failure modes before anything is logged or saved
        report = sanitize_extraction(extraction, parish_id)
        for msg in report.repairs:
            log(f"Sanitized: {msg}")
        for msg in report.flags:
            warn(msg)

        # A dated Mass far from its own bulletin is a year typo, and unlike
        # every other dated-Mass error it does not expire within the week - it
        # publishes until its date passes. Dropped rather than flagged.
        for mass, reason in implausible_dated_masses(
            extraction.sites, result.bulletin_date
        ):
            for site in extraction.sites:
                for entries in (site.mass_times, site.confession_times):
                    if mass in entries:
                        entries.remove(mass)
            warn(reason)

        # The inverse of every other check here: a Holy Day of obligation in
        # the covered week with no dated Mass extracted for it. Absence is the
        # expensive error on a holiday - someone opening the app on Christmas
        # morning and seeing the ordinary weekday schedule - and nothing else
        # in this pipeline looks for something that should be there and isn't.
        # Fires at most five weeks a year (Jan 1, Aug 15, Nov 1, Dec 8, Dec 25),
        # and abrogated obligations are already excluded.
        extracted_dates = {
            m.mass_date for site in extraction.sites for m in site.mass_times
            if m.mass_date is not None
        }
        for when, feast in sorted(obligations_in(week_start, week_end).items()):
            if when in extracted_dates:
                continue
            warn(
                f"{feast} falls on {when.isoformat()} ({when.strftime('%A')}), "
                f"inside this bulletin's week, but no Mass was extracted for "
                f"that date. A Holy Day of obligation the parish is certainly "
                f"celebrating - check the bulletin prints the times, and that "
                f"they were not folded into the recurring schedule."
            )

        # Flag recurring Mass times the bulletin's own text never prints
        # (fabrication check). Uses the downloaded bytes, not what the LLM
        # saw - compression rasterizes the text layer away.
        for msg in verify_times_against_source(
            extraction, result.pdf_bytes, result.content_type
        ):
            warn(msg)

        # Diff against the stored schedule and verify any change: one
        # re-extraction to separate real changes from noise, then the
        # bulletin's own text to see which side is printed. Flag-only.
        pairings = _pair_sites(extraction, parish, group_parishes)
        stored_schedules = {}
        for pid in pairings:
            stored_row = await db.get_stored_schedules(pid)
            if stored_row is not None:
                stored_schedules[pid] = stored_row

        async def _reextract():
            second = await extractor.extract(
                result.pdf_bytes, content_type=result.content_type
            )
            collapse_sites(second, parish_id, parish_name, len(group_parishes))
            sanitize_extraction(second, parish_id)
            return _pair_sites(second, parish, group_parishes)

        # A slot the bulletin prints beside "NO MASS" is suspended for this
        # week, not gone from the standing schedule. Restoring it as
        # `cancelled` has to happen BEFORE the diff, or every restoration would
        # also warn as a change - and it is not one, it is the absence of one.
        for msg in mark_cancelled_slots(
            pairings, stored_schedules, result.pdf_bytes, result.content_type,
            week=(week_start, week_end),
        ):
            log(msg)

        if listing_task is not None:
            for pid, listing in (await listing_task).items():
                stored_masses = (stored_schedules.get(pid) or (None,))[0]
                if not stored_masses:
                    continue
                try:
                    for line in holiday_check.records(
                        pid,
                        next(p.name for p in group_parishes if p.parish_id == pid),
                        listing, stored_masses,
                        [m.model_dump(mode="json") for m in pairings[pid].mass_times],
                        week_start, week_end,
                    ):
                        log(line)
                except Exception as e:
                    log(f"Holiday check failed for {pid}: {e}")

        for msg in await verify_schedule_changes(
            pairings, stored_schedules, _reextract,
            result.pdf_bytes, result.content_type,
            held_weekdays=held_weekdays,
            covered=(week_start, week_end),
        ):
            warn(msg)

        # Log extraction summary
        total_masses = sum(len(s.mass_times) for s in extraction.sites)
        total_confessions = sum(len(s.confession_times) for s in extraction.sites)
        log(
            f"Found: {len(extraction.sites)} sites, {total_masses} masses, "
            f"{total_confessions} confessions, {len(extraction.events)} events"
        )

        for site in extraction.sites:
            has_adoration = site.adoration.is_perpetual or len(site.adoration.times) > 0
            log(
                f"  Site '{site.site_name}': {len(site.mass_times)} masses, "
                f"{len(site.confession_times)} confessions"
                + (" (perpetual adoration)" if site.adoration.is_perpetual else "")
                + (f" ({len(site.adoration.times)} adoration times)" if site.adoration.times else "")
            )

        if extraction.extraction_notes:
            log(f"Notes: {extraction.extraction_notes}")

        # 3. Validate
        if len(extraction.sites) == 0 or all(len(s.mass_times) == 0 for s in extraction.sites):
            warn("No mass times found - may indicate extraction issue")

        # 4. Match sites to parishes and save
        if not dry_run:
            if len(extraction.sites) == 1 and len(group_parishes) == 1:
                # Simple case: one site, one parish
                # TEMPORARY: keep the adoration Notion won't be given
                adoration_capture.record(
                    parish_id, parish_name, extraction.sites[0], result.url
                )
                for retraction in await db.save_extraction(
                    parish_id=parish_id,
                    extraction=extraction,
                    bulletin_url=result.url,
                    log=log_entries,
                    site_index=0,
                    content_fingerprint=content_fingerprint,
                    held_weekdays=held_weekdays,
                    covered=(week_start, week_end),
                ):
                    warn(retraction)
                log("Saved to database")
            else:
                # Multi-site: match sites to parishes
                matches = match_sites_to_parishes(
                    extraction.sites, group_parishes, parish.bulletin_group_id
                )

                # Group sites by matched parish, so multiple sites mapping to
                # the same parish (e.g., Church + temporary chapel) are merged
                # instead of overwriting each other.
                sites_by_parish: dict[str, list[tuple[int, SiteInfo]]] = {}
                parish_by_id = {}
                for site_idx, (site, matched_parish) in enumerate(matches):
                    if matched_parish:
                        sites_by_parish.setdefault(matched_parish.parish_id, []).append(
                            (site_idx, site)
                        )
                        parish_by_id[matched_parish.parish_id] = matched_parish
                    else:
                        warn(f"No match for site '{site.site_name}'")

                for pid, indexed_sites in sites_by_parish.items():
                    matched_parish = parish_by_id[pid]
                    if len(indexed_sites) > 1:
                        site_names = [s.site_name for _, s in indexed_sites]
                        merged = merge_sites([s for _, s in indexed_sites], matched_parish.name)
                        extraction.sites.append(merged)
                        site_idx = len(extraction.sites) - 1
                        log(f"Merged sites {site_names} → {matched_parish.name}")
                    else:
                        site_idx = indexed_sites[0][0]
                    # TEMPORARY: keep the adoration Notion won't be given
                    adoration_capture.record(
                        matched_parish.parish_id,
                        matched_parish.name,
                        extraction.sites[site_idx],
                        result.url,
                    )
                    for retraction in await db.save_extraction(
                        parish_id=matched_parish.parish_id,
                        extraction=extraction,
                        bulletin_url=result.url,
                        log=log_entries,
                        site_index=site_idx,
                        skip_name_update=True,
                        # The fingerprint describes the one page we fetched, so
                        # it belongs on the row that page was fetched for.
                        content_fingerprint=(
                            content_fingerprint
                            if matched_parish.parish_id == parish_id
                            else None
                        ),
                        held_weekdays=held_weekdays,
                        covered=(week_start, week_end),
                    ):
                        warn(retraction)
                    log(f"Saved site '{extraction.sites[site_idx].site_name}' → {matched_parish.name}")

                # Check for unmatched parishes
                matched_ids = set(sites_by_parish)
                for p in group_parishes:
                    if p.parish_id not in matched_ids:
                        warn(f"No site matched parish '{p.name}'")
        else:
            # TEMPORARY: capture in dry run too, keyed by the primary parish, so
            # the capture can be exercised without touching Notion.
            for i, site in enumerate(extraction.sites):
                adoration_capture.record(
                    parish_id, parish_name, site, result.url,
                    key=parish_id if len(extraction.sites) == 1 else f"{parish_id}#{i}",
                )
            log("Dry run - skipping database save")

        return ProcessResult(
            parish_id, parish_name, success=True, warnings=warnings,
            held=held_weekdays,
            # save_extraction appends its hold notes to this same list.
            held_applied=sum(
                1 for e in log_entries if e.startswith("Holiday week")
            ),
        )

    except Exception as e:
        logger.exception(f"Failed to process {parish_id}")
        return ProcessResult(parish_id, parish_name, success=False, error=str(e), warnings=warnings)
    finally:
        if listing_task is not None and not listing_task.done():
            listing_task.cancel()


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Parish bulletin processor")

    parser.add_argument(
        "parish_ids",
        nargs="*",
        help="Specific parish IDs to process",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Process all enabled parishes with stale data",
    )
    parser.add_argument(
        "-d",
        "--dry-run",
        action="store_true",
        help="Download and extract but do not save to database",
    )
    parser.add_argument(
        "--method",
        choices=["direct_pdf", "marker_ocr"],
        default="direct_pdf",
        help="Extraction method (default: direct_pdf)",
    )
    parser.add_argument(
        "--stale-days",
        type=int,
        default=6,
        # 6, not 7: the weekly job would otherwise land exactly on its own
        # cutoff (last_run == today - 7) and skip everything it ran last week.
        help="Days before data is considered stale (default: 6)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )

    return parser.parse_args()


async def main():
    args = parse_arguments()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    # Initialize components
    try:
        openai_client = AsyncOpenAI()
        extractor = BulletinExtractor(
            openai_client, method=cast(ExtractionMethod, args.method)
        )
        db = NotionClient.from_environment()
    except Exception as e:
        logger.error(f"Failed to initialize: {e}")
        sys.exit(1)

    # Get parishes to process
    if args.all:
        parishes = await db.get_parishes_to_process(stale_days=args.stale_days)
        logger.info(f"Found {len(parishes)} parishes to process")
    elif args.parish_ids:
        parishes = []
        for pid in args.parish_ids:
            parish = await db.get_parish(pid)
            if parish:
                parishes.append(parish)
            else:
                logger.warning(f"Parish not found: {pid}")
    else:
        logger.error("Specify parish IDs or use --all")
        sys.exit(1)

    if not parishes:
        logger.error("No parishes to process")
        sys.exit(1)

    # Filter out secondary sites (they're processed with their primary)
    primary_parishes = [p for p in parishes if p.is_primary_site]
    secondary_count = len(parishes) - len(primary_parishes)
    if secondary_count > 0:
        logger.info(f"Skipping {secondary_count} secondary sites (processed with primary)")

    # Process parishes concurrently (max 5 at a time to avoid Notion rate limits)
    semaphore = asyncio.Semaphore(5)

    async def process_with_limit(parish: ParishRecord):
        async with semaphore:
            return await process_parish(
                parish=parish,
                extractor=extractor,
                db=db,
                dry_run=args.dry_run,
            )

    results: list[ProcessResult] = await asyncio.gather(
        *[process_with_limit(p) for p in primary_parishes]
    )

    # Summarize results
    succeeded = [r for r in results if r.success]
    failed = [r for r in results if not r.success]
    with_warnings = [r for r in succeeded if r.warnings]

    logger.info(f"Complete: {len(succeeded)} succeeded, {len(failed)} failed")

    # TEMPORARY: dump the adoration this run extracted but did not save.
    try:
        adoration_capture.write()
    except OSError as e:
        logger.error(f"Failed to write adoration capture: {e}")

    # Report failures and save issues to Notion
    if failed:
        logger.error("=" * 60)
        logger.error("FAILED PARISHES:")
        for r in failed:
            logger.error(f"  [{r.parish_id}] {r.parish_name}: {r.error}")
            if not args.dry_run:
                try:
                    await db.save_issue(r.parish_id, error=r.error, warnings=r.warnings)
                except Exception as e:
                    logger.error(f"  [{r.parish_id}] save_issue failed: {e}")

    # One line for the whole run, not one per parish: a change on a displaced
    # weekday is expected, is not written, and is already recorded in each
    # row's GPT Logs. The count is what a human needs at triage time.
    held_rows = [r for r in results if r.held]
    if held_rows:
        observances = sorted({
            f"{day} ({name})"
            for r in held_rows for day, name in r.held.items()
        })
        logger.info("=" * 60)
        applied = [r for r in held_rows if r.held_applied]
        logger.info(
            f"HOLIDAY WEEK: {', '.join(observances)}. "
            f"{len(held_rows)} parish(es) processed a bulletin covering it; "
            f"{len(applied)} had a schedule frozen because the extraction "
            f"disagreed on that weekday. Those changes were NOT written and "
            f"are reconsidered next week - details in each row's GPT Logs."
        )
        for r in applied:
            logger.info(f"    held: [{r.parish_id}] {r.parish_name}")

    # Report warnings and save to Notion
    if with_warnings:
        logger.warning("=" * 60)
        logger.warning("PARISHES WITH WARNINGS:")
        for r in with_warnings:
            logger.warning(f"  [{r.parish_id}] {r.parish_name}:")
            for w in r.warnings:
                logger.warning(f"    - {w}")
            if not args.dry_run:
                try:
                    await db.save_issue(r.parish_id, warnings=r.warnings)
                except Exception as e:
                    logger.error(f"  [{r.parish_id}] save_issue failed: {e}")


if __name__ == "__main__":
    asyncio.run(main())
