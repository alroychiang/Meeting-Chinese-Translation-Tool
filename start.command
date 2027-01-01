#!/bin/zsh
# Double-click in Finder to start the meeting translator.
cd "$(dirname "$0")"
# If an older copy is still running, close it so the newest version starts.
old=$(lsof -ti tcp:8765 -sTCP:LISTEN 2>/dev/null)
if [ -n "$old" ] && ps -o command= -p $old | grep -q meeting-translator; then
  echo "Closing the copy that was already running…"
  kill $old; sleep 1
fi
exec /opt/homebrew/bin/uv run meeting-translator "$@"
