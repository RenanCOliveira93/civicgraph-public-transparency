"""Content-addressed raw store. Bytes are written once and never modified."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Protocol


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class RawStore(Protocol):
    def put(self, source_id: str, content: bytes) -> tuple[str, str, bool]:
        """Store bytes. Returns (source_hash, storage_uri, newly_written)."""
        ...

    def get(self, storage_uri: str) -> bytes: ...


class LocalRawStore:
    """``<root>/<source_id>/<hash[:2]>/<hash>``; atomic writes, read-only files.

    The interface is deliberately the same shape as an S3/MinIO put/get so the backend can be swapped
    without touching connectors or the ingestion flow (see ADR-0005).
    """

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, source_id: str, digest: str) -> Path:
        return self.root / source_id / digest[:2] / digest

    def put(self, source_id: str, content: bytes) -> tuple[str, str, bool]:
        digest = sha256_hex(content)
        path = self._path(source_id, digest)
        uri = path.resolve().as_uri()
        if path.exists():
            if sha256_hex(path.read_bytes()) != digest:  # bit rot or tampering
                raise RuntimeError(f"raw object {path} does not match its hash")
            return digest, uri, False
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(content)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        path.chmod(0o444)
        return digest, uri, True

    def get(self, storage_uri: str) -> bytes:
        path = Path(storage_uri.removeprefix("file://"))
        content = path.read_bytes()
        if sha256_hex(content) != path.name:
            raise RuntimeError(f"raw object {path} does not match its hash")
        return content
