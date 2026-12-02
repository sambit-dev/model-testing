#!/usr/bin/env bash
# Serves Qwen3.5-9B on the Mac's Apple GPU with an OpenAI-compatible API on :8000.
#   BACKEND=vllm (default) -> vllm-metal (vLLM on MLX/Metal), API key enforced
#   BACKEND=mlx            -> mlx_lm.server fallback, NO API key enforcement
# Runs in the foreground; stop with Ctrl-C.
set -euo pipefail
cd "$(dirname "$0")"

BACKEND="${BACKEND:-vllm}"
MODEL_ID="${MODEL_ID:-Qwen/Qwen3.5-9B}"
SERVED_NAME="qwen3.5-9b"
PORT=8000
# 127.0.0.1 is enough: Colima reaches the Mac's loopback via host.lima.internal.
# Set BIND_HOST=0.0.0.0 only if the cluster can't connect (exposes the port on your LAN).
BIND_HOST="${BIND_HOST:-127.0.0.1}"
MAX_MODEL_LEN="${MAX_MODEL_LEN:-32768}"

KEY_FILE=.api-key
if [[ ! -s $KEY_FILE ]]; then
  (umask 077; openssl rand -hex 24 > "$KEY_FILE")
fi
VLLM_API_KEY="$(cat "$KEY_FILE")"

case "$BACKEND" in
  vllm)
    VLLM_BIN="$(command -v vllm || true)"
    [[ -z $VLLM_BIN && -x "$HOME/.venv-vllm-metal/bin/vllm" ]] && VLLM_BIN="$HOME/.venv-vllm-metal/bin/vllm"
    if [[ -z $VLLM_BIN ]]; then
      echo "vllm-metal not found. Install with:"
      echo "  curl -fsSL https://raw.githubusercontent.com/vllm-project/vllm-metal/main/install.sh | bash -s -- --stable"
      exit 1
    fi
    echo ">> vllm-metal serving $MODEL_ID as '$SERVED_NAME' on $BIND_HOST:$PORT"
    exec "$VLLM_BIN" serve "$MODEL_ID" \
      --served-model-name "$SERVED_NAME" \
      --host "$BIND_HOST" --port "$PORT" \
      --api-key "$VLLM_API_KEY" \
      --max-model-len "$MAX_MODEL_LEN" \
      --reasoning-parser qwen3 \
      --enable-auto-tool-choice --tool-call-parser qwen3_coder
    ;;
  mlx)
    MLX_MODEL="${MLX_MODEL:-mlx-community/Qwen3.5-9B-8bit}"
    PY="$HOME/.venv-mlx/bin/python"
    if [[ ! -x $PY ]]; then
      python3 -m venv "$HOME/.venv-mlx"
      "$PY" -m pip install -q --upgrade pip mlx-lm
    fi
    echo ">> mlx_lm.server serving $MLX_MODEL on $BIND_HOST:$PORT (no API key enforced)"
    exec "$PY" -m mlx_lm.server --model "$MLX_MODEL" --host "$BIND_HOST" --port "$PORT"
    ;;
  *) echo "BACKEND must be vllm or mlx"; exit 1 ;;
esac
