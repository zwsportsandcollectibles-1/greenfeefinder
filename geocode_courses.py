#!/usr/bin/env python3
"""
Bulk Geocoder for GreenFeeFinder (index.html)
---------------------------------------------
Populates real [lat, lon] coordinates in KNOWN_COORDS for every course in COURSES.
Uses Google Maps Geocoding API if GOOGLE_MAPS_API_KEY is set, otherwise uses the
free OpenStreetMap Nominatim API (no API key or pip packages required).

Usage:
    python3 geocode_courses.py            # Geocode all missing courses in index.html
    python3 geocode_courses.py --dry-run  # Parse and report counts without network calls
"""

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HTML_FILE = "index.html"
USER_AGENT = "GreenFeeFinderGeocoder/1.0 (https://greenfeefinder.com)"


def parse_courses(html: str):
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
        cm = re.search(r"""city:\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""", chunk)
        hub = hm.group(1) if hm else ""
        raw_name = nm.group(1)[1:-1].replace("\\'", "'").replace('\\"', '"') if nm else cid
        raw_city = cm.group(1)[1:-1].replace("\\'", "'").replace('\\"', '"') if cm else ""
        courses.append((cid, hub, raw_name, raw_city))
    return courses


def parse_known_coords(html: str):
    start = html.find("const KNOWN_COORDS = {")
    end = html.find("};", start)
    if start == -1 or end == -1:
        raise RuntimeError("Could not locate KNOWN_COORDS object in index.html")
    block = html[start:end]
    coords = {}
    for m in re.finditer(r"'([^']+)':\s*\[\s*(-?[0-9.]+)\s*,\s*(-?[0-9.]+)\s*\]", block):
        coords[m.group(1)] = [float(m.group(2)), float(m.group(3))]
    return coords, start, end + 2


def write_known_coords(html: str, coords: dict) -> str:
    start = html.find("const KNOWN_COORDS = {")
    end = html.find("};", start)
    lines = ["const KNOWN_COORDS = {"]
    items = list(coords.items())
    for idx, (cid, (lat, lon)) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append(f"          '{cid}': [{lat:.4f}, {lon:.4f}]{comma}")
    lines.append("        };")
    new_block = "\n".join(lines)
    return html[:start] + new_block + html[end + 2 :]


def geocode_nominatim(query: str):
    url = (
        "https://nominatim.openstreetmap.org/search?"
        + urllib.parse.urlencode({"q": query, "format": "json", "limit": 1, "countrycodes": "us"})
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if data:
            return [round(float(data[0]["lat"]), 4), round(float(data[0]["lon"]), 4)]
    return None


def geocode_google(query: str, api_key: str):
    url = (
        "https://maps.googleapis.com/maps/api/geocode/json?"
        + urllib.parse.urlencode({"address": query, "key": api_key})
    )
    with urllib.request.urlopen(url, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if data.get("status") == "OK" and data.get("results"):
            loc = data["results"][0]["geometry"]["location"]
            return [round(float(loc["lat"]), 4), round(float(loc["lng"]), 4)]
    return None


def lookup_course(name: str, city: str, api_key: str | None):
    clean_name = re.sub(r"\s*\([^)]*\)", "", name).strip()
    clean_city = re.sub(r"\s*/[^,]*", "", city).strip()
    queries = []
    for q in [f"{name}, {clean_city}", f"{clean_name}, {clean_city}", clean_city]:
        if q not in queries:
            queries.append(q)

    for q in queries:
        try:
            if api_key:
                res = geocode_google(q, api_key)
                time.sleep(0.05)
            else:
                res = geocode_nominatim(q)
                time.sleep(1.05)
            if res:
                return res
        except Exception as e:
            print(f"  Warning for '{q}': {e}", file=sys.stderr)
            time.sleep(1.5)
    return None


def main():
    dry_run = "--dry-run" in sys.argv
    with open(HTML_FILE, "r", encoding="utf-8") as f:
        html = f.read()

    courses = parse_courses(html)
    coords, _, _ = parse_known_coords(html)
    missing = [c for c in courses if c[0] not in coords]

    print(f"Parsed {len(courses)} courses | Existing KNOWN_COORDS: {len(coords)} | Missing: {len(missing)}")
    if dry_run or not missing:
        return

    api_key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip() or None
    provider = "Google Maps Geocoding API" if api_key else "OpenStreetMap Nominatim"
    print(f"Geocoding {len(missing)} courses via {provider}...")

    for i, (cid, hub, name, city) in enumerate(missing, 1):
        res = lookup_course(name, city, api_key)
        if res:
            coords[cid] = res
            print(f"[{i}/{len(missing)}] {cid}: {res}")
        else:
            print(f"[{i}/{len(missing)}] {cid}: NOT FOUND ({name}, {city})")

        if i % 50 == 0 or i == len(missing):
            html = write_known_coords(html, coords)
            with open(HTML_FILE, "w", encoding="utf-8") as f:
                f.write(html)
            print(f"Saved checkpoint ({len(coords)} total KNOWN_COORDS).")


if __name__ == "__main__":
    main()
