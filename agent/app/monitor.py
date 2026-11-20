"""Invoice Monitor: watches incoming/, checksums files, records them in the audit trail, and starts the workflow.
incoming/ is mounted read-only; files are never moved or deleted. "Already audited" is decided only by the
content checksum in PostgreSQL, so a renamed copy of the same invoice is skipped.
"""

import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path

from . import db
from .graph import process_invoice
from .settings import settings

log = logging.getLogger("agent.monitor")
FILE_TYPES = {".pdf": "pdf", ".docx": "docx", ".png": "png"}


def is_ignored(name: str) -> bool:
    """Email sidecars, the folder README and dotfiles are not invoices."""
    lowered = name.lower()
    return (
        name.startswith(".") or lowered.endswith(".meta.json") or lowered == "readme.md"
    )


def file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_email_meta(path: Path) -> dict | None:
    """The simulated email header stored next to the invoice as <name>.meta.json."""
    sidecar = path.with_name(f"{path.stem}.meta.json")
    try:
        with open(sidecar, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        log.warning("no readable email sidecar for %s", path.name)
        return None


def handle_file(path: Path) -> None:
    checksum = file_checksum(path)
    file_type = FILE_TYPES.get(path.suffix.lower())
    if file_type is None:
        if db.add_invoice(
            str(path),
            checksum,
            status="failed",
            error=f"unsupported file type: {path.suffix}",
        ):
            log.warning("unsupported file recorded as failed: %s", path.name)
        return
    existing = db.get_invoice_by_checksum(checksum)
    if existing:
        if existing["processing_status"] == "failed" and file_type:
            log.warning("retrying failed invoice %s", path.name)
            process_invoice(str(existing["invoice_id"]), path, file_type)
        else:
            log.info("skipped %s: already in audit trail", path.name)
        return
    invoice_id = db.add_invoice(str(path), checksum, email_meta=read_email_meta(path))
    if invoice_id is None:
        log.info("skipped %s: already in the audit trail", path.name)
        return
    process_invoice(invoice_id, path, file_type)


async def watch_folder() -> None:
    seen: set[Path] = set()
    first_pass = True
    log.info(
        "watching %s (scan_existing_on_start=%s)",
        settings.incoming_dir,
        settings.scan_existing_on_start,
    )
    while True:
        settings.incoming_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(settings.incoming_dir.iterdir()):
            if not path.is_file() or is_ignored(path.name) or path in seen:
                continue
            if time.time() - path.stat().st_mtime < 2:  # still being written
                continue
            seen.add(path)
            if first_pass and not settings.scan_existing_on_start:
                continue
            try:
                await asyncio.to_thread(handle_file, path)
                existing = db.get_invoice_by_checksum(file_checksum(path))
                if existing and existing["processing_status"] == "failed":
                    seen.discard(path)
            except Exception:
                log.exception("could not process %s", path.name)
                seen.remove(path)
        first_pass = False
        await asyncio.sleep(2)
