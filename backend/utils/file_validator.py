import os
import uuid
import logging
from pathlib import Path

logger = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", 5 * 1024 * 1024))
ALLOWED_MIMES = {"application/pdf", "image/png", "image/jpeg", "image/gif", "text/plain", "text/csv"}
MIME_EXTS = {
    "application/pdf": {".pdf"},
    "image/png": {".png"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/gif": {".gif"},
    "text/plain": {".txt"},
    "text/csv": {".csv"},
}
MAGIC = {b"%PDF": "application/pdf", b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif"}
UPLOADS_DIR = Path(__file__).parent.parent / "uploads"


def validate_and_save(content: bytes, original_name: str) -> Path:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("File too large")

    ext = Path(original_name).suffix.lower()
    allowed_exts = {e for exts in MIME_EXTS.values() for e in exts}
    if ext not in allowed_exts:
        raise ValueError(f"Invalid or forbidden file extension: {ext or '(none)'}")

    detected = next((mime for sig, mime in MAGIC.items() if content.startswith(sig)), None)
    if not detected:
        try:
            import magic
            detected = magic.from_buffer(content[:2048], mime=True)
        except ImportError:
            if ext in {".txt", ".csv"} and b"\x00" not in content:
                try:
                    content.decode("utf-8")
                    detected = "text/csv" if ext == ".csv" else "text/plain"
                except UnicodeDecodeError:
                    detected = None

    if not detected or detected not in ALLOWED_MIMES:
        raise ValueError(f"Invalid or forbidden file type: {detected}")
    if ext not in MIME_EXTS.get(detected, set()):
        raise ValueError(f"File extension {ext} does not match detected type {detected}")

    dest = UPLOADS_DIR / f"{uuid.uuid4().hex}{ext}"
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    return dest
