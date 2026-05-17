#!/bin/bash
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$DIR/venv"
PLIST="$HOME/Library/LaunchAgents/com.user.controlc.plist"

echo "→ Creating virtual environment..."
python3 -m venv "$VENV"
"$VENV/bin/pip" install -q rumps pyperclip

echo "→ Creating LaunchAgent (auto-start on login)..."
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.user.controlc</string>
    <key>ProgramArguments</key>
    <array>
        <string>$VENV/bin/python</string>
        <string>$DIR/clipboard_manager.py</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardErrorPath</key>
    <string>$DIR/controlc.log</string>
    <key>StandardOutPath</key>
    <string>$DIR/controlc.log</string>
</dict>
</plist>
EOF

chmod 644 "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

echo "✅ Control+C is running! Look for 'C' in your menu bar."
