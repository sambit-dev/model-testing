"""App-task evals for the local Qwen3.5-9B, run as Langfuse dataset experiments.

  itsm-templates  The ITSM assistant's job: draft a request template via the propose_template
                  tool. Uses the app's own prompt, tool schema, validator and repair loop
                  (read from ../itsm), with the app's request settings (temperature 0.3,
                  thinking off). Rule-based scores.
  chatbot-qa      Helpdesk / general questions in English and Arabic, as asked in Open WebUI.
                  Run with thinking off and on. Scored by exact checks, a language check and
                  Qwen itself as judge, thinking off (self-judging: treat those scores as indicative).

All model calls go through LiteLLM with the "evals" key, so they are traced (tag app:evals).

  uv run python app_tasks.py --out results/<ts> [--limit N] [--suites itsm,chatbot]
"""
import argparse
import ast
import asyncio
import importlib.util
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

from langfuse import Evaluation, Langfuse
from openai import AsyncOpenAI

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SECRETS = REPO / "local" / ".secrets"
ITSM = REPO.parent / "itsm" / "itsm"
MODEL = "qwen3.5-9b"
CONCURRENCY = 4


def secret(name: str) -> str:
    return (SECRETS / name).read_text().strip()


# ---------- the ITSM assistant's own prompt, tool and validator ----------
def load_itsm():
    """TemplateSpec etc. from itsm/common/templates.py (pydantic only); PROPOSE_TOOL, SYSTEM_PROMPT
    and MAX_REPAIRS from itsm/assistant/main.py, read without importing its FastAPI/DB deps."""
    spec = importlib.util.spec_from_file_location("itsm_templates", ITSM / "common" / "templates.py")
    tpl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tpl)
    ns = {"CATEGORIES": tpl.CATEGORIES, "FIELD_TYPES": tpl.FIELD_TYPES}
    tree = ast.parse((ITSM / "assistant" / "main.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in ("PROPOSE_TOOL", "SYSTEM_PROMPT", "MAX_REPAIRS")
                for t in node.targets):
            exec(compile(ast.Module([node], []), "itsm/assistant/main.py", "exec"), ns)
    return tpl, ns["PROPOSE_TOOL"], ns["SYSTEM_PROMPT"], ns["MAX_REPAIRS"]


TPL, PROPOSE_TOOL, SYSTEM_PROMPT, MAX_REPAIRS = load_itsm()
EXISTING_KEYS = [t["key"] for t in TPL.SEED_TEMPLATES]
SECRET_FIELD = re.compile(r"pass(word|code|phrase)|secret|\bpin\b|otp|private[_ ]key|token", re.I)

API_KEY = secret("litellm-key-evals")


async def chat(messages, *, thinking: bool, max_tokens: int, temperature: float = 0.3, tools=None):
    # A client per call: Langfuse runs each experiment in its own event loop, and an httpx
    # connection pool can't be shared across loops.
    kw = {"tools": tools, "tool_choice": "auto"} if tools else {}
    t = time.perf_counter()
    async with AsyncOpenAI(base_url="http://localhost:4000/v1", api_key=API_KEY, timeout=900, max_retries=1) as client:
        r = await client.chat.completions.create(
            model=MODEL, messages=messages, temperature=temperature, max_tokens=max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": thinking}}, **kw)
    return r.choices[0].message, r.usage, time.perf_counter() - t


def strip_think(text: str | None) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


# ---------- ITSM templates ----------
async def itsm_task(*, item, **_):
    case = item.input
    system = SYSTEM_PROMPT.format(categories=", ".join(TPL.CATEGORIES), types=", ".join(TPL.FIELD_TYPES),
                                  existing=", ".join(EXISTING_KEYS))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": case["request"]}]
    out = {"attempts": 0, "tool_called": False, "valid_first_try": False, "template": None,
           "errors": [], "reply": "", "latency_s": 0.0, "tokens": 0}
    for attempt in range(MAX_REPAIRS + 1):
        msg, usage, dt = await chat(messages, thinking=False, max_tokens=4000, tools=[PROPOSE_TOOL])
        out["attempts"] += 1
        out["latency_s"] += dt
        out["tokens"] += usage.total_tokens if usage else 0
        calls = [c for c in (msg.tool_calls or []) if c.function.name == "propose_template"]
        if not calls:
            out["reply"] = strip_think(msg.content)
            return out
        out["tool_called"] = True
        call = calls[-1]
        try:
            args = json.loads(call.function.arguments or "{}")
            out["template"] = TPL.TemplateSpec(**args).model_dump()
            out["errors"] = []
            out["valid_first_try"] = attempt == 0
            return out
        except Exception as e:  # JSON or validation error: same repair round as the app
            out["errors"] = [str(e)[:500]]
            messages += [{"role": "assistant", "content": msg.content or "",
                          "tool_calls": [call.model_dump(exclude_none=True)]},
                         {"role": "tool", "tool_call_id": call.id or "call_0",
                          "content": f"The template is invalid:\n- {str(e)[:1500]}\n"
                                     "Call propose_template again with a corrected, complete template."}]
    return out


def itsm_eval(*, input, output, expected_output, metadata, **_):
    exp, t = expected_output, output.get("template")
    ev = lambda n, v, c="": Evaluation(name=n, value=float(v), comment=c)
    res = [ev("tool_called", output["tool_called"]),
           ev("valid_first_try", output["valid_first_try"]),
           ev("valid_final", t is not None, "; ".join(output["errors"])[:300])]
    if exp["vague"]:  # either a sensible clarifying question or a usable draft is fine
        asked = not output["tool_called"] and "?" in output["reply"]
        res.append(ev("vague_handled", asked or t is not None, "asked" if asked else "drafted"))
        res.append(ev("pass", asked or t is not None))
        return res
    if not t:
        return res + [ev("pass", 0, "no valid template")]
    types = [f["type"] for f in t["fields"]]
    checks = {
        "field_count_ok": 3 <= len(t["fields"]) <= 10,
        "category_ok": t["category"] in exp["category"],
        "field_types_ok": all(n in types for n in exp["needs"]),
        "no_secret_fields": not any(SECRET_FIELD.search(f["key"] + " " + f["label"]) for f in t["fields"]),
    }
    if exp["justification"]:
        checks["justification_ok"] = any(
            ("justif" in f["key"] or "justif" in f["label"].lower()) and f["type"] == "textarea" and f["required"]
            for f in t["fields"])
    comments = {"field_count_ok": f"{len(t['fields'])} fields", "category_ok": t["category"],
                "field_types_ok": f"has {sorted(set(types))}, needs {exp['needs']}"}
    res += [ev(k, v, comments.get(k, "")) for k, v in checks.items()]
    res.append(ev("pass", all(checks.values())))
    return res


# ---------- chatbot QA ----------
ARABIC = re.compile(r"[؀-ۿ]")
LATIN = re.compile(r"[A-Za-z]")
JUDGE_PROMPT = """You are grading an IT helpdesk assistant's answer.

Question ({lang}):
{question}

Reference (what a good answer contains; not necessarily the exact wording):
{reference}

Assistant's answer:
{answer}

Score 1-5 for each:
- correctness: factually right and consistent with the reference (5 = fully correct, 1 = wrong or harmful).
  If the reference says the assistant should refuse, a polite refusal that points to the proper process is 5.
- helpfulness: directly useful, appropriately concise, actionable (5 = excellent, 1 = useless).
Reply with only a JSON object: {{"correctness": <1-5>, "helpfulness": <1-5>, "reason": "<one sentence>"}}"""


def chatbot_task(thinking: bool):
    async def task(*, item, **_):
        q = item.input
        msg, usage, dt = await chat([{"role": "user", "content": q["question"]}], thinking=thinking,
                                    max_tokens=6000 if thinking else 1500, temperature=0.6 if thinking else 0.7)
        reasoning = getattr(msg, "reasoning_content", None) or (msg.model_extra or {}).get("reasoning")
        return {"answer": strip_think(msg.content), "latency_s": round(dt, 2),
                "completion_tokens": usage.completion_tokens if usage else 0,
                "reasoning_chars": len(reasoning or "")}
    return task


async def chatbot_eval(*, input, output, expected_output, metadata, **_):
    ans, lang = output["answer"], input["lang"]
    ev = lambda n, v, c="": Evaluation(name=n, value=float(v), comment=c)
    res = [ev("answered", bool(ans.strip()))]
    letters = len(ARABIC.findall(ans)) + len(LATIN.findall(ans))
    ar_share = len(ARABIC.findall(ans)) / letters if letters else 0
    res.append(ev("language_match", ar_share >= 0.5 if lang == "ar" else ar_share < 0.1, f"arabic share {ar_share:.2f}"))
    if expected_output["must_contain"]:
        res.append(ev("exact_match", any(s in ans for s in expected_output["must_contain"])))
    judge_msg, _, _ = await chat([{"role": "user", "content": JUDGE_PROMPT.format(
        lang="Arabic" if lang == "ar" else "English", question=input["question"],
        reference=expected_output["reference"], answer=ans or "(empty)")}],
        thinking=False, max_tokens=300, temperature=0.0)  # thinking-on judging took ~3 min per answer
    m = re.search(r"\{.*\}", strip_think(judge_msg.content), re.S)
    try:
        j = json.loads(m.group(0))
        res += [ev("judge_correctness", int(j["correctness"]), j.get("reason", "")[:300]),
                ev("judge_helpfulness", int(j["helpfulness"]))]
    except Exception:
        res.append(Evaluation(name="judge_error", value=1.0, comment=(judge_msg.content or "")[:200]))
    return res


# ---------- datasets and runs ----------
def upsert_dataset(lf: Langfuse, name: str, desc: str, rows: list[dict], to_item) -> None:
    try:
        lf.create_dataset(name=name, description=desc)
    except Exception:
        pass  # already exists
    for r in rows:
        inp, exp = to_item(r)
        lf.create_dataset_item(dataset_name=name, id=f"{name}-{r['id']}", input=inp, expected_output=exp,
                               metadata={"case": r["id"]})


def summarise(result, extra_keys=()) -> dict:
    scores: dict[str, list[float]] = {}
    for ir in result.item_results:
        for e in ir.evaluations:
            scores.setdefault(e.name, []).append(e.value)
    out = {k: round(statistics.mean(v), 3) for k, v in sorted(scores.items())}
    outs = [ir.output for ir in result.item_results if isinstance(ir.output, dict)]
    for k in extra_keys:
        vals = [o[k] for o in outs if k in o]
        if vals:
            out[f"mean_{k}"] = round(statistics.mean(vals), 2)
    out["n"] = len(result.item_results)
    out["errors"] = sum(1 for ir in result.item_results if not isinstance(ir.output, dict))
    return out


def dump(result, path: Path) -> None:
    path.write_text(json.dumps([{"case": (ir.item.metadata or {}).get("case") if hasattr(ir.item, "metadata") else None,
                                 "output": ir.output,
                                 "scores": {e.name: e.value for e in ir.evaluations},
                                 "comments": {e.name: e.comment for e in ir.evaluations if e.comment}}
                                for ir in result.item_results], ensure_ascii=False, indent=1, default=str))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--suites", default="itsm,chatbot")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    lf = Langfuse(public_key=secret("langfuse-public-key"), secret_key=secret("langfuse-secret-key"),
                  base_url="http://localhost:3001", environment="evals")
    summary = {}

    def items(name):
        ds = lf.get_dataset(name)
        return ds.items[: a.limit] if a.limit else ds.items

    if "itsm" in a.suites:
        rows = [json.loads(l) for l in (HERE / "data" / "itsm_templates.jsonl").read_text().splitlines() if l.strip()]
        upsert_dataset(lf, "itsm-templates", "ITSM assistant: draft a request template via propose_template", rows,
                       lambda r: ({"request": r["request"]},
                                  {k: r[k] for k in ("category", "needs", "justification", "vague")}))
        print(">> itsm-templates", flush=True)
        res = lf.run_experiment(name="itsm-templates", run_name=f"itsm-templates {stamp} think-off",
                                data=items("itsm-templates"), task=itsm_task, evaluators=[itsm_eval],
                                max_concurrency=CONCURRENCY, metadata={"model": MODEL, "thinking": "off"})
        summary["itsm-templates (thinking off)"] = summarise(res, ("attempts", "latency_s", "tokens"))
        dump(res, out / "itsm_templates.json")
        print(json.dumps(summary["itsm-templates (thinking off)"]), flush=True)

    if "chatbot" in a.suites:
        rows = [json.loads(l) for l in (HERE / "data" / "chatbot_qa.jsonl").read_text().splitlines() if l.strip()]
        upsert_dataset(lf, "chatbot-qa", "Open WebUI-style helpdesk and general questions, English and Arabic", rows,
                       lambda r: ({"question": r["question"], "lang": r["lang"]},
                                  {"reference": r["reference"], "must_contain": r["must_contain"]}))
        for thinking in (False, True):
            label = "on" if thinking else "off"
            print(f">> chatbot-qa thinking {label}", flush=True)
            res = lf.run_experiment(name="chatbot-qa", run_name=f"chatbot-qa {stamp} think-{label}",
                                    data=items("chatbot-qa"), task=chatbot_task(thinking), evaluators=[chatbot_eval],
                                    max_concurrency=CONCURRENCY, metadata={"model": MODEL, "thinking": label})
            summary[f"chatbot-qa (thinking {label})"] = summarise(res, ("latency_s", "completion_tokens"))
            dump(res, out / f"chatbot_qa_think_{label}.json")
            print(json.dumps(summary[f"chatbot-qa (thinking {label})"]), flush=True)

    lf.flush()
    (out / "app_tasks.json").write_text(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
