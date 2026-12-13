# Chatbot app: specification and decision record

Status: living document, last updated 2026-12-13.
Scope: the local chatbot stack in this repo (Open WebUI on the `llm-local` kind cluster, backed by Qwen3.5-9B on the Mac GPU), its features and integrations. The AKS GPU deployment of the same model is covered in the [README](../README.md).

Each decision records **what** was decided, **why**, and its **status**. Where a decision changed an earlier one, the earlier one is kept and marked *superseded*.

---

## 1. Overview

```
Browser :3000 ─> Open WebUI (v0.12.5, login required)
                  │
                  ├─ chat + background tasks ──> LiteLLM :4000 ──> vLLM qwen3.5-9b (Mac GPU, vllm-metal)
                  │      key open-webui            │  qwen3.5-9b-fast = same model, thinking off
                  │                                │  qwen3-embedding-0.6b (CPU pod)
                  │                                └─ every call traced ──> Langfuse :3001
                  ├─ documents (paperclip / Knowledge) ─ embeddings via LiteLLM ─> Qdrant (rag-qdrant)
                  ├─ web search (DuckDuckGo) and memory (built in)
                  ├─ tool server "Gmail" (OpenAPI) ──> gmail-api ──> Google OAuth / Gmail API   [blocked by DLP]
                  └─ tool server "Bank database" (MCP) ──> bank-mcp ── read-only ──> bank-postgres
```

All components run in namespace `llm` of the kind cluster `llm-local` (Colima VM), except the chat model, which runs natively on macOS.

| Component | Where | Code / manifest |
|---|---|---|
| Chat model Qwen3.5-9B | macOS, vllm-metal on 127.0.0.1:8000 | `local/start-model.sh`, `local/deploy.sh` |
| LiteLLM gateway + Langfuse | pods | `k8s/litellm`, `k8s/langfuse`, `local/deploy-llmops.sh` |
| Embedding model Qwen3-Embedding-0.6B | pod (vLLM CPU) | `k8s/embedding` |
| Open WebUI | pod | `k8s/local/open-webui.yaml`, `local/open-ui.sh` |
| Qdrant | pod | `k8s/qdrant/qdrant.yaml` |
| Gmail plugin | pod | `gmail/`, `k8s/gmail`, `local/deploy-gmail.sh`, `local/open-gmail.sh` |
| Bank database + MCP server | 2 pods | `bankdb/`, `k8s/bankdb`, `local/deploy-bankdb.sh` |

---

## 2. Platform

### D1. Serve Qwen3.5-9B with vLLM; run it natively on the Mac GPU locally
- **Decision:** On AKS, vLLM serves `Qwen/Qwen3.5-9B` on a GPU node. Locally, the model runs **natively on macOS** with vllm-metal (vLLM on MLX/Metal); the cluster reaches it through a selectorless Service + EndpointSlice (`vllm-qwen35-9b.llm:8000` → `host.lima.internal:8000`). Fallback: `BACKEND=mlx` (mlx_lm.server).
- **Why:** The Linux VM that hosts kind can't use the Apple GPU. Keeping the same service name, API and model name (`qwen3.5-9b`) means apps behave the same locally and on AKS.
- **Status:** In place. Measured speed: ~16 tokens/s generation (full precision).

### D2. Local cluster: kind on Colima, 6 CPU / 16 GB / 80 GB disk
- **Decision:** `local/setup-cluster.sh` creates the Colima VM with `--cpu 6 --memory 16 --disk 80`.
- **Why:** The disk was grown from 40 GB to 80 GB on 2026-12-12 after it filled up (Qdrant failed with "No space left on device"). Many apps share the single node (ITSM, DocAI, Langfuse, LiteLLM, Open WebUI, embedding vLLM).
- **Status:** In place. With everything deployed, node memory requests are ~73% of the VM.

### D3. Every app calls models through LiteLLM, traced in Langfuse
- **Decision:** Apps never call vLLM directly. Each app has its own LiteLLM virtual key (`open-webui`, `itsm-assistant`, `evals`), tagged `app:<name>`. Open WebUI forwards the signed-in user's email (Langfuse user) and the chat id (Langfuse session).
- **Why:** One place for keys, model routing and per-app/per-user tracing of every request and response.
- **Status:** In place. Allowed models per key: `qwen3.5-9b`, `qwen3.5-9b-fast`, `qwen3-embedding-0.6b`.

### D4. Open WebUI as the chat front end; settings applied through its admin API
- **Decision:** Open WebUI v0.12.5, login required (admin `admin@localhost`, generated password), sign-up off, reachable only on the Mac (port-forward to localhost:3000). `local/open-ui.sh` applies every setting through the admin API (and the config table for memory) on each run; the manifest's env vars only seed a fresh database.
- **Why:** Open WebUI stores most settings in its database, so env vars alone don't change an existing install. Re-running one idempotent script keeps the live config equal to what's in git.
- **Status:** In place.

---

## 3. Chat features

### D5. Web search: on by default, model decides when to search
- **Decision:** `search_web` / `fetch_url` tools with the DuckDuckGo library (no API key, falls back across engines), 5 results. A CA bundle (macOS roots + the corporate Netskope root) is mounted so the pod can reach the internet through the TLS-inspecting proxy.
- **Status:** In place.

### D6. Memory: on, with a background review after every turn
- **Decision:** The model can save and recall memories; saved memories go into every new chat; a background review after each turn extracts durable preferences. Users manage them in Settings > Personalization > Memory.
- **Status:** In place. **Known cost:** the review runs on the chat model with thinking on (see O1).

---

## 4. Documents in the chat (RAG)

### D7. Use Open WebUI's built-in document handling; remove the separate RAG service
- **Decision (2026-12-13):** Users upload documents in the chat (paperclip) or into shared collections (Workspace > Knowledge, `#` in a chat) and ask about them. This is Open WebUI's built-in RAG. The separate pipeline (rag-api pod, upload page :3002, tool "Document search", LiteLLM key `rag-service`, `rag/` code, `deploy-rag.sh`, `open-rag.sh`, RAG evals) was **removed**.
- **Why:** The requirement is "upload a document in the chatbot and query it there". One pipeline instead of two separate document stores that couldn't see each other's files.
- **Supersedes:** the rag-api service with its own upload page (2026-12-12).
- **Status:** In place. The test corpus (`evals/data/rag_corpus`) and the 36 questions (`evals/data/rag_qa.jsonl`) are kept.

### D8. Embeddings: Qwen3-Embedding-0.6B through LiteLLM
- **Decision:** `RAG_EMBEDDING_ENGINE=openai`, model `qwen3-embedding-0.6b`, base URL LiteLLM, key `open-webui`; batch 16; top-k 5; chunks of 1000 characters with 100 overlap. `open-ui.sh` re-indexes Knowledge when the embedding model changes or Qdrant has no Open WebUI collections.
- **Why:** The default (`all-MiniLM-L6-v2`, in the Open WebUI pod) is English-only; Qwen3-Embedding handles Arabic and English, and calls go through the gateway and are traced.
- **Status:** In place. Verified: English and Arabic questions answered correctly with citations.

### D9. Vector store: Qdrant
- **Decision:** `VECTOR_DB=qdrant`, `QDRANT_URI=http://rag-qdrant.llm.svc.cluster.local:6333`, collections prefixed `open-webui` (multitenancy mode). Qdrant moved to its own manifest `k8s/qdrant/qdrant.yaml`; the name `rag-qdrant` was kept so its volume carries over.
- **Why:** Persistent, inspectable vector store outside the Open WebUI pod (instead of the built-in Chroma file inside it).
- **Status:** In place. Vectors are 1024-dim.

### D10. Seed a shared "Company documents" collection
- **Decision:** The 12 documents from the removed pipeline (9 fictional policies/reports incl. one in Arabic, plus the docai, itsm and model-testing READMEs under distinct names) were uploaded into the Knowledge collection **Company documents**.
- **Status:** Done (data in the local Open WebUI database, not in git).

### D11. Embedding pod memory limit 8 Gi → 10 Gi
- **Decision:** `k8s/embedding/qwen3-embedding.yaml` limit raised to 10 Gi.
- **Why:** At 8 Gi the pod was OOM-killed at start-up (~4 GiB fp32 weights + 2 GiB KV cache + runtime), so uploads failed with "processing failed".
- **Status:** In place, stable since.

---

## 5. Performance

### D12. Background tasks run on `qwen3.5-9b-fast` (thinking off)
- **Decision:** LiteLLM model `qwen3.5-9b-fast` = same vLLM backend with `chat_template_kwargs: {enable_thinking: false}`. Open WebUI's task model (`TASK_MODEL_EXTERNAL`) uses it for titles, tags, follow-ups and search/retrieval query generation. It's also selectable in the chat for quick answers.
- **Why (measured):** Each message triggered up to 6 background tasks; with thinking on, each produced 2,500–4,700 reasoning tokens (160–290 s at ~16 tokens/s) and queued ahead of answers. A title on the fast model takes 0.9 s (5 tokens); the thinking model used its whole 1,500-token budget without answering. A document question went from **~163 s to 6.5 s**.
- **Status:** In place.

---

## 6. Integrations

### D13. Gmail plugin: per-user OAuth, human-confirmed sending
- **Decision:** `gmail-api` pod registered as OpenAPI tool server **Gmail** (`server:gmail`), session auth (Open WebUI forwards the user's token; each user reaches only their own connection). Scopes `gmail.readonly` + `gmail.compose`. Refresh tokens stored encrypted (Fernet). `gmail_send_email` only stages an email; it is sent when the user presses **Send** on a confirmation page (:3003). Email content is marked untrusted in tool results.
- **Why:** Sending needs a human click so instructions hidden in an email can't make the chatbot send mail.
- **Status (2026-12-13):** Deployed, Google OAuth client configured (Web application, redirect `http://localhost:3003/oauth/callback`), Google APIs reachable from the pod. **Blocked:** the corporate DLP (Netskope) blocks Google sign-in in the browser. **Decision: no bypass** of the DLP control. Options: (a) IT/security exception for this OAuth client, (b) an Outlook / Microsoft 365 plugin using Entra ID sign-in (see O3).

### D14. Demo bank database with fictional data
- **Decision:** `bank-postgres` (PostgreSQL 17, `postgres:17-alpine`), schema `bank`: 12 branches, 1,000 customers, 1,838 accounts, 50,420 transactions (last 12 months relative to creation), 1,441 cards, 355 loans. Generated in SQL with a fixed seed (`bankdb/sql/02-seed.sql`); names match nationality groups; emails on example.com; phones in an unassigned block; table/column comments describe meanings. Balances are not reconciled with transactions.
- **Why:** Realistic enough for natural-language analytics demos (segments, spend by category, branch totals, loan arrears) without any real customer data.
- **Status:** In place. `./local/deploy-bankdb.sh --reseed` rebuilds it.

### D15. Database access through an MCP server
- **Decision:** `bank-mcp` (`bankdb/mcp`), official `mcp` Python SDK 2.3.0 (same version as Open WebUI's client), stateless Streamable HTTP at `/mcp`, bearer key, host-header allow-list. Tools: `list_tables`, `describe_table` (columns, comments, constraints, 3 sample rows), `run_query` (one SELECT/WITH, default 100 rows, max 500). Server instructions tell the model to inspect the schema first and aggregate in SQL. Registered in Open WebUI as tool server type **MCP**, **Bank database** (`server:mcp:bankdb`).
- **Why MCP:** Standard protocol, supported natively by Open WebUI, and reusable by any other MCP client (other apps, IDEs, agents) with the same URL and key.
- **Status:** In place. Verified 4/4 natural-language questions answered exactly right (22–38 s each on `qwen3.5-9b-fast`).

### D16. Read-only access is enforced by Postgres, not only by the server
- **Decision:** The MCP server logs in as `mcp_reader`: SELECT on schema `bank` only, no CREATE, no temp tables, every transaction read-only by default, 15 s statement timeout, 10 connections max. The server additionally sets each transaction READ ONLY, accepts one statement starting with SELECT/WITH, caps rows, and logs every query with duration and row count. Errors (refused SQL, Postgres errors) are returned to the model as `ToolError` so it can correct its query.
- **Why:** Model-written SQL can't be trusted; text checks alone are bypassable. Verified that INSERT, UPDATE, CREATE, a DELETE inside a WITH, and turning read-only off then writing are all refused by Postgres.
- **Status:** In place.

### D17. Integrations are available to all users; only Bank database starts on in a chat
- **Decision:** Gmail and Bank database are enabled for every user. Bank database is **on by default** in new chats (`DEFAULT_MODEL_METADATA.toolIds`, set by `local/deploy-bankdb.sh`); Gmail stays off until a chat switches it on under the message box (tools icon). Web search is on by default. Any of them can be switched off per chat.
- **Why:** Bank database was turned on by default at the user's request (2026-12-13), so questions about the bank work without a click. The cost: its tool descriptions are added to every prompt (slightly slower on the 9B model) and the model may query the database when it doesn't need to. Gmail stays off because it can't connect (D13).

---

## 7. Cross-cutting

- **Secrets:** generated once into `local/.secrets/` (git-ignored, mode 600) or `local/.webui-*`; passed to pods as Kubernetes secrets. Third-party credentials (the Google OAuth client JSON) live there too, never elsewhere in the repo.
- **Corporate TLS proxy:** images that call out (gmail-api, bank-mcp) bake in the Netskope root CA at build time from the Mac keychain; the cert files are git-ignored.
- **Deploy scripts** are idempotent, run unit tests in the image before loading it into kind, and end with a smoke test.
- **Data:** everything in the demo database and document corpus is fictional.
- **API note:** Open WebUI runs tool calls (MCP and OpenAPI) only for messages that belong to a saved chat (`chat_id` + message `id`, as the UI sends); a bare `/api/chat/completions` call returns after the model's first tool call.

---

## 8. Open items

| # | Item | Options |
|---|---|---|
| O1 | Memory review still runs on the chat model with thinking on (1–5 min of GPU after each answer; a quick follow-up waits) | review every 5 turns, or switch the background review off |
| O2 | Chat answers on `qwen3.5-9b` think before every answer | make `qwen3.5-9b-fast` the default; or 8-bit model (expected ~2× faster, not measured) |
| O3 | Gmail blocked by DLP | IT exception, or Outlook / Microsoft 365 plugin via Entra ID (app registration needed) |
| O4 | No evals for the new document flow or the bank database | evals using `rag_corpus` + `rag_qa.jsonl` through Open WebUI, and a natural-language → SQL question set with expected answers |
| O5 | Gmail tool still listed although it can't connect | hide until O3 is settled |

---

## 9. Starting the stack (local)

```bash
colima start --cpu 6 --memory 16 --disk 80 --arch aarch64
./local/start-model.sh            # own terminal: Qwen3.5-9B on the Mac GPU
./local/deploy.sh                 # cluster -> model link, checks localhost:8080
./local/open-ui.sh                # applies settings, serves http://localhost:3000
./local/open-llmops.sh            # optional: LiteLLM UI :4000, Langfuse :3001
./local/deploy-bankdb.sh          # only after changes; the pods persist
./local/open-gmail.sh             # only when using Gmail (:3003)
```
