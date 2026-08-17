#!/usr/bin/env bash
# Re-export Azure resources from Resource Graph and reload them into the NLWeb vector DB.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SITE="${NLWEB_SITE:-azure-resources}"
OUT="$ROOT/data/azure_resources.txt"

source "$ROOT/nlweb/.venv/bin/activate"

python "$ROOT/ingest/azure_resources_to_schema.py" --output "$OUT" --include-containers "$@"

cd "$ROOT/nlweb/AskAgent/python"
python -m data_loading.db_load "$OUT" "$SITE" --delete-site --force-recompute --batch-size 25

echo "Reloaded site '$SITE'."
