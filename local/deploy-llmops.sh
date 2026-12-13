#!/usr/bin/env bash
# Deploys the LLM gateway and observability stack into the local kind cluster:
#   Langfuse (namespace langfuse): web, worker, Postgres, Valkey, SeaweedFS (S3), ClickHouse
#   LiteLLM  (namespace llm):      proxy in front of vllm-qwen35-9b + its Postgres
# and creates one LiteLLM virtual key per app (Open WebUI, ITSM assistant).
# Idempotent: re-run after changing k8s/litellm or k8s/langfuse.
#
# Secrets are generated once into local/.secrets/ (mode 700, not committed):
#   litellm-master-key        LiteLLM admin key (UI login: admin / this key)
#   litellm-key-open-webui    virtual key used by Open WebUI
#   litellm-key-itsm          virtual key used by the ITSM assistant
#   litellm-key-evals         virtual key used by evals/ (traces tagged app:evals)
#   langfuse-admin-password   Langfuse login admin@localhost.local
#   ...                       DB passwords, Langfuse project keys
set -euo pipefail
cd "$(dirname "$0")/.."

CTX=kind-llm-local
K="kubectl --context $CTX"
S=local/.secrets
LANGFUSE_CHART_VERSION=2.3.2

for t in kubectl helm openssl; do
  command -v "$t" >/dev/null || { echo "Missing $t"; exit 1; }
done
[[ -s local/.api-key ]] || { echo "local/.api-key missing: run ./local/start-model.sh first"; exit 1; }

# ---------- secrets (generated once) ----------
mkdir -p "$S" && chmod 700 "$S"
gen() { [[ -s "$S/$1" ]] || (umask 077; printf '%s' "$2" > "$S/$1"); }
gen litellm-master-key      "sk-$(openssl rand -hex 24)"
gen litellm-salt-key        "sk-$(openssl rand -hex 24)"
gen litellm-db-password     "$(openssl rand -hex 20)"
gen litellm-key-open-webui  "sk-$(openssl rand -hex 24)"
gen litellm-key-itsm        "sk-$(openssl rand -hex 24)"
gen litellm-key-evals       "sk-$(openssl rand -hex 24)"
gen langfuse-public-key     "pk-lf-$(openssl rand -hex 16)"
gen langfuse-secret-key     "sk-lf-$(openssl rand -hex 16)"
gen langfuse-admin-password "$(openssl rand -base64 18 | tr -d '/+=')"
gen clickhouse-password     "$(openssl rand -hex 20)"
r() { cat "$S/$1"; }

# ---------- Langfuse ----------
echo ">> Langfuse"
$K create namespace langfuse --dry-run=client -o yaml | $K apply -f - >/dev/null
$K -n langfuse create secret generic langfuse-clickhouse \
  --from-literal=password="$(r clickhouse-password)" \
  --dry-run=client -o yaml | $K apply -f -
$K -n langfuse create secret generic langfuse-init \
  --from-literal=admin-password="$(r langfuse-admin-password)" \
  --from-literal=public-key="$(r langfuse-public-key)" \
  --from-literal=secret-key="$(r langfuse-secret-key)" \
  --dry-run=client -o yaml | $K apply -f -
$K apply -f k8s/langfuse/clickhouse.yaml
$K -n langfuse rollout status statefulset/clickhouse --timeout=10m

helm repo add langfuse https://langfuse.github.io/langfuse-k8s >/dev/null 2>&1 || true
helm repo update langfuse >/dev/null
echo ">> helm upgrade --install langfuse (first run pulls ~2 GB of images)"
helm upgrade --install langfuse langfuse/langfuse --version "$LANGFUSE_CHART_VERSION" \
  --kube-context "$CTX" -n langfuse -f k8s/langfuse/values.yaml --wait --timeout 20m

# ---------- LiteLLM ----------
echo ">> LiteLLM"
$K -n llm create secret generic litellm-secrets \
  --from-literal=LITELLM_MASTER_KEY="$(r litellm-master-key)" \
  --from-literal=LITELLM_SALT_KEY="$(r litellm-salt-key)" \
  --from-literal=DB_PASSWORD="$(r litellm-db-password)" \
  --from-literal=VLLM_API_KEY="$(cat local/.api-key)" \
  --from-literal=LANGFUSE_PUBLIC_KEY="$(r langfuse-public-key)" \
  --from-literal=LANGFUSE_SECRET_KEY="$(r langfuse-secret-key)" \
  --dry-run=client -o yaml | $K apply -f -
$K apply -f k8s/litellm/postgres.yaml
$K -n llm rollout status statefulset/litellm-postgres --timeout=5m
$K apply -f k8s/litellm/litellm.yaml
# Roll the pod when the config changes (the ConfigMap is read only at startup).
SUM="$(cat k8s/litellm/litellm.yaml | shasum | cut -c1-16)"
$K -n llm patch deploy litellm --type merge \
  -p "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"checksum/config\":\"$SUM\"}}}}}" >/dev/null
$K -n llm rollout status deploy/litellm --timeout=10m

# ---------- per-app virtual keys (created once; key values come from local/.secrets) ----------
echo ">> LiteLLM virtual keys"
ensure_key() {  # alias, key-file, tag
  $K -n llm exec -i deploy/litellm -- python3 - "$1" "$(r "$2")" "$3" <<'PY'
import json, os, sys, urllib.error, urllib.request
alias, key, tag = sys.argv[1:4]
BASE, MASTER = "http://127.0.0.1:4000", os.environ["LITELLM_MASTER_KEY"]
def call(path, body=None):
    req = urllib.request.Request(BASE + path, method="GET" if body is None else "POST",
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", f"Bearer {MASTER}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)
MODELS = ["qwen3.5-9b", "qwen3.5-9b-fast", "qwen3-embedding-0.6b"]
try:
    info = call("/key/info?key=" + key)["info"]
    if sorted(info.get("models") or []) != sorted(MODELS):
        call("/key/update", {"key": key, "models": MODELS})
        print(f"   {alias}: exists, models updated")
    else:
        print(f"   {alias}: exists")
except urllib.error.HTTPError:
    call("/key/generate", {"key": key, "key_alias": alias, "models": MODELS,
                           "metadata": {"app": alias, "tags": [tag]}})
    print(f"   {alias}: created")
PY
}
ensure_key open-webui     litellm-key-open-webui app:open-webui
ensure_key itsm-assistant litellm-key-itsm       app:itsm
ensure_key evals          litellm-key-evals      app:evals

cat <<EOF

Done.
  LiteLLM (in cluster):  http://litellm.llm.svc.cluster.local:4000/v1   model qwen3.5-9b
  Langfuse (in cluster): http://langfuse-web.langfuse.svc.cluster.local:3000
  Open both UIs:         ./local/open-llmops.sh
     LiteLLM  http://localhost:4000/ui   admin / local/.secrets/litellm-master-key
     Langfuse http://localhost:3001      admin@localhost.local / local/.secrets/langfuse-admin-password
EOF
