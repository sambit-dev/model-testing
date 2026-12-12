#!/usr/bin/env bash
# Deploys the chatbot's RAG service (rag-api + rag-qdrant pods, k8s/rag/rag.yaml) into the local kind
# cluster and connects it to Open WebUI as the tool server "Document search" (tool id server:rag).
#   - builds rag/ into rag-api:0.1.0 and loads it into kind
#   - LiteLLM virtual key "rag-service" (tag app:rag-service) for embeddings + chat
#   - RAG_API_KEY (local/.secrets/rag-api-key) protects the API; Open WebUI uses it as bearer
#   - Open WebUI: global tool server (search_documents, list_documents), on by default for qwen3.5-9b
# Idempotent. Needs deploy-llmops.sh, deploy-embedding.sh and open-ui.sh to have run.
# Upload page: ./local/open-rag.sh -> http://localhost:3002
set -euo pipefail
cd "$(dirname "$0")/.."

TAG=0.1.0
CTX=kind-llm-local
k() { kubectl --context "$CTX" -n llm "$@"; }
S=local/.secrets
r() { cat "$S/$1"; }

# ---------- image ----------
mkdir -p rag/certs
if security find-certificate -c "CertServiceCA" -p /Library/Keychains/System.keychain \
     > rag/certs/corporate-root.crt 2>/dev/null && [[ -s rag/certs/corporate-root.crt ]]; then
  echo ">> Including corporate root CA in the image"
else
  rm -f rag/certs/corporate-root.crt
fi
echo ">> Building rag-api:$TAG"
docker build -q -t "rag-api:$TAG" rag
kind load docker-image "rag-api:$TAG" --name llm-local

# ---------- keys ----------
(umask 077
 [[ -s $S/rag-api-key ]] || openssl rand -hex 24 > "$S/rag-api-key"
 [[ -s $S/litellm-key-rag ]] || echo "sk-$(openssl rand -hex 24)" > "$S/litellm-key-rag")
echo ">> LiteLLM key rag-service"
k exec -i deploy/litellm -- python3 - "$(r litellm-key-rag)" <<'PY'
import json, os, sys, urllib.error, urllib.request
key = sys.argv[1]
BASE, MASTER = "http://127.0.0.1:4000", os.environ["LITELLM_MASTER_KEY"]
def call(path, body=None):
    req = urllib.request.Request(BASE + path, method="GET" if body is None else "POST",
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", f"Bearer {MASTER}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)
MODELS = ["qwen3.5-9b", "qwen3-embedding-0.6b"]
try:
    call("/key/info?key=" + key)
    call("/key/update", {"key": key, "models": MODELS})
    print("   rag-service: exists")
except urllib.error.HTTPError:
    call("/key/generate", {"key": key, "key_alias": "rag-service", "models": MODELS,
                           "metadata": {"app": "rag-service", "tags": ["app:rag-service"]}})
    print("   rag-service: created")
PY
k create secret generic rag-secrets \
  --from-literal=LITELLM_API_KEY="$(r litellm-key-rag)" \
  --from-literal=RAG_API_KEY="$(r rag-api-key)" \
  --dry-run=client -o yaml | k apply -f -

# ---------- deploy ----------
echo ">> Applying k8s/rag/rag.yaml"
k apply -f k8s/rag/rag.yaml
k rollout restart deploy/rag-api >/dev/null          # pick up a rebuilt image with the same tag
k rollout status statefulset/rag-qdrant --timeout=5m
k rollout status deploy/rag-api --timeout=5m

# ---------- Open WebUI: tool server ----------
echo ">> Registering 'Document search' in Open WebUI"
{ printf 'ADMIN_PASSWORD = "%s"\nRAG_KEY = "%s"\n' "$(cat local/.webui-admin-password)" "$(r rag-api-key)"
  cat <<'PY'
import json, urllib.request
BASE = "http://localhost:8080/api/v1"
def call(path, body=None, token=None):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)
token = call("/auths/signin", {"email": "admin@localhost", "password": ADMIN_PASSWORD})["token"]
RAG = {
    "type": "openapi", "url": "http://rag-api.llm.svc.cluster.local:8000", "path": "openapi.json",
    "auth_type": "bearer", "key": RAG_KEY,
    "config": {"enable": True, "function_name_filter_list": "search_documents,list_documents",
               "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}]},
    "info": {"id": "rag", "name": "Document search",
             "description": "Search the internal documents uploaded to the knowledge base"},
}
conns = [c for c in call("/configs/tool_servers", token=token)["TOOL_SERVER_CONNECTIONS"]
         if (c.get("info") or {}).get("id") != "rag"] + [RAG]
import time
for attempt in range(6):          # saving re-fetches the spec; rag-api may still be rolling out
    call("/configs/tool_servers", {"TOOL_SERVER_CONNECTIONS": conns}, token)
    specs = [t for t in call("/tools/", token=token) if t["id"] == "server:rag"]
    if specs:
        break
    time.sleep(5)
print(f"   tool server:rag -> functions {[s['name'] for s in specs[0]['specs']] if specs else 'NOT LOADED'}")

# On by default in new chats, next to web search.
models = call("/configs/models", token=token)
meta = models.get("DEFAULT_MODEL_METADATA") or {}
meta["toolIds"] = sorted(set(meta.get("toolIds") or []) | {"server:rag"})
models["DEFAULT_MODEL_METADATA"] = meta
call("/configs/models", models, token)
print(f"   default tools: {meta['toolIds']}")
PY
} | k exec -i deploy/open-webui -- python3 -

# ---------- smoke test ----------
echo ">> Test: index + search inside the cluster"
k exec -i deploy/rag-api -- python3 - <<'PY'
import json, os, urllib.request
H = {"Authorization": "Bearer " + os.environ["RAG_API_KEY"], "Content-Type": "application/json"}
def post(path, body):
    req = urllib.request.Request("http://127.0.0.1:8000" + path, data=json.dumps(body).encode(), headers=H)
    return json.load(urllib.request.urlopen(req, timeout=120))
d = post("/documents/text", {"title": "_smoke-test.txt",
         "text": "The RAG smoke-test passphrase is purple-otter-42. It rotates every Tuesday."})
r = post("/search", {"query": "What is the smoke test passphrase?", "top_k": 1})["results"]
print(f"   indexed {d['filename']} ({d['status']}); top hit: {r[0]['source']} score {r[0]['score']}")
req = urllib.request.Request(f"http://127.0.0.1:8000/documents/{d['document_id']}", method="DELETE", headers=H)
urllib.request.urlopen(req, timeout=30)
PY
echo ">> Done. Upload page: ./local/open-rag.sh (http://localhost:3002)"
