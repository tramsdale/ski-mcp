#!/bin/bash
# Build + deploy the scraper Lambda (SAM, container image).
# Reads SNOW_USER/SNOW_PASS from .env.deploy (gitignored) so real
# credentials never land in a tracked file.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env.deploy ]; then
  echo "Missing .env.deploy - copy .env.deploy.example and fill in your real credentials." >&2
  exit 1
fi
source .env.deploy

sam build
sam deploy \
  --parameter-overrides "SnowUser=${SNOW_USER}" "SnowPass=${SNOW_PASS}" \
  --no-confirm-changeset
