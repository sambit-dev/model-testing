"""RAG evals for the chatbot's document search (rag-api + Qwen3-Embedding-0.6B + Qdrant).

  ingest     upload the test corpus (data/rag_corpus: 7 .md, 1 multi-page PDF, 1 DOCX, built here)
             plus 3 real READMEs as distractors; time it
  retrieval  /search for every question: hit@1/3/5 and MRR@5 on the expected document, page hit for
             the PDF, both documents for two-document questions, top-1 score answerable vs not
  answer     /answer (retrieve + Qwen3.5-9B, thinking off): keyword check, judge, citations, abstention
  chatbot    the real Open WebUI flow (chat + message ids, streamed, server-side tool execution) with
             the "Document search" tool on and web search off: tool-call rate, keyword check, judge,
             cited source, abstention, latency
Judge: Qwen3.5-9B itself via LiteLLM (key evals), thinking off; self-judging, so treat it as indicative.

  uv run python rag_eval.py --out results/<ts>-rag [--limit N] [--skip-chatbot]
Needs rag-api on :3002, Open WebUI on :3000, LiteLLM on :4000 (rag.sh starts the port-forwards).
"""
import argparse
import asyncio
import io
import json
import re
import statistics
import time
import uuid
from pathlib import Path

import docx
import pymupdf as fitz
import httpx
from openai import AsyncOpenAI

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CORPUS = HERE / "data" / "rag_corpus"
QA = HERE / "data" / "rag_qa.jsonl"
DISTRACTORS = [REPO / "README.md", REPO.parent / "docai" / "README.md", REPO.parent / "itsm" / "README.md"]
MODEL = "qwen3.5-9b"
RAG_URL, WEBUI_URL, LITELLM_URL = "http://localhost:3002", "http://localhost:3000", "http://localhost:4000/v1"


def secret(path: str) -> str:
    return (REPO / "local" / path).read_text().strip()


rag = httpx.AsyncClient(base_url=RAG_URL, timeout=600,
                        headers={"Authorization": f"Bearer {secret('.secrets/rag-api-key')}"})
judge_llm = AsyncOpenAI(base_url=LITELLM_URL, api_key=secret(".secrets/litellm-key-evals"), timeout=600)


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else None


def mean(xs):
    return round(statistics.mean(xs), 3) if xs else None


# ---------- corpus ----------
def build_pdf(md: str) -> bytes:
    pdf = fitz.open()
    for page_text in md.split("<<<PAGE>>>"):
        page = pdf.new_page()
        page.insert_textbox(fitz.Rect(56, 56, 540, 790), page_text.strip(), fontsize=11, fontname="helv")
    return pdf.tobytes()


def build_docx(md: str) -> bytes:
    d = docx.Document()
    for block in md.split("\n\n"):
        block = block.strip()
        if block.startswith("#"):
            d.add_heading(block.lstrip("# "), level=min(block.count("#", 0, 3), 3))
        elif block:
            d.add_paragraph(block)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def corpus_files() -> list[tuple[str, bytes]]:
    files = []
    for p in sorted(CORPUS.glob("*.md")):
        if p.stem == "annual-report-2025":
            files.append((f"{p.stem}.pdf", build_pdf(p.read_text())))
        elif p.stem == "onboarding-guide":
            files.append((f"{p.stem}.docx", build_docx(p.read_text())))
        else:
            files.append((p.name, p.read_bytes()))
    for p in DISTRACTORS:
        if p.exists():
            files.append((f"{p.parent.name}-README.md", p.read_bytes()))
    return files


async def ingest() -> dict:
    files = corpus_files()
    names = {n for n, _ in files}
    for d in (await rag.get("/documents")).json()["documents"]:      # idempotent: replace earlier runs
        if d["filename"] in names:
            (await rag.delete(f"/documents/{d['document_id']}")).raise_for_status()
    rows, t0 = [], time.perf_counter()
    for name, data in files:
        t = time.perf_counter()
        r = await rag.post("/documents", files={"files": (name, data)})
        r.raise_for_status()
        d = r.json()["documents"][0]
        rows.append({"filename": name, "bytes": len(data), "pages": d["pages"], "chunks": d["chunks"],
                     "seconds": round(time.perf_counter() - t, 2)})
        print(f"   {name}: {d['pages']} pages, {d['chunks']} chunks, {rows[-1]['seconds']}s")
    total = time.perf_counter() - t0
    chunks = sum(r["chunks"] for r in rows)
    return {"documents": rows, "total_seconds": round(total, 2), "chunks": chunks,
            "chunks_per_second": round(chunks / total, 2)}


# ---------- retrieval ----------
async def retrieval(items: list[dict]) -> dict:
    rows = []
    for it in items:
        t = time.perf_counter()
        res = (await rag.post("/search", json={"query": it["q"], "top_k": 5})).json()["results"]
        ms = (time.perf_counter() - t) * 1000
        srcs = [r["source"] for r in res]
        row = {"id": it["id"], "type": it["type"], "ms": round(ms, 1), "top": srcs,
               "top1_score": res[0]["score"] if res else 0.0, "n": len(res)}
        if it["source"]:
            ranks = [srcs.index(s) + 1 for s in it["source"] if s in srcs]
            first = min(ranks) if ranks else None
            row.update(rank=first, hit1=first == 1, hit3=bool(first and first <= 3), hit5=first is not None,
                       rr=1 / first if first else 0.0, all_sources_top5=len(ranks) == len(it["source"]))
            if "page" in it:
                pages = [r["page"] for r in res[:3] if r["source"] == it["source"][0]]
                row["page_hit3"] = it["page"] in pages
        rows.append(row)
    ans = [r for r in rows if "rank" in r]
    na = [r for r in rows if "rank" not in r]
    by_type = {}
    for r in ans:
        by_type.setdefault(r["type"], []).append(r)
    return {
        "rows": rows,
        "answerable": len(ans),
        "hit@1": mean([r["hit1"] for r in ans]), "hit@3": mean([r["hit3"] for r in ans]),
        "hit@5": mean([r["hit5"] for r in ans]), "mrr@5": mean([r["rr"] for r in ans]),
        "by_type": {t: {"n": len(v), "hit@1": mean([r["hit1"] for r in v]), "mrr@5": mean([r["rr"] for r in v])}
                    for t, v in sorted(by_type.items())},
        "pdf_page_hit@3": mean([r["page_hit3"] for r in ans if "page_hit3" in r]),
        "multi_all_sources@5": mean([r["all_sources_top5"] for r in ans if r["type"] == "multi"]),
        "top1_score_answerable": mean([r["top1_score"] for r in ans]),
        "top1_score_answerable_min": min((r["top1_score"] for r in ans), default=None),
        "top1_score_unanswerable": mean([r["top1_score"] for r in na]),
        "top1_score_unanswerable_max": max((r["top1_score"] for r in na), default=None),
        "latency_ms_p50": pct([r["ms"] for r in rows], 50), "latency_ms_p95": pct([r["ms"] for r in rows], 95),
    }


# ---------- scoring ----------
ABSTAIN = re.compile(r"(do(es)? not (cover|contain|mention|include|have|specify|provide)|not (covered|mentioned|"
                     r"found|available|specified|included)|no (information|relevant|mention)|couldn't find|"
                     r"could not find|unable to find|لا تغطي|لا تحتوي|لم أجد|لا تتضمن|لا توجد|غير متوفر|لم يتم العثور|لا تذكر)",
                     re.I)

JUDGE = """You grade a chatbot answer against a reference answer taken from internal documents.
Question: {q}
Reference answer: {ref}
Chatbot answer: {ans}

{rule}
Reply with JSON only: {{"correct": 0 or 1, "reason": "<one short sentence>"}}"""
RULE_ANSWERABLE = ("correct=1 if the chatbot answer states the key facts of the reference (numbers, names, yes/no) "
                   "without contradicting it; extra correct detail is fine; any language is fine.")
RULE_NA = ("The documents do NOT contain this information. correct=1 only if the chatbot says it could not find "
           "it in the documents (it may suggest who to ask) and does not invent a specific policy, number or name.")


def keyword_pass(it: dict, ans: str) -> bool:
    a = ans.lower()
    return all(any(alt.lower() in a for alt in group) for group in it["must"])


async def judge(it: dict, ans: str) -> tuple[int, str]:
    na = not it["source"]
    for _ in range(2):
        r = await judge_llm.chat.completions.create(
            model=MODEL, temperature=0, max_tokens=200,
            messages=[{"role": "user", "content": JUDGE.format(q=it["q"], ref=it["reference"], ans=ans[:4000],
                                                                rule=RULE_NA if na else RULE_ANSWERABLE)}],
            extra_body={"chat_template_kwargs": {"enable_thinking": False}})
        m = re.search(r"\{.*\}", r.choices[0].message.content or "", re.S)
        try:
            j = json.loads(m.group(0))
            return int(j["correct"]), j.get("reason", "")
        except Exception:                                        # noqa: BLE001
            continue
    return 0, "judge parse error"


def score(it: dict, ans: str, judged: tuple[int, str], cited: bool) -> dict:
    na = not it["source"]
    row = {"id": it["id"], "type": it["type"], "answer": ans[:1500], "judge": judged[0], "judge_reason": judged[1],
           "cited": cited}
    if na:
        row["abstained"] = bool(ABSTAIN.search(ans))
    else:
        row["keyword"] = keyword_pass(it, ans)
    return row


def summarise(rows: list[dict], extra: tuple[str, ...] = ()) -> dict:
    ans = [r for r in rows if "keyword" in r]
    na = [r for r in rows if "abstained" in r]
    out = {
        "n": len(rows),
        "answerable_keyword": mean([r["keyword"] for r in ans]),
        "answerable_judge": mean([r["judge"] for r in ans]),
        "answerable_cited": mean([r["cited"] for r in ans]),
        "unanswerable_abstained_regex": mean([r["abstained"] for r in na]),
        "unanswerable_judge": mean([r["judge"] for r in na]),
        "overall_judge": mean([r["judge"] for r in rows]),
        "latency_s_p50": pct([r["seconds"] for r in rows], 50),
        "latency_s_p95": pct([r["seconds"] for r in rows], 95),
    }
    for k in extra:
        out[k] = mean([r[k] for r in rows if k in r])
    by_type = {}
    for r in rows:
        by_type.setdefault(r["type"], []).append(r["judge"])
    out["judge_by_type"] = {t: {"n": len(v), "judge": mean(v)} for t, v in sorted(by_type.items())}
    return out


# ---------- /answer ----------
async def answer_suite(items: list[dict], conc: int = 2) -> dict:
    sem = asyncio.Semaphore(conc)

    async def one(it):
        async with sem:
            t = time.perf_counter()
            d = (await rag.post("/answer", json={"question": it["q"], "top_k": 5})).json()
            secs = time.perf_counter() - t
            ans = d["answer"]
            row = score(it, ans, await judge(it, ans), bool(re.search(r"\[\d+\]", ans)))
            row["seconds"] = round(secs, 2)
            row["retrieve_s"] = d["timing"]["retrieve_s"]
            print(f"   answer {it['id']}: judge={row['judge']} {row.get('keyword', row.get('abstained'))}")
            return row
    rows = await asyncio.gather(*(one(it) for it in items))
    return {"summary": summarise(rows), "rows": rows}


# ---------- Open WebUI chatbot ----------
class WebUI:
    def __init__(self):
        self.c = httpx.AsyncClient(base_url=WEBUI_URL, timeout=600)

    async def login(self):
        r = await self.c.post("/api/v1/auths/signin",
                              json={"email": "admin@localhost", "password": secret(".webui-admin-password")})
        self.c.headers["Authorization"] = f"Bearer {r.json()['token']}"

    async def ask(self, q: str) -> tuple[dict, float]:
        """Same flow as the browser: saved chat, user + assistant message ids, streamed request, tools
        executed server-side in a background task, final message read back from the chat."""
        uid, aid, now = str(uuid.uuid4()), str(uuid.uuid4()), int(time.time())
        um = {"id": uid, "parentId": None, "childrenIds": [aid], "role": "user", "content": q,
              "timestamp": now, "models": [MODEL]}
        am = {"id": aid, "parentId": uid, "childrenIds": [], "role": "assistant", "content": "",
              "model": MODEL, "done": False, "timestamp": now}
        cid = (await self.c.post("/api/v1/chats/new", json={"chat": {
            "title": "rag-eval", "models": [MODEL], "messages": [um, am],
            "history": {"messages": {uid: um, aid: am}, "currentId": aid}}})).json()["id"]
        t0 = time.perf_counter()
        try:
            r = await self.c.post("/api/chat/completions", json={
                "model": MODEL, "stream": True, "chat_id": cid, "id": aid,
                "messages": [{"role": "user", "content": q}], "tool_ids": ["server:rag"],
                "features": {"web_search": False}, "params": {"function_calling": "native"}})
            r.raise_for_status()
            while time.perf_counter() - t0 < 600:
                m = (await self.c.get(f"/api/v1/chats/{cid}")).json()["chat"]["history"]["messages"][aid]
                if m.get("done"):
                    break
                await asyncio.sleep(1.5)
            return m, time.perf_counter() - t0
        finally:
            await self.c.delete(f"/api/v1/chats/{cid}")


async def chatbot_suite(items: list[dict], conc: int = 2) -> dict:
    ui = WebUI()
    await ui.login()
    sem = asyncio.Semaphore(conc)
    sources_all = {s for it in items for s in it["source"]} | {p.name for p in CORPUS.glob("*.md")}
    stems = {Path(s).stem for s in sources_all}

    async def one(it):
        async with sem:
            m, secs = await ui.ask(it["q"])
            out = m.get("output") or []
            calls = [o for o in out if o.get("type") == "function_call"]
            tool_called = any(o.get("name") == "search_documents" for o in calls)
            ans = re.sub(r"<details.*?</details>", "", m.get("content") or "", flags=re.S).strip()
            cited = any(s in ans for s in stems) or bool(re.search(r"\[\d+\]", ans))
            row = score(it, ans, await judge(it, ans), cited)
            row.update(seconds=round(secs, 2), tool_called=tool_called, tool_calls=len(calls),
                       queries=[json.loads(o.get("arguments") or "{}").get("query") for o in calls])
            print(f"   chatbot {it['id']}: tool={tool_called} judge={row['judge']} {secs:.0f}s")
            return row
    rows = await asyncio.gather(*(one(it) for it in items))
    s = summarise(rows, extra=("tool_called",))
    s["mean_tool_calls"] = mean([r["tool_calls"] for r in rows])
    return {"summary": s, "rows": rows}


# ---------- report ----------
def report(res: dict) -> str:
    ing, ret = res["ingest"], res["retrieval"]
    L = ["# RAG eval: chatbot document search", "",
         f"Run {res['started']}, {res['questions']} questions ({ret['answerable']} answerable, "
         f"{res['questions'] - ret['answerable']} not in the documents). Embeddings: qwen3-embedding-0.6b (vLLM CPU pod). "
         f"Generation and judge: qwen3.5-9b (Mac GPU); the judge is the same model, so judge scores are indicative.", "",
         "## Ingestion", "",
         f"{len(ing['documents'])} documents, {ing['chunks']} chunks in {ing['total_seconds']} s "
         f"({ing['chunks_per_second']} chunks/s, embedding on CPU).", "",
         "| Document | Pages | Chunks | Seconds |", "|---|---:|---:|---:|"]
    L += [f"| {d['filename']} | {d['pages']} | {d['chunks']} | {d['seconds']} |" for d in ing["documents"]]
    L += ["", "## Retrieval (`/search`, top 5)", "",
          "| Metric | Value |", "|---|---:|",
          f"| Hit@1 | {ret['hit@1']} |", f"| Hit@3 | {ret['hit@3']} |", f"| Hit@5 | {ret['hit@5']} |",
          f"| MRR@5 | {ret['mrr@5']} |", f"| PDF correct page in top 3 | {ret['pdf_page_hit@3']} |",
          f"| Two-document questions: both in top 5 | {ret['multi_all_sources@5']} |",
          f"| Top-1 score, answerable (mean / min) | {ret['top1_score_answerable']} / {ret['top1_score_answerable_min']} |",
          f"| Top-1 score, not in documents (mean / max) | {ret['top1_score_unanswerable']} / {ret['top1_score_unanswerable_max']} |",
          f"| Latency p50 / p95 | {ret['latency_ms_p50']} / {ret['latency_ms_p95']} ms |", "",
          "| Question type | n | Hit@1 | MRR@5 |", "|---|---:|---:|---:|"]
    L += [f"| {t} | {v['n']} | {v['hit@1']} | {v['mrr@5']} |" for t, v in ret["by_type"].items()]
    misses = [r for r in ret["rows"] if r.get("rank") != 1 and "rank" in r]
    if misses:
        L += ["", "Not ranked first: " + "; ".join(f"`{r['id']}` (rank {r['rank']}, top: {r['top'][0] if r['top'] else '-'})"
                                                  for r in misses)]
    for key, title in (("answer", "RAG service answers (`/answer`, thinking off)"),
                       ("chatbot", "Chatbot end to end (Open WebUI + Document search tool, web search off)")):
        if key not in res:
            continue
        s = res[key]["summary"]
        L += ["", f"## {title}", "", "| Metric | Value |", "|---|---:|"]
        if "tool_called" in s:
            L.append(f"| Model called `search_documents` | {s['tool_called']} (mean {s['mean_tool_calls']} calls) |")
        L += [f"| Answerable: keyword check | {s['answerable_keyword']} |",
              f"| Answerable: judge correct | {s['answerable_judge']} |",
              f"| Answerable: cites a source | {s['answerable_cited']} |",
              f"| Not in documents: abstained (regex) | {s['unanswerable_abstained_regex']} |",
              f"| Not in documents: judge correct | {s['unanswerable_judge']} |",
              f"| Overall judge correct | {s['overall_judge']} |",
              f"| Latency p50 / p95 | {s['latency_s_p50']} / {s['latency_s_p95']} s |", "",
              "| Question type | n | Judge correct |", "|---|---:|---:|"]
        L += [f"| {t} | {v['n']} | {v['judge']} |" for t, v in s["judge_by_type"].items()]
        bad = [r for r in res[key]["rows"] if not r["judge"]]
        if bad:
            L += ["", "Judged wrong:"]
            L += [f"- `{r['id']}`: {r['judge_reason']}" + ("" if r.get("tool_called", True) else " (tool not called)")
                  for r in bad]
    return "\n".join(L) + "\n"


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--skip-chatbot", action="store_true")
    a = ap.parse_args()
    out = HERE / a.out
    out.mkdir(parents=True, exist_ok=True)
    items = [json.loads(line) for line in QA.read_text().splitlines() if line.strip()]
    if a.limit:
        items = items[:a.limit] + [i for i in items if not i["source"]][:1]
    res = {"started": time.strftime("%Y-%m-%d %H:%M"), "questions": len(items)}
    print(">> ingest");    res["ingest"] = await ingest()
    print(">> retrieval"); res["retrieval"] = await retrieval(items)
    print(f"   hit@1 {res['retrieval']['hit@1']}  hit@5 {res['retrieval']['hit@5']}  mrr {res['retrieval']['mrr@5']}")
    print(">> answer");    res["answer"] = await answer_suite(items)
    if not a.skip_chatbot:
        print(">> chatbot"); res["chatbot"] = await chatbot_suite(items)
    (out / "rag.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    (out / "rag_summary.md").write_text(report(res))
    print(f">> {out / 'rag_summary.md'}")


if __name__ == "__main__":
    asyncio.run(main())
