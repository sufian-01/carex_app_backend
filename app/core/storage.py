"""File storage abstraction. LocalStorage for dev; swap for S3/R2 (signed URLs) in prod."""
import re
import uuid
from pathlib import Path

from fastapi import UploadFile

from app.core.config import settings
from app.core.errors import AppError

# magic-number sniffing: never trust the client's content-type
_SIGS = {
    b"\xff\xd8\xff": ("image/jpeg", ".jpg"),
    b"\x89PNG\r\n\x1a\n": ("image/png", ".png"),
    b"RIFF": ("image/webp", ".webp"),
    b"%PDF": ("application/pdf", ".pdf"),
}


def sniff(data: bytes, allow_pdf: bool) -> tuple[str, str]:
    for sig, (mime, ext) in _SIGS.items():
        if data.startswith(sig):
            if mime == "image/webp" and data[8:12] != b"WEBP":
                continue
            if mime == "application/pdf" and not allow_pdf:
                continue
            return mime, ext
    raise AppError(415, "unsupported_file", "Upload a JPG, PNG or WebP image" + (" or PDF" if allow_pdf else ""))


async def read_upload(file: UploadFile, allow_pdf: bool = False) -> tuple[bytes, str, str]:
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise AppError(413, "file_too_large", f"Max file size is {settings.max_upload_mb} MB")
    if not data:
        raise AppError(400, "empty_file", "File is empty")
    mime, ext = sniff(data, allow_pdf)
    return data, mime, ext


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root)

    def save(self, folder: str, data: bytes, ext: str) -> str:
        key = f"{folder}/{uuid.uuid4().hex}{ext}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def path(self, key: str) -> Path:
        if not re.fullmatch(r"[a-z]+/[0-9a-f]{32}\.[a-z]{3,4}", key):
            raise AppError(400, "bad_key", "Invalid file key")
        return self.root / key


storage = LocalStorage(settings.media_dir)
