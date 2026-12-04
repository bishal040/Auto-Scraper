#!/bin/bash
set -u

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

INTERVAL_SECONDS="${INTERVAL_SECONDS:-60}" # short 60s cooldown between batches

echo "=== Starting Continuous Auto-Scraper Loop (every ${INTERVAL_SECONDS}s) ===" >> "$ROOT_DIR/scraper/scraper.log"

while true; do
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting scheduled 20-postcode batch..." >> "$ROOT_DIR/scraper/scraper.log"
  bash "$ROOT_DIR/scraper/run_batch.sh"
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Batch finished. Sleeping ${INTERVAL_SECONDS}s..." >> "$ROOT_DIR/scraper/scraper.log"
  sleep "$INTERVAL_SECONDS"
done
