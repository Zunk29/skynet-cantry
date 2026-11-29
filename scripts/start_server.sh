#!/usr/bin/env bash
# Start the backend on a Linux host with Docker Engine and Compose installed.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

if [[ $(uname -s) != Linux ]]; then
    printf '%s\n' 'Run this script on the Linux server.' >&2
    exit 2
fi
if [[ ! -f .env || ! -f .docker.env ]]; then
    printf '%s\n' 'Configure .env and .docker.env as described in docs/docker.md.' >&2
    exit 2
fi

compose=(docker compose --env-file .docker.env)
if [[ ${1:-} == --nvidia && $# == 1 ]]; then
    compose+=(-f compose.yaml -f compose.nvidia.yaml)
elif [[ $# != 0 ]]; then
    printf '%s\n' 'Usage: bash scripts/start_server.sh [--nvidia]' >&2
    exit 2
fi

export SIGNAL_MICROPHONE_CONTROL=0
"${compose[@]}" up --detach --wait db
"${compose[@]}" up --build --detach db-init viewer api stt worker
