#!/bin/bash
# Deploy the MCP Flask app via Zappa. Uses a dedicated .venv-server so the
# Playwright/bs4/lxml deps (only needed by the scraper Lambda) never get
# bundled into this Lambda's zip.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv-server ]; then
  uv venv .venv-server --python 3.12
  uv pip install --python .venv-server -e . --group server
fi

source .venv-server/bin/activate
if zappa status production >/dev/null 2>&1; then
  zappa update production
else
  zappa deploy production
fi
