#!/bin/bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

# Run 20 postcode cells per scheduled batch across Food & Retail keywords directly into MongoDB
/usr/bin/python3 "$ROOT_DIR/scraper/upazila_restaurant_scraper.py" \
  --direct-mongo \
  --grid-mode postcode \
  --engine playwright_xhr \
  --keywords "restaurant,biryani,cafe,fast food,sweet shop,bakery,general store,supermarket" \
  --limit 20 \
  --max-results 80 \
  --headless \
  >> "$ROOT_DIR/scraper/scraper.log" 2>&1
