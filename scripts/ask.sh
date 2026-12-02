#!/usr/bin/env bash
# Send a prompt to Qwen3.5-9B and print the answer.
# Usage: ./scripts/ask.sh "your prompt"           (thinking off, fast)
#        THINK=1 ./scripts/ask.sh "your prompt"   (show reasoning too)
# BASE_URL defaults to the local cluster NodePort; set it to the AKS LB address for AKS.
set -euo pipefail
cd "$(dirname "$0")/.."

PROMPT="${1:?Usage: ./scripts/ask.sh \"your prompt\"}"
BASE_URL="${BASE_URL:-http://localhost:8080}"
MODEL="${MODEL:-qwen3.5-9b}"
MAX_TOKENS="${MAX_TOKENS:-1024}"
API_KEY="${VLLM_API_KEY:-$(cat local/.api-key 2>/dev/null || true)}"
[[ "${THINK:-0}" == 1 ]] && THINKING=true || THINKING=false

BODY=$(python3 -I -c 'import json,sys
print(json.dumps({"model":sys.argv[1],"messages":[{"role":"user","content":sys.argv[2]}],
 "max_tokens":int(sys.argv[3]),"temperature":0.7,
 "chat_template_kwargs":{"enable_thinking":sys.argv[4]=="true"}}))' \
  "$MODEL" "$PROMPT" "$MAX_TOKENS" "$THINKING")

START=$(python3 -I -c 'import time;print(time.time())')
RESP=$(curl -sf "$BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" -d "$BODY")

python3 -I -c 'import json,sys,time
r=json.loads(sys.argv[1]); m=r["choices"][0]["message"]; u=r["usage"]
secs=time.time()-float(sys.argv[2])
p,c,fin=u["prompt_tokens"],u["completion_tokens"],r["choices"][0]["finish_reason"]
if m.get("reasoning"): print("--- reasoning ---\n"+m["reasoning"].strip()+"\n")
print("--- answer ---\n"+(m.get("content") or "").strip())
print(f"\n[{p} prompt + {c} completion tokens, {secs:.1f}s, ~{c/secs:.1f} tok/s, finish={fin}]")' \
  "$RESP" "$START"
