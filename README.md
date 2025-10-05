# Team AI — djanog + es + kafka

Production-ready platform for building, indexing, and operating AI agents with hybrid retrieval, voice (TTS/STT), multi-channel messaging, analytics, and billing.

---

## What’s inside

* **Agents**: Avatars, Voices (provider-agnostic), UI themes, tool allowlist.
* **Retrieval**: Hybrid BM25 + ANN (OpenAI embeddings) with optional **CrossEncoder rerank** (toggle on/off).
* **Knowledge**: File upload → text extraction → sectioning → chunking → embeddings → Elasticsearch index.
* **Chats & Analytics**: Chats & Analysis sessions mirrored to ES for search, metrics, and dashboards.
* **Config via Admin** (single active row + cache):

  * **LLMConfig** (LLM, embeddings, **TTS**, **STT**)
  * **RetrieveConfig** (BM25/KNN/alpha/topN, **rerank on/off**)
  * **ProjectConfig** (branding/media)
* **Channels (MCP)**: WhatsApp, Messenger, Instagram, Telegram.
* **Auth**: Email (allauth) + optional SAML.
* **Ops**: Celery workers/beat, Redis cache, Elasticsearch, optional S3, DRF + Swagger.

---

## Repository layout

```
teamai/
  ├── .github/
  ├── app/                # Django project (manage.py lives here)
  ├── backup/
  ├── infra/
  ├── media/
  ├── saml/
  ├── static/
  ├── temp/
  ├── venv/               # Python virtualenv
  ├── .env
  ├── .env.example
  ├── .gitignore
  ├── elastic.md
  ├── kafka.md
  ├── notes.md
  ├── README.md
  ├── requirements.txt
  ├── s3.md
  ├── Procfile            # Process definition (dev stack)
  └── runner.sh           # One-command dev orchestrator (this repo’s entrypoint)
```

> **Docs & Guides:**
>
> * 📘 [elastic.md](elastic.md): How to install and configure Elasticsearch.
> * ☁️ [s3.md](s3.md): Optional S3 storage configuration.
> * 📝 [notes.md](notes.md): Useful day-to-day management commands.
> * 📦 [kafka.md](kafka.md): WSL Kafka + Kafdrop setup (no Docker).

---

## Prerequisites

* **Python**
* **PostgreSQL**
* **Redis**
* **RabbitMQ**
* **Elasticsearch** (see [elastic.md](elastic.md))
* **Kafka** + **Kafdrop** for streaming/event pipelines (see [kafka.md](kafka.md))

---

## Quick start (single command)

> The **runner.sh** script activates `venv/`, switches to `app/` for Django/Celery commands, prepares the project, and launches everything (Django, Celery worker/beat, Flower, Kafka consumer) with multiplexed logs in one terminal.

```bash
# 1) Create & activate venv (first time)
cd teamai/
python -m venv venv && source venv/bin/activate

# 2) Install dependencies
pip install -U pip wheel
pip install -r requirements.txt
# If Honcho isn't in requirements.txt:
# pip install honcho

# 3) Configure environment
cp .env.example .env
# (edit .env with DB/Redis/RabbitMQ/ES/Kafka/etc.)

# 4) Make the runner executable (one-time)
chmod +x runner.sh

# 5) Start the full dev stack (from teamai/)
./runner.sh
```

**What runner.sh does:**

* Ensures virtualenv is active and all Django/Celery commands run from `teamai/app/`.
* Proactively frees common ports (e.g., `8000` for Django, `5555` for Flower) if already occupied.
* Runs **makemigrations**, **migrate**, **collectstatic --noinput**, and **search\_index --rebuild -f**.
* Starts all services defined in the **Procfile** (Django, Celery worker/beat, Flower, Kafka consumer).
* Streams **all logs in one terminal** with process prefixes (e.g., `[web]`, `[worker]`, `[beat]`, `[flower]`, `[kafka]`).
* If **Elasticsearch** or **Kafka** are unreachable during setup/startup, it logs clearly and exits (non-zero), so you can fix infra and re-run.

**Stopping:** press `Ctrl+C` in that terminal.
**Persistence:** this is a foreground dev stack; closing the terminal stops all processes (by design).

---

## Open

* **Admin**: `http://127.0.0.1:8000/admin/`
* **API Docs**: `http://127.0.0.1:8000/api/schema/swagger-ui/`
* **Test Ground**: `http://127.0.0.1:8000/api/test/`
* **Flower**: `http://127.0.0.1:5555/`

---

## First-run admin setup

1. **LLM Configs (Core → LLM Configs)** – Pick `text_model`, `embed_model`, and default **TTS/STT** service + model.
2. **Elasticsearch Configs (Engine)** – Set shards/replicas/refresh/timeout and index names if you don’t want defaults.
3. **Retrieval Configs (Engine)** – Tune BM25/KNN/hybrid alpha/topN and **toggle rerank on/off**.
4. **Project Config (Core)** – Branding, logos, favicon, videos.
5. **Agents / Voices / Avatars (Agent)** – Create a voice (e.g. ElevenLabs `voice_id`), an avatar, and an agent.

---

## Knowledge indexing flow

1. Upload a document (Admin → **Memory → Knowledge**).
2. Signals enqueue:

   * DB → ES meta sync
   * chunk rebuild (extract → structure → split → embed → index)
3. Old chunk versions are cleaned up after successful swap.

---

## Troubleshooting

* **Elasticsearch**: refer to [elastic.md](elastic.md).
* **Kafka**: follow setup and troubleshooting instructions in [kafka.md](kafka.md).
* **Common CLI commands**: see [notes.md](notes.md).
* **Celery**: ensure both worker and beat come up under the runner.
* **Ports in use**: the runner preemptively frees common ports; adjust the list in the script if you use custom ports.
* **Permissions**: check `.env`, DB creds, and that `PROJECT_ROOT` matches your access URL.

---

**Notes**

* `Procfile` and `runner.sh` both live in `teamai/`.
* All Django/Celery commands are executed from `teamai/app/` automatically by the runner.
* The runner is for **development**; for production use systemd/Supervisor/Docker Compose or Kubernetes.