#!/usr/bin/env bash
# Port-forwards the LiteLLM and Langfuse UIs to this Mac. Ctrl-C stops both.
#   LiteLLM  http://localhost:4000/ui  (also the OpenAI API at http://localhost:4000/v1)
#            login: admin / local/.secrets/litellm-master-key
#   Langfuse http://localhost:3001
#            login: admin@localhost.local / local/.secrets/langfuse-admin-password
set -euo pipefail
cd "$(dirname "$0")/.."
K="kubectl --context kind-llm-local"

$K -n llm port-forward svc/litellm 4000:4000 &
$K -n langfuse port-forward svc/langfuse-web 3001:3000 &
trap 'kill $(jobs -p) 2>/dev/null' EXIT
(sleep 2; open http://localhost:3001; open http://localhost:4000/ui) &
wait
