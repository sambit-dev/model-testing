# Qwen3.5-9B on AKS with vLLM

Serves `Qwen/Qwen3.5-9B` through vLLM's OpenAI-compatible API on an Azure Kubernetes Service cluster with one GPU node.

```
infra/
  config.env              # region, VM sizes, names  <- edit first
  aks-create.sh           # RG + AKS + autoscaling GPU pool + NVIDIA device plugin
  aks-delete.sh           # tear everything down
k8s/
  cluster/nvidia-device-plugin.yaml
  vllm/                   # kustomize app: namespace, configmap, pvc, deployment, services
scripts/
  deploy.sh               # creates secret + kubectl apply -k
  test.sh                 # /v1/models + chat completion smoke test
```

## Prerequisites
- `az` (logged in: `az login`), `kubectl` (`az aks install-cli` or `brew install kubectl`), `openssl`
- GPU quota in the target region for the chosen family (e.g. *Standard NCADS_A100_v4 Family vCPUs* ≥ 24)

## 1. Create the cluster
```bash
vi infra/config.env          # subscription, region, GPU VM size
./infra/aks-create.sh        # ~10–15 min
```

## 2. Deploy the model
```bash
export VLLM_API_KEY=$(openssl rand -hex 24)   # clients use this as the bearer token
export HF_TOKEN=hf_xxx                        # optional
./scripts/deploy.sh
```
The first start downloads ~20 GB of weights into the PVC and can take 10–20 min; restarts reuse the cache.

## 3. Test
```bash
./scripts/test.sh                       # via port-forward
BASE_URL=http://<lb-ip> ./scripts/test.sh
```

Any OpenAI SDK works:
```python
from openai import OpenAI
c = OpenAI(base_url="http://<lb-ip>/v1", api_key="<VLLM_API_KEY>")
print(c.chat.completions.create(model="qwen3.5-9b",
      messages=[{"role": "user", "content": "Hello"}]).choices[0].message.content)
```

## Run locally (Mac, Apple Silicon)
A local cluster runs in a Linux VM that can't use the Apple GPU, so locally the model runs **natively on macOS** (vllm-metal = vLLM on MLX/Metal), and a kind cluster exposes it through a selectorless Service + EndpointSlice. Clients get the same API, service name and model name as on AKS.

```
Mac: vllm-metal on 127.0.0.1:8000 (Apple GPU)
 └─ Colima VM → kind "llm-local"
      Service llm/vllm-qwen35-9b :8000 → EndpointSlice → host.lima.internal:8000
      NodePort 30080 → http://localhost:8080
```

```bash
brew install colima docker kind kubectl
curl -fsSL https://raw.githubusercontent.com/vllm-project/vllm-metal/main/install.sh | bash -s -- --stable
./local/setup-cluster.sh                 # Colima + kind
./local/start-model.sh                   # own terminal; first run downloads ~19 GB
./local/deploy.sh                        # Service + EndpointSlice, checks localhost:8080
BASE_URL=http://localhost:8080 ./scripts/test.sh
./scripts/ask.sh "your prompt"           # one-off prompt from the terminal
./local/open-ui.sh                       # Open WebUI chat in the browser: http://localhost:3000 (with web search and memory)
./local/teardown.sh                      # delete cluster, stop Colima
```
If vllm-metal can't load Qwen3.5, use `BACKEND=mlx ./local/start-model.sh` (mlx_lm.server; no API key enforced, and requests must use the MLX model id: `MODEL=mlx-community/Qwen3.5-9B-8bit ./scripts/test.sh`).
The API key is generated into `local/.api-key` (mode 600).

**Web search in the chat:** Open WebUI gives the model `search_web` / `fetch_url` tools (DuckDuckGo search library, automatic fallback across engines, no API key) and the model decides per question whether to use them. The web search toggle under the chat box is on by default; switch it off for offline-only answers. `open-ui.sh` builds a CA bundle (macOS roots + the corporate Netskope root, if present) into the `ca-bundle` ConfigMap so the pod can reach the internet through the TLS-inspecting proxy, and applies the settings through the admin API because Open WebUI keeps its settings in its database.

**Memory in the chat:** the chatbot learns durable facts and preferences about you. During a chat the model can save or look up memories with its memory tools; after every turn a background review (another Qwen call, ~30–40 s of GPU time) extracts lasting preferences from the conversation, skipping one-off details and secrets. Saved memories are added to the context of every new chat. Review, edit or delete them in **Settings > Personalization > Memory**, where you can also switch memory off. To review less often, raise `MEMORIES_REVIEW_INTERVAL_TURNS` in `k8s/local/open-webui.yaml` and the matching value in `local/open-ui.sh`.

**Login:** Open WebUI requires a login. The admin is `admin@localhost`, with the password in `local/.webui-admin-password` (generated, mode 600, not committed). Sign-up is off, and the UI listens only on this Mac.

## LLM gateway (LiteLLM) and tracing (Langfuse), local
Apps don't call vLLM directly: they go through **LiteLLM**, which gives each app its own virtual key and traces every call to **Langfuse**.

```
Open WebUI ─┐  key open-webui (+ user email, chat id)
ITSM asst. ─┼─> LiteLLM  litellm.llm:4000/v1 ──> vllm-qwen35-9b.llm:8000 (Mac GPU)
other apps ─┘  key per app       │
                                 └─ every request/response ──> Langfuse (namespace langfuse)
```

```bash
./local/deploy-llmops.sh   # Langfuse + ClickHouse + LiteLLM + Postgres, creates the app keys
./local/open-ui.sh         # re-run once: switches Open WebUI's stored connection to LiteLLM
./local/open-llmops.sh     # LiteLLM UI http://localhost:4000/ui, Langfuse http://localhost:3001
```
- **Model name stays `qwen3.5-9b`**; base URL `http://litellm.llm.svc.cluster.local:4000/v1`. Request params such as `chat_template_kwargs` pass through to vLLM.
- **Keys** (generated into `local/.secrets/`, mode 700, not committed): `litellm-key-open-webui`, `litellm-key-itsm`, the LiteLLM master key (UI login `admin`), and the Langfuse admin password (login `admin@localhost.local`). Add a key for a new app in the LiteLLM UI, or with `ensure_key` in `deploy-llmops.sh`.
- **In Langfuse** (project *LLM Gateway*): each trace is tagged with its app (`app:open-webui`, `app:itsm`; set in the key metadata) and records the key alias and token usage. For Open WebUI the signed-in user's email is the trace user and each chat is a session (`ENABLE_FORWARD_USER_INFO_HEADERS`, chat id sent as `X-LiteLLM-Session-Id`).
- **Langfuse v4** (chart `langfuse/langfuse` 2.3.2, `k8s/langfuse/values.yaml`) with its bundled Postgres, Valkey and SeaweedFS. ClickHouse runs as a single-node StatefulSet (`k8s/langfuse/clickhouse.yaml`) instead of the chart's operator + Keeper setup. Images come from Docker Hub because the corporate TLS proxy breaks pulls from `docker.langfuse.com`.
- The Colima VM needs about 16 GB with everything deployed (`setup-cluster.sh` creates it that size).

## Embedding model (Qwen3-Embedding-0.6B), local
A second vLLM, the CPU build (`vllm/vllm-openai-cpu:v0.35.0`, multi-arch), runs as a pod in the kind cluster (`k8s/embedding/qwen3-embedding.yaml`). It is registered in LiteLLM, so apps use the same base URL and virtual key as for chat:
```bash
./local/deploy-embedding.sh   # downloads weights on the Mac, stages them into the PVC, deploys, adds to LiteLLM + app keys, tests
```
- **Model** `qwen3-embedding-0.6b`, `POST http://litellm.llm.svc.cluster.local:4000/v1/embeddings`. It returns 1024-dim normalised vectors (cosine = dot product) and accepts up to 8192 tokens per input. For retrieval, prefix queries (not documents) with `Instruct: <task>\nQuery: `.
- Direct (no gateway): `http://vllm-qwen3-embedding.llm.svc.cluster.local:8000/v1`, bearer `VLLM_API_KEY`.
- The existing app keys (`open-webui`, `itsm-assistant`, `evals`) are allowed both models.
- **Weights are served offline from the PVC.** The pod's Python rejects the corporate TLS proxy's root CA (strict X.509: "CA cert does not include key usage extension"), so it can't download from Hugging Face. On AKS huggingface.co is blocked anyway, so stage the weights the same way (or from blob storage).
- Resources: fp32 (~4 GiB weights; Apple M1-class CPUs have no bf16), 2 GiB KV cache (`VLLM_CPU_KVCACHE_SPACE`), memory limit 10 GiB (8 GiB was OOM-killed at start-up), `--enforce-eager` (skips the slow CPU torch.compile warm-up). With everything deployed the 16 GB Colima VM is nearly full: scale this deployment to 0 when it isn't needed, or give Colima more memory.

## Documents in the chatbot (RAG), local
Users upload documents in the chat itself and ask about them. This is Open WebUI's built-in RAG, wired to the local stack:

```
Open WebUI ─ paperclip / Workspace > Knowledge ─> extract + chunk (1000 chars, 100 overlap)
                 │  embeddings: LiteLLM key open-webui ─> qwen3-embedding-0.6b (traced in Langfuse)
                 └─ vectors ─> rag-qdrant (Qdrant, k8s/qdrant/qdrant.yaml, PVC; collections open-webui_*)
question ─> top 5 passages ─> qwen3.5-9b answers with [n] citations
```
- **One-off document:** attach it with the paperclip / **+** next to the message box, then ask.
- **Shared collection:** create it under **Workspace > Knowledge**, upload files, then type `#` in any chat to pick it.
- Set up by `./local/open-ui.sh`: it deploys Qdrant, sets `VECTOR_DB=qdrant` (env, `k8s/local/open-webui.yaml`) and applies the embedding/retrieval settings through the admin API. When the embedding model changes, or Qdrant has no `open-webui` collections yet, it re-indexes Knowledge; files attached directly in older chats must be re-attached.
- Uploads fail with "processing failed" when the embedding pod (`vllm-qwen3-embedding`) isn't ready.
- `evals/data/rag_corpus` (fictional policies, one in Arabic) and `evals/data/rag_qa.jsonl` (36 questions) are test material: upload the corpus into a Knowledge collection to try it.

## Gmail plugin for the chatbot, local
A separate pod (`gmail-api`, code in `gmail/`, `k8s/gmail/gmail.yaml`) that Open WebUI uses as the tool server **Gmail** (`server:gmail`). Each Open WebUI user connects **their own** Gmail through Google OAuth.

- **Tools:** `gmail_status`, `gmail_search` (Gmail search syntax), `gmail_read_message`, `gmail_read_thread`, `gmail_create_draft` (new or reply, nothing sent), `gmail_send_email`, `gmail_disconnect`. Available to every user, off by default: switch **Gmail** on under the chat box (tools icon).
- **Who is calling:** the tool server uses auth type *session*: Open WebUI forwards the signed-in user's token, which the service checks with Open WebUI (`/api/v1/auths/`). A user can only reach their own connection.
- **Connecting:** the first Gmail request returns a personal link (valid 30 min) → Google consent (scopes `gmail.readonly` + `gmail.compose`) → `http://localhost:3003/oauth/callback`. The refresh token is stored encrypted (Fernet, key in `local/.secrets/gmail-secret-key`) in SQLite on the `gmail-data` PVC. Revoked or expired access asks the user to reconnect.
- **Sending needs you:** `gmail_send_email` only stages the email and returns a confirmation link. It is sent when you press **Send** on that page (expires after 30 min, sends once). The model can't press it, so an instruction hidden in an email can't make the chatbot send mail. Tool results mark email content as untrusted.
- **Setup (once):** in Google Cloud Console, enable the Gmail API, configure the OAuth consent screen (add yourself and colleagues as test users while it's in *Testing*; refresh tokens of apps in Testing expire after 7 days), and create an OAuth client of type **Web application** with authorized redirect URI `http://localhost:3003/oauth/callback`. Save its JSON as `local/.secrets/google-oauth-client.json`, then:
```bash
./local/deploy-gmail.sh   # tests (mock Google), build, deploy, register the tool in Open WebUI
./local/open-gmail.sh     # keep running: serves the Google sign-in return and send-confirmation pages on :3003
```

## Bank database for the chatbot (Postgres + MCP), local
A demo bank database the chatbot can query in plain language, through an MCP server. Two pods in namespace `llm` (`k8s/bankdb/bankdb.yaml`, code in `bankdb/`):

```
chat question ─> Qwen ─ tool calls ─> Open WebUI ─ MCP (Streamable HTTP, bearer key) ─> bank-mcp :8000/mcp
                                                       list_tables / describe_table / run_query
                                                                         │ role mcp_reader (read-only)
                                                                         └─> bank-postgres (PostgreSQL 17, schema bank)
```
```bash
./local/deploy-bankdb.sh            # build + unit tests, secrets, deploy both pods, register the tool, smoke test
./local/deploy-bankdb.sh --reseed   # delete the database volume and rebuild the data
```
- **In the chat:** **Bank database** is on by default in new chats (switch it off per chat under the message box, tools icon); just ask, e.g. *"Which 3 branches hold the most money in AED accounts?"*. The model looks up the tables and columns, writes one SELECT, and answers from the rows. `qwen3.5-9b-fast` answers in ~20–40 s; the thinking model is slower.
- **Data** (`bankdb/sql`, fictional, fixed random seed): 12 branches, 1,000 customers, ~1,840 accounts, ~50,000 transactions over the last 12 months (relative to when the database was created), ~1,440 cards, ~355 loans. Emails use example.com and phone numbers the unassigned 000 block. Balances aren't reconciled with transactions.
- **Read-only, enforced by Postgres:** the MCP server connects as `mcp_reader`, which has SELECT on schema `bank` only (no other schema, no CREATE, no temp tables). Every transaction is read-only, and statements time out after 15 s. The server also accepts one SELECT/WITH statement per call, returns at most 500 rows (default 100), and logs each query with its duration. Postgres errors go back to the model so it can fix its SQL.
- **MCP server** (`bankdb/mcp`, official `mcp` SDK 2.3.0, same as Open WebUI's client): stateless Streamable HTTP at `/mcp`, `Authorization: Bearer <local/.secrets/bankdb-mcp-key>`, host-header allow-list; `/healthz` is open. Registered in Open WebUI as tool server type *MCP* (`server:mcp:bankdb`), available to every user, on by default in new chats (`DEFAULT_MODEL_METADATA.toolIds`, set by `deploy-bankdb.sh`). Other MCP clients in the cluster can use the same URL and key.
- **Via the API:** Open WebUI runs MCP tool calls only for messages that belong to a saved chat (`chat_id` + message `id`, as the UI sends), not for a bare `/api/chat/completions` call.
- Secrets (generated, `local/.secrets`): `bankdb-admin-password` (owner `bank_admin`), `bankdb-reader-password`, `bankdb-mcp-key`. The init scripts run only on an empty volume: use `--reseed` after changing `bankdb/sql`.

## Evals
`evals/` measures the local model through LiteLLM (virtual key `evals`, traces tagged `app:evals`):
```bash
./local/open-llmops.sh                 # LiteLLM :4000 and Langfuse :3001 must be reachable
./evals/run.sh all                     # ~40 min on the Mac GPU; or: app | bench | load
./evals/run.sh all --limit 2           # smoke run
```
- **app**: ITSM template drafting (20 cases, using the assistant's own prompt, tool and validator from `../itsm`) and chatbot Q&A in English and Arabic (20 cases, thinking off and on, judged by Qwen itself). They run as Langfuse dataset experiments (`itsm-templates`, `chatbot-qa`), so runs can be compared in Langfuse under *Datasets*. Test cases: `evals/data/*.jsonl`.
- **bench**: lm-evaluation-harness `gsm8k_cot_zeroshot`, `ifeval`, `arc_challenge_chat`, 50 samples each, thinking off.
- **load**: streaming speed at 1/4/8 concurrent requests, through LiteLLM and directly to vLLM.
- Output: `evals/results/<timestamp>/summary.md` plus raw JSON (not committed). Open WebUI and ITSM are slow while evals run.

## Apps using this model
- **DocAI** (document OCR + Q&A with page citations) lives in its own repo: https://github.com/sambit-dev/docai. It calls `vllm-qwen35-9b.llm:8000/v1` and reads the local API key from `../model-testing/local/.api-key`, so check it out next to this repo.

## Exposure
| Service | Type | Reach |
|---|---|---|
| `vllm-qwen35-9b` | ClusterIP :8000 | in-cluster apps |
| `vllm-qwen35-9b-lb` | LoadBalancer :80 | **internal** VNet IP by default |

For a public endpoint, remove the `azure-load-balancer-internal` annotation in `k8s/vllm/service.yaml` and set `loadBalancerSourceRanges`. For TLS/a domain, put an ingress controller (e.g. AKS app-routing add-on) in front of the ClusterIP service.

## Tuning
All in `k8s/vllm/configmap.yaml`:
- **A10 24GB node** – `MAX_MODEL_LEN=8192`, `GPU_MEMORY_UTILIZATION=0.92`
- **More throughput** – raise `MAX_NUM_SEQS`, or scale `replicas` (each needs its own GPU; switch the PVC to Azure Files / `ReadWriteMany` first)
- **Thinking off by default** – clients can pass `"chat_template_kwargs": {"enable_thinking": false}`

## Operations
```bash
kubectl -n llm logs -f deploy/vllm-qwen35-9b
kubectl -n llm get pods -o wide
az aks nodepool scale -g rg-model-testing --cluster-name aks-model-testing -n gpupool --node-count 0   # stop GPU cost
./infra/aks-delete.sh
```
