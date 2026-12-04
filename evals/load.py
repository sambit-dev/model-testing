"""Speed/load test for the local Qwen3.5-9B: streaming requests at 1 / 4 / 8 concurrent users,
through LiteLLM (:4000, "evals" key) and straight to vLLM (:8000) to show the gateway's overhead.
Each request: the same ~300-token prompt, exactly 256 output tokens (ignore_eos), thinking off.

  uv run python load.py --out results/<ts> [--requests 10] [--levels 1,4,8]
"""
import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
SECRETS = REPO / "local"
OUT_TOKENS = 256
PASSAGE = (
    "The service desk handles incidents, service requests and changes. Every ticket is approved by the "
    "Security team and implemented by the Network team. Incidents are prioritised by impact and urgency; "
    "a P1 incident affects many users or a critical service and must be acknowledged within fifteen minutes. "
    "Service requests are raised from templates that collect the details each team needs, such as the "
    "source and destination of a firewall rule, the access profile for VPN, or the size of a new subnet. "
    "Changes are classed as standard, normal or emergency. Standard changes are pre-approved and low risk; "
    "normal changes go to the change advisory board, which meets weekly; emergency changes can be approved "
    "by the on-call manager at any time but must be reviewed afterwards. The knowledge base holds articles "
    "written by the Security and Network teams, and the portal suggests relevant articles while a user is "
    "raising a ticket, which deflects a large share of simple requests. ") * 2
PROMPT = PASSAGE + "\nExplain this process to a new employee in detail, step by step."

TARGETS = {
    "litellm": ("http://localhost:4000/v1/chat/completions", (SECRETS / ".secrets" / "litellm-key-evals")),
    "vllm-direct": ("http://localhost:8000/v1/chat/completions", (SECRETS / ".api-key")),
}


async def one(client: httpx.AsyncClient, url: str, key: str) -> dict:
    body = {"model": "qwen3.5-9b", "stream": True, "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": PROMPT}], "max_tokens": OUT_TOKENS,
            "temperature": 0.7, "ignore_eos": True, "chat_template_kwargs": {"enable_thinking": False}}
    t0 = time.perf_counter()
    ttft, out_tokens, prompt_tokens = None, 0, 0
    try:
        async with client.stream("POST", url, json=body, headers={"Authorization": f"Bearer {key}"}) as r:
            if r.status_code != 200:
                return {"error": f"HTTP {r.status_code}: {(await r.aread())[:200]!r}"}
            async for line in r.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[6:])
                if chunk.get("choices") and ttft is None:
                    d = chunk["choices"][0].get("delta") or {}
                    if d.get("content") or d.get("reasoning_content") or d.get("reasoning"):
                        ttft = time.perf_counter() - t0
                if chunk.get("usage"):
                    out_tokens = chunk["usage"].get("completion_tokens", 0)
                    prompt_tokens = chunk["usage"].get("prompt_tokens", 0)
    except httpx.HTTPError as e:
        return {"error": f"{type(e).__name__}: {e}"}
    total = time.perf_counter() - t0
    gen = total - (ttft or total)
    return {"ttft": ttft, "total": total, "out_tokens": out_tokens, "prompt_tokens": prompt_tokens,
            "stream_tps": out_tokens / gen if gen > 0 and out_tokens else 0}


def pct(vals, p):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, round(p / 100 * (len(vals) - 1)))] if vals else None


async def level(url: str, key: str, conc: int, n: int) -> dict:
    sem = asyncio.Semaphore(conc)
    async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10)) as client:
        async def run():
            async with sem:
                return await one(client, url, key)
        t0 = time.perf_counter()
        rs = await asyncio.gather(*[run() for _ in range(n)])
        wall = time.perf_counter() - t0
    ok = [r for r in rs if "error" not in r]
    errs = [r["error"] for r in rs if "error" in r]
    r2 = lambda v: round(v, 2) if v is not None else None
    return {"concurrency": conc, "requests": n, "ok": len(ok), "errors": len(errs), "first_error": errs[0] if errs else "",
            "prompt_tokens": ok[0]["prompt_tokens"] if ok else 0,
            "ttft_p50_s": r2(pct([r["ttft"] for r in ok if r["ttft"]], 50)),
            "ttft_p95_s": r2(pct([r["ttft"] for r in ok if r["ttft"]], 95)),
            "latency_p50_s": r2(pct([r["total"] for r in ok], 50)),
            "latency_p95_s": r2(pct([r["total"] for r in ok], 95)),
            "stream_tok_s": r2(statistics.mean([r["stream_tps"] for r in ok])) if ok else None,
            "total_tok_s": r2(sum(r["out_tokens"] for r in ok) / wall)}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--requests", type=int, default=10)
    ap.add_argument("--levels", default="1,4,8")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for name, (url, keyfile) in TARGETS.items():
        key = keyfile.read_text().strip()
        await level(url, key, 1, 1)  # warm-up
        for conc in [int(x) for x in a.levels.split(",")]:
            r = {"target": name, **await level(url, key, conc, max(a.requests, conc))}
            print(json.dumps(r), flush=True)
            results.append(r)
    (out / "load.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
