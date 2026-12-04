#!/usr/bin/env python3
"""
Free OpenStreetMap (Overpass API) Bulk Seeder for Bangladesh Businesses.
Pulls restaurants, cafes, fast food, bakeries, sweet shops, supermarkets,
general stores, and pharmacies across Bangladesh in minutes with zero CAPTCHAs.
"""

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import requests

SCRAPER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRAPER_DIR))
from mongo_ingest import get_db, ingest_leads_direct  # noqa: E402

PID_FILE = SCRAPER_DIR / "scraper.pid"

# 8 Division bounding boxes (south, west, north, east) so Overpass never times out
DIVISION_BBOXES = {
    "Dhaka": (23.0, 89.6, 24.8, 91.0),
    "Chattogram": (20.7, 90.6, 24.3, 92.7),
    "Rajshahi": (23.8, 88.0, 25.3, 89.8),
    "Khulna": (21.6, 88.6, 24.1, 89.9),
    "Barishal": (21.8, 89.9, 23.1, 91.1),
    "Sylhet": (24.1, 91.0, 25.2, 92.5),
    "Rangpur": (25.1, 88.1, 26.7, 89.9),
    "Mymensingh": (24.3, 89.7, 25.3, 91.1),
}

OVERPASS_URL = "https://overpass-api.de/api/interpreter"


def log(msg: str):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def query_overpass_division(division: str, bbox: tuple) -> List[Dict[str, Any]]:
    s, w, n, e = bbox
    ql = f"""
    [out:json][timeout:60];
    (
      node["amenity"~"^(restaurant|cafe|fast_food|ice_cream|bakery|pharmacy)$"]({s},{w},{n},{e});
      way["amenity"~"^(restaurant|cafe|fast_food|ice_cream|bakery|pharmacy)$"]({s},{w},{n},{e});
      node["shop"~"^(bakery|confectionery|supermarket|convenience|general|department_store|grocery|beverages|pastry)$"]({s},{w},{n},{e});
      way["shop"~"^(bakery|confectionery|supermarket|convenience|general|department_store|grocery|beverages|pastry)$"]({s},{w},{n},{e});
    );
    out center tags;
    """
    resp = requests.post(OVERPASS_URL, data={"data": ql}, timeout=75)
    resp.raise_for_status()
    elements = resp.json().get("elements", [])

    leads: List[Dict[str, Any]] = []
    for el in elements:
        tags = el.get("tags") or {}
        name = (tags.get("name:en") or tags.get("name") or "").strip()
        if not name or len(name) < 2:
            continue

        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        phone = tags.get("contact:phone") or tags.get("phone") or tags.get("contact:mobile") or ""
        website = tags.get("contact:website") or tags.get("website") or tags.get("contact:facebook") or ""
        city = tags.get("addr:city") or tags.get("addr:district") or division
        suburb = tags.get("addr:suburb") or tags.get("addr:street") or ""
        postcode = tags.get("addr:postcode") or ""
        raw_cat = tags.get("amenity") or tags.get("shop") or "restaurant"

        addr_parts = [tags.get("addr:housenumber"), tags.get("addr:street"), suburb, city, postcode]
        address = ", ".join(p for p in addr_parts if p)

        maps_url = f"https://www.google.com/maps/search/?api=1&query={lat},{lon}" if lat and lon else ""

        leads.append({
            "name": name,
            "nameBn": tags.get("name:bn") or "",
            "placeId": f"osm_{el.get('type')}_{el.get('id')}",
            "mapsUrl": maps_url,
            "category": raw_cat.replace("_", " ").title(),
            "phone": phone,
            "website": website,
            "address": address,
            "area": suburb or city,
            "upazila": suburb,
            "postcode": postcode,
            "district": city,
            "division": division,
            "source": "osm_overpass",
            "sourceQuery": f"osm:{division}",
        })

    return leads


def main():
    parser = argparse.ArgumentParser(description="OpenStreetMap Bangladesh Bulk Lead Seeder")
    parser.add_argument("--division", default="", help="Optional single division to seed")
    args = parser.parse_args()

    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    try:
        db = get_db()
        targets = (
            {args.division: DIVISION_BBOXES[args.division]}
            if args.division in DIVISION_BBOXES
            else DIVISION_BBOXES
        )

        total_added = 0
        total_fetched = 0

        for div, bbox in targets.items():
            log(f"Querying OpenStreetMap Overpass for {div} Division...")
            try:
                leads = query_overpass_division(div, bbox)
                total_fetched += len(leads)
                added, dups = ingest_leads_direct(
                    db,
                    leads,
                    default_district=div,
                    default_division=div,
                    source="osm_overpass",
                    source_query=f"osm:{div}",
                )
                total_added += added
                log(f"DONE OSM {div}: fetched={len(leads)}, added={added} new, skipped={dups} dupes")
            except Exception as e:
                log(f"FAILED OSM {div}: {e}")
            time.sleep(2.0)

        log(f"OSM Bulk Seed complete! Total fetched={total_fetched} | Newly added={total_added}")
    finally:
        try:
            if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
