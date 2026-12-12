#!/usr/bin/env bash
# Deploys the Gmail plugin (gmail-api pod, k8s/gmail/gmail.yaml) and registers it in Open WebUI as the
# tool server "Gmail" (tool id server:gmail, auth: the user's session, available to every user, off by
# default: switch it on per chat under the chat box).
#   Google OAuth client: put the JSON downloaded from Google Cloud Console (OAuth client, type
#   "Web application", authorized redirect URI http://localhost:3003/oauth/callback) at
#   local/.secrets/google-oauth-client.json and re-run. Without it the tools say Gmail isn't configured.
# Runs the test suite in the image first. Idempotent. Browser pages: ./local/open-gmail.sh
set -euo pipefail
cd "$(dirname "$0")/.."

TAG=0.1.0
k() { kubectl --context kind-llm-local -n llm "$@"; }
S=local/.secrets
CLIENT_JSON=$S/google-oauth-client.json

mkdir -p gmail/certs
if security find-certificate -c "CertServiceCA" -p /Library/Keychains/System.keychain \
     > gmail/certs/corporate-root.crt 2>/dev/null && [[ -s gmail/certs/corporate-root.crt ]]; then
  echo ">> Including corporate root CA in the image"
else
  rm -f gmail/certs/corporate-root.crt
fi
echo ">> Building gmail-api:$TAG"
docker build -q -t "gmail-api:$TAG" gmail
echo ">> Tests (mock Google + Open WebUI)"
docker run --rm -v "$PWD/gmail/tests:/srv/tests:ro" "gmail-api:$TAG" \
  sh -c "pip install -q --user pytest 2>/dev/null; python -m pytest -q -p no:cacheprovider tests 2>&1 | tail -1"
kind load docker-image "gmail-api:$TAG" --name llm-local

# ---------- secrets ----------
(umask 077; [[ -s $S/gmail-secret-key ]] || python3 -c \
  'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())' > "$S/gmail-secret-key")
CID="" CSECRET=""
if [[ -s $CLIENT_JSON ]]; then
  read -r CID CSECRET < <(python3 -c 'import json,sys
d=json.load(open(sys.argv[1])); c=d.get("web") or d.get("installed")
print(c["client_id"], c["client_secret"])' "$CLIENT_JSON")
  echo ">> Google OAuth client: ${CID%%-*}-…"
else
  echo "!! No $CLIENT_JSON: deploying unconfigured (see the header of this script)"
fi
k create secret generic gmail-secrets \
  --from-literal=GMAIL_SECRET_KEY="$(cat "$S/gmail-secret-key")" \
  --from-literal=GOOGLE_CLIENT_ID="$CID" --from-literal=GOOGLE_CLIENT_SECRET="$CSECRET" \
  --dry-run=client -o yaml | k apply -f - >/dev/null

# ---------- deploy ----------
k apply -f k8s/gmail/gmail.yaml
k rollout restart deploy/gmail-api >/dev/null
k rollout status deploy/gmail-api --timeout=5m

# ---------- Open WebUI: tool server ----------
echo ">> Registering 'Gmail' in Open WebUI"
{ printf 'ADMIN_PASSWORD = "%s"\n' "$(cat local/.webui-admin-password)"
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
GMAIL = {
    "type": "openapi", "url": "http://gmail-api.llm.svc.cluster.local:8000", "path": "openapi.json",
    "auth_type": "session", "key": "",
    "config": {"enable": True,
               "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}]},
    "info": {"id": "gmail", "name": "Gmail", "description": "Search, read and draft email in your own Gmail; "
             "send after you confirm"},
}
conns = [c for c in call("/configs/tool_servers", token=token)["TOOL_SERVER_CONNECTIONS"]
         if (c.get("info") or {}).get("id") != "gmail"] + [GMAIL]
for _ in range(6):
    call("/configs/tool_servers", {"TOOL_SERVER_CONNECTIONS": conns}, token)
    specs = [t for t in call("/tools/", token=token) if t["id"] == "server:gmail"]
    if specs:
        break
    time.sleep(5)
print(f"   tool server:gmail -> {[s['name'] for s in specs[0]['specs']] if specs else 'NOT LOADED'}")
PY
} | k exec -i deploy/open-webui -- python3 -

echo ">> Health: $(k exec deploy/gmail-api -- python3 -c 'import urllib.request;print(urllib.request.urlopen("http://127.0.0.1:8000/healthz").read().decode())')"
echo ">> Done. Keep ./local/open-gmail.sh running for the connect and send-confirmation pages."
