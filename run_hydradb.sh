#!/usr/bin/env bash
# Start the local HydraDB node (needs Docker). The graph stays on this computer,
# under $FINGRAPH_DATA_DIR/hydradb (default ./data/hydradb).
set -euo pipefail
cd "$(dirname "$0")"

image=ghcr.io/hydra-db/hydradb:0.6.0
name=fingraph-hydradb
data="${FINGRAPH_DATA_DIR:-./data}"

docker info >/dev/null 2>&1 || { echo "Docker is not running. Install or start Docker, then run this again." >&2; exit 1; }
mkdir -p "$data/hydradb/store"
dir="$(cd "$data/hydradb" && pwd)"
if [ ! -s "$dir/auth-token" ]; then
  (umask 077; od -An -N32 -tx1 /dev/urandom | tr -d ' \n' > "$dir/auth-token")
fi

# A container left from another folder would serve that folder's data.
mounted="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$name" 2>/dev/null || true)"
case "$mounted" in
  ""|*"$dir/store") ;;
  *) docker rm -f "$name" >/dev/null ;;
esac

if ! docker start "$name" >/dev/null 2>&1; then
  # On Linux the mounts keep their owner, so the node runs as that user.
  user=()
  [ "$(uname -s)" = Linux ] && user=(--user "$(id -u):$(id -g)")
  # Ports are published on this computer only; traffic is not encrypted.
  docker run -d --name "$name" --restart unless-stopped ${user[@]+"${user[@]}"} \
    -p 127.0.0.1:7687:7687 -p 127.0.0.1:8443:8443 -p 127.0.0.1:9090:9090 \
    -v "$dir/store:/data" -v "$dir/auth-token:/run/secrets/auth-token:ro" \
    -e CLOUD_PROVIDER=local -e LOCAL_PATH=/data \
    -e GRAPH_NAMESPACE=default -e GRAPH_ID=default \
    -e GRAPH_CELL_ID=cell-0 -e GRAPH_CELLS=cell-0 -e GRAPH_NODE_ID=node-0 \
    -e GRAPH_ADVERTISED_BOLT_ADDR=127.0.0.1:7687 \
    -e GRAPH_BOLT_NODE_ADDRESSES=node-0=127.0.0.1:7687 \
    -e GRAPH_AUTH_TOKEN_FILE=/run/secrets/auth-token -e GRAPH_ALLOW_PLAINTEXT=true \
    "$image" >/dev/null
fi
for _ in $(seq 90); do
  curl -fsS http://127.0.0.1:9090/readyz >/dev/null 2>&1 && { echo "HydraDB ready."; exit 0; }
  sleep 1
done
echo "HydraDB did not become ready; see: docker logs $name" >&2
exit 1
