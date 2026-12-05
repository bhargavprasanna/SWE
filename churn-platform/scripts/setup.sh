#!/usr/bin/env bash
# One-time setup for macOS / Linux
set -e
cd "$(dirname "$0")/.."
python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements-dev.txt
[ -f backend/.env ] || cp backend/.env.example backend/.env
echo; echo "Setup done. Edit backend/.env and add GROQ_API_KEY, then run: ./scripts/start.sh"
