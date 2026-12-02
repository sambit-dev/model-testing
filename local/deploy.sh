#!/usr/bin/env bash
# Points the kind cluster's vllm-qwen35-9b Service at the model running on the Mac host.
set -euo pipefail
cd "$(dirname "$0")/.."

CTX=kind-llm-local
NODE=llm-local-control-plane
K="kubectl --context $CTX"

HOST_IP="$(docker exec "$NODE" getent ahostsv4 host.lima.internal 2>/dev/null | awk 'NR==1{print $1}')"
HOST_IP="${HOST_IP:-192.168.5.2}"
echo ">> Mac host as seen from the cluster: $HOST_IP"

$K apply -f k8s/vllm/namespace.yaml
$K apply -f k8s/local/service.yaml
sed "s/HOST_IP/$HOST_IP/" k8s/local/endpointslice.yaml.tmpl | $K apply -f -

$K -n llm get svc,endpointslice

KEY_FILE=local/.api-key
echo ">> Checking http://localhost:8080/v1/models through the cluster"
if curl -sf --max-time 10 "http://localhost:8080/v1/models" \
     ${KEY_FILE:+-H "Authorization: Bearer $(cat "$KEY_FILE" 2>/dev/null)"}; then
  echo; echo "OK. Test with: BASE_URL=http://localhost:8080 ./scripts/test.sh"
else
  echo "Not reachable yet. Is ./local/start-model.sh running and finished loading?"
  exit 1
fi
