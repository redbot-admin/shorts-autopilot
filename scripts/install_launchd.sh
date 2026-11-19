#!/bin/sh
# Mac only. Schedule a channel's daily job (or the dashboard job) with launchd.
#   sh scripts/install_launchd.sh <channel-key>     # runs `run.py <key> daily` at 6:15 AM and 4:15 PM
#   sh scripts/install_launchd.sh stats             # rebuilds the dashboard every 3 hours
#   sh scripts/install_launchd.sh --remove <key|stats>
set -eu
REPO=$(cd "$(dirname "$0")/.." && pwd)
AGENTS="$HOME/Library/LaunchAgents"
mkdir -p "$AGENTS"
if [ "${1:-}" = "--remove" ]; then
  KEY=${2:?usage: install_launchd.sh --remove <key|stats>}
  PL="$AGENTS/local.shorts-autopilot.$KEY.plist"
  launchctl bootout "gui/$(id -u)" "$PL" 2>/dev/null || true
  rm -f "$PL"; echo "removed $PL"; exit 0
fi
KEY=${1:?usage: install_launchd.sh <channel-key|stats>}
if [ "$KEY" = "stats" ]; then
  TPL="$REPO/scripts/launchd/stats.plist.template"; mkdir -p "$REPO/logs"
else
  [ -f "$REPO/channels/$KEY/config.json" ] || { echo "no channels/$KEY/config.json"; exit 1; }
  TPL="$REPO/scripts/launchd/channel-daily.plist.template"; mkdir -p "$REPO/channels/$KEY/logs"
fi
PL="$AGENTS/local.shorts-autopilot.$KEY.plist"
sed -e "s#__REPO__#$REPO#g" -e "s#__KEY__#$KEY#g" "$TPL" > "$PL"
launchctl bootout "gui/$(id -u)" "$PL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PL"
echo "scheduled: $PL"
