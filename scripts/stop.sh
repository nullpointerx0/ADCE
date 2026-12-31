#!/usr/bin/env bash
# Stop the ADCE demonstration (Linux and macOS). Containers, volumes, keys and data are kept.
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
exec docker compose --profile tools stop
