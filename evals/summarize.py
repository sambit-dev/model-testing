"""Writes <run-dir>/summary.md from the result files of app_tasks.py, bench.sh and load.py."""
import glob
import json
import sys
from pathlib import Path

run = Path(sys.argv[1])
md = [f"# Qwen3.5-9B evals — {run.name}", ""]

app = run / "app_tasks.json"
if app.exists():
    md += ["## App tasks (Langfuse datasets `itsm-templates`, `chatbot-qa`; per-item scores in Langfuse)", ""]
    for suite, s in json.loads(app.read_text()).items():
        md += [f"**{suite}** — n={s.pop('n')}, task errors={s.pop('errors')}", "",
               "| metric | value |", "|---|---|"]
        md += [f"| {k} | {v} |" for k, v in s.items()]
        md.append("")
    md += ["Rates are 0–1 (share of cases); judge scores are 1–5 from Qwen judging itself (thinking off), "
           "so read them as indicative. `pass` for ITSM = every rule check passed for that case.", ""]

bench = sorted(glob.glob(str(run / "bench" / "*" / "results_*.json")))
if bench:
    md += ["## Standard benchmarks (lm-evaluation-harness, thinking off)", "",
           "| task | metric | score | ± stderr | n |", "|---|---|---|---|---|"]
    keep = {"gsm8k_cot_zeroshot": ["exact_match,flexible-extract", "exact_match,strict-match"],
            "ifeval": ["prompt_level_strict_acc,none", "inst_level_strict_acc,none"],
            "arc_challenge_chat": ["exact_match,remove_whitespace"]}
    latest = {}  # task -> (results, n): a re-run of a task replaces the earlier result
    for f in bench:  # sorted: file names carry a timestamp
        r = json.loads(Path(f).read_text())
        for task, res in r["results"].items():
            latest[task] = (res, (r.get("n-samples", {}).get(task) or {}).get("effective", ""))
    for task, (res, n) in latest.items():
        if True:
            for m in keep.get(task, []):
                if m in res:
                    se = res.get(m.replace(",", "_stderr,"))
                    se = f"{se:.3f}" if isinstance(se, (int, float)) else "–"
                    md.append(f"| {task} | {m.split(',')[0]} ({m.split(',')[1]}) | {res[m]:.3f} | {se} | {n} |")
    md += ["", "Subsets (`--limit`), so compare runs with each other rather than with published full-set scores.", ""]

load = run / "load.json"
if load.exists():
    md += ["## Speed / load (256 output tokens, ~390 prompt tokens, thinking off)", "",
           "| target | concurrent | ok/req | TTFT p50 / p95 (s) | latency p50 / p95 (s) | tok/s per stream | total tok/s |",
           "|---|---|---|---|---|---|---|"]
    for r in json.loads(load.read_text()):
        md.append(f"| {r['target']} | {r['concurrency']} | {r['ok']}/{r['requests']} | "
                  f"{r['ttft_p50_s']} / {r['ttft_p95_s']} | {r['latency_p50_s']} / {r['latency_p95_s']} | "
                  f"{r['stream_tok_s']} | {r['total_tok_s']} |")
    md += ["", "`litellm` vs `vllm-direct` at the same concurrency is the gateway's overhead.", ""]

(run / "summary.md").write_text("\n".join(md))
print("\n".join(md))
