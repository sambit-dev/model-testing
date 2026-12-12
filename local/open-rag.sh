#!/usr/bin/env bash
# Opens the RAG service's upload/search page at http://localhost:3002 (API key: local/.secrets/rag-api-key).
# Keep running; Ctrl-C stops the port-forward.
set -euo pipefail
cd "$(dirname "$0")/.."
echo ">> API key for the page: $(pwd)/local/.secrets/rag-api-key"
(sleep 2; open http://localhost:3002) &
exec kubectl --context kind-llm-local -n llm port-forward svc/rag-api 3002:8000
