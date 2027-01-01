#!/bin/zsh
# Double-click in Finder to stop the meeting translator (turns the mic off).
pid=$(lsof -ti tcp:8765 -sTCP:LISTEN 2>/dev/null)
if [ -n "$pid" ] && ps -o command= -p $pid | grep -q meeting-translator; then
  kill $pid && echo "Meeting translator stopped. Mic is off."
else
  echo "Meeting translator wasn't running."
fi
