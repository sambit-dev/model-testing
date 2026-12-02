#!/usr/bin/env bash
# Deploys vLLM serving Qwen3.5-9B to the current kube context.
# Usage: VLLM_API_KEY=... [HF_TOKEN=...] ./scripts/deploy.sh
set -euo pipefail
cd "$(dirname "$0")/.."

NS=llm
VLLM_API_KEY="${VLLM_API_KEY:-$(openssl rand -hex 24)}"

kubectl apply -f k8s/vllm/namespace.yaml

echo ">> Secret vllm-secrets"
kubectl -n "$NS" create secret generic vllm-secrets \
  --from-literal=VLLM_API_KEY="$VLLM_API_KEY" \
  ${HF_TOKEN:+--from-literal=HF_TOKEN="$HF_TOKEN"} \
  --dry-run=client -o yaml | kubectl apply -f -

echo ">> Manifests"
kubectl apply -k k8s/vllm

echo ">> Waiting for vLLM to become ready (first run downloads ~20 GB)..."
kubectl -n "$NS" rollout status deploy/vllm-qwen35-9b --timeout=40m

echo ">> Load balancer address:"
kubectl -n "$NS" get svc vllm-qwen35-9b-lb -o jsonpath='{.status.loadBalancer.ingress[0].ip}'; echo
echo "API key: $VLLM_API_KEY"
echo "Run ./scripts/test.sh to send a test request."
