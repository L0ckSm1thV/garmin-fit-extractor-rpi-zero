#!/usr/bin/env bash
set -eu
exec .venv/bin/uvicorn garmin_node.api:app --host 127.0.0.1 --port 8088 --workers 1
