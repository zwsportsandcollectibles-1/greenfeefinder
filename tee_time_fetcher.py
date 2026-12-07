#!/usr/bin/env python3
"""
Real-Time Tee Time Fetcher for GreenFeeFinder (GreenFeeFinder.com)
--------------------------------------------------------------------
Automatically reads courses from index.html, filters strictly to live
booking-engine URLs (GolfNow, Teesnap, Chronogolf, ForeUP), scrapes live
tee times via Playwright in fast <5-minute rotating batches, and merges
fresh results into tee_times_export.json (auto-loaded on page load).

Setup (run once locally):
    pip install playwright
    playwright install chromium

Usage:
    python3 tee_time_fetcher.py                   # Rotating batch (18 live-engine courses, 5 days)
    python3 tee_time_fetcher.py --hubs wgv,jax    # Refresh specific hub(s)
    python3 tee_time_fetcher.py --all --days 7    # Refresh all live-engine courses
    python3 tee_time_fetcher.py --dry-run         # Parse index.html and print coverage stats
"""

import argparse
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HTML_FILE = Path("index.html")
OUTPUT_FILE = Path("tee_times_export.json")
LIVE_ENGINE_DOMAINS = ("golfnow.com", "teesnap.net", "chronogolf", "chrono.golf", "foreupsoftware.com", "foreup")


def is_live_engine_url(url: str) -> bool:
    u = (url or "").lower()
    return any(k in u for k in LIVE_ENGINE_DOMAINS)


def parse_courses_from_html(html_path: Path) -> tuple[list[dict], int]:
    html = html_path.read_text(encoding="utf-8")
    start = html.find("const COURSES = [")
    end = html.find("];", start)
    if start == -1 or end == -1:
        raise RuntimeError("Could not locate COURSES array in index.html")
    block = html[start:end]

    id_matches = list(re.finditer(r"id:\s*'([^']+)'", block))
    live_courses = []
    for idx, m in enumerate(id_matches):
        cid = m.group(1)
        chunk_end = id_matches[idx + 1].start() if idx + 1 < len(id_matches) else len(block)
        chunk = block[m.start():chunk_end]
        hm = re.search(r"hub:\s*'([^']+)'", chunk)
        nm = re.search(r"""name:\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""", chunk)
        dm = re.search(r"distance:\s*([0-9.]+)", chunk)
        links = re.findall(r"source:\s*'([^']+)'\s*,\s*url:\s*'([^']+)'", chunk)
        if not hm or not links:
            continue

        chosen = None
        for src, url in links:
            if is_live_engine_url(url):
                chosen = (src, url)
                break
        if not chosen:
            continue

        chosen_src, chosen_url = chosen
        live_courses.append({
            "id": cid,
            "hub": hm.group(1),
            "course": nm.group(1)[1:-1].replace("\\'", "'").replace('\\"', '"') if nm else cid,
            "distance": float(dm.group(1)) if dm else 5.0,
            "source": chosen_src,
            "facility_url": chosen_url,
        })
    return live_courses, len(id_matches)


def parse_price(text: str):
    match = re.search(r"\$(\d+(?:\.\d{1,2})?)", text or "")
    return float(match.group(1)) if match else None


def scrape_facility_for_date(page, facility: dict, target_date: date) -> tuple[list[dict], str]:
    date_str = target_date.strftime("%Y-%m-%d")
    base_url = facility["facility_url"]
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}date={date_str}" if ("golfnow" in base_url.lower() or "teesnap" in base_url.lower()) else base_url
    results = []

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(1200)

        title_lower = (page.title() or "").lower()
        body_head = (page.locator("body").inner_text(timeout=3000) or "")[:500].lower()
        if any(sig in title_lower or sig in body_head for sig in (
            "just a moment", "attention required", "access denied", "verify you are human", "cloudflare",
            "your request was blocked"
        )):
            return [], "blocked"

        selectors = (
            "[data-testid='tee-time-card'], .tee-time-card, .tt-row, .teetime-row, "
            "[class*='TeeTime'], .teetime, [data-testid*='teetime'], .time-tile, .booking-slot"
        )
        cards = page.locator(selectors)
        count = min(cards.count(), 25)

        for i in range(count):
            card_text = cards.nth(i).inner_text()
            time_match = re.search(r"\b(\d{1,2}:\d{2}\s*(?:AM|PM))\b", card_text, re.I)
            price = parse_price(card_text)
            if not time_match or price is None:
                continue

            is_walk = "walk" in card_text.lower() or "no cart" in card_text.lower()
            results.append({
                "hub": facility["hub"],
                "course": facility["course"],
                "courseId": facility["id"],
                "date": date_str,
                "time": time_match.group(1).upper(),
                "cartPrice": None if is_walk else price,
                "walkPrice": price if is_walk else None,
                "source": facility["source"],
                "url": url,
                "distance": facility["distance"],
            })
        return results, ("ok" if results else "empty")
    except Exception as exc:
        print(f"Skipping {facility['course']} ({date_str}): {exc}")
        return [], "error"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hubs", default="", help="Comma-separated hub IDs (e.g. wgv,jax,lax)")
    parser.add_argument("--days", type=int, default=5, help="Days ahead to scrape (default: 5)")
    parser.add_argument("--max-courses", type=int, default=18, help="Max courses per run (default: 18)")
    parser.add_argument("--all", action="store_true", help="Scrape all live-engine courses without cap")
    parser.add_argument("--dry-run", action="store_true", help="Parse index.html and exit")
    args = parser.parse_args()

    live_courses, total_courses = parse_courses_from_html(HTML_FILE)
    if args.hubs:
        hub_set = {h.strip() for h in args.hubs.split(",") if h.strip()}
        targets = [c for c in live_courses if c["hub"] in hub_set]
    else:
        targets = live_courses

    if not args.all and len(targets) > args.max_courses:
        now = datetime.now(timezone.utc)
        slot = now.timetuple().tm_yday * 48 + now.hour * 2 + (1 if now.minute >= 30 else 0)
        start_idx = (slot * args.max_courses) % len(targets)
        targets = (targets[start_idx:] + targets[:start_idx])[:args.max_courses]

    gn_count = sum(1 for c in live_courses if "golfnow.com" in c["facility_url"].lower())
    cg_count = sum(1 for c in live_courses if "chronogolf" in c["facility_url"].lower() or "chrono.golf" in c["facility_url"].lower())
    ts_count = sum(1 for c in live_courses if "teesnap.net" in c["facility_url"].lower())
    fu_count = sum(1 for c in live_courses if "foreup" in c["facility_url"].lower())

    print(
        f"Total courses: {total_courses} | Live-engine scrapable: {len(live_courses)} "
        f"(GolfNow: {gn_count}, Chronogolf: {cg_count}, Teesnap: {ts_count}, ForeUP: {fu_count}) | "
        f"Batch: {len(targets)} courses x {args.days} days"
    )
    if args.dry_run:
        return

    new_rows = []
    courses_with_slots = set()
    blocked_courses = set()
    error_courses = set()
    start = date.today()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        for facility in targets:
            facility_blocked = False
            for offset in range(args.days):
                target = start + timedelta(days=offset)
                rows, status = scrape_facility_for_date(page, facility, target)
                if status == "blocked":
                    blocked_courses.add(facility["id"])
                    facility_blocked = True
                    print(f"Blocked on {facility['course']} ({facility['source']}); skipping remaining days")
                    break
                elif status == "error":
                    error_courses.add(facility["id"])
                elif rows:
                    courses_with_slots.add(facility["id"])
                    new_rows.extend(rows)
                    print(f"{target} | {facility['course']}: {len(rows)} slots")
            if facility_blocked:
                continue

        browser.close()

    # Merge with existing tee_times_export.json: keep unexpired rows for non-refreshed OR blocked courses
    existing_rows = []
    if OUTPUT_FILE.exists():
        try:
            prev = json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
            today_str = date.today().isoformat()
            replace_ids = courses_with_slots
            existing_rows = [
                r for r in (prev.get("teeTimes") or [])
                if r.get("date", "") >= today_str and r.get("courseId") not in replace_ids
            ]
        except Exception:
            existing_rows = []

    merged = existing_rows + new_rows
    stats = {
        "totalCoursesInApp": total_courses,
        "scrapableLiveEngineCourses": len(live_courses),
        "batchCourses": len(targets),
        "daysAhead": args.days,
        "coursesWithLiveSlots": len(courses_with_slots),
        "coursesBlocked": len(blocked_courses),
        "coursesErrored": len(error_courses),
        "newSlotsScraped": len(new_rows),
        "totalLiveSlotsStored": len(merged),
    }
    payload = {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "stats": stats,
        "teeTimes": merged,
    }
    OUTPUT_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Summary: {json.dumps(stats)}")


if __name__ == "__main__":
    main()
