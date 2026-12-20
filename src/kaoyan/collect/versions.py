"""Immutable cache files and linear document revisions for the staging database."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from kaoyan.collect.dedupe import safe_filename, sha256_bytes
from kaoyan.db import KaoyanStore
from kaoyan.models import Document


def cache_file(folder: Path, data_dir: Path, name: str, data: bytes, sha: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    # Keep the extension without putting names from private attachments into the cache path.
    suffix = Path(safe_filename(name)).suffix.lower()
    path = folder / f"{sha}{suffix}"
    with NamedTemporaryFile(dir=folder) as tmp:
        tmp.write(data)
        tmp.flush()
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            if sha256_bytes(path.read_bytes()) != sha:
                raise ValueError(f"cache checksum mismatch: {path.name}") from None
    return str(path.relative_to(data_dir) if path.is_relative_to(data_dir) else path)


def register_version(store: KaoyanStore, doc: Document) -> None:
    """Never replace evidence under an existing ID, even if two workers raced."""
    with store.transaction() as conn:
        if doc.parent_doc_id:
            changed = conn.execute(
                "UPDATE documents SET status='superseded' WHERE id=? AND school_id=? "
                "AND status!='superseded' AND NOT EXISTS (SELECT 1 FROM documents WHERE parent_doc_id=?)",
                (doc.parent_doc_id, doc.school_id, doc.parent_doc_id),
            )
            if not changed.rowcount:
                raise ValueError(f"not the current revision: {doc.parent_doc_id}")
        store.insert(conn, "documents", doc)
