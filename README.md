# Invatex API & Realtime Chat — README

**Version:** 1.0.0
**Date:** 2025-10-20
**Author:** Saiful Islam
**Base URL:** `https://invatex.tm8.ai/`

---

## Overview

This service exposes a focused REST API and a WebSocket endpoint to:

* Create **Visitors** for a given external user and **Agent** (`bot_id`)
* List **Visitors** and paginate their **Chats**
* Export **PDFs** (single Visitor or single Chat) and **ZIPs** (all Visitors for an ApiUser)
* Chat in real-time via **WebSocket** (with optional TTS)
* Browse OpenAPI docs (Swagger UI / ReDoc / raw schema)
* Use an in-browser **Test Console** to exercise endpoints

> 🔑 **You must obtain from the service provider:**
>
> * `Api-Key` (issued per ApiClient/tenant)
> * `bot_id` (UUID of the Agent you’ll use)

---

## Quick Links

| Name                             | URL                                                | Notes            |
| -------------------------------- | -------------------------------------------------- | ---------------- |
| **Main site**                    | `https://invatex.tm8.ai/`                          | Landing          |
| **Swagger UI**                   | `https://invatex.tm8.ai/api/schema/swagger-ui/`    | Interactive docs |
| **ReDoc**                        | `https://invatex.tm8.ai/api/schema/redoc/`         | Reference docs   |
| **Raw OpenAPI Schema**           | `https://invatex.tm8.ai/api/schema/`               | JSON schema      |
| **Test Endpoint (HTML Console)** | `https://invatex.tm8.ai/api/test/`                 | Try WS & REST    |
| **Avatar Builder**               | `https://invatex.tm8.ai/static/js/build.loader.js` | Asset helper     |

---

## Authentication

Include this header on **all REST** requests:

```
Authorization: Api-Key <YOUR_API_KEY>
```

* **CSRF**: The only POST endpoint (`/api/visitors/create/`) is explicitly **CSRF-exempt**. GET endpoints don’t require CSRF.
* **Tenant/permissions**: Your `Api-Key` is tenant-scoped. The **Agent** (`bot_id`) and any **Visitor/Chat** must belong to the same tenant or you will receive a normalized `"permission_denied"` response.

---

## Response Envelope & Pagination

All API responses (including errors) are 200 OK with a normalized envelope:

```json
{
  "status": "success | bad_request | not_found | permission_denied | api_error | server_error",
  "code": "validation_error | not_found | permission_denied | ...",
  "message": "human readable",
  "data": { /* endpoint-specific payload OR paginated wrapper */ }
}
```

**Paginated shape** (list endpoints):

```json
{
  "status": "success",
  "message": "ok",
  "data": {
    "count": 42,
    "next": "https://.../api/visitors/?page=3&page_size=10",
    "previous": "https://.../api/visitors/?page=1&page_size=10",
    "results": [ /* array OR an object, depending on endpoint */ ]
  }
}
```

Use `page` and `page_size` (1–100).

---

## Endpoints

### 1) Get Agent (by `bot_id`)

```
GET /api/agents/{bot_id}/
```

**200 Example**

```json
{
  "status":"success",
  "message":"ok",
  "data":{
    "bot_id":"6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7",
    "name":"Acme Tax Assistant",
    "thumbnail":"/media/agents/6a97a3.../thumb.png",
    "avatar":{
      "datafile":"/media/avatars/agent1.data",
      "frameworkfile":"/media/avatars/agent1.framework",
      "wasmfile":"/media/avatars/agent1.wasm"
    }
  }
}
```

> ℹ️ **SmartMediaMiddleware** converts relative media paths to **absolute URLs** for API/GraphQL/WS JSON responses.

---

### 2) Create Visitor (always creates a **new** session)

```
POST /api/visitors/create/
Content-Type: application/json
Authorization: Api-Key <key>

{
  "external_user_id": "partner_user_42",
  "bot_id": "6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7"
}
```

**200 Example**

```json
{
  "status":"success",
  "message":"ok",
  "data":{
    "thread_id":"user_ab12cd34ef56gh78",
    "created_at":"2025-10-20T01:45:12Z",
    "chats":[]
  }
}
```

---

### 3) List Visitors (for an ApiUser + Agent)

```
GET /api/visitors/?external_user_id=<str>&bot_id=<uuid>&page=1&page_size=10
```

**200 Example**

```json
{
  "status":"success",
  "message":"ok",
  "data":{
    "count":2,
    "next":null,
    "previous":null,
    "results":[
      {"thread_id":"user_11aa22bb33cc44dd","created_at":"2025-10-19T15:00:00Z","chats":[]},
      {"thread_id":"user_55ee66ff77aa88bb","created_at":"2025-10-18T11:22:33Z","chats":[]}
    ]
  }
}
```

---

### 4) Visitor Detail (by `thread_id`) with paginated **Chats**

```
GET /api/visitors/{thread_id}/?page=1&page_size=10
```

**200 Example**

```json
{
  "status":"success",
  "message":"ok",
  "data":{
    "count":37,
    "next":"https://.../api/visitors/user_11aa...?page=2&page_size=10",
    "previous":null,
    "results":{
      "thread_id":"user_11aa22bb33cc44dd",
      "created_at":"2025-10-19T15:00:00Z",
      "chats":[
        {
          "id":123,
          "query":"When is the tax refund issued?",
          "answer":"Typical refunds are issued within...",
          "citations":[{"chunk_id":"kb:42","title":"IRS guide","score":0.81}],
          "meta":{
            "schema":"engine.v1",
            "response_time_ms":5204,
            "question_type":["Tax_Refund"]
          },
          "created_at":"2025-10-20T01:46:24Z"
        }
      ]
    }
  }
}
```

> 🧠 **Classification:** The LLM appends an invisible trailing line during generation:
> `[[CLASSIFY]] {"question_type": ["Tax_Filing" | "Tax_Refund" | "Tax_Compliance" | "General_Other"]}`
> The server **strips** it from the user-visible stream and saves to `chat.meta.question_type`.
> If missing/invalid ⇒ defaults to `["General_Other"]`.

---

### 5) Export Chats (PDF / ZIP)

```
GET /api/exports/chats/?bot_id=<uuid>&thread_id=<str>           # Visitor PDF
GET /api/exports/chats/?bot_id=<uuid>&external_user_id=<str>    # ZIP of all Visitor PDFs for that ApiUser+Agent
GET /api/exports/chats/?bot_id=<uuid>&chat_id=<int>             # Single Chat PDF
```

* **PDF fields per chat:** `id`, `created_at`, `query`, `answer`, `meta` (pretty JSON), `citations` (pretty JSON)
* **Headers:** `Content-Type: application/pdf` (or `application/zip`), `Content-Disposition: attachment; filename="..."`

**Logical error example**

```json
{"status":"not_found","code":"not_found","message":"Visitor not found."}
```

---

## WebSocket — `/ws/chat/`

**Endpoint**

```
wss://invatex.tm8.ai/ws/chat/?bot_id=<uuid>&thread_id=<user_16hex>&website_language=en
```

**Client → Server**

```json
{ "type": "user_interacted" }
{ "type": "text_query",  "text": "Hello", "local_time": "2025-10-20 01:39:00", "muteAudio": false }
{ "type": "audio_query", "audio": "<base64>", "format": "webm", "muteAudio": true }
{ "type": "stop_audio" }
{ "type": "ping" }
```

**Server → Client**

* `connected` — handshake info
* `welcome_text` — optional greeting (may be multiple sentences)
* `text_query` — echo of user message
* `text_response` — **streamed** agent sentences
* `audio_response` — base64 TTS audio chunks
* `response_start` / `response_done` / `response_ended`
* `stop_audio` — confirmation
* `error` — error message
* `pong` — ping reply

> Each completed response is persisted to **Chat** with `meta.question_type` set per the classification contract.

---

## Test Console

Developer console: **`https://invatex.tm8.ai/api/test/`**

Features:

* WebSocket connect/disconnect, text input, streamed responses, optional TTS
* Create Visitor / List Visitors / Visitor Detail (shared pagination UI)
* Export Visitor / ApiUser / Chat (PDF or ZIP)
* JSON log panel (filters + copy), concise toasts, clean table rendering

---

## Curl Quickstart

**Get Agent**

```bash
curl -H "Authorization: Api-Key $API_KEY" \
  https://invatex.tm8.ai/api/agents/6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7/
```

**Create Visitor**

```bash
curl -X POST -H "Authorization: Api-Key $API_KEY" -H "Content-Type: application/json" \
  -d '{"external_user_id":"partner_user_42","bot_id":"6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7"}' \
  https://invatex.tm8.ai/api/visitors/create/
```

**List Visitors**

```bash
curl -H "Authorization: Api-Key $API_KEY" \
  "https://invatex.tm8.ai/api/visitors/?external_user_id=partner_user_42&bot_id=6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7&page=1&page_size=10"
```

**Visitor Detail + Chats**

```bash
curl -H "Authorization: Api-Key $API_KEY" \
  "https://invatex.tm8.ai/api/visitors/user_ab12cd34ef56gh78/?page=1&page_size=10"
```

**Export Visitor (PDF)**

```bash
curl -H "Authorization: Api-Key $API_KEY" -o visitor.pdf \
  "https://invatex.tm8.ai/api/exports/chats/?bot_id=6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7&thread_id=user_ab12cd34ef56gh78"
```

**Export ApiUser Visitors (ZIP)**

```bash
curl -H "Authorization: Api-Key $API_KEY" -o visitors.zip \
  "https://invatex.tm8.ai/api/exports/chats/?bot_id=6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7&external_user_id=partner_user_42"
```

**Export Single Chat (PDF)**

```bash
curl -H "Authorization: Api-Key $API_KEY" -o chat_123.pdf \
  "https://invatex.tm8.ai/api/exports/chats/?bot_id=6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7&chat_id=123"
```

---

## Data Model (response snippets)

**Agent**

```json
{
  "bot_id": "uuid",
  "name": "string",
  "thumbnail": "url",
  "avatar": {
    "datafile": "url",
    "frameworkfile": "url",
    "wasmfile": "url"
  }
}
```

**Visitor**

```json
{
  "thread_id": "user_16hex",
  "created_at": "ISO8601",
  "chats": [ /* paginated in Visitor detail */ ]
}
```

**Chat**

```json
{
  "id": 123,
  "query": "string",
  "answer": "string",
  "citations": [{"chunk_id":"kb:42","title":"IRS guide","score":0.81}],
  "meta": {
    "schema": "engine.v1",
    "question_type": ["Tax_Refund"],      // classification
    "response_time_ms": 5204,
    "retrieved": 0,
    "tools_called": [],
    "tool_errors": [],
    "timings": { "...": 0 }
  },
  "created_at": "ISO8601"
}
```

---

## LLM Classification Contract (internal)

At the **end** of every model message:

```
[[CLASSIFY]] {"question_type": ["Tax_Filing" | "Tax_Refund" | "Tax_Compliance" | "General_Other"]}
```

* The server **removes** this tail line from the stream
* Parsed labels are stored in `chat.meta.question_type`
* Fallback: `["General_Other"]`

---

## Errors (normalized)

**Validation**

```json
{
  "status":"bad_request",
  "code":"validation_error",
  "message":"'external_user_id' and 'bot_id' are required.",
  "errors":{"external_user_id":["This field is required."]}
}
```

**Not Found**

```json
{"status":"not_found","code":"not_found","message":"Visitor not found."}
```

**Permission**

```json
{"status":"permission_denied","code":"permission_denied","message":"This agent does not belong to your API key."}
```

---

## Requirements ↔ Implementation (Merge Table)

| Area                     | Requirement (summary)                           | Implemented                                                                               | Status                     | Notes / Mapping                                                     |                                                      |         |                                                  |
| ------------------------ | ----------------------------------------------- | ----------------------------------------------------------------------------------------- | -------------------------- | ------------------------------------------------------------------- | ---------------------------------------------------- | ------- | ------------------------------------------------ |
| Session creation         | POST `/chat/create` → new chat session per user | POST `/api/visitors/create/` → new **Visitor** (session) for `(external_user_id, bot_id)` | **Met (renamed + scoped)** | Session id is `thread_id` on Visitor (tenant + agent aware).        |                                                      |         |                                                  |
| Chat history             | GET `/chat/{chat_id}/history`                   | GET `/api/visitors/{thread_id}/` with **paginated chats**                                 | **Met (different id)**     | Our session id is `thread_id`; each QA entry has its own `chat.id`. |                                                      |         |                                                  |
| Export whole chat        | `/chat/{chat_id}/export/pdf`                    | `/api/exports/chats/?bot_id=&thread_id=`                                                  | **Met**                    | “Whole chat” == Visitor transcript by `thread_id`.                  |                                                      |         |                                                  |
| Export single QA         | `/chat/{chat_id}/query/{query_id}/export/pdf`   | `/api/exports/chats/?bot_id=&chat_id=`                                                    | **Met**                    | `chat_id` = one QA pair.                                            |                                                      |         |                                                  |
| Export all chats by user | `/user/{user_id}/chats/export/zip`              | `/api/exports/chats/?bot_id=&external_user_id=`                                           | **Met**                    | ZIP of Visitor PDFs for that ApiUser + Agent.                       |                                                      |         |                                                  |
| Metadata push API        | Separate POST `/chat/metadata`                  | **Inline persist**: classification + timings saved on each Chat                           | **Partially met**          | No separate push endpoint; handled atomically during generation.    |                                                      |         |                                                  |
| Question categories      | `Tax_Filing                                     | Tax_Refund                                                                                | Tax_Compliance             | General_Other`                                                      | Exactly these; default to `General_Other` if missing | **Met** | Hidden `[[CLASSIFY]] {}` tail parsed & stripped. |
| WebSocket features       | Realtime, streaming                             | `/ws/chat/` + STT (audio→text), TTS streaming                                             | **Partially met**          | File uploads/3D model metadata not implemented.                     |                                                      |         |                                                  |
| Pagination               | Required                                        | Normalized `count/next/previous/results`                                                  | **Met**                    | Page size 1–100, consistent envelope.                               |                                                      |         |                                                  |
| Auth                     | —                                               | `Authorization: Api-Key …`                                                                | **Met**                    | CSRF-exempt for POST create; GETs no CSRF.                          |                                                      |         |                                                  |

---

## Security & Middleware

* **Auth header**: `Authorization: Api-Key <key>`
* **CSRF**: Only `/api/visitors/create/` is `csrf_exempt` (M2M safe)
* **SmartMediaMiddleware**: Absolutizes media URLs in JSON (API/GraphQL/WS)
* **Origin checks**: Custom permission `HasValidAPIKeyAndAllowedOrigin`

---

## Changelog (since 1.0.0)

* Unified error envelope (HTTP 200 + normalized body)
* CSRF exemption for `POST /api/visitors/create/`
* Export endpoint: **Visitor/Chat PDFs**, **ApiUser ZIP**
* Visitor detail: **paginated chats**
* LLM **classification** extraction → `chat.meta.question_type`
* Test Console: shared pagination & JSON logs

---

## Contact

For API onboarding (keys: `Api-Key`, `bot_id`) and technical support, please contact the service provider.
