#!/bin/zsh
# Polls the macOS permissions until all are granted (or ~3 minutes pass), then prints the full report.
cd "$(dirname "$0")/.." || exit 1
for i in $(seq 1 20); do
  if uv run python -c "from jarvis.permissions import status; import sys; sys.exit(0 if all(p['ok'] for p in status()) else 1)" 2>/dev/null; then
    echo "ALL_PERMISSIONS_OK"
    break
  fi
  echo "en attente de la case Accessibilite ($i/20)..."
  sleep 8
done
uv run edwin permissions
