#!/usr/bin/env bash
# Build the container image for Azure Container Apps.
#
# The build context is the patched NLWeb clone (`nlweb/`), not this repository:
# the image ships the vector store that `ingest/refresh.sh` populated, so no data
# loading happens in the cloud.
#
# Usage:
#   ACR=<registry-name> ./deploy/build.sh          # build in Azure Container Registry
#   ./deploy/build.sh                              # build locally with docker
#
# Environment:
#   ACR       Container registry name. Unset builds locally instead.
#   IMAGE     Image repository name (default: nlweb-azres).
#   TAG       Image tag (default: v1).
#   CONTEXT   Path to the NLWeb clone (default: <repo>/nlweb).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${IMAGE:-nlweb-azres}"
TAG="${TAG:-v1}"
CONTEXT="${CONTEXT:-$ROOT/nlweb}"
DOCKERFILE="$ROOT/deploy/Dockerfile"
DB_DIR="$CONTEXT/AskAgent/data/db"

if [[ ! -d "$CONTEXT" ]]; then
    echo "NLWeb clone not found at $CONTEXT. Clone it and apply deploy/nlweb-config.patch first." >&2
    exit 1
fi

# Without the vector store the deployed container answers every query with nothing,
# and the failure only shows up after the image is live.
if [[ ! -d "$DB_DIR" ]] || [[ -z "$(ls -A "$DB_DIR" 2>/dev/null)" ]]; then
    echo "Vector store $DB_DIR is missing or empty. Run ./ingest/refresh.sh before building." >&2
    exit 1
fi

# The local store is single-writer; a lock left by a running server would be copied
# into the image and stop the container from opening it.
if [[ -f "$DB_DIR/.lock" ]] && pgrep -f "app-aiohttp.py" > /dev/null; then
    echo "NLWeb server is running and holds the Qdrant lock. Stop it first:" >&2
    echo "  pkill -f app-aiohttp.py" >&2
    exit 1
fi

if [[ -n "${ACR:-}" ]]; then
    echo "Building $IMAGE:$TAG in registry $ACR from $CONTEXT"
    az acr build -r "$ACR" -t "$IMAGE:$TAG" -f "$DOCKERFILE" "$CONTEXT"
    echo "Pushed $ACR.azurecr.io/$IMAGE:$TAG"
else
    echo "ACR is not set; building $IMAGE:$TAG locally from $CONTEXT"
    docker build -t "$IMAGE:$TAG" -f "$DOCKERFILE" "$CONTEXT"
    echo "Built $IMAGE:$TAG"
fi
