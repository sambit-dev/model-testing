#!/usr/bin/env bash
# Deploys Qwen3-Embedding-0.6B (vLLM CPU pod) into the local kind cluster and adds it to LiteLLM.
#   apps:   http://litellm.llm.svc.cluster.local:4000/v1/embeddings   model "qwen3-embedding-0.6b"
#   direct: http://vllm-qwen3-embedding.llm.svc.cluster.local:8000/v1  (VLLM_API_KEY)
# The pod can't reach huggingface.co (the corporate TLS proxy's root CA fails Python's strict
# X.509 checks), so the weights are downloaded on the Mac and copied into the PVC once.
# Idempotent. Needs ./local/deploy-llmops.sh to have run (litellm-secrets, LiteLLM).
set -euo pipefail
cd "$(dirname "$0")/.."

CTX=kind-llm-local
k() { kubectl --context "$CTX" -n llm "$@"; }
MODEL_DIR="${MODEL_DIR:-$HOME/models/Qwen3-Embedding-0.6B}"
MANIFEST=k8s/embedding/qwen3-embedding.yaml

# ---------- weights on the Mac ----------
if [[ ! -s $MODEL_DIR/model.safetensors ]]; then
  HF="$(command -v hf || echo "$HOME/.venv-vllm-metal/bin/hf")"
  echo ">> Downloading Qwen/Qwen3-Embedding-0.6B to $MODEL_DIR (~1.1 GB)"
  "$HF" download Qwen/Qwen3-Embedding-0.6B --local-dir "$MODEL_DIR"
fi

# ---------- stage into the PVC (skipped if already there) ----------
k apply -f "$MANIFEST"
if ! k get pod -l app=vllm-qwen3-embedding -o jsonpath='{.items[*].status.containerStatuses[0].ready}' | grep -q true; then
  k scale deploy/vllm-qwen3-embedding --replicas=0
  k wait --for=delete pod -l app=vllm-qwen3-embedding --timeout=2m || true
  k apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata: { name: stage-qwen3-embedding, namespace: llm }
spec:
  restartPolicy: Never
  containers:
    - name: stage
      image: vllm/vllm-openai-cpu:v0.35.0     # already on the node; only needs tar
      command: ["sleep", "3600"]
      volumeMounts: [{ name: models, mountPath: /models }]
  volumes:
    - name: models
      persistentVolumeClaim: { claimName: models-qwen3-embedding }
EOF
  k wait --for=condition=Ready pod/stage-qwen3-embedding --timeout=5m
  if k exec stage-qwen3-embedding -- test -s /models/Qwen3-Embedding-0.6B/model.safetensors; then
    echo ">> Weights already staged"
  else
    echo ">> Copying weights into the PVC"
    tar -C "$(dirname "$MODEL_DIR")" --exclude .cache -cf - "$(basename "$MODEL_DIR")" \
      | k exec -i stage-qwen3-embedding -- tar -C /models -xf -
  fi
  k delete pod stage-qwen3-embedding --wait=false
  k scale deploy/vllm-qwen3-embedding --replicas=1
fi
echo ">> Waiting for vllm-qwen3-embedding"
k rollout status deploy/vllm-qwen3-embedding --timeout=10m

# ---------- LiteLLM: model entry + allow it on every app key ----------
echo ">> LiteLLM"
k apply -f k8s/litellm/litellm.yaml
SUM="$(shasum < k8s/litellm/litellm.yaml | cut -c1-16)"
k patch deploy litellm --type merge \
  -p "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"checksum/config\":\"$SUM\"}}}}}" >/dev/null
k rollout status deploy/litellm --timeout=10m
k exec -i deploy/litellm -- python3 - <<'PY'
import json, os, urllib.request
BASE, MASTER = "http://127.0.0.1:4000", os.environ["LITELLM_MASTER_KEY"]
def call(path, body=None):
    req = urllib.request.Request(BASE + path, method="GET" if body is None else "POST",
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", f"Bearer {MASTER}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)
EMB = "qwen3-embedding-0.6b"
for k in call("/key/list?return_full_object=true&size=100")["keys"]:
    models = k.get("models") or []
    if models and EMB not in models:      # empty list = all models already
        call("/key/update", {"key": k["token"], "models": models + [EMB]})
        print(f"   {k.get('key_alias')}: + {EMB}")
PY

# ---------- smoke test through LiteLLM with the evals key ----------
echo ">> Test: POST /v1/embeddings via LiteLLM"
k exec -i deploy/litellm -- python3 - "$(cat local/.secrets/litellm-key-evals)" <<'PY'
import json, sys, urllib.request
req = urllib.request.Request("http://127.0.0.1:4000/v1/embeddings",
    data=json.dumps({"model": "qwen3-embedding-0.6b",
                     "input": ["What is Kubernetes?", "ما هو كوبرنيتس؟"]}).encode(),
    headers={"Authorization": f"Bearer {sys.argv[1]}", "Content-Type": "application/json"})
d = json.load(urllib.request.urlopen(req, timeout=120))
a, b = (e["embedding"] for e in d["data"])
print(f"   OK: {len(d['data'])} vectors, dim {len(a)}, cosine(en, ar) = {sum(x*y for x, y in zip(a, b)):.3f}, usage {d['usage']}")
PY
