#!/usr/bin/env bash
# Deploys the demo bank database and its MCP server (k8s/bankdb/bankdb.yaml) and registers the MCP
# server in Open WebUI as the tool server "Bank database" (tool id server:mcp:bankdb; available to
# every user, on by default in new chats: switch it off per chat under the chat box).
#   bank-postgres  PostgreSQL 17, fictional bank data from bankdb/sql (created on first start only)
#   bank-mcp       MCP server (bankdb/mcp): list_tables, describe_table, run_query, as read-only mcp_reader
# Secrets in local/.secrets (generated once): bankdb-admin-password, bankdb-reader-password, bankdb-mcp-key.
# Usage: ./local/deploy-bankdb.sh [--reseed]   (--reseed deletes the database volume and rebuilds the data)
# Idempotent. Needs open-ui.sh to have run.
set -euo pipefail
cd "$(dirname "$0")/.."

TAG=0.1.0
k() { kubectl --context kind-llm-local -n llm "$@"; }
S=local/.secrets
r() { cat "$S/$1"; }
MCP_URL=http://bank-mcp.llm.svc.cluster.local:8000/mcp

# ---------- image: build, unit tests, load ----------
mkdir -p bankdb/mcp/certs
if security find-certificate -c "CertServiceCA" -p /Library/Keychains/System.keychain \
     > bankdb/mcp/certs/corporate-root.crt 2>/dev/null && [[ -s bankdb/mcp/certs/corporate-root.crt ]]; then
  echo ">> Including corporate root CA in the image"
else
  rm -f bankdb/mcp/certs/corporate-root.crt
fi
echo ">> Building bank-mcp:$TAG"
docker build -q -t "bank-mcp:$TAG" bankdb/mcp
echo ">> Unit tests"
docker run --rm -v "$PWD/bankdb/mcp/tests:/srv/tests:ro" "bank-mcp:$TAG" \
  sh -c "pip install -q --user pytest 2>/dev/null; python -m pytest -q -p no:cacheprovider tests 2>&1 | tail -1"
kind load docker-image "bank-mcp:$TAG" --name llm-local

# ---------- secrets + init scripts ----------
(umask 077
 for f in bankdb-admin-password bankdb-reader-password bankdb-mcp-key; do
   [[ -s $S/$f ]] || openssl rand -hex 24 > "$S/$f"
 done)
k create secret generic bankdb-secrets \
  --from-literal=POSTGRES_PASSWORD="$(r bankdb-admin-password)" \
  --from-literal=MCP_READER_PASSWORD="$(r bankdb-reader-password)" \
  --from-literal=MCP_API_KEY="$(r bankdb-mcp-key)" \
  --dry-run=client -o yaml | k apply -f - >/dev/null
k create configmap bankdb-init --from-file=bankdb/sql --dry-run=client -o yaml | k apply -f - >/dev/null

if [[ ${1:-} == --reseed ]]; then
  echo ">> --reseed: deleting the database and its volume"
  k delete statefulset bank-postgres --ignore-not-found --wait=true
  k delete pvc data-bank-postgres-0 --ignore-not-found --wait=true
fi

# ---------- deploy ----------
k apply -f k8s/bankdb/bankdb.yaml
k rollout status statefulset/bank-postgres --timeout=5m
k rollout restart deploy/bank-mcp >/dev/null          # pick up a rebuilt image with the same tag
k rollout status deploy/bank-mcp --timeout=5m
echo ">> Rows:"
k exec statefulset/bank-postgres -- psql -U bank_admin -d bank -At -F ' ' -c \
  "SELECT '   ' || t, n FROM (VALUES ('branches', (SELECT count(*) FROM bank.branches)),
     ('customers', (SELECT count(*) FROM bank.customers)), ('accounts', (SELECT count(*) FROM bank.accounts)),
     ('transactions', (SELECT count(*) FROM bank.transactions)), ('cards', (SELECT count(*) FROM bank.cards)),
     ('loans', (SELECT count(*) FROM bank.loans))) v(t, n)"

# ---------- Open WebUI: MCP tool server ----------
echo ">> Registering 'Bank database' in Open WebUI"
{ printf 'ADMIN_PASSWORD = "%s"\nMCP_KEY = "%s"\nMCP_URL = "%s"\n' \
    "$(cat local/.webui-admin-password)" "$(r bankdb-mcp-key)" "$MCP_URL"
  cat <<'PY'
import json, time, urllib.request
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
BANK = {
    "type": "mcp", "url": MCP_URL, "path": "", "auth_type": "bearer", "key": MCP_KEY,
    "config": {"enable": True,
               "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}]},
    "info": {"id": "bankdb", "name": "Bank database",
             "description": "Query the demo bank's database (fictional customers, accounts, transactions, cards, loans) with read-only SQL"},
}
conns = [c for c in call("/configs/tool_servers", token=token)["TOOL_SERVER_CONNECTIONS"]
         if (c.get("info") or {}).get("id") != "bankdb"] + [BANK]
call("/configs/tool_servers", {"TOOL_SERVER_CONNECTIONS": conns}, token)
ok = call("/configs/tool_servers/verify", BANK, token)
print(f"   tool server:mcp:bankdb -> verify: {ok.get('status', ok)}")

# On by default in new chats (users can switch it off per chat under the message box).
models = call("/configs/models", token=token)
meta = models.get("DEFAULT_MODEL_METADATA") or {}
meta["toolIds"] = sorted(set(meta.get("toolIds") or []) | {"server:mcp:bankdb"})
models["DEFAULT_MODEL_METADATA"] = meta
call("/configs/models", models, token)
print(f"   default tools: {meta['toolIds']}")
PY
} | k exec -i deploy/open-webui -- python3 -

# ---------- smoke test: MCP calls from the Open WebUI pod (same client library as the chat) ----------
echo ">> Test: MCP tools from Open WebUI's pod"
k exec -i deploy/open-webui -- python3 - "$MCP_URL" "$(r bankdb-mcp-key)" <<'PY'
import asyncio, json, sys
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
URL, KEY = sys.argv[1], sys.argv[2]
async def main():
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {KEY}"}, timeout=30) as http:
        async with streamable_http_client(URL, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                print("   tools:", [t.name for t in (await s.list_tools()).tools])
                r = await s.call_tool("run_query", {"sql": "SELECT count(*) AS customers FROM customers"})
                print("   customers:", json.loads(r.content[0].text)["rows"][0][0])
                r = await s.call_tool("run_query", {"sql": "DELETE FROM customers"})
                print("   write refused:", r.is_error)
asyncio.run(main())
PY
echo ">> Done. New chats start with 'Bank database' on: just ask a question."
