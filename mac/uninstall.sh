#!/bin/bash
PLIST="$HOME/Library/LaunchAgents/com.user.controlc.plist"
launchctl unload "$PLIST" 2>/dev/null || true
rm -f "$PLIST"
echo "Control+C uninstalled."
