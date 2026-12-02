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
./local/open-ui.sh                       # Open WebUI chat in the browser: http://localhost:3000
./local/teardown.sh                      # delete cluster, stop Colima
```
If vllm-metal can't load Qwen3.5, use `BACKEND=mlx ./local/start-model.sh` (mlx_lm.server; no API key enforced, and requests must use the MLX model id: `MODEL=mlx-community/Qwen3.5-9B-8bit ./scripts/test.sh`).
The API key is generated into `local/.api-key` (mode 600).

## DocAI – document OCR + Q&A app
Upload documents, extract their text (OCR), and ask questions answered by Qwen3.5-9B with page citations.

```
browser ──> docai-api (FastAPI + web UI)           namespace: docai
              ├─ extract: PDF text layer | Tesseract (eng+ara) | Qwen vision
              ├─ chunk + embed (multilingual MiniLM, in-pod, CPU)
              ├─ Qdrant StatefulSet (vectors)       qdrant.docai:6333
              └─ answers ──> vllm-qwen35-9b.llm:8000/v1   (local: Mac GPU; AKS: GPU pod)
```

| Path | What |
|---|---|
| `apps/docai/` | App source, `Dockerfile` (Tesseract + baked embedding model) |
| `apps/docai/certs/` | Optional extra root CAs trusted in the image (corporate TLS proxy) |
| `k8s/docai/` | Kustomize: namespace, configmap, Qdrant StatefulSet, API Deployment/PVC/Service |
| `local/docai-up.sh` | Build → `kind load` → apply → http://localhost:3001 |

**Extraction modes** (chosen per upload): *Auto* uses the PDF text layer and falls back to Tesseract for scanned pages and images; *Tesseract* forces OCR; *Qwen vision* sends each page image to the model (best for tables and messy scans, ~10 s/page).
Supported: PDF, PNG/JPG/TIFF/BMP/WebP, DOCX, TXT/MD/CSV, up to 50 MB.

**API** (all under `/api`): `POST /documents` (multipart `files`, `ocr_mode`), `GET /documents`, `GET /documents/{id}/text`, `GET /documents/{id}/file`, `POST /documents/{id}/reprocess`, `DELETE /documents/{id}`, `POST /ask` (SSE stream: `sources`, `token`, `done`), `GET /status`.

**On AKS:** push the image to ACR, set `newName` in `k8s/docai/kustomization.yaml`, create the `docai-secrets` Secret with `LLM_API_KEY`, `kubectl apply -k k8s/docai`, and expose `svc/docai-api` through an ingress with TLS. The app has no login of its own: put it behind your SSO (e.g. ingress + oauth2-proxy / Entra ID) before sharing it.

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
