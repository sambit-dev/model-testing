#!/usr/bin/env bash
# Runs the Qwen3.5-9B evals and writes results/<timestamp>/summary.md.
#   ./evals/run.sh [app|bench|load|all] [--limit N]
#     app    ITSM template drafting + chatbot Q&A (thinking off/on) as Langfuse experiments
#     bench  gsm8k_cot_zeroshot, ifeval, arc_challenge_chat (lm-evaluation-harness), 50 each
#     load   streaming speed at 1/4/8 concurrent requests, via LiteLLM and direct to vLLM
#   --limit N  cases per suite/task (e.g. 2 for a smoke run)
# Needs: the model running (local/start-model.sh) and ./local/open-llmops.sh (LiteLLM :4000,
# Langfuse :3001). The Mac GPU is shared: Open WebUI and ITSM are slow while this runs.
set -euo pipefail
cd "$(dirname "$0")"
SUITE="${1:-all}"; LIMIT=""
[[ "${2:-}" == "--limit" ]] && LIMIT="${3:?--limit needs a number}"

for u in http://localhost:8000/health http://localhost:4000/health/liveliness http://localhost:3001/api/public/health; do
  curl -sf -o /dev/null --max-time 5 "$u" || { echo "Not reachable: $u (start-model.sh / open-llmops.sh running?)"; exit 1; }
done
[[ -s ../local/.secrets/litellm-key-evals ]] || { echo "Missing evals key: run ./local/deploy-llmops.sh"; exit 1; }

# Keep the Mac from idle-sleeping while this runs: a sleeping Mac freezes the model mid-run.
caffeinate -i -w $$ &
pmset -g batt | grep -q "Battery Power" && echo "!! On battery: plug in; the GPU drains it fast and idle sleep is likelier"

OUT="results/$(date +%Y%m%d-%H%M)"; mkdir -p "$OUT"
echo ">> results in evals/$OUT"
UV=~/.local/bin/uv
if [[ $SUITE == app || $SUITE == all ]]; then
  echo ">> [app] ITSM templates + chatbot Q&A"
  $UV run python app_tasks.py --out "$OUT" ${LIMIT:+--limit "$LIMIT"}
fi
if [[ $SUITE == bench || $SUITE == all ]]; then
  echo ">> [bench] gsm8k / ifeval / arc"
  ./bench.sh "$OUT" "${LIMIT:-50}" 2>&1 | grep -E "^\||Error|error" || true
fi
if [[ $SUITE == load || $SUITE == all ]]; then
  echo ">> [load] 1/4/8 concurrent"
  $UV run python load.py --out "$OUT" --requests "${LIMIT:-8}"
fi
$UV run python summarize.py "$OUT" >/dev/null
echo ">> done: evals/$OUT/summary.md"
