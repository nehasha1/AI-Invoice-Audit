"""Agent service: /health endpoint plus the background folder watcher."""

import asyncio
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import psycopg
import redis
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from langgraph.checkpoint.postgres import PostgresSaver
from pydantic import BaseModel, Field

from . import db
from .graph import build_invoice_graph, revalidate_invoice
from .monitor import watch_folder
from .rag import answer_question
from .settings import settings

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stdout,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

for noisy in ("httpx", "httpcore", "LiteLLM", "litellm", "pdfminer", "psycopg.pool"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

log = logging.getLogger("agent")


def check_dependencies() -> dict[str, str]:
    """Each dependency maps to 'ok' or the reason it is unreachable."""

    results = {}

    def probe(name, fn):

        try:
            fn()

            results[name] = "ok"

        except Exception as exc:
            results[name] = f"{type(exc).__name__}: {exc}"

    def http_ok(url):

        httpx.get(url, timeout=3).raise_for_status()

    probe("postgres", lambda: psycopg.connect(db.conninfo()).close())

    probe("qdrant", lambda: http_ok(f"{settings.qdrant_url}/readyz"))

    probe(
        "redis",
        lambda: redis.Redis.from_url(settings.redis_url, socket_timeout=3).ping(),
    )

    probe("mock-erp", lambda: http_ok(f"{settings.erp_url}/health"))

    return results


def wait_for_dependencies(seconds: int = 30) -> None:
    """Fail fast and clearly instead of starting in a broken state."""

    deadline = time.monotonic() + seconds

    while True:
        down = {name: why for name, why in check_dependencies().items() if why != "ok"}

        if not down:
            return

        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Dependencies unavailable after {seconds}s: "
                + "; ".join(f"{n} ({w})" for n, w in down.items())
            )

        log.warning("waiting for: %s", ", ".join(down))

        time.sleep(2)


def start_up() -> None:

    wait_for_dependencies()

    db.pool = db.open_pool()

    db.checkpoint_pool = db.open_checkpoint_pool()
    checkpointer = PostgresSaver(db.checkpoint_pool)

    checkpointer.setup()

    build_invoice_graph(checkpointer)


@asynccontextmanager
async def lifespan(app: FastAPI):

    await asyncio.to_thread(start_up)

    watcher = asyncio.create_task(watch_folder())

    log.info("agent ready")

    yield

    watcher.cancel()
    await asyncio.gather(watcher, return_exceptions=True)

    if db.checkpoint_pool is not None:
        db.checkpoint_pool.close()
    if db.pool is not None:
        db.pool.close()


app = FastAPI(title="AI Invoice Auditor - agent", lifespan=lifespan)


class Correction(BaseModel):
    field_name: str

    line_number: int | None = None  # None for invoice-level fields

    corrected_value: str

    corrected_by: str


class RevalidateRequest(BaseModel):
    corrections: list[Correction] = Field(default_factory=list)


class AskRequest(BaseModel):
    question: str

    invoice_id: uuid.UUID | None = None


@app.post("/invoices/{invoice_id}/revalidate")
async def revalidate(invoice_id: uuid.UUID, body: RevalidateRequest):
    """Save the auditor's corrections and re-run validation on the corrected values."""

    if await asyncio.to_thread(db.get_invoice, str(invoice_id)) is None:
        raise HTTPException(status_code=404, detail="Invoice not found")

    try:
        return await asyncio.to_thread(
            revalidate_invoice,
            str(invoice_id),
            [c.model_dump() for c in body.corrections],
        )

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/invoices/upload", status_code=202)
async def upload_invoice(file: UploadFile = File(...)):
    """Persist an uploaded invoice into the watched incoming directory.

    A hidden temporary file is used so the folder watcher cannot observe a partial upload.
    """
    original_name = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(original_name).suffix.lower()
    if suffix not in {".pdf", ".docx", ".png"}:
        raise HTTPException(
            status_code=415, detail="Only PDF, DOCX and PNG invoices are supported"
        )
    if not original_name or original_name in {".", ".."}:
        raise HTTPException(status_code=400, detail="A valid filename is required")

    incoming_dir = settings.incoming_dir
    try:
        incoming_dir.mkdir(parents=True, exist_ok=True)
        upload_id = uuid.uuid4().hex
        safe_name = f"{upload_id}_{original_name}"
        temporary_path = incoming_dir / f".{upload_id}.upload"
        final_path = incoming_dir / safe_name
        try:
            uploaded_size = getattr(file, "size", None)
            if uploaded_size is not None and uploaded_size > settings.max_upload_bytes:
                raise HTTPException(
                    status_code=413, detail="Uploaded invoice exceeds the size limit"
                )

            bytes_written = 0
            with temporary_path.open("wb") as destination:
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    bytes_written += len(chunk)
                    if bytes_written > settings.max_upload_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail="Uploaded invoice exceeds the size limit",
                        )
                    destination.write(chunk)
            if temporary_path.stat().st_size == 0:
                raise HTTPException(
                    status_code=400, detail="The uploaded file is empty"
                )
            os.replace(temporary_path, final_path)
        finally:
            temporary_path.unlink(missing_ok=True)
    except OSError as exc:
        log.exception("could not persist uploaded invoice")
        raise HTTPException(
            status_code=500, detail="Could not save the uploaded invoice"
        ) from exc
    finally:
        await file.close()

    return {"status": "accepted", "filename": safe_name}


@app.post("/ask")
async def ask(body: AskRequest):

    invoice_id = str(body.invoice_id) if body.invoice_id else None

    return await asyncio.to_thread(answer_question, body.question, invoice_id)


@app.get("/health")
async def health():

    results = await asyncio.to_thread(check_dependencies)

    healthy = all(v == "ok" for v in results.values())

    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ok" if healthy else "degraded", "dependencies": results},
    )
