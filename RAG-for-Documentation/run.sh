#!/usr/bin/env bash
# Convenience wrapper: ./run.sh [command]   (e.g. ./run.sh ingest)
cd "$(dirname "$0")"
exec .venv/bin/python main.py "$@"
