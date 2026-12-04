#!/usr/bin/env python3
"""
Direct MongoDB ingestion & queue helper for 200k+ lead scale.
Reads MONGODB_URI from crm/.env.local (with local fallback), performs O(batch)
indexed deduplication, and atomically allocates BD-XXXXX globalIds.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pymongo import MongoClient, ReturnDocument

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_LOCAL = BASE_DIR / "crm" / ".env.local"
GEO_JSON = BASE_DIR / "crm" / "src" / "data" / "bangladesh-geo.json"

DIVISION_MAP = {
    "Dhaka": ["Dhaka", "Gazipur", "Narayanganj", "Faridpur", "Tangail", "Narsingdi", "Munshiganj", "Manikganj", "Rajbari", "Shariatpur", "Gopalganj", "Kishoreganj", "Madaripur"],
    "Chattogram": ["Chattogram", "Comilla", "Brahmanbaria", "Feni", "Noakhali", "Lakshmipur", "Chandpur", "Coxs_Bazar", "Bandarban", "Khagrachhari", "Rangamati"],
    "Rajshahi": ["Rajshahi", "Bogra", "Pabna", "Sirajganj", "Naogaon", "Natore", "Chapainawabganj", "Joypurhat"],
    "Khulna": ["Khulna", "Jessore", "Satkhira", "Kushtia", "Jhenaidah", "Chuadanga", "Meherpur", "Bagerhat", "Magura", "Narail"],
    "Barishal": ["Barishal", "Barguna", "Bhola", "Patuakhali", "Pirojpur", "Jhalokati"],
    "Sylhet": ["Sylhet", "Moulvibazar", "Habiganj", "Sunamganj"],
    "Rangpur": ["Rangpur", "Dinajpur", "Kurigram", "Gaibandha", "Nilphamari", "Lalmonirhat", "Thakurgaon", "Panchagarh"],
    "Mymensingh": ["Mymensingh", "Jamalpur", "Netrokona", "Sherpur"],
}

CATEGORY_KEYWORDS = {
    "General Store": [
        "general store", "grocery", "supermarket", "super shop", "supershop",
        "departmental", "convenience", "daily shopping", "variety store",
        "mudi", "shwapno", "meena bazar", "agora", "unimart", "pharmacy",
    ],
    "Sweet Shop": [
        "sweet", "mishti", "misti", "mithai", "bakery", "confectionery",
        "cake", "pastry", "dessert", "ice cream", "ice-cream", "candy",
        "chocolate", "monda", "doi", "yogurt", "baker", "faluda", "lassi",
        "dairy", "cream", "rasgulla", "rosogolla", "chomchom", "sandesh",
    ],
    "Restaurants": [
        "restaurant", "restora", "hotel", "cafe", "coffee", "fast food",
        "biryani", "biriyani", "kebab", "kabab", "burger", "pizza",
        "bistro", "dining", "kitchen", "canteen", "grill", "fried chicken",
        "chowmein", "dhaba", "food", "shawarma", "chinese", "snack",
    ],
}


def get_mongo_uri() -> str:
    default_uri = "mongodb://127.0.0.1:27017/bangladesh_crm"
    if ENV_LOCAL.exists():
        for line in ENV_LOCAL.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("MONGODB_URI="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return default_uri


def get_db():
    uri = get_mongo_uri()
    try:
        client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        client.admin.command("ping")
    except Exception:
        client = MongoClient("mongodb://127.0.0.1:27017/bangladesh_crm", serverSelectionTimeoutMS=5000)
    db = client.get_default_database()
    if db is None:
        db = client["bangladesh_crm"]
    return db


def norm_text(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def norm_phone(s: str) -> str:
    digits = re.sub(r"[^\d]", "", s or "")
    return digits[-10:] if len(digits) >= 10 else digits


def clean_phone(raw: str) -> str:
    if not raw:
        return ""
    cleaned = raw.strip()
    if cleaned.lower() in {"none", "not found", "n/a", "—", "-"}:
        return ""
    m = re.search(
        r"(\+?880\s?[\d\s-]+|\b01[3-9]\d{2}[-\s]?\d{6}\b|\b02[-\s]?\d{7,8}\b|\b096\d{2}[-\s]?\d{6}\b)",
        cleaned,
    )
    target = m.group(1) if m else cleaned
    digits = re.sub(r"[^\d]", "", target)
    if digits.startswith("880"):
        digits = digits[3:]
    elif digits.startswith("88"):
        digits = digits[2:]
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits.startswith("1"):
        return f"+880 {digits[:4]}-{digits[4:]}"
    return cleaned


def normalize_district(district: str) -> str:
    if not district:
        return "Dhaka"
    cleaned = re.sub(r"['’]", "", district.strip())
    norm = re.sub(r"[\s_-]", "", cleaned.lower())
    for dists in DIVISION_MAP.values():
        for d in dists:
            if re.sub(r"[\s_-]", "", d.lower()) == norm:
                return d
    return re.sub(r"\s+", "_", cleaned)


def find_division(district: str) -> str:
    norm = re.sub(r"[\s_'-]", "", (district or "").lower())
    for div, dists in DIVISION_MAP.items():
        if any(re.sub(r"[\s_'-]", "", d.lower()) == norm for d in dists):
            return div
    return "Dhaka"


def classify_category(name: str, raw_cat: str = "", address: str = "") -> str:
    text = f"{name} {raw_cat} {address}".lower()
    for cat, kws in CATEGORY_KEYWORDS.items():
        if any(kw in text for kw in kws):
            return cat
    return "Other Store"


def ensure_indexes_and_backfill(db):
    leads = db["leads"]
    leads.create_index("placeId")
    leads.create_index("phoneNorm")
    leads.create_index([("district", 1), ("nameNorm", 1)])
    leads.create_index("postcode")
    leads.create_index("source")

    # One-time fast backfill for older leads missing phoneNorm/nameNorm
    missing = list(
        leads.find(
            {"$or": [{"nameNorm": {"$exists": False}}, {"nameNorm": ""}]},
            {"_id": 1, "name": 1, "phone": 1},
        ).limit(2000)
    )
    if missing:
        from pymongo import UpdateOne

        ops = []
        for doc in missing:
            nn = norm_text(doc.get("name", ""))
            pn = norm_phone(doc.get("phone", ""))
            ops.append(UpdateOne({"_id": doc["_id"]}, {"$set": {"nameNorm": nn, "phoneNorm": pn}}))
        if ops:
            leads.bulk_write(ops, ordered=False)


def allocate_global_id_range(db, count: int) -> int:
    if count <= 0:
        return 0
    counters = db["counters"]
    if not counters.find_one({"_id": "lead_global_id"}):
        top = db["leads"].find({"globalId": {"$regex": r"^BD-\d+$"}}, {"globalId": 1}).sort("globalId", -1).limit(20)
        max_num = 935
        for doc in top:
            m = re.match(r"BD-(\d+)", doc.get("globalId", ""), re.I)
            if m:
                max_num = max(max_num, int(m.group(1)))
        counters.update_one({"_id": "lead_global_id"}, {"$setOnInsert": {"seq": max_num}}, upsert=True)

    updated = counters.find_one_and_update(
        {"_id": "lead_global_id"},
        {"$inc": {"seq": count}},
        return_document=ReturnDocument.AFTER,
    )
    end_seq = updated["seq"]
    return end_seq - count + 1


def ingest_leads_direct(
    db,
    raw_leads: List[Dict[str, Any]],
    default_upazila: str = "",
    default_postcode: str = "",
    default_district: str = "Dhaka",
    default_division: str = "",
    source: str = "auto_map_scraper",
    source_query: str = "",
) -> Tuple[int, int]:
    """Insert deduplicated leads directly into MongoDB. Returns (added, duplicates)."""
    ensure_indexes_and_backfill(db)
    leads_col = db["leads"]

    norm_dist = normalize_district(default_district)
    resolved_div = default_division or find_division(norm_dist)

    batch_place_ids = set()
    batch_phone_norms = set()
    batch_raw_phones = set()
    batch_name_norms = set()
    batch_districts = set()
    prepared = []

    for raw in raw_leads:
        clean_name = (raw.get("name") or "").strip()
        if len(clean_name) < 2:
            continue

        lead_dist = normalize_district(raw.get("district") or norm_dist)
        lead_div = raw.get("division") or resolved_div or find_division(lead_dist)
        lead_upazila = (raw.get("upazila") or default_upazila or "").strip()
        lead_postcode = str(raw.get("postcode") or default_postcode or "").strip()
        cleaned_phone = clean_phone(raw.get("phone") or "")
        p_norm = norm_phone(cleaned_phone) if cleaned_phone else ""
        n_norm = norm_text(clean_name)
        place_id = (raw.get("placeId") or "").strip()

        if place_id:
            batch_place_ids.add(place_id)
        if len(p_norm) >= 7:
            batch_phone_norms.add(p_norm)
        if cleaned_phone:
            batch_raw_phones.add(cleaned_phone)
        if n_norm:
            batch_name_norms.add(n_norm)
        batch_districts.add(lead_dist)

        prepared.append({
            "raw": raw,
            "clean_name": clean_name,
            "name_norm": n_norm,
            "lead_dist": lead_dist,
            "lead_div": lead_div,
            "lead_upazila": lead_upazila,
            "lead_postcode": lead_postcode,
            "cleaned_phone": cleaned_phone,
            "phone_norm": p_norm,
            "place_id": place_id,
        })

    if not prepared:
        return (0, 0)

    or_conds = []
    if batch_place_ids:
        or_conds.append({"placeId": {"$in": list(batch_place_ids)}})
    if batch_phone_norms:
        or_conds.append({"phoneNorm": {"$in": list(batch_phone_norms)}})
    if batch_raw_phones:
        or_conds.append({"phone": {"$in": list(batch_raw_phones)}})
    if batch_name_norms and batch_districts:
        or_conds.append({"district": {"$in": list(batch_districts)}, "nameNorm": {"$in": list(batch_name_norms)}})

    existing_place_ids = set()
    existing_phones = set()
    existing_dist_names = set()

    if or_conds:
        for ex in leads_col.find(
            {"$or": or_conds},
            {"placeId": 1, "phoneNorm": 1, "phone": 1, "nameNorm": 1, "name": 1, "district": 1},
        ):
            if ex.get("placeId"):
                existing_place_ids.add(ex["placeId"].strip().lower())
            pn = ex.get("phoneNorm") or (norm_phone(ex.get("phone", "")) if ex.get("phone") else "")
            if len(pn) >= 7:
                existing_phones.add(pn)
            nn = ex.get("nameNorm") or norm_text(ex.get("name", ""))
            if nn and ex.get("district"):
                existing_dist_names.add(f"{nn}::{norm_text(ex['district'])}")

    now = datetime.now(timezone.utc)
    docs_to_insert = []
    dups = 0

    for item in prepared:
        pid = item["place_id"]
        pn = item["phone_norm"]
        key = f"{item['name_norm']}::{norm_text(item['lead_dist'])}"

        if (
            (pid and pid.lower() in existing_place_ids)
            or (len(pn) >= 7 and pn in existing_phones)
            or (key in existing_dist_names)
        ):
            dups += 1
            continue

        if pid:
            existing_place_ids.add(pid.lower())
        if len(pn) >= 7:
            existing_phones.add(pn)
        existing_dist_names.add(key)

        raw = item["raw"]
        raw_cat = (raw.get("category") or "").strip()
        classified = classify_category(item["clean_name"], raw_cat, raw.get("address") or "")
        if classified == "Other Store" and "restaurant" in raw_cat.lower():
            classified = "Restaurants"

        reviews_str = re.sub(r"[^\d]", "", str(raw.get("reviews") or ""))
        reviews_num = int(reviews_str) if reviews_str else 0
        website = (raw.get("website") or "").strip()
        looks_new = 0 < reviews_num <= 25
        priority = "Hot" if (looks_new or (not website and len(pn) >= 7)) else "Warm"

        notes = " • ".join(
            part
            for part in [
                f"Auto-scraped ({item['lead_upazila']})" if item["lead_upazila"] else "Auto-scraped",
                f"Postcode: {item['lead_postcode']}" if item["lead_postcode"] else "",
                f"Low reviews ({reviews_num}) — likely newer listing" if looks_new else "",
                f"Web: {website}" if website else "",
                raw.get("notes") or "",
            ]
            if part
        )

        docs_to_insert.append({
            "district": item["lead_dist"],
            "division": item["lead_div"],
            "upazila": item["lead_upazila"],
            "postcode": item["lead_postcode"],
            "name": item["clean_name"],
            "nameNorm": item["name_norm"],
            "nameBn": (raw.get("nameBn") or "").strip(),
            "category": classified,
            "subcategory": raw.get("subcategory") or raw_cat,
            "phone": item["cleaned_phone"],
            "phoneNorm": pn,
            "area": (raw.get("area") or item["lead_upazila"] or item["lead_dist"]).strip(),
            "address": (raw.get("address") or "").strip(),
            "mapsUrl": (raw.get("mapsUrl") or "").strip(),
            "placeId": pid,
            "website": website,
            "rating": str(raw.get("rating") or "").strip(),
            "reviews": reviews_str,
            "hasPOS": "No",
            "priority": priority,
            "stage": "⏳ New",
            "assignedTo": "",
            "followUp": "",
            "notes": notes,
            "source": raw.get("source") or source,
            "sourceQuery": raw.get("sourceQuery") or source_query,
            "firstSeenAt": now,
            "createdAt": now,
            "updatedAt": now,
        })

    if docs_to_insert:
        start_id = allocate_global_id_range(db, len(docs_to_insert))
        for idx, doc in enumerate(docs_to_insert):
            doc["globalId"] = f"BD-{str(start_id + idx).zfill(5)}"
        leads_col.insert_many(docs_to_insert, ordered=False)

    return (len(docs_to_insert), dups)
