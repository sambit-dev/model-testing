#!/usr/bin/env bash
# Builds the DocAI image, loads it into the local kind cluster, deploys it,
# and opens the UI at http://localhost:3001. Keep running; Ctrl-C stops the port-forward.
set -euo pipefail
cd "$(dirname "$0")/.."

TAG=0.1.0
CTX=kind-llm-local
K="kubectl --context $CTX -n docai"

# Trust the corporate TLS-inspection root (Netskope) inside the image, if this Mac has it.
mkdir -p apps/docai/certs
if security find-certificate -c "CertServiceCA" -p /Library/Keychains/System.keychain \
     > apps/docai/certs/corporate-root.crt 2>/dev/null && [[ -s apps/docai/certs/corporate-root.crt ]]; then
  echo ">> Including corporate root CA in the image"
else
  rm -f apps/docai/certs/corporate-root.crt
fi

echo ">> Building docai-api:$TAG"
docker build -t "docai-api:$TAG" apps/docai

echo ">> Loading image into kind"
kind load docker-image "docai-api:$TAG" --name llm-local

kubectl --context "$CTX" apply -f k8s/docai/namespace.yaml
$K create secret generic docai-secrets \
  --from-literal=LLM_API_KEY="$(cat local/.api-key)" \
  --dry-run=client -o yaml | $K apply -f -

echo ">> Applying manifests"
kubectl --context "$CTX" apply -k k8s/docai
$K rollout restart deploy/docai-api >/dev/null   # pick up a rebuilt image with the same tag
$K rollout status statefulset/qdrant --timeout=5m
$K rollout status deploy/docai-api --timeout=10m

echo ">> Open http://localhost:3001"
(sleep 2; open http://localhost:3001) &
exec $K port-forward svc/docai-api 3001:80
