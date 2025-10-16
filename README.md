# 🧠 Invatex — Intelligent AI Agent Platform

Invatex is a **Django + DRF + Elasticsearch** platform for building and managing intelligent AI agents, knowledge indexing, chat history, and API-based integrations — with full admin control, authentication, and modern OpenAPI documentation.

---

## 🚀 Features

* **Agents** — customizable with avatars, voices, roles, prompts, and domain restrictions.
* **Knowledge Management** — upload files → extract → chunk → embed → index in Elasticsearch.
* **Retrieval** — hybrid BM25 + Embeddings with optional reranking.
* **Chats & Visitors** — session tracking, message history, and analytics.
* **API Clients & Keys** — secure access control via per-domain API keys.
* **Admin Interface** — optimized Django Admin for all entities.
* **REST + Swagger API** — drf-spectacular auto-docs.
* **Async Processing** — Celery + Redis task queues for background jobs.

---

## 🧱 Tech Stack

| Component         | Technology                        |
| ----------------- | --------------------------------- |
| **Framework**     | Django 5 + Django REST Framework  |
| **Database**      | MySQL 8 +                         |
| **Cache / Queue** | Redis                             |
| **Async Tasks**   | Celery + Celery Beat              |
| **Search Engine** | Elasticsearch 8 +                 |
| **Docs**          | drf-spectacular (Swagger / ReDoc) |
| **Storage**       | Local or S3-compatible            |
| **Environment**   | Python 3.12 +                     |

---

## 📂 Repository Layout

```
invatex/
  ├── app/                  # Django project (manage.py, settings, apps)
  ├── media/                # Uploaded media (avatars, voices, files)
  ├── static/               # Collected static files
  ├── infra/                # Optional scripts for ES/Redis setup
  ├── venv/                 # Python virtual environment
  ├── .env                  # Environment variables
  ├── .env.example
  ├── requirements.txt
  ├── runner.sh             # One-command dev orchestrator
  ├── Procfile              # Honcho process definitions
  ├── elastic.md            # Elasticsearch configuration & tips
  ├── notes.md              # Helpful commands
  ├── README.md
  └── requirements.txt
```

---

## ⚙️ Prerequisites

You’ll need the following services running locally or via Docker:

* **Python 3.12 +**
* **MySQL 8 +**
* **Redis**
* **Elasticsearch 8 +** *(see [`elastic.md`](elastic.md))*

Optional: **RabbitMQ** (if you prefer it over Redis as the Celery broker).

---

## 🧩 Quick Start

```bash
# 1️⃣ Clone & enter project
git clone https://github.com/yourorg/invatex.git
cd invatex/

# 2️⃣ Create venv
python3.12 -m venv venv
source venv/bin/activate

# 3️⃣ Install dependencies
pip install -U pip wheel
pip install -r requirements.txt

# 4️⃣ Configure environment
cp .env.example .env
# edit MySQL, Redis, Elasticsearch URLs, etc.

# 5️⃣ Run setup
chmod +x runner.sh
./runner.sh
```

---

## 🧠 What `runner.sh` Does

* Activates the virtualenv
* Runs `makemigrations`, `migrate`, and `collectstatic`
* Validates Elasticsearch connectivity
* Starts:

  * Django web server (`:8002`)
  * Celery worker & beat
* Streams logs with tagged prefixes (`[web]`, `[worker]`, `[beat]`)

Stop all with **Ctrl + C**.

---

## 🔗 Access Points

| Service                | URL                                                                                          |
| ---------------------- | -------------------------------------------------------------------------------------------- |
| **Admin Panel**        | [http://127.0.0.1:8002/admin/](http://127.0.0.1:8002/admin/)                                 |
| **API Docs — Swagger** | [http://127.0.0.1:8002/api/schema/swagger-ui/](http://127.0.0.1:8002/api/schema/swagger-ui/) |
| **API Docs — ReDoc**   | [http://127.0.0.1:8002/api/schema/redoc/](http://127.0.0.1:8002/api/schema/redoc/)           |
| **Test Endpoint**      | [http://127.0.0.1:8002/api/test/](http://127.0.0.1:8002/api/test/)                           |

---

## 🧩 Admin Setup (First Run)

1. **Create Superuser**

   ```bash
   python3.12 manage.py createsuperuser
   ```
2. **Configure via Admin UI**

   * **LLM Configs** → text & embedding models, TTS/STT
   * **Elasticsearch Configs** → index names, shard count, refresh interval
   * **Retrieval Configs** → BM25 / KNN weights + rerank toggle
   * **Agents** → create Voice, Avatar, Agent profiles
   * **ApiClients** → issue API keys & allowed origins

---

## 🔄 Core Workflows

### 🧍 API User Creation

External systems integrate via their **API Key**:

```bash
POST /api/user/
{
  "external_user_id": "partner_user_42",
  "bot_id": "6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7"
}
```

Response: `ApiUser` with paginated Visitors.

### 💬 Visitor Chats

Retrieve chat history for a visitor:

```
GET /api/visitor/<thread_id>/
```

Returns paginated chat records + metadata.

---

## 🧰 Useful Commands

```bash
# Run only Django
python3.12 manage.py runserver 8002

# Celery worker / beat
celery -A app worker -l info
celery -A app beat -l info

# Rebuild Elasticsearch indexes
python3.12 manage.py search_index --rebuild -f
```