#!/bin/zsh
# Double-click to start E.D.W.I.N. (web interface + assistant).
cd "$(dirname "$0")" || exit 1
exec uv run edwin
