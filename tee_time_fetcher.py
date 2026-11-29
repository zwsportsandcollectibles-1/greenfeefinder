"""
Local Daily Tee Time Fetcher for GreenFeeFinder (GreenFeeFinder.com)
----------------------------------------------
Fetches tee times over a 14-day window from GolfNow facility pages and exports
a JSON array formatted for GreenFeeFinder (auto-loaded when hosted as tee_times_export.json, or pasted into "Import CSV / JSON").

Setup (run once locally):
    pip install playwright
    playwright install chromium

Usage:
    python tee_time_fetcher.py
    # Then paste the contents of tee_times_export.json into "Import CSV / JSON"
"""

import json
import re
from datetime import date, timedelta
from pathlib import Path
from playwright.sync_api import sync_playwright

# Add or edit facility URLs for any region you want to refresh daily
FACILITIES = [
    {
        "course": "Slammer & Squire Golf Course",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/1858-world-golf-village-slammer-squire-golf-course/search",
        "distance": 1.9,
    },
    {
        "course": "King & Bear Golf Course",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/1859-world-golf-village-king-bear-golf-course/search",
        "distance": 2.2,
    },
    {
        "course": "St. Johns Golf & Country Club",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/1345-st-johns-golf-and-country-club/search",
        "distance": 6.4,
    },
    {
        "course": "Dos Lagos Golf Course",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/3510-dos-lagos-golf-course/search",
        "distance": 4.8,
    },
    {
        "course": "Eagle Glen Golf Club",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/350-eagle-glen-golf-club/search",
        "distance": 5.5,
    },
    {
        "course": "Santa Barbara Golf Club",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/6252-santa-barbara-golf-club/search",
        "distance": 2.0,
    },
    {
        "course": "Recreation Park Golf Course 18",
        "source": "GolfNow",
        "facility_url": "https://www.golfnow.com/tee-times/facility/937-recreation-park-golf-course-18/search",
        "distance": 15.5,
    },
]

DAYS_AHEAD = 14
OUTPUT_FILE = Path("tee_times_export.json")


def parse_price(text: str):
    match = re.search(r"\$(\d+(?:\.\d{1,2})?)", text or "")
    return float(match.group(1)) if match else None


def scrape_facility_for_date(page, facility: dict, target_date: date) -> list[dict]:
    date_str = target_date.strftime("%Y-%m-%d")
    url = f"{facility['facility_url']}?date={date_str}"
    results = []

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=25000)
        page.wait_for_timeout(2500)

        # GolfNow tee-time rows typically render time + price inside tee-time cards
        cards = page.locator("[data-testid='tee-time-card'], .tee-time-card, .tt-row")
        count = min(cards.count(), 25)

        for i in range(count):
            card_text = cards.nth(i).inner_text()
            time_match = re.search(r"\b(\d{1,2}:\d{2}\s*(?:AM|PM))\b", card_text, re.I)
            price = parse_price(card_text)
            if not time_match or price is None:
                continue

            is_walk = "walk" in card_text.lower() or "no cart" in card_text.lower()
            results.append({
                "course": facility["course"],
                "date": date_str,
                "time": time_match.group(1).upper(),
                "cartPrice": None if is_walk else price,
                "walkPrice": price if is_walk else None,
                "source": facility["source"],
                "url": url,
                "distance": facility["distance"],
            })
    except Exception as exc:
        print(f"Skipping {facility['course']} on {date_str}: {exc}")

    return results


def main():
    all_rows = []
    start = date.today()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
        )
        page = context.new_page()

        for offset in range(DAYS_AHEAD):
            target = start + timedelta(days=offset)
            for facility in FACILITIES:
                rows = scrape_facility_for_date(page, facility, target)
                all_rows.extend(rows)
                print(f"{target} | {facility['course']}: {len(rows)} slots")

        browser.close()

    OUTPUT_FILE.write_text(json.dumps(all_rows, indent=2), encoding="utf-8")
    print(f"\nSaved {len(all_rows)} tee times to {OUTPUT_FILE.resolve()}")


if __name__ == "__main__":
    main()
