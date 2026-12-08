# Folio

A self-hosted web app that turns scanned images and PDFs into a searchable archive. Upload documents, let a background worker read their text (printed or handwritten), then search by the words inside, correct the text, organize with folders and tags.

![alt text](images/image1.png)

## Usage

**With Docker:**

```bash
docker compose up -d --build
```

Open <http://127.0.0.1:8000> (app) and <http://127.0.0.1:8000/docs> (API docs).

```bash
docker compose down        # Stops containers
docker compose down -v     # Stops container and removes the data
```

## Functionalities

- **Processing:** upload documents (JPEG, PNG, TIFF, WebP, PDFs) and extract text; text extraction modes:
    - **Auto-detect:** the default. Reads with Tesseract first; pages it is unsure about are read again by a handwriting model (and by the LLM if available)
    - **Auto-printed:** for typed or printed text, uses Tesseract
    - **Auto-handwritten:** for handwriting, uses a local handwriting model (TrOCR, docTR or EasyOCR) on cleaned lines; if it takes longer than 60 s, the page goes to the LLM when one is chosen
    - **Auto-LLM:** every page is read by the LLM you choose (OpenRouter)
    - **Auto-mix:** a local model reads first, then the LLM corrects its text
    - **Manual:** you pick the exact model, and switch preprocessing on or off
- **Documents:** browse like in a file manager
- **Search:** finds words inside every page, filters by folder, tags, document type, upload date range,
- **Viewer:** the original file with extracted text, that can be manually corrected
- **AI:** after a document is read, an AI model suggests its type, a title and summary, the dates, amounts and senders in it, and tags (reusing your existing ones). Suggestions appear in the viewer's **Details** tab and nothing changes until you accept them
- **Ask:** questions in plain language across the whole archive; answers come only from your own pages, each with links to the exact source page, and say so when your documents don't contain the answer

![alt text](images/image2.png)

![alt text](images/image3.png)

![alt text](images/image4.png)

## OCR models

Switch models on in Settings; a job only uses the models you allowed.

| Model | Type | Best for |
| --- | --- | --- |
| Tesseract | Local, always available | Printed documents, scans and PDFs, in several languages |
| TrOCR | Local, optional | Handwritten notes and letters with clean writing, line by line; English only |
| docTR | Local, optional | Printed documents with complex layouts, photographed pages and forms |
| EasyOCR | Local, optional | Uneven photos: signs, labels, receipts and other short printed text |
| Gemini 3.5 Flash Lite | LLM (OpenRouter) | Fast and inexpensive; handwriting and print, tables and forms |
| Gemini 3.1 Pro Preview | LLM (OpenRouter) | Messy handwriting and complex layouts; slower and costlier |
| GPT-4o mini | LLM (OpenRouter) | Low-cost reading of clean printed pages and photos |
| GPT-4o | LLM (OpenRouter) | All-round reading of mixed print and handwriting |
| Claude Sonnet | LLM (OpenRouter) | Handwriting and long pages; follows the page layout closely |
| Claude Haiku | LLM (OpenRouter) | Quick, low-cost reading of printed pages and clear handwriting |
| Qwen2.5 VL 72B | LLM (OpenRouter) | Open-weights vision model; documents and many languages |

## LLM integration

To use LLM models for OCR, generate your own OpenRouter API key, then paste it under **Settings - AI provider** in the app. Choose an LLM model in Settings before using an LLM processing mode. OpenRouter charges for model usage; local OCR models do not require an API key.

## Public demo mode

For a public deployment, three optional settings limit and clean up accounts (see `.env.example`):

```ini
OCR_PERMANENT_EMAILS=["test1@example.com","test2@example.com"]
OCR_TEMPORARY_ACCOUNT_LIMIT=20
OCR_TEMPORARY_ACCOUNT_LIFETIME_SECONDS=3600
```

- The listed accounts are permanent. Create them with `docker compose exec api python -m app.cli create-account --email test1@example.com`; the sign-up form cannot register these addresses.
- All other accounts are temporary. At most 20 exist at once; further sign-ups get "The demo is full right now".
- The worker deletes each temporary account, with its documents and stored files, one hour after it was created. It checks every minute (`OCR_TEMPORARY_ACCOUNT_SWEEP_SECONDS`), so the real lifetime is up to one hour and one minute. `python -m app.cli purge-temporary-accounts` does the same on demand.

## Architecture

- **Frontend and backend:** Folio has a plain JavaScript frontend and a layered FastAPI backend.
- **Routers** (`app/api/routers`) are thin: HTTP only, no rules or SQL.
- **Services** (`app/services`) hold the rules and own transactions (`async with sessions.begin()`).
- **Repositories** (`app/repositories`) read and write PostgreSQL data. They are built with a `WorkspaceContext`, so every query is workspace-scoped; they only `flush()`. The worker has no signed-in user, so its `ProcessingRepository` takes the workspace id of the job it claimed instead. Composite foreign keys enforce the same boundary in the database.
- **Models** (SQLAlchemy) and **schemas** (Pydantic) are separate; storage keys and password hashes are never exposed.
- **File storage:** Original documents and generated PDFs live in private file storage.
- **Worker:** A separate process claims processing jobs from PostgreSQL, runs the selected OCR pipeline, and saves page text for search.
- **Interfaces:** Storage, queue, OCR, and LLM interfaces let the application choose concrete implementations at startup.
- **Security and errors:** The workspace comes from the session, never from client input. Logs never contain passwords, tokens, query strings or document text. Errors share one shape: `{"error": {"code", "message", "request_id", "details"}}`.

![Folio architecture: browser, API process, shared storage, LLM providers and worker process](images/architecture.png)

The API and worker coordinate through processing jobs stored in PostgreSQL. Both access the same document volume. Solid arrows show application calls or data access; dashed arrows show optional AI calls.

**Document processing workflow:**

![Document processing workflow: validate, store and queue in the API process; claim, prepare, read and save in the worker process; then completed or failed](images/processing-workflow.png)

The API validates and stores the upload, then leaves a queued job in PostgreSQL. The worker claims it, keeps text layers that already exist, reads the remaining pages with the engines allowed by the job's OCR mode, and saves the page text. If all engines fail or the job times out, it is marked failed and can be reprocessed.

**Job status:**

![Job status lifecycle: queued, processing, completed and failed, with the transitions between them](images/job-status.png)

Every status change goes through the State pattern in `app/services/job_states.py`; transitions not shown here are rejected. The document always has the same status as its job. Reprocessing a completed or failed document creates a new job.

The backend exposes chat endpoints at `/api/v1/conversations`, used by the web app's chat screen.

## Used design patterns

| Pattern | Implementation | Use case in Folio |
| --- | --- | --- |
| Repository | `app/repositories/` | When listing documents or retrieving pages for chat, query only the current workspace through repository methods. |
| Unit of Work | Transactions in `app/services/documents.py` and `app/services/chat.py` | Save a document and its processing job together, or save a chat exchange and its citations together; commit each group as one transaction. |
| Ports and Adapters | `JobQueue` and `ArchiveAI` in `app/services/ports.py`; `FileStorage` and `ResetMailer` in `app/services/` | Submit jobs, store files, answer questions, and send reset mail through interfaces so configured implementations can change without rewriting service rules. |
| Factory | `create_app` in `app/main.py`, `create_queue` in `app/services/queues.py`, `create_llm` in `app/llm/factory.py`, and `create_processor` in `app/worker/processor.py` | Build the queue, AI provider, and OCR processor selected by configuration when the application starts. |
| Dependency injection | `create_app` in `app/main.py` | Supply fake storage, queue, AI, or mailer implementations to tests while production uses configured implementations. |
| Strategy | OCR mode planners in `app/worker/plans.py`, page readers in `app/worker/recognizers.py`, and upload inspectors in `app/services/upload_validation.py` | Choose how to read a page for Auto, Printed, Handwritten, or LLM mode; choose validation behavior for each upload type. |
| Adapter | `AnthropicProvider` and `OpenAICompatibleProvider` in `app/llm/`; `LLMArchiveAI` in `app/llm/archive_chat.py` | Let chat call the `ArchiveAI` interface while provider adapters translate requests and responses for different external LLM APIs. |
| Chain of Responsibility | `ArchiveAIChain` in `app/llm/assistant.py`; `OcrProcessor._recognize` in `app/worker/ocr.py` | Use server AI when configured, otherwise try the user's OpenRouter key and then the development fake; try the next OCR engine if one fails. |
| Decorator | `app/llm/decorators.py`, `app/llm/cache.py`, `app/llm/pricing.py`, and `app/worker/retry.py` | Cache repeated LLM requests and add cost tracking, logging, retries, and timeouts around providers or OCR processing. |
| Null Object | `UnavailableQueue` in `app/services/ports.py`, `UnavailableLLM` in `app/llm/base.py`, and `UnavailableMailer` in `app/services/mail.py` | Handle an unconfigured worker, LLM, or mail service through the same interface and report that the integration is unavailable when used. |
| State | `Queued`, `Processing`, `Completed`, and `Failed` in `app/services/job_states.py` | Permit a queued job to start and a processing job to finish or be requeued; reject invalid status transitions. |
| Observer | `UploadQueue` in `frontend/js/uploads.js` | Notify the Processing view of upload progress while uploads continue across screens; unsubscribe when the view closes. |

**Adapter / Ports and Adapters**

The backend chat service calls `ArchiveAI`. `LLMArchiveAI` translates that interface into an `LLMProvider` request, while provider adapters handle the external APIs. Solid arrows show calls; dashed arrows lead from an interface to its implementations.

<img src="images/pattern-adapter.png" alt="Adapter: ChatService calls the ArchiveAI interface, implemented by LLMArchiveAI, which calls the LLMProvider interface implemented by the Anthropic and OpenAI-compatible providers" width="300">

**Strategy**

`plan_reading` selects a planner from the `PLANNERS` registry using the job's OCR mode. Each planner returns the same `ReadingPlan` type for `OcrProcessor` to execute.

<img src="images/pattern-strategy.png" alt="Strategy: plan_reading selects one of four planners by OCR mode; each returns a ReadingPlan for OcrProcessor" width="620">

**Decorator**

`create_llm` builds wrappers that share the `LLMProvider` interface. Each wrapper delegates to the next one; a cache hit returns a stored answer without calling the provider. The diagram shows the request path.

<img src="images/pattern-decorator.png" alt="Decorator: logging, caching, pricing, retry and timeout wrappers around the LLM provider" width="260">

**Observer**

Frontend views subscribe to `UploadQueue` while visible. The queue notifies listeners when an upload changes, so each view can update independently.

<img src="images/pattern-observer.png" alt="Observer: a frontend view subscribes to UploadQueue, receives updates, and unsubscribes when it closes" width="520">

## Evaluation metrics

| Criterion | How to evaluate it |
| --- | --- |
| Scalability | Add a sample OCR provider, LLM model, storage backend, document type, and import source. Count changes outside their adapters; the target is no changes to core processing or domain rules. Existing extension points include `OcrEngine`, `LLMProvider`, and `FileStorage`. |
| Documentation | Check the generated API reference at `/docs` and `/openapi.json`, and review the architecture decisions and module extension instructions. Earlier documentation, including `docs/architecture.md`, `docs/worker-contract.md`, and `docs/llm.md`, is available in Git commit `2072465` but is not in the current checkout. |
| Testability | Run unit tests with fake OCR/LLM adapters and PostgreSQL integration tests; report the pass rate and coverage of the processing pipeline. The end-to-end test exercises a real worker process. |
| Coupling | Audit imports between API, services, worker, and adapters, and count dependencies that bypass their defined interfaces. The service ports use `Protocol`; persistence models intentionally depend on SQLAlchemy. |
| Cohesion | Review whether each module has one responsibility and record unrelated modules changed for a typical feature. API routes, processing logic, and storage implementations should remain in their respective modules. |
| Processing performance | On a fixed document set and hardware, measure completed documents per minute and median and 95th-percentile search response times. Repeat with different worker counts. The existing end-to-end test checks API health response time during processing, but does not establish a throughput or search-latency baseline. |
| LLM cost efficiency | Record input/output tokens and estimated USD cost per chat API or LLM OCR request. Compare the same workload with and without answer caching, then count LLM calls avoided by duplicate-document detection; report savings as `(baseline cost - optimized cost) / baseline cost`. Cache hits use zero new tokens, and duplicate uploads are rejected before processing. |

## Technologies

- **Frontend:** plain JavaScript and CSS, served by the API without a build step.
- **Backend:** Python 3.13, FastAPI, Uvicorn, and Pydantic for HTTP APIs and validation.
- **Database:** PostgreSQL 17, SQLAlchemy, psycopg, and Alembic for persistence and migrations.
- **OCR:** a separate Python worker using OCRmyPDF and Tesseract, with optional TrOCR, docTR, and EasyOCR models.
- **AI integrations:** OpenRouter, Anthropic, and OpenAI-compatible endpoints.
- **Deployment:** Docker Compose runs the API, worker, PostgreSQL, and migrations, with private volumes for documents and model files.

## AI usage

Claude Sonnet 5.5 (Medium) and GPT-6 Sol (Medium / High) were used for coding, debugging, and documentation, and Claude Opus 5.5 was used separately.

Estimated token use for card 1, counted from the local Claude Code and Codex session logs for this repository (24 October to 8 December 2026):

| Tool | New tokens | Of which output | Cached context re-read | Total processed |
| --- | --- | --- | --- | --- |
| Claude Code (Claude Sonnet 5.5) | about 3.8 million | 1.1 million | about 369 million | about 373 million |
| Codex (mostly GPT-6 Sol) | about 2.2 million | 0.4 million | about 81 million | about 83 million |
| Total | about 6 million | 1.4 million | about 450 million | about 456 million |

New tokens are fresh input, cache writes and output. Cached context is the earlier conversation that the tools re-read on every turn, so it greatly inflates the total. The counts exclude the use recorded on card 2 and any chat outside these two tools, and they are not subscription spending.
