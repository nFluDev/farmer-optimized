#!/bin/bash
cd "$(dirname "$0")"
TARGET_PORT="${PORT:-5555}"
echo "Farmer Reborn başlatılıyor (Port: $TARGET_PORT)..."
python3 server.py "$TARGET_PORT"
