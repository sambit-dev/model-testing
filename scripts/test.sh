#!/usr/bin/env bash
# Smoke test against the OpenAI-compatible API.
# Uses a port-forward by default; set BASE_URL=http://<lb-ip> to hit the load balancer.
set -euo pipefail
NS=llm
LOCAL_KEY="$(dirname "$0")/../local/.api-key"
MODEL="${MODEL:-qwen3.5-9b}"
if [[ -n "${VLLM_API_KEY:-}" ]]; then API_KEY="$VLLM_API_KEY"
elif [[ -s "$LOCAL_KEY" ]]; then API_KEY="$(cat "$LOCAL_KEY")"
else API_KEY="$(kubectl -n $NS get secret vllm-secrets -o jsonpath='{.data.VLLM_API_KEY}' | base64 -d)"
fi

if [[ -z "${BASE_URL:-}" ]]; then
  kubectl -n "$NS" port-forward svc/vllm-qwen35-9b 8000:8000 >/dev/null 2>&1 &
  PF=$!; trap 'kill $PF' EXIT; sleep 3
  BASE_URL="http://localhost:8000"
fi

echo ">> /v1/models"
curl -sf "$BASE_URL/v1/models" -H "Authorization: Bearer $API_KEY"; echo

echo ">> /v1/chat/completions"
curl -sf "$BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{
    "model": "'"$MODEL"'",
    "messages": [{"role": "user", "content": "In one sentence, what is Kubernetes?"}],
    "max_tokens": 512,
    "temperature": 0.7
  }'; echo
