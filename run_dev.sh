#!/bin/bash
# FinGraph UI dev server with auto-reload: restarts on any .py change.
# Same environment as run_server.sh.
cd "${FINGRAPH_HOME:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}" || exit 1
set -a
source .env 2>/dev/null || true
set +a
export FINGRAPH_DEV_LOGIN=1
exec python tools/dev_server.py "$@"
