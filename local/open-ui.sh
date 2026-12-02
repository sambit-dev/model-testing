#!/usr/bin/env bash
# Deploys Open WebUI into the local cluster and opens it at http://localhost:3000.
# Keep this running; Ctrl-C stops the port-forward (the UI stays deployed).
set -euo pipefail
cd "$(dirname "$0")/.."
K="kubectl --context kind-llm-local -n llm"

$K create secret generic vllm-secrets \
  --from-literal=VLLM_API_KEY="$(cat local/.api-key)" \
  --dry-run=client -o yaml | $K apply -f -
$K apply -f k8s/local/open-webui.yaml

echo ">> Waiting for Open WebUI (first run pulls a ~2 GB image)..."
$K rollout status deploy/open-webui --timeout=15m

echo ">> Open http://localhost:3000"
(sleep 2; open http://localhost:3000) &
exec $K port-forward svc/open-webui 3000:80
