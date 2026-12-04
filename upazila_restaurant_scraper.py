#!/usr/bin/env python3
"""
High-Speed Automated Google Maps Scraper for Bangladesh (492 Upazilas & 1,337 Postcodes).

Engines:
  - playwright_xhr (default): Intercepts Google Maps `search?tbm=map` JSON responses
    for 10x-15x faster extraction (gets phones, addresses, websites, Place IDs without
    clicking every card).
  - playwright_click: Scrolls feed and clicks cards individually for DOM extraction.
  - serper: Uses Serper.dev `/maps` JSON API (no browser needed, fastest for 200k+ scale).

Supports --direct-mongo (runs 24/7 standalone without Next.js) or CRM HTTP API.
"""

import argparse
import atexit
import json
import os
import random
import re
import signal
import socket
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

SCRAPER_DIR = Path(__file__).resolve().parent
PID_FILE = SCRAPER_DIR / "scraper.pid"
OUTPUT_DIR = SCRAPER_DIR / "output"

STOP_REQUESTED = False


def handle_signal(signum, _frame):
    global STOP_REQUESTED
    print(f"\n[SIGNAL] Received signal {signum}. Finishing current step and stopping cleanly...", flush=True)
    STOP_REQUESTED = True


signal.signal(signal.SIGTERM, handle_signal)
signal.signal(signal.SIGINT, handle_signal)


def cleanup_pid():
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except Exception:
        pass


atexit.register(cleanup_pid)


def log(msg: str):
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def extract_place_id(url: str) -> str:
    if not url:
        return ""
    m_chij = re.search(r"!19s(ChIJ[^!&?]+)", url)
    if m_chij:
        return m_chij.group(1)
    m_hex = re.search(r"!1s(0x[0-9a-fA-F]+:0x[0-9a-fA-F]+)", url)
    if m_hex:
        return m_hex.group(1)
    return ""


def clean_phone_text(raw: str) -> str:
    if not raw:
        return ""
    return re.sub(r"^[^\d+]+", "", raw.strip()).strip()


def is_captcha_or_blocked(page: Page) -> bool:
    url = (page.url or "").lower()
    if "google.com/sorry" in url or "/sorry/index" in url:
        return True
    try:
        body_text = page.locator("body").inner_text(timeout=1500).lower()
        markers = [
            "unusual traffic from your computer network",
            "our systems have detected unusual traffic",
            "to continue, please type the characters below",
            "i'm not a robot",
        ]
        return any(m in body_text for m in markers)
    except Exception:
        return False


def dismiss_consent_if_present(page: Page):
    try:
        for label in ["Accept all", "Reject all", "I agree"]:
            btn = page.locator(f'button:has-text("{label}")').first
            if btn.is_visible(timeout=900):
                btn.click()
                time.sleep(0.8)
                return
    except Exception:
        pass


def parse_xhr_tbm_map(raw_text: str, job: Dict[str, Any], query: str) -> List[Dict[str, Any]]:
    """Parse Google Maps `search?tbm=map` XHR JSON payload into structured leads."""
    results: List[Dict[str, Any]] = []
    try:
        cleaned = raw_text.lstrip(")]}'\n ")
        data = json.loads(cleaned)
        if not isinstance(data, list) or len(data) <= 64 or not isinstance(data[64], list):
            return results
        items = data[64]
    except Exception:
        return results

    for row in items:
        if not isinstance(row, list) or len(row) < 2 or not isinstance(row[1], list):
            continue
        sub = row[1]
        name = sub[11] if len(sub) > 11 and isinstance(sub[11], str) else ""
        if not name:
            continue

        place_id = sub[78] if len(sub) > 78 and isinstance(sub[78], str) else ""
        hex_id = sub[10] if len(sub) > 10 and isinstance(sub[10], str) else ""

        rating = ""
        reviews = ""
        if len(sub) > 4 and isinstance(sub[4], list):
            if len(sub[4]) > 7 and sub[4][7] is not None:
                rating = str(sub[4][7])
            if len(sub[4]) > 8 and sub[4][8] is not None:
                reviews = str(sub[4][8])

        website = ""
        if len(sub) > 7 and isinstance(sub[7], list) and sub[7]:
            if isinstance(sub[7][0], str):
                website = sub[7][0].strip()

        phone = ""
        if len(sub) > 178 and isinstance(sub[178], list) and sub[178]:
            first_phone = sub[178][0]
            if isinstance(first_phone, list) and first_phone and isinstance(first_phone[0], str):
                phone = first_phone[0].strip()

        address = sub[39] if len(sub) > 39 and isinstance(sub[39], str) else ""
        area = sub[14] if len(sub) > 14 and isinstance(sub[14], str) else job["upazila"]
        category = "Restaurant"
        if len(sub) > 13 and isinstance(sub[13], list) and sub[13]:
            if isinstance(sub[13][0], str):
                category = sub[13][0].strip()

        maps_url = (
            f"https://www.google.com/maps/place/?q=place_id:{place_id}"
            if place_id
            else f"https://www.google.com/maps/search/{urllib.parse.quote_plus(name + ' ' + address)}"
        )

        results.append({
            "name": name.strip(),
            "placeId": place_id or hex_id,
            "mapsUrl": maps_url,
            "rating": rating,
            "reviews": reviews,
            "category": category,
            "phone": phone,
            "address": address,
            "website": website,
            "area": area or job["upazila"],
            "upazila": job["upazila"],
            "postcode": job.get("postcode", ""),
            "district": job["district"],
            "division": job["division"],
            "source": "auto_map_scraper",
            "sourceQuery": query,
        })

    return results


def parse_card_summary(card_text: str) -> Dict[str, str]:
    lines = [ln.strip() for ln in card_text.splitlines() if ln.strip()]
    rating, reviews, category = "", "", ""
    for ln in lines:
        m = re.search(r"(\d\.\d)\s*\(([\d,]+)\)", ln)
        if m and not rating:
            rating = m.group(1)
            reviews = m.group(2).replace(",", "")
        if "·" in ln and not category:
            parts = [p.strip() for p in ln.split("·") if p.strip()]
            if parts and not re.match(r"^[\d৳$]+$", parts[0]):
                category = parts[0]
    return {"rating": rating, "reviews": reviews, "category": category}


def extract_detail_panel(page: Page, fallback: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(fallback)
    try:
        h1 = page.locator("h1.DUwDvf").first
        if h1.is_visible(timeout=2000):
            t = h1.inner_text().strip()
            if t:
                data["name"] = t
    except Exception:
        pass

    current_url = page.url or data.get("mapsUrl", "")
    if "/maps/place/" in current_url:
        data["mapsUrl"] = current_url
        pid = extract_place_id(current_url)
        if pid:
            data["placeId"] = pid

    try:
        el = page.locator('div.F7nice span[aria-hidden="true"]').first
        if el.is_visible(timeout=800):
            rt = el.inner_text().strip()
            if re.match(r"^\d(\.\d)?$", rt):
                data["rating"] = rt
    except Exception:
        pass

    try:
        rev_el = page.locator('div.F7nice span[aria-label*="review"]').first
        if rev_el.is_visible(timeout=800):
            aria = rev_el.get_attribute("aria-label") or rev_el.inner_text()
            m_rev = re.search(r"([\d,]+)", aria or "")
            if m_rev:
                data["reviews"] = m_rev.group(1).replace(",", "")
    except Exception:
        pass

    try:
        cat_btn = page.locator('button[jsaction*="category"]').first
        if cat_btn.is_visible(timeout=800):
            ct = cat_btn.inner_text().strip()
            if ct:
                data["category"] = ct
    except Exception:
        pass

    try:
        addr_btn = page.locator('button[data-item-id="address"]').first
        if addr_btn.is_visible(timeout=800):
            aria = addr_btn.get_attribute("aria-label") or addr_btn.inner_text()
            addr = re.sub(r"^Address:\s*", "", aria or "", flags=re.IGNORECASE).strip()
            if addr:
                data["address"] = addr
    except Exception:
        pass

    try:
        phone_btn = page.locator('button[data-item-id^="phone:tel:"]').first
        if phone_btn.is_visible(timeout=800):
            aria = phone_btn.get_attribute("aria-label") or phone_btn.inner_text()
            cp = clean_phone_text(re.sub(r"^Phone:\s*", "", aria or "", flags=re.IGNORECASE))
            if cp:
                data["phone"] = cp
    except Exception:
        pass

    try:
        web_link = page.locator('a[data-item-id="authority"]').first
        if web_link.is_visible(timeout=800):
            href = web_link.get_attribute("href") or ""
            if href:
                data["website"] = href.strip()
    except Exception:
        pass

    return data


def scrape_with_playwright(
    page: Page,
    job: Dict[str, Any],
    query: str,
    max_results: int,
    fast_xhr: bool = True,
) -> Dict[str, Any]:
    lat = job.get("lat") or ""
    lng = job.get("long") or ""

    xhr_payloads: List[str] = []

    def on_response(resp):
        if "tbm=map" in resp.url:
            try:
                xhr_payloads.append(resp.text())
            except Exception:
                pass

    if fast_xhr:
        page.on("response", on_response)

    try:
        encoded_q = urllib.parse.quote_plus(query)
        if lat and lng:
            search_url = f"https://www.google.com/maps/search/{encoded_q}/@{lat},{lng},13z?hl=en"
        else:
            search_url = f"https://www.google.com/maps/search/{encoded_q}?hl=en"

        page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
        time.sleep(random.uniform(1.6, 2.5))
        dismiss_consent_if_present(page)

        if is_captcha_or_blocked(page):
            return {"blocked": True, "query": query, "leads": []}

        feed = page.locator('div[role="feed"]').first
        has_feed = False
        try:
            feed.wait_for(state="visible", timeout=6500)
            has_feed = True
        except PlaywrightTimeoutError:
            has_feed = False

        if not has_feed:
            # Single direct place fallback
            leads: List[Dict[str, Any]] = []
            try:
                h1 = page.locator("h1.DUwDvf").first
                if h1.is_visible(timeout=2000):
                    leads.append(
                        extract_detail_panel(
                            page,
                            {
                                "name": h1.inner_text().strip(),
                                "upazila": job["upazila"],
                                "postcode": job.get("postcode", ""),
                                "district": job["district"],
                                "division": job["division"],
                                "area": job["upazila"],
                                "source": "auto_map_scraper",
                                "sourceQuery": query,
                            },
                        )
                    )
            except Exception:
                pass
            return {"blocked": False, "query": query, "leads": leads}

        # Scroll feed to trigger all XHR batches up to max_results
        stagnant = 0
        prev_count = 0
        for _ in range(20):
            if STOP_REQUESTED:
                break
            cards = page.locator('div[role="feed"] a.hfpxzc')
            count = cards.count()
            if count >= max_results:
                break
            try:
                if page.locator("text=You've reached the end of the list").first.is_visible(timeout=200):
                    break
            except Exception:
                pass
            if count == prev_count:
                stagnant += 1
                if stagnant >= 3:
                    break
            else:
                stagnant = 0
                prev_count = count
            try:
                feed.evaluate("el => el.scrollBy(0, 1600)")
            except Exception:
                break
            time.sleep(random.uniform(0.9, 1.5))

        if is_captcha_or_blocked(page):
            return {"blocked": True, "query": query, "leads": []}

        # Collect DOM summaries (gives exact review counts + fallback if XHR missed any)
        dom_summaries: Dict[str, Dict[str, str]] = {}
        card_anchors = page.locator('div[role="feed"] a.hfpxzc')
        total_cards = min(card_anchors.count(), max_results)
        targets = []

        for i in range(total_cards):
            try:
                anchor = card_anchors.nth(i)
                name = (anchor.get_attribute("aria-label") or "").strip()
                href = (anchor.get_attribute("href") or "").strip()
                if not name or not href:
                    continue
                parent_text = ""
                try:
                    parent_text = anchor.locator("..").inner_text(timeout=500)
                except Exception:
                    pass
                summary = parse_card_summary(parent_text)
                dom_summaries[name.lower()] = summary
                targets.append({
                    "index": i,
                    "name": name,
                    "mapsUrl": href,
                    "placeId": extract_place_id(href),
                    "rating": summary["rating"],
                    "reviews": summary["reviews"],
                    "category": summary["category"] or "Restaurant",
                    "upazila": job["upazila"],
                    "postcode": job.get("postcode", ""),
                    "district": job["district"],
                    "division": job["division"],
                    "area": job["upazila"],
                    "phone": "",
                    "address": "",
                    "website": "",
                    "source": "auto_map_scraper",
                    "sourceQuery": query,
                })
            except Exception:
                continue

        if fast_xhr and xhr_payloads:
            deduped_xhr: Dict[str, Dict[str, Any]] = {}
            for payload in xhr_payloads:
                for item in parse_xhr_tbm_map(payload, job, query):
                    key = item.get("placeId") or item["name"].lower()
                    if key not in deduped_xhr:
                        dom_sum = dom_summaries.get(item["name"].lower())
                        if dom_sum:
                            if not item["reviews"] and dom_sum["reviews"]:
                                item["reviews"] = dom_sum["reviews"]
                            if not item["rating"] and dom_sum["rating"]:
                                item["rating"] = dom_sum["rating"]
                        deduped_xhr[key] = item
                    if len(deduped_xhr) >= max_results:
                        break
                if len(deduped_xhr) >= max_results:
                    break

            if deduped_xhr:
                return {"blocked": False, "query": query, "leads": list(deduped_xhr.values())}

        # Fallback: click-through mode
        leads_clicked: List[Dict[str, Any]] = []
        for item in targets:
            if STOP_REQUESTED:
                break
            try:
                anchor = page.locator('div[role="feed"] a.hfpxzc').nth(item["index"])
                anchor.scroll_into_view_if_needed(timeout=1500)
                anchor.click(timeout=2500)
                time.sleep(random.uniform(0.8, 1.3))
                if is_captcha_or_blocked(page):
                    return {"blocked": True, "query": query, "leads": leads_clicked}
                leads_clicked.append(extract_detail_panel(page, item))
            except Exception:
                leads_clicked.append(item)
        return {"blocked": False, "query": query, "leads": leads_clicked}
    finally:
        if fast_xhr:
            try:
                page.remove_listener("response", on_response)
            except Exception:
                pass


def scrape_with_serper(job: Dict[str, Any], query: str, api_key: str) -> Dict[str, Any]:
    """Use Serper.dev /maps API for ultra-fast JSON scraping without Chrome."""
    headers = {"X-API-KEY": api_key, "Content-Type": "application/json"}
    payload: Dict[str, Any] = {"q": query, "gl": "bd", "hl": "en"}
    if job.get("lat") and job.get("long"):
        payload["ll"] = f"@{job['lat']},{job['long']},13z"

    resp = requests.post("https://google.serper.dev/maps", headers=headers, json=payload, timeout=20)
    resp.raise_for_status()
    data = resp.json()

    leads = []
    for place in data.get("places", []):
        pid = place.get("placeId") or place.get("cid") or ""
        leads.append({
            "name": place.get("title") or "",
            "placeId": str(pid),
            "mapsUrl": f"https://www.google.com/maps/place/?q=place_id:{pid}" if pid else "",
            "rating": str(place.get("rating") or ""),
            "reviews": str(place.get("ratingCount") or ""),
            "category": place.get("type") or (place.get("types") or ["Restaurant"])[0],
            "phone": place.get("phoneNumber") or "",
            "address": place.get("address") or "",
            "website": place.get("website") or "",
            "area": job.get("postOffice") or job["upazila"],
            "upazila": job["upazila"],
            "postcode": job.get("postcode", ""),
            "district": job["district"],
            "division": job["division"],
            "source": "serper_maps_api",
            "sourceQuery": query,
        })
    return {"blocked": False, "query": query, "leads": leads}


def build_queries_for_job(job: Dict[str, Any], keywords: List[str], query_template: str) -> List[str]:
    area_name = job.get("postOffice") or job["upazila"]
    postcode = job.get("postcode") or ""
    district = job["district"].replace("_", " ")
    division = job["division"]

    queries = []
    for kw in keywords:
        kw_clean = kw.strip()
        if not kw_clean:
            continue
        if "{keyword}" in query_template:
            q = query_template.format(
                keyword=kw_clean,
                upazila=area_name,
                upazila_bn=job.get("upazilaBn", ""),
                postcode=postcode,
                district=district,
                division=division,
            )
        else:
            # Replace default "restaurants" prefix or prepend keyword cleanly
            loc = f"{area_name} {postcode}".strip() if postcode else area_name
            q = f"{kw_clean} in {loc}, {district}, Bangladesh"
        queries.append(re.sub(r"\s+", " ", q).strip())

    if not queries:
        queries.append(
            query_template.format(
                keyword="restaurants",
                upazila=area_name,
                upazila_bn=job.get("upazilaBn", ""),
                postcode=postcode,
                district=district,
                division=division,
            )
        )
    return queries


def main():
    parser = argparse.ArgumentParser(description="High-Speed Bangladesh Map Scraper (Upazila & Postcode Grids)")
    parser.add_argument("--crm-url", default="http://127.0.0.1:3000")
    parser.add_argument("--api-key", default=os.environ.get("SCRAPER_API_KEY", ""), help="Team X-Scraper-Key for Vercel CRM API")
    parser.add_argument("--worker-name", default=socket.gethostname(), help="Friendly worker name shown in CRM")
    parser.add_argument("--direct-mongo", action="store_true", help="Read/write MongoDB directly (local/standalone)")
    parser.add_argument("--grid-mode", default="postcode", choices=["upazila", "postcode", "all"])
    parser.add_argument("--engine", default="playwright_xhr", choices=["playwright_xhr", "playwright_click", "serper"])
    parser.add_argument("--serper-key", default=os.environ.get("SERPER_API_KEY", ""))
    parser.add_argument("--division", default="")
    parser.add_argument("--district", default="")
    parser.add_argument("--upazila-key", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--forever", action="store_true", help="Keep claiming cells continuously until stopped or queue empty")
    parser.add_argument("--recycle-every", type=int, default=15, help="Restart Chrome every N cells to prevent memory leaks")
    parser.add_argument("--max-results", type=int, default=60)
    parser.add_argument("--keywords", default="restaurant", help="Comma-separated business keywords to rotate per grid cell")
    parser.add_argument("--query-template", default="{keyword} in {upazila} {postcode}, {district}, Bangladesh")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--include-done", action="store_true")
    parser.add_argument("--sync-vault", action="store_true")
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()] or ["restaurant"]
    crm_base = args.crm_url.rstrip("/")
    api_headers = {"X-Scraper-Key": args.api_key} if args.api_key else {}
    worker_name = (args.worker_name or socket.gethostname()).strip()[:60]

    db = None
    remote_claim_mode = False
    jobs: List[Dict[str, Any]] = []

    if args.direct_mongo:
        sys.path.insert(0, str(SCRAPER_DIR))
        from mongo_ingest import get_db, ingest_leads_direct  # noqa: E402

        db = get_db()
        jobs_col = db["scrapejobs"]
        q_filter: Dict[str, Any] = {}
        if args.upazila_key:
            q_filter["upazilaKey"] = args.upazila_key
        else:
            if args.grid_mode != "all":
                q_filter["gridMode"] = args.grid_mode
            if args.division:
                q_filter["division"] = args.division
            if args.district:
                q_filter["district"] = args.district
            if not args.include_done:
                q_filter["status"] = {"$ne": "done"}

        cursor = jobs_col.find(q_filter).sort([("division", 1), ("district", 1), ("upazila", 1), ("postcode", 1)])
        if args.limit and args.limit > 0 and not args.upazila_key:
            cursor = cursor.limit(args.limit)
        jobs = list(cursor)
        if not jobs:
            log("No matching pending grid cells found. Try switching grid mode or resetting queue.")
            return
    elif args.upazila_key:
        res = requests.get(
            f"{crm_base}/api/scrape/jobs",
            params={"gridMode": "all", "limit": "500"},
            headers=api_headers,
            timeout=20,
        )
        res.raise_for_status()
        jobs = [j for j in res.json().get("jobs", []) if j["upazilaKey"] == args.upazila_key]
        if not jobs:
            log(f"Cell {args.upazila_key} not found on CRM.")
            return
    else:
        remote_claim_mode = True

    if args.engine == "serper" and not args.serper_key:
        log("ERROR: --engine serper requires --serper-key or SERPER_API_KEY env var.")
        sys.exit(1)

    target_desc = "remote-atomic-claim" if remote_claim_mode else f"cells={len(jobs)}"
    log(
        f"Starting {args.engine} | worker={worker_name} | grid={args.grid_mode} | {target_desc} | keywords={keywords} | direct_mongo={args.direct_mongo}"
    )

    total_new_added = 0
    total_found = 0

    def claim_next_remote_job() -> Optional[Dict[str, Any]]:
        resp = requests.post(
            f"{crm_base}/api/scrape/claim",
            json={
                "gridMode": args.grid_mode,
                "division": args.division,
                "district": args.district,
                "workerName": worker_name,
                "includeDone": args.include_done,
                "count": 1,
            },
            headers=api_headers,
            timeout=25,
        )
        resp.raise_for_status()
        claimed = resp.json().get("jobs", [])
        return claimed[0] if claimed else None

    def mark_job(ukey: str, status: str, err: str = "", last_q: str = "", found_inc: int = 0, add_inc: int = 0, dup_inc: int = 0):
        if db is not None:
            upd: Dict[str, Any] = {"$set": {"status": status, "lastError": err, "claimedBy": worker_name}}
            if last_q:
                upd["$set"]["lastQuery"] = last_q
            if status in {"done", "failed", "blocked"}:
                upd["$set"]["lastScrapedAt"] = datetime.now(timezone.utc)
            if found_inc or add_inc or dup_inc:
                upd["$inc"] = {"totalFound": found_inc, "newAdded": add_inc, "duplicatesSkipped": dup_inc}
            db["scrapejobs"].update_one({"upazilaKey": ukey}, upd)
        else:
            requests.post(
                f"{crm_base}/api/scrape/jobs",
                json={
                    "action": "update_job",
                    "upazilaKey": ukey,
                    "status": status,
                    "lastError": err,
                    "lastQuery": last_q,
                    "workerName": worker_name,
                },
                headers=api_headers,
                timeout=15,
            )

    def run_cell(job: Dict[str, Any], page: Optional[Page]):
        nonlocal total_found, total_new_added
        ukey = job["upazilaKey"]
        area_label = f"{job.get('postOffice') or job['upazila']} ({job['district']})"
        queries = build_queries_for_job(job, keywords, args.query_template)
        if not remote_claim_mode:
            mark_job(ukey, "running")

        cell_leads: List[Dict[str, Any]] = []
        last_q = ""

        for q in queries:
            if STOP_REQUESTED:
                break
            last_q = q
            log(f"  Query: '{q}'")
            if args.engine == "serper":
                res = scrape_with_serper(job, q, args.serper_key)
            else:
                assert page is not None
                res = scrape_with_playwright(
                    page,
                    job,
                    q,
                    args.max_results,
                    fast_xhr=(args.engine == "playwright_xhr"),
                )
            if res.get("blocked"):
                mark_job(ukey, "blocked", "Google anti-bot/CAPTCHA detected; paused safely.", last_q)
                return "blocked"
            cell_leads.extend(res.get("leads", []))
            if len(queries) > 1:
                time.sleep(random.uniform(0.8, 1.8))

        total_found += len(cell_leads)

        if db is not None:
            added, dups = ingest_leads_direct(
                db,
                cell_leads,
                default_upazila=job["upazila"],
                default_postcode=job.get("postcode", ""),
                default_district=job["district"],
                default_division=job["division"],
                source="serper_maps_api" if args.engine == "serper" else "auto_map_scraper",
                source_query=last_q,
            )
            mark_job(ukey, "done", "", last_q, len(cell_leads), added, dups)
        else:
            ingest_resp = requests.post(
                f"{crm_base}/api/scrape/ingest",
                json={
                    "upazilaKey": ukey,
                    "upazila": job["upazila"],
                    "postcode": job.get("postcode", ""),
                    "district": job["district"],
                    "division": job["division"],
                    "query": last_q,
                    "workerName": worker_name,
                    "source": "serper_maps_api" if args.engine == "serper" else "auto_map_scraper",
                    "leads": cell_leads,
                    "syncFiles": False,
                },
                headers=api_headers,
                timeout=60,
            )
            ingest_resp.raise_for_status()
            ingest_res = ingest_resp.json()
            added = ingest_res.get("addedCount", 0)
            dups = ingest_res.get("duplicateCount", 0)

        total_new_added += added
        log(f"DONE {area_label}: scraped={len(cell_leads)}, added={added} new, skipped={dups} dupes")
        return "ok"

    def launch_browser_page(p):
        browser = p.chromium.launch(
            channel="chrome",
            headless=args.headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="en-US",
            timezone_id="Asia/Dhaka",
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        )
        return browser, context.new_page()

    def iterate_jobs(p_instance=None):
        browser = None
        page = None
        cells_since_launch = 0
        recycle_n = max(1, args.recycle_every)

        def ensure_page(force_restart: bool = False):
            nonlocal browser, page, cells_since_launch
            if args.engine == "serper" or p_instance is None:
                return None
            if force_restart or page is None or cells_since_launch >= recycle_n:
                if browser is not None:
                    try:
                        browser.close()
                    except Exception:
                        pass
                    time.sleep(1.5)
                log("Launching fresh Chrome session...")
                browser, page = launch_browser_page(p_instance)
                cells_since_launch = 0
            return page

        try:
            if remote_claim_mode:
                idx = 0
                infinite = args.forever or args.limit == 0
                max_cells = 10**9 if infinite else args.limit
                while idx < max_cells and not STOP_REQUESTED:
                    idx += 1
                    try:
                        job = claim_next_remote_job()
                    except Exception as e:
                        log(f"Network error claiming next cell ({e}); retrying in 15s...")
                        time.sleep(15)
                        continue

                    if not job:
                        if args.forever:
                            log("Queue currently empty. Waiting 60s for new/reset cells...")
                            time.sleep(60)
                            continue
                        log("No more pending cells to claim from CRM. All done!")
                        break

                    log(f"--- [{idx}] Claimed {job['upazilaKey']} (worker={worker_name}) ---")
                    try:
                        active_page = ensure_page()
                        status = run_cell(job, active_page)
                        cells_since_launch += 1
                        if status == "blocked":
                            log("Stopped cleanly due to anti-bot/CAPTCHA guard.")
                            break
                    except Exception as e:
                        log(f"FAILED {job['upazilaKey']}: {e}")
                        try:
                            mark_job(job["upazilaKey"], "failed", str(e)[:300])
                        except Exception:
                            pass
                        # Recycle browser in case Chrome crashed
                        ensure_page(force_restart=True)

                    if not STOP_REQUESTED and idx < max_cells:
                        time.sleep(random.uniform(1.5, 3.0))
            else:
                for idx, job in enumerate(jobs, start=1):
                    if STOP_REQUESTED:
                        break
                    log(f"--- [{idx}/{len(jobs)}] {job['upazilaKey']} ---")
                    try:
                        active_page = ensure_page()
                        status = run_cell(job, active_page)
                        cells_since_launch += 1
                        if status == "blocked":
                            log("Stopped cleanly due to anti-bot/CAPTCHA guard.")
                            break
                    except Exception as e:
                        log(f"FAILED {job['upazilaKey']}: {e}")
                        try:
                            mark_job(job["upazilaKey"], "failed", str(e)[:300])
                        except Exception:
                            pass
                        ensure_page(force_restart=True)
                    if idx < len(jobs) and not STOP_REQUESTED:
                        time.sleep(random.uniform(1.5, 3.0))
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    if args.engine == "serper":
        iterate_jobs(None)
    else:
        with sync_playwright() as p:
            iterate_jobs(p)

    if args.sync_vault and total_new_added > 0 and not STOP_REQUESTED:
        log("Syncing Hot leads to Excel & Obsidian Vault...")
        try:
            requests.post(f"{crm_base}/api/scrape/jobs", json={"action": "sync_vault"}, headers=api_headers, timeout=120)
        except Exception as e:
            log(f"Sync skipped (CRM server offline or error): {e}")

    log(f"Batch complete! Scanned={total_found} | Newly added to MongoDB={total_new_added}")


if __name__ == "__main__":
    main()
