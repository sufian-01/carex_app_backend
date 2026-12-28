"""File storage abstraction: local disk for dev/tests, S3-compatible (R2/S3/MinIO) for production."""
import asyncio
import re
import uuid
from pathlib import Path
from typing import Protocol

from fastapi import UploadFile
from fastapi.responses import Response

from app.core.config import settings
from app.core.errors import AppError

# magic-number sniffing: never trust the client's content-type
_SIGS = {
    b"\xff\xd8\xff": ("image/jpeg", ".jpg"),
    b"\x89PNG\r\n\x1a\n": ("image/png", ".png"),
    b"RIFF": ("image/webp", ".webp"),
    b"%PDF": ("application/pdf", ".pdf"),
}
_MIME_BY_EXT = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".pdf": "application/pdf"}
_KEY_RE = re.compile(r"(photos|docs)/[0-9a-f]{32}\.(jpg|png|webp|pdf)")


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


class Storage(Protocol):
    async def save(self, folder: str, data: bytes, ext: str) -> str: ...
    async def get(self, key: str) -> bytes | None: ...
    async def exists(self, key: str) -> bool: ...


def check_key(key: str) -> str:
    if not _KEY_RE.fullmatch(key):
        raise AppError(400, "bad_key", "Invalid file key")
    return key


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root)

    async def save(self, folder: str, data: bytes, ext: str) -> str:
        key = f"{folder}/{uuid.uuid4().hex}{ext}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        return key

    async def get(self, key: str) -> bytes | None:
        path = self.root / check_key(key)
        return await asyncio.to_thread(path.read_bytes) if path.exists() else None

    async def exists(self, key: str) -> bool:
        return (self.root / check_key(key)).exists()


class S3Storage:
    def __init__(self):
        import boto3  # imported lazily so dev/test do not need it

        self.bucket = settings.s3_bucket
        self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint, aws_access_key_id=settings.s3_access_key,
                                   aws_secret_access_key=settings.s3_secret_key, region_name=settings.s3_region)

    async def save(self, folder: str, data: bytes, ext: str) -> str:
        key = f"{folder}/{uuid.uuid4().hex}{ext}"
        await asyncio.to_thread(self.client.put_object, Bucket=self.bucket, Key=key, Body=data,
                                ContentType=_MIME_BY_EXT.get(ext, "application/octet-stream"))
        return key

    async def get(self, key: str) -> bytes | None:
        def _get():
            try:
                return self.client.get_object(Bucket=self.bucket, Key=check_key(key))["Body"].read()
            except self.client.exceptions.NoSuchKey:
                return None

        return await asyncio.to_thread(_get)

    async def exists(self, key: str) -> bool:
        def _head():
            try:
                self.client.head_object(Bucket=self.bucket, Key=check_key(key))
                return True
            except Exception:  # noqa: BLE001
                return False

        return await asyncio.to_thread(_head)


storage: Storage = S3Storage() if settings.s3_bucket else LocalStorage(settings.media_dir)


async def serve(key: str, mime: str | None = None, *, private: bool) -> Response:
    """Stream a stored file. Private files (KYC) are never cacheable."""
    data = await storage.get(key)
    if data is None:
        raise AppError(404, "file_missing", "This file is no longer on the server. Ask the person to upload it again.")
    ext = "." + key.rsplit(".", 1)[-1]
    cache = "private, no-store" if private else "public, max-age=86400"
    return Response(content=data, media_type=mime or _MIME_BY_EXT.get(ext, "application/octet-stream"),
                    headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"})
