#!/usr/bin/env bash
# Starts a Colima Docker VM and a kind cluster "llm-local" on this Mac.
set -euo pipefail
cd "$(dirname "$0")"

CLUSTER=llm-local

for t in colima docker kind kubectl; do
  command -v "$t" >/dev/null || { echo "Missing $t. Run: brew install colima docker kind kubectl"; exit 1; }
done

if ! colima status >/dev/null 2>&1; then
  echo ">> Starting Colima VM (6 CPU / 16 GB / 80 GB disk – the model runs on the host; Langfuse/LiteLLM/apps run here)"
  colima start --cpu 6 --memory 16 --disk 80 --arch aarch64
fi

if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  echo ">> Creating kind cluster $CLUSTER"
  kind create cluster --config kind-config.yaml --wait 120s
fi

kubectl config use-context "kind-$CLUSTER" >/dev/null
kubectl cluster-info
kubectl get nodes
