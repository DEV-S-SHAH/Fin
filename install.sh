#!/usr/bin/env bash
# One-time install on this computer: Python packages, the local HydraDB node, the sample graph.
# Needs Python 3.13 and Docker. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")"

command -v python3.13 >/dev/null || { echo "Python 3.13 is required: https://www.python.org/downloads/" >&2; exit 1; }
command -v docker >/dev/null || { echo "Docker is required: https://docs.docker.com/get-docker/" >&2; exit 1; }

[ -d .venv ] || python3.13 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
[ -f .env ] || (umask 077; cp .env.example .env)
set -a; source .env; set +a
./run_hydradb.sh
.venv/bin/python -m sandbox_engine --reset
echo
echo "Installed. Start the app with ./run_server.sh, then open http://127.0.0.1:9100"
