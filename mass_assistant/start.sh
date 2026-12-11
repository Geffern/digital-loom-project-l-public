#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
uv run python -X utf8 -m langgraph_cli dev --host 127.0.0.1 --no-browser "$@"
