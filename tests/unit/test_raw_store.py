from __future__ import annotations

import os
from pathlib import Path

import pytest

from civicgraph.raw.store import LocalRawStore, sha256_hex


def test_put_is_idempotent_and_content_addressed(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    digest, uri, new = store.put("src", b"hello")
    assert new and digest == sha256_hex(b"hello")
    assert store.put("src", b"hello") == (digest, uri, False)
    assert store.get(uri) == b"hello"
    assert len(list(tmp_path.rglob("*"))) == 3  # src/, src/xx/, file


def test_tampering_is_detected(tmp_path: Path) -> None:
    store = LocalRawStore(tmp_path)
    _, uri, _ = store.put("src", b"original")
    path = Path(uri.removeprefix("file://"))
    os.chmod(path, 0o644)
    path.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="does not match"):
        store.get(uri)
    with pytest.raises(RuntimeError, match="does not match"):
        store.put("src", b"original")
