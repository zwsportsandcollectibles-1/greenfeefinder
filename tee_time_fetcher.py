#!/usr/bin/env python3
"""
Real-Time Tee Time Fetcher for GreenFeeFinder (GreenFeeFinder.com)
--------------------------------------------------------------------
Automatically reads all 1,207+ courses from index.html, scrapes live tee times
across GolfNow, Teesnap, Chronogolf, and Course Direct pages via Playwright,
and merges fresh results into tee_times_export.json (auto-loaded on page load).

Setup (run once locally):
    pip install playwright
    playwright install chromium

Usage:
    python3 tee_time_fetcher.py                   # Refresh rotating batch (up to 45 courses, 7 days)
    python3 tee_time_fetcher.py --hubs wgv,jax    # Refresh specific hub(s)
    python3 tee_time_fetcher.py --all --days 14   # Full 14-day refresh across all scrapable courses
    python3 tee_time_fetcher.py --dry-run         # Parse index.html and print coverage stats
"""

import argparse
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HTML_FILE = Path("index.html")
OUTPUT_FILE = Path("tee_times_export.json")


def parse_courses_from_html(html_path: Path) -> list[dict]:
    html = html_path.read_text(encoding="utf-8")
    start = html.find("const COURSES = [")
    end = html.find("];", start)
    if start == -1 or end == -1:
        raise RuntimeError("Could not locate COURSES array in index.html")
    block = html[start:end]

    id_matches = list(re.finditer(r"id:\s*'([^']+)'", block))
    courses = []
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
        # Prefer GolfNow / Teesnap / Chronogolf URLs for structured scraping, else first direct URL
        chosen_src, chosen_url = links[0]
        for src, url in links:
            if any(k in url.lower() for k in ("golfnow.com", "teesnap.net", "chronogolf", "chrono.golf")):
                chosen_src, chosen_url = src, url
                break
        courses.append({
            "id": cid,
            "hub": hm.group(1),
            "course": nm.group(1)[1:-1].replace("\\'", "'").replace('\\"', '"') if nm else cid,
            "distance": float(dm.group(1)) if dm else 5.0,
            "source": chosen_src,
            "facility_url": chosen_url,
        })
    return courses


def parse_price(text: str):
    match = re.search(r"\$(\d+(?:\.\d{1,2})?)", text or "")
    return float(match.group(1)) if match else None


def scrape_facility_for_date(page, facility: dict, target_date: date) -> list[dict]:
    date_str = target_date.strftime("%Y-%m-%d")
    base_url = facility["facility_url"]
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}date={date_str}" if ("golfnow" in base_url or "teesnap" in base_url) else base_url
    results = []

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=22000)
        page.wait_for_timeout(2000)

        selectors = "[data-testid='tee-time-card'], .tee-time-card, .tt-row, .teetime-row, [class*='TeeTime']"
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
    except Exception as exc:
        print(f"Skipping {facility['course']} ({date_str}): {exc}")

    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hubs", default="", help="Comma-separated hub IDs (e.g. wgv,jax,lax)")
    parser.add_argument("--days", type=int, default=7, help="Days ahead to scrape (default: 7)")
    parser.add_argument("--max-courses", type=int, default=45, help="Max courses per run (default: 45)")
    parser.add_argument("--all", action="store_true", help="Scrape all courses without cap")
    parser.add_argument("--dry-run", action="store_true", help="Parse index.html and exit")
    args = parser.parse_args()

    all_courses = parse_courses_from_html(HTML_FILE)
    if args.hubs:
        hub_set = {h.strip() for h in args.hubs.split(",") if h.strip()}
        targets = [c for c in all_courses if c["hub"] in hub_set]
    else:
        targets = all_courses

    if not args.all and len(targets) > args.max_courses:
        # Rotate slice based on current hour so 30-min cron cycles through all hubs
        slot = (datetime.now(timezone.utc).timetuple().tm_yday * 48 + datetime.now(timezone.utc).hour * 2)
        start_idx = (slot * args.max_courses) % len(targets)
        targets = (targets[start_idx:] + targets[:start_idx])[:args.max_courses]

    gn_count = sum(1 for c in all_courses if "golfnow.com" in c["facility_url"].lower())
    ts_count = sum(1 for c in all_courses if "teesnap.net" in c["facility_url"].lower())
    print(f"Loaded {len(all_courses)} courses from {HTML_FILE} (GolfNow: {gn_count}, Teesnap: {ts_count}) | Batch: {len(targets)} courses x {args.days} days")
    if args.dry_run:
        return

    # Load existing tee_times_export.json to merge & retain fresh rows from other hubs
    existing_rows = []
    if OUTPUT_FILE.exists():
        try:
            prev = json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
            today_str = date.today().isoformat()
            refreshed_ids = {c["id"] for c in targets}
            existing_rows = [
                r for r in (prev.get("teeTimes") or [])
                if r.get("date", "") >= today_str and r.get("courseId") not in refreshed_ids
            ]
        except Exception:
            existing_rows = []

    new_rows = []
    start = date.today()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
        )
        page = context.new_page()

        for offset in range(args.days):
            target = start + timedelta(days=offset)
            for facility in targets:
                rows = scrape_facility_for_date(page, facility, target)
                new_rows.extend(rows)
                if rows:
                    print(f"{target} | {facility['course']}: {len(rows)} slots")

        browser.close()

    merged = existing_rows + new_rows
    payload = {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "teeTimes": merged,
    }
    OUTPUT_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nSaved {len(merged)} total tee times ({len(new_rows)} new) to {OUTPUT_FILE.resolve()}")


if __name__ == "__main__":
    main()
