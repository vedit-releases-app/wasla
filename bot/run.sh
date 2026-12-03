#!/bin/sh
# misho exits on its own after MISHO_RUN_SECS, so keep it coming back.
cd "$(dirname "$0")"
while true; do
  python3 misho.py
  echo "misho exited at $(date -u +%H:%M:%S), restarting in 3s"
  sleep 3
done
