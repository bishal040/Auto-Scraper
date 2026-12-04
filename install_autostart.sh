#!/bin/bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST_NAME="com.jobhunt.autoscraper.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/$PLIST_NAME"

if [ "${1:-install}" = "uninstall" ]; then
  launchctl unload "$PLIST_DEST" 2>/dev/null || true
  rm -f "$PLIST_DEST"
  echo "Auto-scraper LaunchAgent uninstalled."
  exit 0
fi

chmod +x "$ROOT_DIR/scraper/run_batch.sh"
mkdir -p "$HOME/Library/LaunchAgents"

cat > "$PLIST_DEST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.jobhunt.autoscraper</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$ROOT_DIR/scraper/run_batch.sh</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$ROOT_DIR</string>
  <key>StartInterval</key>
  <integer>7200</integer>
  <key>RunAtLoad</key>
  <false/>
  <key>StandardOutPath</key>
  <string>$ROOT_DIR/scraper/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>$ROOT_DIR/scraper/launchd.err.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST_DEST" 2>/dev/null || true
launchctl load "$PLIST_DEST"
echo "Installed & loaded LaunchAgent: $PLIST_DEST (runs every 2 hours)."
echo "To stop/uninstall later: bash scraper/install_autostart.sh uninstall"
