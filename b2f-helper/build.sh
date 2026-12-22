#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
command -v go >/dev/null || { echo "Go 1.26 or newer is required to build the B2F helper." >&2; exit 1; }
CGO_ENABLED=0 GOTOOLCHAIN=auto go build -mod=vendor -o packetpost-b2f .
echo "Built $(pwd)/packetpost-b2f"
