# Implementation Plan for Priority Actions

## 1. Overview

This plan converts the findings in `review.md` into small, backward-compatible patches. The patches preserve the existing FastAPI endpoints, LangGraph node responsibilities, PostgreSQL tables, RAG pipeline stages, and Docker service boundaries.

The implementation should proceed in priority order:

1. P0: make RAGAS reflection produce real RAG Triad scores in a live RAG request.
2. P1: improve recovery, correction-status reporting, validation configurability, defaults, and automated coverage.
3. P2: add demonstration polish, upload limits, cleanup, and documentation.

Do not rewrite the existing architecture. Each patch should be reviewed, rebuilt, and tested against the same HTTP and database contracts already in use.

---

## Architect Audit Verdict

### RAGAS metrics verdict

**Required:** yes. `client-requirement.txt:84-90` explicitly requires a LangGraph RAG Reflection Agent that evaluates the answer using the RAG Triad — relevance, groundedness, and context relevance — with RAGAS. The same requirement appears in the RAG Agent deliverable table at `client-requirement.txt:303-305`.

Therefore:

- Do **not** delete `AnswerRelevancy`, `ResponseGroundedness`, or `ContextRelevance`.
- Do not remove RAGAS solely because of provider integration failures.
- `agent/app/rag.py:203-239` instantiates the metrics, `agent/app/rag.py:243-268` runs them, and `agent/app/rag.py:272-292` exposes the fallback state.
- Current implementation does **not** satisfy the requirement at runtime. `terminal_output.txt:13-19` records a synchronous-client RAGAS failure, and `rag.py:292` returns no scores.
- `config/prompts.yaml:79-104` contains a duplicate, unused `rag_score` prompt. RAGAS 0.4.3 uses its own metric prompts; delete this entry unless application code starts loading `rag_score`.

### Additional critical findings

1. **Missing implementation after file deletion** — `agent/app/discovery.py` no longer exists, but `README.md:117-118` and `data/test-scripts/verify_phase3.sh:14-16` still invoke `python -m app.discovery`. Restore the diagnostic or remove/update the verification contract.
2. **No automated test suite** — No Python tests are present. Add isolated pytest coverage before changing RAG, validators, DB corrections, or revalidation.
3. **Watcher retry is not durable** — `agent/app/monitor.py:68-89` stores seen paths in process memory and permanently skips them after first observation. Database status must control retry eligibility.
4. **Revalidation status is not transitioned** — `agent/app/graph.py:209-225` never sets `processing_status` to `processing`, `completed`, or `failed` for revalidation.
5. **DB correction logic marks all feedback revalidated** — `agent/app/db.py:388-393` updates every human-feedback row for the invoice, not only the corrections from the current run.
6. **RAG SQL routing ignores invoice scope** — `agent/app/rag.py:323-355` answers global totals/counts and does not apply `invoice_id`, despite `/ask` accepting it at `agent/app/main.py:138-141`.
7. **Rules configuration is partially enforced** — `config/rules.yaml:7-51` declares data types and mismatch/missing-field policies, but `agent/app/validator.py:87-160` only consumes required fields, tolerances, and accepted currencies.
8. **Hardcoded validation thresholds** — `agent/app/validator.py:42-48` and `agent/app/validator.py:163-170` encode totals, matching, and description thresholds outside the rules/config boundary.
9. **RAG module owns too much** — `agent/app/rag.py` combines indexing, retrieval, reranking, SQL routing, generation, RAGAS, and graph construction. Extract SQL routing and reflection/evaluation.
10. **Sequential chunk embedding** — `agent/app/llm.py:85-93` makes one LiteLLM call per chunk. Batch `litellm.embedding(input=texts)` and preserve ordered vectors.
11. **Mutable Pydantic defaults** — `agent/app/main.py:134-135` and `agent/app/parser.py:59-66` use `=[]`; replace with `Field(default_factory=list)`.
12. **Unknown currencies are silently truncated** — `agent/app/parser.py:99-111` truncates text to three characters. Return `None` unless it is a verified symbol or three-letter ISO code.

---

## 2. Action-by-Action Breakdown

## P0 — Resolve RAGAS Reflection

### P0.1 — Replace the incompatible RAGAS LLM adapter with a Bedrock-safe evaluator

**Target files/functions:**

- `agent/app/rag.py`
- `_ragas_metrics()`
- `_evaluate_with_ragas()`
- `reflect()`

**Patch strategy:**

1. Keep `_ragas_metrics()` and `reflect()` at their existing responsibilities.
2. Replace the LiteLLM `Router`/`llm_factory(..., adapter="litellm")` construction if it continues to pass Pydantic `response_model` metadata directly into LiteLLM Bedrock calls.
3. Add a small local evaluator class using the existing RAGAS metric interface:
   - implement `generate(prompt, response_model)`;
   - implement `async agenerate(prompt, response_model)`;
   - call `litellm.acompletion()` or `litellm.completion()` with plain text messages only;
   - append the Pydantic JSON schema to the user prompt and request a JSON object;
   - extract the first complete `{...}` JSON object from the reply;
   - validate it locally with `response_model.model_validate_json(...)` or `response_model.model_validate(...)`.
4. Construct `AnswerRelevancy`, `ResponseGroundedness`, and `ContextRelevance` with the same evaluator and existing embeddings setup.
5. Preserve the current sequential metric calls in `_evaluate_with_ragas()`; this avoids exceeding Bedrock provider limits.
6. Preserve `reflect()` behavior: on evaluator failure, log the exception and return `scores: {}` with `evaluation_status: "unavailable"`.
7. Do not alter `answer_question()` or its `{route, answer, scores, evaluation_status, sources}` response shape.

**Edge cases and risks:**

- Bedrock/Nova can return Markdown fences or extra commentary. Extract only the JSON object and validate against the RAGAS Pydantic model.
- A malformed or out-of-range score must remain a reflection failure. `_evaluate_with_ragas()` should continue rejecting nonfinite values and values outside `[0, 1]`.
- The custom evaluator must not cache RAGAS prompts with the normal RAG Redis cache unintentionally unless cache keys include the full prompt and model.
- `litellm.acompletion()` must receive `aws_region_name`, `model`, `temperature`, and `max_tokens` consistently with existing LLM calls.
- RAGAS metric constructors may require embeddings; retain `embedding_factory()` for `AnswerRelevancy`.

**Verification:**

1. Rebuild only the agent service:
   ```bash
   docker compose up -d --build agent
   ```
2. Call a live RAG question that has retrieved context:
   ```bash
   curl --max-time 180 -X POST http://localhost:8000/ask \
     -H 'Content-Type: application/json' \
     -d '{"question":"What is the main invoice issue?","invoice_id":null}'
   ```
3. Require `evaluation_status == "evaluated"` and finite values for:
   - `answer_relevance`
   - `groundedness`
   - `context_relevance`
4. Trigger a controlled evaluator/provider error and confirm the answer still returns with `evaluation_status == "unavailable"`.

### P0.2 — Add a focused RAGAS regression test

**Target files/functions:**

- New file: `agent/tests/test_rag_reflection.py` if a test directory is introduced
- `agent/app/rag.py::_ragas_metrics()`
- `agent/app/rag.py::_evaluate_with_ragas()`
- `agent/app/rag.py::reflect()`

**Patch strategy:**

1. Add one unit test for successful JSON parsing and Pydantic model validation.
2. Add one unit test for malformed JSON, expecting reflection to return `evaluation_status: "unavailable"` and an empty score map.
3. Add one unit test for score values outside `[0, 1]`, expecting a reflection failure rather than an invalid result.
4. Mock LiteLLM and RAGAS metric calls in unit tests; do not require AWS or live Qdrant for the regression test.
5. Add one optional live integration test behind an environment flag.

**Edge cases and risks:**

- Do not make AWS credentials a unit-test dependency.
- Mock by function boundary only; preserve the real RAGAS metric constructors in the integration test.
- Tests must not weaken the existing fallback behavior if the provider is unavailable.

---

## P1 — Harden Monitoring and Recovery

### P1.1 — Repair the discovery verification contract

**Target files/functions:**

- `agent/app/discovery.py` — restore only if verification requires it
- `README.md:117-118`
- `data/test-scripts/verify_phase3.sh:14-16`
- `agent/app/extractor.py`

**Patch strategy:**

1. Because `agent/app/discovery.py` is currently missing, choose exactly one outcome: restore a small diagnostic module or remove the three verification references.
2. If retained, restore it as a read-only diagnostic that calls `extract_text()` and writes `/tmp/discovery`; do not add it to startup or API routing.
3. Update the README and Phase 3 script to use the restored command consistently.
4. Do not describe it as a temporary phase artifact once it is part of final verification.

**Edge cases and risks:**

- `README.md` and shell scripts should not reference modules that are absent from the Docker build.
- Discovery must not insert database records or call the LLM; its purpose is extraction-only diagnostics.

### P1.2 — Improve failed-file recovery without changing checksum semantics

**Target files/functions:**

- `agent/app/monitor.py::watch_folder()`
- `agent/app/monitor.py::handle_file()`
- `agent/app/db.py::set_status()`
- `agent/app/db.py::add_invoice()`

**Patch strategy:**

1. Keep the existing checksum first: call `db.add_invoice()` before workflow execution.
2. Add a narrow retry criterion for the existing in-memory seen set:
   - when a path is in `seen`, query the audit row status only if processing is `failed`;
   - remove only that path from `seen` and call `handle_file()` again after a retry interval;
   - do not reprocess `completed` rows.
3. Keep the existing retry interval configurable in code or environment only if needed for a testable patch; do not add a new architecture.
4. Keep unsupported files as one failed audit record by checksum and do not re-enter them repeatedly.
5. Before polling `iterdir()`, call `incoming_dir.mkdir(parents=True, exist_ok=True)` in the watcher or startup path.

**Edge cases and risks:**

- Failed rows can be retried by a new replacement file or repeated watcher passes. The retry interval must be long enough to avoid a tight error loop.
- A content replacement with the same filename creates a different checksum and a new invoice row.
- `seen` remains only an in-process optimization; PostgreSQL status remains the durable source of truth.
- Do not delete or move invoice files; preserve the existing contract.

### P1.3 — Make revalidation status explicit

**Target files/functions:**

- `agent/app/graph.py::revalidate_invoice()`
- `agent/app/db.py::set_status()`
- `agent/app/main.py::revalidate()`

**Patch strategy:**

1. Before invoking `_revalidate_graph`, call `db.set_status(invoice_id, "processing")` if that status is compatible with UI and existing status filtering.
2. After successful revalidation, call `db.set_status(invoice_id, "completed")`.
3. On `_revalidate_graph` exceptions, let `revalidate()` preserve the existing HTTP 400/500 behavior and set `processing_status = "failed"` with the exception message.
4. Preserve `human_feedback.revalidated = TRUE` only after successful revalidation, as the current code already intends.
5. Do not overwrite the original invoice extraction or typed fields.

**Edge cases and risks:**

- UI code may currently filter only `completed`; use the existing status values `processing`, `completed`, and `failed`.
- Set failed status only after storing the correction so that the correction remains auditable.
- Revalidation should remain a last-four-step workflow and must not rerun extraction or translation.

### P1.4 — Use Pydantic-safe collection defaults

**Target files/functions:**

- `agent/app/main.py::RevalidateRequest`
- `agent/app/parser.py::ParsedInvoice`
- `agent/app/db.py::?` no database type changes are required

**Patch strategy:**

1. In `main.py`, import `Field` from Pydantic and use:
   ```python
   corrections: list[Correction] = Field(default_factory=list)
   ```
2. In `parser.py`, import `Field` from Pydantic and change:
   ```python
   line_items: list[ParsedLine] = Field(default_factory=list)
   ```
3. Keep the HTTP request and Pydantic serialized shape unchanged.

**Edge cases and risks:**

- Pydantic v2 already copies these defaults, but the explicit factory improves static clarity and prevents accidental shared-container assumptions.
- No API payload format changes are required.

### P1.5 — Make configured quantity tolerance active

**Target files/functions:**

- `agent/app/validator.py::check_against_erp()`
- `agent/app/validator.py` module constants
- `config/rules.yaml::tolerances.quantity_difference_percent`

**Patch strategy:**

1. Preserve the existing loop and discrepancy format.
2. Include `quantity` in the existing tolerance loop with `QUANTITY_TOLERANCE`:
   ```python
   for field, erp_key, tolerance in (
       ("quantity", "qty", QUANTITY_TOLERANCE),
       ("unit_price", "unit_price", PRICE_TOLERANCE),
   ):
   ```
3. Continue converting `actual` and `expected` to `Decimal` before calculating deviation.
4. Preserve `deviation_pct()` behavior and the existing line-level discrepancy payload.

**Edge cases and risks:**

- The existing configuration is zero tolerance, so normal behavior remains unchanged.
- Raising the tolerance in YAML reduces discrepancies only for quantities, not unit prices.
- No other YAML format or ERP response shape needs to change.

### P1.6 — Improve unknown-currency handling

**Target files/functions:**

- `agent/app/parser.py::ParsedInvoice.to_iso_code()`
- `agent/app/db.py::currency_code()`
- `agent/app/validator.py::check_invoice_data()`

**Patch strategy:**

1. Parse a three-letter currency code with the existing symbol map first.
2. If the normalized value is not exactly a three-letter alphabetic code, return `None` in the parser instead of truncating arbitrary text.
3. Preserve `db.currency_code()` strict validation for human corrections; it already raises on invalid values.
4. Leave accepted-currency validation in `check_invoice_data()` to produce a deterministic discrepancy.

**Edge cases and risks:**

- Existing text such as “US Dollars” previously became “US D”; it will now remain missing and trigger required-field validation.
- This is preferable to a false valid ISO code, but it changes parsed output for nonstandard currency labels.
- Do not add a new external currency-library dependency unless requirements expand beyond the accepted four currencies.

### P1.7 — Add incremental automated tests

**Target files/functions:**

- New `agent/tests/` package
- Existing modules under `agent/app/`

**Patch strategy:**

Add focused tests in this order:

1. `test_extractor.py`: PDF text, PDF OCR fallback, DOCX, PNG, empty text, corrupt input.
2. `test_parser.py`: Decimal cleaning, currency mapping, date parsing, missing fields, and line items.
3. `test_validator.py`: required fields, line totals, invoice totals, tax, quantity/price tolerance, 404 PO, vendor, SKU, and currency mismatch.
4. `test_db_corrections.py`: checksum conflict and effective latest correction behavior with a test PostgreSQL database or mocked SQL boundary.
5. `test_graph_revalidation.py`: confirm revalidation does not call extraction or translation and replaces discrepancies/report/index only.
6. `test_rag.py`: SQL routing, context assembly, invoice filtering, and RAGAS reflection fallback.
7. `test_startup.py`: mocked dependency health and `/health` status behavior.

**Edge cases and risks:**

- Prefer module-level unit tests first; do not add AWS credentials to normal test execution.
- Use mocks for HTTP/Bedrock/Qdrant and a disposable PostgreSQL container for SQL tests.
- Keep test fixtures under `agent/tests/fixtures/` outside runtime Docker builds.

**Verification:**

```bash
cd agent
python -m compileall app
pytest -q
```

Container-level verification should remain separate from unit tests.

### P1.8 — Add a timeout for RAGAS reflection

**Target files/functions:**

- `agent/app/rag.py::reflect()`
- `agent/app/rag.py::_evaluate_with_ragas()`

**Patch strategy:**

1. Keep the reflection fallback contract unchanged.
2. Wrap the existing `asyncio.run(_evaluate_with_ragas(...))` call with the smallest timeout mechanism appropriate to the running Python environment.
3. Convert timeout exceptions into the existing caught `Exception` fallback, returning no scores instead of blocking `/ask` indefinitely.
4. Keep the total timeout shorter than or equal to the API caller timeout where practical.

**Edge cases and risks:**

- Cancelling async LiteLLM calls may leave HTTP provider calls partially complete.
- Do not retry reflection indefinitely; use one bounded reflection attempt unless provider retries are already managed by LiteLLM.

### P1.9 — Scope structured SQL answers by invoice when requested

**Target files/functions:**

- `agent/app/rag.py::answer_with_sql()`
- `agent/app/rag.py::answer_question()`
- `agent/app/db.py::count_by_recommendation()`, `list_by_recommendation()`, `totals_by_vendor()`

**Patch strategy:**

1. Pass `invoice_id` into `answer_with_sql(question, invoice_id)` instead of ignoring it.
2. Add an invoice predicate for invoice-scoped SQL queries, or return `None` and let RAG handle questions that cannot be answered safely.
3. Preserve existing global SQL functions for genuinely global questions.
4. Do not change `/ask` route names or response keys.

**Edge cases and risks:**

- The keyword classifier can misroute ambiguous vendor-specific questions. Route ambiguous intent to RAG.
- Validate invoice scope against PostgreSQL before a SQL answer.

### P1.10 — Batch embedding calls

**Target files/functions:**

- `agent/app/llm.py::embed_texts()`
- `agent/app/rag.py::index_invoice()` call site

**Patch strategy:**

1. Replace the list comprehension with one LiteLLM call:
   ```python
   response = litellm.embedding(model=settings.model_embedding, input=texts, aws_region_name=settings.aws_region)
   ```
2. Preserve input order with `[item["embedding"] for item in response.data]`.
3. Retain clear failure behavior; do not silently return partial vectors.

**Edge cases and risks:**

- Provider input limits may require bounded batches.
- Do not change chunk size or Qdrant payload fields in this patch.

### P1.11 — Split RAG SQL and reflection responsibilities

**Target files/functions:**

- `agent/app/rag.py`
- Suggested new `agent/app/rag_sql.py`
- Suggested new `agent/app/rag_reflection.py`

**Patch strategy:**

1. Move `answer_with_sql()` and SQL intent helpers to `rag_sql.py`.
2. Move `_ragas_metrics()`, `_evaluate_with_ragas()`, and `reflect()` to `rag_reflection.py`.
3. Keep `answer_question()`, `rag_graph`, and `build_rag_graph()` in `rag.py` as stable imports.
4. Import extracted functions back into `rag.py` only where existing graph contracts need them.

**Edge cases and risks:**

- Avoid circular imports between SQL/reflection modules and `rag.py`.
- Do not change Qdrant payload fields or `/ask` response keys.

### P1.12 — Make rules policy keys effective or remove them

**Target files/functions:**

- `config/rules.yaml`
- `agent/app/validator.py::check_invoice_data()`
- `agent/app/reporter.py::decide_recommendation()`

**Patch strategy:**

1. Decide which declarative keys are real requirements:
   - `data_types`
   - `missing_field_action`
   - `total_mismatch_action`
   - `reporting.output_dir`
   - `reporting.report_format`
2. Keep `missing_field_action: flag` mapped to discrepancy rows.
3. Map `total_mismatch_action: manual_review` to the review recommendation.
4. Keep invalid-currency rejection and auto-approval threshold behavior.
5. Remove unused keys only after confirming they are non-required and absent from submitted configuration.

**Edge cases and risks:**

- Validate unknown YAML actions/report formats at startup.
- Do not add behavior that silently differs from `rules.yaml` defaults.

### P1.13 — Scope `revalidated` updates to the current correction batch

**Target files/functions:**

- `agent/app/db.py::add_feedback()`
- `agent/app/db.py::mark_revalidated()`
- `agent/app/graph.py::revalidate_invoice()`

**Patch strategy:**

1. Capture the inserted human-feedback IDs or a correction batch identifier.
2. Pass only those IDs to `mark_revalidated()` after a successful revalidation graph run.
3. If no correction batch identifier is added, filter `mark_revalidated()` to feedback rows with `corrected_at >=` a transaction timestamp captured immediately before insertion.
4. Preserve append-only `human_feedback` records and the existing no-overwrite behavior.

**Edge cases and risks:**

- Timestamp-only filtering can be ambiguous at high frequency; IDs or a batch column are safer.
- Do not mark feedback revalidated before the graph succeeds.

---

## P2 — Demonstration and Operational Polish

### P2.1 — Document and verify agent image size

**Target files/functions:**

- `agent/Dockerfile`
- Root `README.md`
- Compose image tag `invoice-agent:1.0`

**Patch strategy:**

1. Perform a clean build.
2. Run:
   ```bash
   docker image inspect invoice-agent:1.0 --format '{{.Size}}'
   docker history invoice-agent:1.0 --no-trunc
   ```
3. Record the measured size and a no-secrets Docker history check in `README.md`.
4. Change the Dockerfile only if the clean image is outside the approximate 1.5 GB target.

**Edge cases and risks:**

- Cache may reduce rebuild time but does not change final image size significantly.
- Do not remove OCR dependencies solely to reduce image size if PDF or PNG verification fails.

### P2.2 — Add upload size limits

**Target files/functions:**

- `agent/app/main.py::upload_invoice()`
- `streamlit-ui/app.py` upload UI behavior

**Patch strategy:**

1. Add a server-side maximum upload size in settings or a module constant.
2. Before streaming to disk, reject a request whose `Content-Length` or `UploadFile.size` exceeds the limit with HTTP 413.
3. Keep file format validation and temporary-file behavior unchanged.
4. Optionally add the same visible limit to Streamlit before submission.

**Edge cases and risks:**

- `UploadFile.size` or `Content-Length` may be unavailable or inaccurate in some requests.
- Cap the upload while copying rather than relying only on headers if needed.
- Do not create a partial final filename.

### P2.3 — Close database pools during shutdown

**Target files/functions:**

- `agent/app/main.py::lifespan()`
- `agent/app/db.py::open_pool()`
- `agent/app/db.py::open_checkpoint_pool()`

**Patch strategy:**

1. Store the application pool and checkpoint pool in explicit references created during `start_up()`.
2. In the lifespan `finally`/shutdown block, call pool `close()` methods after cancelling the folder watcher.
3. Preserve startup behavior and no-exception pool opening.

**Edge cases and risks:**

- Closing pools may race with active request threads or watcher `handle_file()` calls.
- Cancel or wait for the watcher and active `asyncio.to_thread()` work before pool shutdown.

### P2.4 — Simplify prompt configuration

**Target files/functions:**

- `config/prompts.yaml`
- `agent/app/rag.py` reflection construction

**Patch strategy:**

1. If RAGAS uses its own metric prompts and `rag_score` remains unused, remove `rag_score` from `prompts.yaml`.
2. If RAGAS reflection is replaced by a custom plain-JSON evaluator, keep a project-owned reflection prompt and document its schema.
3. Do not remove `translate`, `parse`, `report`, or `rag_answer`, as application code loads those by name.

**Edge cases and risks:**

- Prompt removal may break external scripts or future UI features that call `load_prompt("rag_score")`.
- Verify no code references `rag_score` before removal.

### P2.5 — Document incoming-directory permissions

**Target files/functions:**

- Root `README.md`
- `compose.yaml` agent bind mount
- `agent/Dockerfile::RUN useradd` section

**Patch strategy:**

1. Document the expected host owner/group or container UID/GID for `data/incoming`.
2. Keep the bind mount and `create_host_path: false` behavior unchanged unless host setup is redesigned.
3. Include a permission-check command and a final write-test command for Linux hosts.
4. Rebuild or restart the agent after permission changes and verify through `docker compose exec agent`.

**Edge cases and risks:**

- Group or owner changes are host-specific and should not be written into image layers.
- Do not set the incoming mount to world-writable if it can be avoided.

---

## 3. Suggested Execution Order

1. Apply P0.1 and P0.2, rebuild the agent, and perform a live RAG request.
2. Apply P1.7 first around validator/parser/DB behavior as patches permit, even if P1.1–P1.6 are pending.
3. Apply P1.1–P1.6 in separate commits or patch reviews.
4. Apply P1.8 reflection timeout after RAGAS is live.
5. Run the full Docker startup and end-to-end invoice flow.
6. Apply P2 items only after functional requirements pass.

## 4. Completion Criteria

A patch is complete only when:

- RAG answers remain usable and RAGAS reflection reports finite Triad scores for a live request.
- Failed and corrected invoice flows remain auditable in PostgreSQL.
- PDF, DOCX, PNG, ERP mismatch, revalidation, and RAG tests pass in the local environment.
- `docker compose up --build -d` starts all services and all health checks become healthy.
- Named PostgreSQL and Qdrant volumes are retained across `docker compose down`.
- `docker compose down -v` produces a demonstrably clean audit and RAG state.
- Docker history and environment files show no credentials baked into an image.

## Phase 1 Status — Verified Complete

The RAGAS reflection patch has been deployed and verified against a live `/ask` request.

Verified result:

```json
{
  "scores": {
    "answer_relevance": 0.786773098535733,
    "groundedness": 1.0,
    "context_relevance": 1.0
  },
  "evaluation_status": "evaluated"
}
```

The implementation remains backward-compatible: `/ask` still returns `scores` and `evaluation_status`, while reflection is observational and can fall back to an empty score map if provider evaluation fails.

No P1 or P2 action should be bundled into the RAGAS patch retroactively.

## P1 Verification Status — Completed

Verified on 20 November 2026:

- Focused P1 tests: `5 passed` in `agent/tests/test_p1_patches.py`.
- All Compose services are running and healthy: PostgreSQL, Qdrant, Redis, mock-ERP, agent, and Streamlit.
- Agent `/health` returns `status: ok` with all dependencies `ok`.
- Agent modules compile successfully inside the container.
- A live RAG request returned:

```json
{
  "answer_relevance": 0.786773098535733,
  "groundedness": 1.0,
  "context_relevance": 1.0,
  "evaluation_status": "evaluated"
}
```

One live request briefly returned `evaluation_status: unavailable`; the immediately repeated request returned all three finite scores. Reflection should retain its graceful fallback, and providers should be monitored for intermittent availability.

## P1 Maintainability Status — Completed

Completed maintainability patches:

- Removed the unused `rag_score` prompt from `config/prompts.yaml`.
- Extracted structured SQL routing into `agent/app/rag_sql.py`; `answer_question()` remains unchanged.
- Added a 120-second timeout around RAGAS reflection.
- Added startup validation for supported validation-policy and report-format values.
- Restored `agent/app/discovery.py` as a read-only extraction diagnostic.
- Batched embedding calls in `agent/app/llm.py::embed_texts()`.
- Restricted parsed currency values to mapped symbols or three-letter ISO codes.
- Rebuilt the agent and reran the 5 focused P1 tests successfully.
- Live `/ask` verification returned `evaluation_status: evaluated` with finite RAG Triad scores.

## P2 Status — Completed

Verified P2 implementation:

- Added configurable `MAX_UPLOAD_BYTES`, defaulting to 20 MiB, with HTTP 413 and bounded chunk copying.
- Oversized 21 MiB test upload returned `413` and `Uploaded invoice exceeds the size limit`.
- Added application and LangGraph PostgreSQL pool references and lifespan shutdown cleanup.
- Added `.gitignore` entries for `.env`, virtual environments, caches, and verification output.
- Added README instructions for startup, incoming-directory permissions, upload limits, persistence, and Docker secret verification.
- Agent image size: `382493784` bytes (approximately 365 MiB), below the approximate 1.5 GB target.
- Docker history credential-string scan found no AWS or database password strings.
- Non-destructive restart preserved the audit count: `before=8 after=8`.
- Live RAG after restart remained evaluated with finite Triad scores.
- All six Compose services are healthy.
