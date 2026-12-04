#!/usr/bin/env bash
# Standard benchmarks with lm-evaluation-harness against the local Qwen3.5-9B, through LiteLLM
# ("evals" key, traced in Langfuse). Chat-completions APIs return no log-likelihoods, so only
# generative tasks: gsm8k_cot_zeroshot (math), ifeval (instruction following),
# arc_challenge_chat (science multiple choice). Thinking off.
#   ./bench.sh <out-dir> [limit-per-task]     default limit 50 (quick; roughly ±7 points)
set -euo pipefail
cd "$(dirname "$0")"
OUT="${1:?out dir}"; LIMIT="${2:-50}"
export OPENAI_API_KEY="$(cat ../local/.secrets/litellm-key-evals)" HF_DATASETS_TRUST_REMOTE_CODE=1
MODEL_ARGS="model=qwen3.5-9b,base_url=http://localhost:4000/v1/chat/completions,num_concurrent=8,max_retries=3,tokenized_requests=False,timeout=900"

run() {  # tasks, extra gen_kwargs JSON
  ~/.local/bin/uv run lm_eval run --model local-chat-completions --model_args "$MODEL_ARGS" \
    --tasks "$1" --apply_chat_template \
    --gen_kwargs "{\"chat_template_kwargs\": {\"enable_thinking\": false}$2}" \
    --limit "$LIMIT" --output_path "$OUT/bench" --log_samples
}

# gsm8k_cot_zeroshot caps answers at 256 tokens; Qwen's chat-style working runs longer and gets cut
# off before the final number, so allow 1024.
run gsm8k_cot_zeroshot ', "max_gen_toks": 1024'
run ifeval ""
# arc_challenge_chat ends with a pre-filled assistant turn ("The best answer is"); over a chat API
# vLLM must be told to continue that message instead of starting a new reply.
run arc_challenge_chat ', "continue_final_message": true, "add_generation_prompt": false'
