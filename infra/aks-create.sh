#!/usr/bin/env bash
# Creates an AKS cluster with a CPU system pool and an autoscaling GPU pool,
# then installs the NVIDIA device plugin so pods can request nvidia.com/gpu.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.env

[[ -n "$SUBSCRIPTION_ID" ]] && az account set --subscription "$SUBSCRIPTION_ID"

echo ">> Resource group"
az group create -n "$RESOURCE_GROUP" -l "$LOCATION" -o none

echo ">> AKS cluster (system pool)"
az aks create \
  -g "$RESOURCE_GROUP" -n "$CLUSTER_NAME" -l "$LOCATION" \
  ${K8S_VERSION:+--kubernetes-version "$K8S_VERSION"} \
  --nodepool-name system \
  --node-vm-size "$SYSTEM_NODE_VM" \
  --node-count "$SYSTEM_NODE_COUNT" \
  --network-plugin azure --network-plugin-mode overlay \
  --enable-managed-identity \
  --enable-oidc-issuer --enable-workload-identity \
  --generate-ssh-keys \
  -o none

echo ">> GPU node pool (tainted so only GPU workloads land there)"
az aks nodepool add \
  -g "$RESOURCE_GROUP" --cluster-name "$CLUSTER_NAME" \
  -n "$GPU_POOL_NAME" \
  --node-vm-size "$GPU_NODE_VM" \
  --enable-cluster-autoscaler --min-count "$GPU_NODE_MIN" --max-count "$GPU_NODE_MAX" \
  --node-count 1 \
  --node-osdisk-size 256 \
  --node-taints "sku=gpu:NoSchedule" \
  --labels "workload=llm" \
  -o none

echo ">> kubeconfig"
az aks get-credentials -g "$RESOURCE_GROUP" -n "$CLUSTER_NAME" --overwrite-existing

echo ">> NVIDIA device plugin (AKS installs the driver on GPU nodes; the plugin advertises GPUs)"
kubectl apply -f ../k8s/cluster/nvidia-device-plugin.yaml
kubectl -n kube-system rollout status ds/nvidia-device-plugin-daemonset --timeout=10m

echo ">> GPU capacity per node:"
kubectl get nodes -L workload -o custom-columns='NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
echo "Cluster ready."
