# Agentic RAG Medical QA

An offline-capable medical question-answering demo with a FastAPI backend and
React/Vite frontend. The default setup uses the checked-in sample corpus, a
NetworkX medical graph, BM25 retrieval, and a safe evidence-based fallback
generator. Optional model integrations can be installed when Ollama,
HuggingFace, ChromaDB, or a Neo4j service is available.

> **Medical disclaimer:** This project is for education and research only. It
> is not a clinical tool or a substitute for professional medical advice.

## Requirements

- Python **3.11.2** (pinned in `.python-version`)
- Node.js 18 or newer and npm
- Docker and Docker Compose only for the container deployment path

The repository does not require API keys, Ollama, Neo4j, or model downloads for
the default local run.

## Quick start

Run these commands from this directory:

```bash
cp .env.example .env       # optional; defaults already work
make install               # creates .venv and runs npm ci for the frontend
make setup                 # builds the BM25 index from bundled sample data
make run                   # starts backend and frontend
```

Open:

- Frontend: <http://localhost:5173>
- Backend: <http://localhost:8000>
- API documentation: <http://localhost:8000/docs>

The frontend uses local chat state when Firebase is not configured. To enable
Firestore chat history, copy `.env.frontend.example` to
`frontend/.env.local` and set `VITE_FIREBASE_CONFIG` to a JSON Firebase
configuration. Keep credentials and private service-account files out of git.

## Manual run

Use two terminals after `make install`:

```bash
# terminal 1
make run-backend

# terminal 2
make run-frontend
```

The backend has these primary endpoints:

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Component health |
| POST | `/api/ask` | Answer a medical question |
| POST | `/api/ask/stream` | Stream a validated answer as SSE |
| POST | `/api/preprocess` | Inspect query processing |
| GET | `/api/stats` | Retrieval statistics |

Example:

```bash
curl -s http://localhost:8000/api/health

curl -s -X POST http://localhost:8000/api/ask \
  -H 'Content-Type: application/json' \
  -d '{"question":"What are the side effects of Metformin?","mode":"patient"}'
```

## Checks

There is one reproducible project check:

```bash
make test
```

It runs the backend pytest suite and the production frontend build. It is
offline after `make install` because it only uses the installed dependencies
and checked-in sample data. The test suite uses `tests/`; older exploratory
scripts in the repository are not part of the default check.

For a clean dependency installation, `requirements.lock` is the committed
Python lockfile and `frontend/package-lock.json` is the npm lockfile.

### Latency and grounding controls

The default path is evidence-first: simple questions use extractive answers,
unavailable retrievers are skipped, hybrid retrievers run concurrently, and
repeated questions use a bounded TTL cache. Answers are validated against the
retrieved evidence before they are returned or streamed.

Measure warm latency while the backend is running:

```bash
make benchmark
```

Useful settings in `.env` include:

| Setting | Default | Effect |
| --- | --- | --- |
| `LLM_BACKEND` | `fallback` | Deterministic extractive answers without a model |
| `LLM_TEMPERATURE` | `0.0` | Disables random sampling when a model is used |
| `LLM_MAX_TOKENS` | `128` | Bounds model generation work |
| `ANSWER_MIN_SUPPORT_SCORE` | `0.55` | Abstains when evidence support is weak |
| `ENABLE_RESPONSE_CACHE` | `True` | Enables answer caching |
| `CACHE_TTL_SECONDS` | `300` | Cache lifetime |
| `EAGER_STARTUP` | `True` | Set `False` to defer initialization until first request |

Streaming is validated streaming: retrieval and safety checks complete before
chunks are sent, so the streaming endpoint cannot bypass the grounding gate.

## Optional model integrations

The default runtime deliberately avoids network-backed model initialization.
For the full model stack, install the pinned optional dependencies and set the
appropriate environment variables:

```bash
make install-ml
# edit .env: LLM_BACKEND=ollama or LLM_BACKEND=huggingface
```

The optional list is in `requirements-ml.txt`. Local model paths must be
relative to this project (for example `./models/biobert-base-cased-v1.2`) or a
portable path supplied through environment configuration.

## Docker deployment

The backend image installs the locked core dependencies and runs without
external services. The frontend image is served by nginx and proxies `/api/`
to the backend container.

```bash
docker compose up --build
```

Open <http://localhost:3000> for the containerised frontend. The API is at
<http://localhost:8000>.

```bash
docker compose up --build -d
docker compose ps
docker compose logs -f backend
docker compose down
```

Neo4j is available as an optional Compose profile for deployments that add
their own graph configuration:

```bash
docker compose --profile neo4j up --build
```

The default backend remains configured for its local NetworkX graph.

## Repository layout

```text
backend/                 FastAPI app, retrieval, generation, and safety code
frontend/                React/Vite application
data/                    Small checked-in demo corpus
tests/                   Backend unit and API tests
requirements.lock        Locked core Python dependencies
requirements-ml.txt      Optional model/service dependencies
Makefile                 Install, setup, test, run, and build commands
Dockerfile               Reproducible backend image
docker-compose.yml       Backend/frontend deployment
```

Generated vector stores, logs, virtual environments, model weights, and
environment files are ignored. Use `.env.example` and
`.env.frontend.example` as templates rather than committing local settings.
