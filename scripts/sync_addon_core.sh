#!/bin/bash
# Vendor core/ into ski-mcp-scraper-addon/core/.
#
# HA Supervisor builds each add-on using its own folder as the Docker build
# context root, so the add-on's Dockerfile can't COPY from the repo root's
# core/ directly — a vendored copy has to live inside the add-on folder.
# Run this after any change to core/.
set -euo pipefail
cd "$(dirname "$0")/.."

rsync -a --delete core/ ski-mcp-scraper-addon/core/
echo "Synced core/ -> ski-mcp-scraper-addon/core/"
