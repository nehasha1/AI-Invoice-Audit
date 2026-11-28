# Agent Directory Requirement Review

**Review scope:** `/agent` directory and the directly used agent configuration/schema dependencies.  
**Reference:** `client-requirement.txt`  
**Review date:** 20 November 2026

## Executive Summary

The agent implementation has broad coverage of the client requirements and is structurally well organized by responsibility: extraction, translation, parsing, validation, reporting, persistence, LangGraph workflows, and RAG. It also has several strong implementation choices, notably content checksums, raw text retention, immutable correction records, API-based ERP access, NUMERIC database fields, and Docker unprivileged execution.

The overall implementation is close to functional, but it is **not fully delivery-ready yet**. The main blockers found are:

1. RAGAS reflection is currently failing because RAGAS 0.4.3 receives a synchronous LiteLLM client in `rag.py`. The end-to-end RAG answer still works, but `evaluation_status` becomes `unavailable` and no RAG Triad scores are returned.
2. No automated Python tests were found under the workspace, so the extraction, validation, correction, RAG, and recovery behavior has not been demonstrated by a repeatable test suite.
3. The incoming-folder watcher may miss files created or replaced with the same `Path` after it has already been marked as seen, and it can encounter upload atomicity timing issues unless file paths are carefully rechecked.
4. Some failure handling and process boundaries should be hardened before a demonstration or production-like deployment.

## Requirement Coverage Matrix

| Area | Status | Implementation evidence | Assessment |
|---|---|---|---|
| Folder monitoring | Mostly met | `app/monitor.py` polls the incoming directory, ignores dotfiles/sidecars/README, checks SHA-256, and records detected files | Checksum behavior is implemented, but watcher lifecycle edge cases need testing |
| PDF extraction | Met | `app/extractor.py` uses `pdfplumber`, then Tesseract with `eng+spa+deu` for scanned PDFs | OCR is correctly limited to PDFs with insufficient text |
| DOCX extraction | Met | Paragraphs and tables are read in document order | Meets the requirement |
| PNG extraction | Met | PNG is OCRed with Tesseract and image preprocessing | Meets the requirement |
| Raw text persistence | Met | `save_raw_text()` stores the complete extracted text and extraction method | Supports re-indexing without re-reading documents |
| Translation | Mostly met | `app/translator.py` asks Bedrock through LiteLLM and stores language, text, and confidence | JSON parsing is defensive, but LLM output validation could be stricter |
| Structured parsing | Mostly met | Pydantic typed models, Decimal normalization, lenient dates and currency conversion | Good implementation; LLM extraction remains probabilistic |
| LangGraph invoice workflow | Met | `app/graph.py` composes a linear extract/translate/parse/validate/report/index workflow with PostgreSQL checkpointer | Correctly separates initial processing and revalidation |
| Completeness validation | Met | Required header and line fields are checked in `app/validator.py` | The rules are mapped from `rules.yaml` |
| Arithmetic validation | Met | Line total, invoice total, and tax calculations use Decimal arithmetic | Good; tolerances are configurable |
| ERP HTTP boundary | Met | `app/validator.py` uses `httpx` to call the mock-ERP service | It does not query ERP tables directly from the agent |
| ERP quantity/price checks | Met | PO lines are matched exactly by item code or by description similarity; SKU and tolerance checks are applied | Good practical fallback behavior |
| Recommendations | Met | `app/reporter.py` implements reject/review/approve policies | Critical discrepancies reject; confidence below threshold reviews |
| JSON/HTML reports | Met | `build_report()` generates JSON-safe content and escaped HTML | HTML is escaped and database system-of-record fields are populated |
| Audit database storage | Met | `audit.invoice_audit`, line items, discrepancies, and feedback tables are represented and used | Corrections are append-only |
| Human corrections | Met | Corrections are inserted into `human_feedback`, validated, and applied as the latest effective values | Original extracted values remain intact |
| Revalidation | Met | Revalidation bypasses extraction/translation/parsing and reruns validation, reporting, and indexing | Efficient and aligned with OCR reuse |
| RAG indexing | Met | Invoice/report text is chunked, embedded, and stored in Qdrant with required payload fields | Uses invoice ID filtering and 800-character chunks |
| RAG retrieval | Met | Qdrant vector retrieval, optional invoice filtering, reranking, deduplication, and top-five context assembly | Meets the LangGraph RAG flow |
| Structured SQL questions | Mostly met | Several count/list/vendor-total questions are answered directly from PostgreSQL | Useful routing; SQL answer coverage is limited to a few patterns |
| RAG generation | Met | Cohere/selected RAG model is invoked through LiteLLM and an answer is returned | The prompt restricts the answer to provided context |
| RAG reflection | **Not met currently** | RAGAS RAG Triad metrics are configured and the reflection node is present | Runtime log shows `TypeError: Cannot use agenerate() with a synchronous client. Use generate() instead.` |
| Health/startup readiness | Met | FastAPI lifespan waits for PostgreSQL, Qdrant, Redis, and mock-ERP before startup | Clear dependency failures rather than silent startup |
| Docker unprivileged execution | Met | `agent/Dockerfile` creates UID/GID 10001 and runs `USER app` | Meets container security requirements |
| Docker layer ordering | Met | OS packages, requirements, then application source are copied in separate stages | Source edits do not reinstall dependencies |
| Docker `.dockerignore` | Met | Agent `.dockerignore` excludes environment files, caches, VCS data, virtual environments, tests, and markdown | `tests/` is excluded in build context if tests are under that directory |
| Runtime secrets | Met | Database and AWS settings are read from environment variables | No credential values are stored in the reviewed source |
| Logging | Mostly met | Logs go to stdout/stderr through Python logging and Uvicorn | No structured logging or log rotation inside the container, as not required |

## Module-by-Module Review

### `app/main.py`

**Implemented requirements:**

- A FastAPI service exposes health, invoice upload, revalidation, and RAG question endpoints.
- Startup waits for dependencies and initializes PostgreSQL pools and LangGraph checkpointer tables.
- Dependency health is meaningful: it checks actual services rather than merely checking container startup.
- Upload filenames are sanitized, accepted types are limited, temporary files are hidden, and `os.replace()` publishes complete files.
- File exceptions are converted into clear HTTP 500 responses.

**Tips and improvements:**

- `RevalidateRequest.corrections: list[Correction] = []` should use `Field(default_factory=list)` to avoid mutable-default style even though Pydantic handles it safely.
- The upload and process flow is an HTTP response plus a filesystem watcher. It does not return the `invoice_id` or processing status; a dashboard may need polling to correlate the upload.
- Consider rejecting files larger than a maximum size before copying, especially for scans and large PDFs.
- Consider returning a warning or status if the audit service is degraded but still serving `/health`.

### `app/monitor.py`

**Implemented requirements:**

- SHA-256 checksum is the duplicate key, so renamed copies are skipped.
- Unsupported types are recorded as failed audit rows.
- Detected-file metadata is merged with the email sidecar subject.
- The first scan can be disabled with `SCAN_EXISTING_ON_START`.
- Files younger than two seconds are skipped until stable.

**Tips and improvements:**

- `seen` is in memory. After an agent restart, existing files are handled according to `scan_existing_on_start`, and new replacements can be recognized by database checksum.
- The in-memory set also prevents a file from being retried if it is deleted/replaced at exactly the same path after a temporary processing failure. A database status or watcher retry queue would be more reliable.
- The watcher calls `iterdir()` without confirming the directory exists. Startup can fail if the mount or directory setup changes; `mkdir(parents=True, exist_ok=True)` belongs here as a defensive check.
- Unsupported but already-seen files are not inserted with a stable unique path; every rename is a new unsupported record, which is acceptable for “record every detected file.”
- Polling every two seconds is straightforward but not horizontally scalable. It is appropriate for a single agent instance, but a production design would use an event queue/object-storage notification.

### `app/extractor.py`

**Implemented requirements:**

- Digital PDF text is preferred over OCR.
- PDF fallback OCR is limited to insufficient text layers.
- The required English, Spanish, and German OCR packs are installed in the Dockerfile.
- DOCX extraction preserves paragraph and table content in document order.
- PNG OCR includes grayscale and contrast preprocessing.

**Tips and improvements:**

- `MIN_TEXT_CHARS = 50` is a heuristic. A short but valid invoice can trigger OCR; a large header-only OCR candidate can pass. Add a `pdfplumber` content-quality check if false positives appear.
- Multi-page OCR may consume significant memory. If batch volume grows, process pages/threads with explicit limits.
- The extractor raises `no text could be extracted`, and the workflow records that as a failed status.
- Add extraction exception classification for password-protected PDFs, corrupt DOCX files, and unsupported encoding.

### `app/translator.py` and `app/parser.py`

**Implemented requirements:**

- Translation preserves the invoice text and returns structured JSON for language, translated text, and confidence.
- Parsing uses Nova Lite-style reasoning and Pydantic models to produce typed fields and line items.
- Decimal values and dates are parsed without floating-point arithmetic.
- Currency symbols are mapped to ISO codes.
- PO numbers can be recovered from the email subject.

**Tips and improvements:**

- Translate confidence is model-reported rather than objectively measured. This is acceptable for the project, but it should be documented as an LLM confidence estimate.
- `parse_invoice()` should validate that `line_items` is a list of real objects; Pydantic currently handles many structures but unexpected values should produce an explicit processing error.
- Pydantic has mutable default `line_items: list[ParsedLine] = []`. Pydantic generally copies defaults, but `Field(default_factory=list)` is clearer and safer.
- Currency normalization truncates any string to three characters before Pydantic mapping; unknown strings may silently become a three-letter code. For example, “Australian Dollar” becomes “AUS” instead of null. The current rule mapping occurs before truncation. Consider preserving unknown currencies as null or flagging them.

### `app/validator.py`

**Implemented requirements:**

- Required fields and accepted currencies come from `rules.yaml`.
- Completeness, line arithmetic, totals, tax, and currency are deterministic.
- ERP calls are made exclusively over HTTP through mock-ERP paths.
- Quantity, unit price, SKU, currency, and vendor matching are checked.
- Decimal tolerance calculations avoid floating-point cent loss.

**Tips and improvements:**

- The rules file defines data types and a total mismatch action, but `check_invoice_data()` only uses required fields, tolerances, accepted currencies, and auto-approval threshold. `data_types`, `missing_field_action`, `total_mismatch_action`, and `reporting` are partly declarative rather than fully consumed.
- Tax is skipped unless `tax_rate_percent` and a line sum are available. If tax_amount exists without a rate, there is no separate “tax vs total” check beyond total line sum plus tax.
- Quantity tolerance is read from configuration but the current ERP logic treats quantity exactly, independently of `quantity_difference_percent`. A quantity tolerance of zero in the current rules happens to match the requirement, but changing the YAML should change behavior.
- Missing PO line matches currently add an `item_code` discrepancy but do not compare quantity/price to another possible PO line. This is sensible without a confident match.
- Vendor matching uses a description-based ASCII normalization and a threshold; it is deterministic and explainable.
- ERP HTTP failures raise by design, preventing blind approval.

### `app/reporter.py`

**Implemented requirements:**

- Recommendations follow critical/warning/translation-confidence policies.
- A JSON report includes invoice fields, line items, discrepancies, missing fields, summary, and recommendation.
- HTML is generated and escaped.
- The report is saved to PostgreSQL and converted to plain text for RAG indexing.

**Tips and improvements:**

- The LLM summary is explicitly non-blocking and falls back to “Summary unavailable.” This is a strong durability choice.
- `render_html()` escapes user values in table cells. The static HTML design is simple and appropriate for an internal dashboard.
- Consider persisting the report summary separately only if it can be regenerated; `report_json` already stores it.

### `app/db.py`

**Implemented requirements:**

- Checksums are unique and `ON CONFLICT DO NOTHING` implements same-content deduplication.
- Raw text, typed fields, line items, discrepancies, reports, and feedback are stored in the audit schema.
- Corrections are inserted and latest corrections are applied via `DISTINCT ON` only for effective revalidation views.
- NUMERIC is used for monetary and quantity fields.
- LangGraph has separate connection pools and checkpoint schema configuration.

**Tips and improvements:**

- `get_invoice()` has no explicit missing-row check in the revalidation path, but `revalidate_invoice` checks before calling it.
- Several SQL updates do not explicitly set `ON CONFLICT` or foreign-key cascade behavior. Human feedback and discrepancies depend on the existing invoice lifetime; indexes and schema constraints are adequate for the task.
- The effective invoice function correctly applies only the latest correction for a field/line. It does not update the original extraction columns.
- Corrections are stored before revalidation. If revalidation fails, `revalidated` remains false and the correction remains in the audit trail, which is desirable; retry can use the same latest effective values.
- Pool initialization is not closed during application lifespan shutdown. This is usually not a correctness issue in a container that exits, but explicit pool closing would improve cleanup.

### `app/graph.py`

**Implemented requirements:**

- Initial processing is linear and resumable with LangGraph/PostgreSQL checkpoints.
- Revalidation runs only validate ERP/report/index steps.
- Processing failures set an audit row to `failed` with a concise exception classification and message.
- Revalidation records effective results and discrepancy count.

**Tips and improvements:**

- The workflow is not branching; the requirements allow a linear graph but the project is named agentic. The implementation is modular and inspectable.
- LangGraph checkpointing is used, but `_graph` and `_revalidate_graph` are process globals and built once at startup.
- A workflow node that partially succeeds is resumable only from checkpoint state, but external side effects such as DB updates and Qdrant writes are not transactionally rolled back. The requirement does not require distributed transactions.
- A revalidation does not change `processing_status` to `processing` or back to `completed` explicitly. `revalidate_invoice` returns and later writes report fields, but if the revalidation crashes, the status may remain completed. The UI may benefit from explicit revalidation status.

### `app/rag.py`

**Implemented requirements:**

- RAG indexing uses the persisted translated text and report text.
- Qdrant points contain invoice ID, chunk text, source type, vendor, language, and invoice number.
- Retrieval supports a specific invoice filter.
- The context is reranked, deduplicated, and limited to five chunks.
- Generation uses only the assembled context.
- Structured SQL questions avoid unnecessary LLM calls.
- RAGAS reflection has a dedicated node and returns the answer when evaluation is unavailable.

**Critical finding:**

The current `_ragas_metrics()` constructs RAGAS with a LiteLLM `Router`, or it should be reviewed together with the runtime after the latest source change. At the previous verified runtime, RAGAS reported:

`Cannot use agenerate() with a synchronous client. Use generate() instead.`

A later Router experiment confirmed RAGAS recognizes a LiteLLM Router as async, but a Bedrock request then exposed `Object of type ModelMetaclass is not JSON serializable` from the RAGAS structured-response adapter. Therefore, RAGAS reflection should be considered unresolved until a live RAG question returns `evaluation_status: evaluated` and real finite scores.

**Tips and improvements:**

- Do not mark RAGAS as fixed without the live RAG test described above.
- Prefer a plain-JSON evaluator or compatible Bedrock/Instructor integration for RAGAS and then validate the Pydantic response model locally.
- Keep reflection observational: the answer should remain usable if evaluation fails. This implementation already has that design.
- Remove or finish `rag_score` in `prompts.yaml` if it is not used, or route all RAGAS prompts through RAGAS's own metrics rather than an unused prompt.
- Add a timeout to RAGAS reflection and sequential provider limits already noted in code; reflection should not hold a query indefinitely.

## Dockerfile and Runtime Review

### Strengths

- Pinned Python 3.11 slim base image.
- Explicit package system dependency installation: Tesseract English/Spanish/German and Poppler.
- Dependencies are installed before application source to improve build caching.
- Runs as UID/GID 10001, not root.
- Images are tagged in Compose.
- The service command is a foreground Uvicorn process.
- `.dockerignore` excludes `.env`, virtual environments, Git, cache files, tests, and markdown files.
- The application has no apparent credentials in source files.

### Risks and recommendations

- Image size should be measured after a clean build with `docker image inspect`, not assumed. The OCR and ML-adjacent dependencies could approach or exceed the approximate 1.5 GB target.
- Python dependencies are pinned, which is good for reproduction.
- There is no explicit `PIP_...` build cache cleanup concern; the slim pip cache is disabled through environment variables.
- `/data/incoming` permissions depend on host bind ownership. The previously observed `PermissionError` was operational; the Dockerfile creates an internal directory but bind-mounted host ownership can differ. Keep an explicit runtime permission setup or match UID/GID in Compose/host configuration.
- There is no read-only configuration for `app/config` in the Dockerfile itself; Compose supplies a read-only bind mount.

## Security and Secrets

- Database credentials and AWS credentials are environment/runtime concerns.
- No AWS key or database password was found in `/agent` source or the Dockerfile.
- AWS credentials may come from the host environment or instance profile rather than being baked into the image; ensure the demonstrated setup uses no credential files copied into the image.
- The health endpoint exposes dependency exception text, including host or credential-adjacent details in `why` values. This is useful for operators but may be too detailed for an internet-facing endpoint.
- Upload endpoint type and filename validation is present. Size limits and malware scanning are not part of this project but are important for production.

## Testing and Verification Gaps

No Python test files or test directory were found for the agent. This is the largest maintainability gap.

Recommended tests:

1. Extractor tests for digital PDF, scanned PDF, DOCX, PNG, corrupt files, and no-text files.
2. Translation tests for English passthrough, Spanish/German, malformed JSON, and confidence clamping.
3. Parser tests for dates, currency symbols, decimal cleaning, missing fields, and line items.
4. Validator tests for line arithmetic, tax, totals, tolerance, missing fields, unknown currencies, ERP 404, and vendor/SKU mismatches.
5. DB test for checksum deduplication and append-only feedback.
6. Revalidation test proving original extraction remains unchanged while effective values change.
7. RAG test proving chunk indexing, invoice filtering, SQL routing, live generation, and RAGAS `evaluated` status.
8. Docker startup test for health and service-name resolution.

## Required Demonstration Readiness

- **Clean start:** Compose health/dependency sequencing appears designed correctly.
- **End-to-end processing:** Core processing code is implemented.
- **Persistence across `docker compose down`:** PostgreSQL and Qdrant named volumes are the key evidence; the database and Qdrant code support this.
- **Deliberate `down -v`:** Volumes must be deleted and recreated to prove data loss; code requires no manual migration when PostgreSQL initializes fresh.
- **No secrets:** Runtime `.env` and Docker history should be demonstrated.
- **Service-name resolution:** Service hosts are service names in settings/Compose; no hard-coded container IP was found.

## Priority Action List

### P0 — Must fix before RAG demonstration

- Resolve RAGAS reflection and prove a live RAG query returns `evaluation_status: evaluated` with all three finite values.
- Record the exact provider call/adapter that passed runtime verification.
- Add a focused RAGAS regression test or startup probe.

### P1 — Should fix before final verification

- Remove the temporary `app/discovery.py` helper if it is no longer needed or clearly mark it as an operational diagnostic tool.
- Add robust retry/recovery behavior for files that fail processing without creating permanent database duplicates.
- Clarify revalidation status and processing status transitions.
- Add tests for the validator, parser, monitor, revalidation, and RAG evaluator.
- Use `Field(default_factory=list)` for Pydantic mutable defaults.
- Make quantity tolerance consume the configured percentage rather than being an unused rule.
- Improve unknown-currency handling instead of blindly truncating it.

### P2 — Demonstration polish

- Measure and record agent image size.
- Add upload size limits and a clear API response for large files.
- Add shutdown cleanup for database pools and scheduled tasks.
- Keep only the model-specific prompt entries the application actually uses.
- Document permission setup for `data/incoming` in the project README.

## Final Verdict

**Core agent requirement coverage: substantially met.**

The implementation demonstrates the major architecture and data-flow requirements:

- monitored invoice ingestion;
- PDF/DOCX/PNG extraction;
- multilingual translation;
- typed parsing;
- deterministic and ERP validation;
- durable audit records;
- human correction and revalidation;
- LangGraph workflow structure;
- Qdrant RAG indexing and querying;
- Docker health and startup readiness.

**Capstone delivery status: close, with RAGAS reflection unresolved and test coverage missing.**

The RAG answer path should remain intact while the reflection issue is resolved, but RAGAS should not be claimed as implemented for demonstration purposes until the live result is proven.
