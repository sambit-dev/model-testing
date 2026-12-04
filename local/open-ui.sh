#!/usr/bin/env bash
# Deploys Open WebUI into the local cluster and opens it at http://localhost:3000.
# Web search is on: the model calls search_web / fetch_url itself when a question needs
# current or external information. Memory is on: it learns durable facts and preferences
# about you from your chats (review/edit them in Settings > Personalization > Memory).
# Login is on: admin@localhost, password in local/.webui-admin-password. Sign-up is off.
# Keep this running; Ctrl-C stops the port-forward (the UI stays deployed).
set -euo pipefail
cd "$(dirname "$0")/.."
K="kubectl --context kind-llm-local -n llm"

# Admin password and session-signing key: generated once, kept out of git (mode 600).
(umask 077
 [[ -s local/.webui-admin-password ]] || openssl rand -base64 18 | tr -d '/+=' > local/.webui-admin-password
 [[ -s local/.webui-secret-key ]] || openssl rand -hex 32 > local/.webui-secret-key)
$K create secret generic open-webui-secrets \
  --from-literal=WEBUI_SECRET_KEY="$(cat local/.webui-secret-key)" \
  --dry-run=client -o yaml | $K apply -f -

# Open WebUI reaches the model through LiteLLM with its own virtual key (local/deploy-llmops.sh).
LITELLM_KEY_FILE=local/.secrets/litellm-key-open-webui
[[ -s $LITELLM_KEY_FILE ]] || { echo "$LITELLM_KEY_FILE missing: run ./local/deploy-llmops.sh first"; exit 1; }
$K create secret generic open-webui-litellm \
  --from-literal=LITELLM_API_KEY="$(cat "$LITELLM_KEY_FILE")" \
  --dry-run=client -o yaml | $K apply -f -

# CA bundle for outbound HTTPS from the pod: macOS system roots + the corporate
# TLS-inspection root (Netskope) if this Mac has it. Never committed to git.
BUNDLE="$(mktemp)"
security find-certificate -a -p /System/Library/Keychains/SystemRootCertificates.keychain > "$BUNDLE"
if security find-certificate -c "CertServiceCA" -p /Library/Keychains/System.keychain >> "$BUNDLE" 2>/dev/null; then
  echo ">> Including corporate root CA for web search"
fi
$K create configmap ca-bundle --from-file=ca-bundle.pem="$BUNDLE" \
  --dry-run=client -o yaml | $K apply -f -
rm -f "$BUNDLE"

$K apply -f k8s/local/open-webui.yaml

echo ">> Waiting for Open WebUI (first run pulls a ~2 GB image)..."
$K rollout status deploy/open-webui --timeout=15m

# The env vars in the manifest only seed a fresh database; Open WebUI keeps settings
# in its DB, so apply the web search settings through the admin API as well (idempotent).
echo ">> Applying model connection, login, web search and memory settings"
{ printf 'ADMIN_PASSWORD = "%s"\n' "$(cat local/.webui-admin-password)"
  printf 'LITELLM_KEY = "%s"\n' "$(cat "$LITELLM_KEY_FILE")"
  cat <<'PY'
import json, urllib.error, urllib.request

BASE = "http://localhost:8080/api/v1"

def call(path, body=None, token=None):
    # Paths starting with /openai are app-level routes, not under /api/v1.
    url = ("http://localhost:8080" if path.startswith("/openai") else BASE) + path
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

ADMIN = {"email": "admin@localhost", "password": ADMIN_PASSWORD}
try:
    token = call("/auths/signin", ADMIN)["token"]
except urllib.error.HTTPError:
    # Fresh database: the first account to sign up becomes the admin.
    token = call("/auths/signup", {**ADMIN, "name": "Admin"})["token"]

# Model connection: the LiteLLM gateway (stored in the DB, so set it here too).
LITELLM_URL = "http://litellm.llm.svc.cluster.local:4000/v1"
conn = call("/openai/config", token=token)
conn.update({"ENABLE_OPENAI_API": True, "OPENAI_API_BASE_URLS": [LITELLM_URL],
             "OPENAI_API_KEYS": [LITELLM_KEY], "OPENAI_API_CONFIGS": {}})
call("/openai/config/update", conn, token)
print(f"   model connection: {LITELLM_URL} (LiteLLM key open-webui)")

admin = call("/auths/admin/config", token=token)
admin.update({"ENABLE_SIGNUP": False, "WEBUI_URL": "http://localhost:3000"})
call("/auths/admin/config", admin, token)
print("   login: on, sign-up: off")

call("/retrieval/config/update", {"web": {
    "ENABLE_WEB_SEARCH": True,
    "WEB_SEARCH_ENGINE": "duckduckgo",
    "WEB_SEARCH_RESULT_COUNT": 5,
}}, token)

models = call("/configs/models", token=token)
meta = models.get("DEFAULT_MODEL_METADATA") or {}
meta["capabilities"] = {**(meta.get("capabilities") or {}), "web_search": True}
meta["defaultFeatureIds"] = sorted(set(meta.get("defaultFeatureIds") or []) | {"web_search"})
models["DEFAULT_MODEL_METADATA"] = meta
call("/configs/models", models, token)

web = call("/retrieval/config", token=token)["web"]
print(f"   web search: {web['ENABLE_WEB_SEARCH']}, engine: {web['WEB_SEARCH_ENGINE']}, "
      f"results: {web['WEB_SEARCH_RESULT_COUNT']}; default features: {meta['defaultFeatureIds']}")

# Memory settings have no admin API; Open WebUI reads its config table on every
# request, so updating the rows takes effect immediately.
import sqlite3, time
memory = {
    "memories.enable": True,
    "memories.system_context.enable": True,
    "memories.background_review.enable": True,
    "memories.review_interval_turns": 1,
}
db = sqlite3.connect("/app/backend/data/webui.db")
with db:
    for key, value in memory.items():
        db.execute("INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                   (key, json.dumps(value), int(time.time())))
print("   memory: " + ", ".join(f"{k.split('.', 1)[1]}={v}" for k, v in memory.items()))
PY
} | $K exec -i deploy/open-webui -- python3 -

echo ">> Open http://localhost:3000 (admin@localhost / password in local/.webui-admin-password)"
(sleep 2; open http://localhost:3000) &
exec $K port-forward svc/open-webui 3000:80
