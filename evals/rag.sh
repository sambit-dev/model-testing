#!/usr/bin/env bash
# RAG evals for the chatbot's document search; writes results/<timestamp>-rag/rag_summary.md.
#   ./evals/rag.sh [--limit N] [--skip-chatbot]
# Needs the model (local/start-model.sh), the RAG service (local/deploy-rag.sh) and Open WebUI.
# Starts the port-forwards it needs (rag-api :3002, Open WebUI :3000, LiteLLM :4000) if they're not up.
# Indexes the test corpus into the knowledge base (replacing earlier eval copies; it stays afterwards).
set -euo pipefail
cd "$(dirname "$0")"
K="kubectl --context kind-llm-local -n llm"

curl -sf -o /dev/null --max-time 5 http://localhost:8000/health || { echo "Model not running: local/start-model.sh"; exit 1; }
PIDS=()
fwd() {  # svc local-port remote-port probe-path
  curl -s -o /dev/null --max-time 3 "http://localhost:$2$4" && return
  $K port-forward "svc/$1" "$2:$3" >/dev/null 2>&1 & PIDS+=($!)
  for _ in $(seq 20); do curl -s -o /dev/null --max-time 2 "http://localhost:$2$4" && return; sleep 1; done
  echo "port-forward $1 failed"; exit 1
}
trap '[[ ${#PIDS[@]} -gt 0 ]] && kill "${PIDS[@]}" 2>/dev/null || true' EXIT
fwd rag-api 3002 8000 /healthz
fwd open-webui 3000 80 /health
fwd litellm 4000 4000 /health/liveliness

caffeinate -i -w $$ &
OUT="results/$(date +%Y%m%d-%H%M)-rag"
~/.local/bin/uv run python rag_eval.py --out "$OUT" "$@"
echo ">> done: evals/$OUT/rag_summary.md"
