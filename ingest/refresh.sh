#!/usr/bin/env bash
# Re-export both sites (Azure resources + Azure Portal docs) and reload them into
# the NLWeb vector DB.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RESOURCE_SITE="${NLWEB_RESOURCE_SITE:-azure-resources}"
DOCS_SITE="${NLWEB_DOCS_SITE:-azure-portal-docs}"
DOCS_LOCALE="${NLWEB_DOCS_LOCALE:-ja-jp}"
CHANGE_DAYS="${NLWEB_CHANGE_DAYS:-14}"

# The local Qdrant store is single-writer; db_load fails while the server holds it.
if pgrep -f "app-aiohttp.py" > /dev/null; then
    echo "NLWeb server is running and holds the Qdrant lock. Stop it first:" >&2
    echo "  pkill -f app-aiohttp.py" >&2
    exit 1
fi

source "$ROOT/nlweb/.venv/bin/activate"

python "$ROOT/ingest/azure_resources_to_schema.py" \
    --output "$ROOT/data/azure_resources.txt" --include-containers

python "$ROOT/ingest/azure_insights_to_schema.py" \
    --output-dir "$ROOT/data" --days "$CHANGE_DAYS"

python "$ROOT/ingest/learn_docs_to_schema.py" \
    --output "$ROOT/data/azure_portal_docs.txt" --locale "$DOCS_LOCALE"

cd "$ROOT/nlweb/AskAgent/python"
load() {
    python -m data_loading.db_load "$ROOT/data/$1" "$2" \
        --delete-site --force-recompute --batch-size 25
}

load azure_resources.txt "$RESOURCE_SITE"
load azure_advisor.txt azure-advisor
load azure_security.txt azure-security
load azure_changes.txt azure-changes
load azure_portal_docs.txt "$DOCS_SITE"

echo "Reloaded sites: $RESOURCE_SITE, azure-advisor, azure-security, azure-changes, $DOCS_SITE."
