"""Local file storage helpers.  Every path stays inside TRAGS_HOME."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Tuple

from ..config import AppPaths

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\-\u0600-\u06FF ]+")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def clean_display_filename(filename: str, fallback: str = "upload.xliff") -> str:
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f")
    name = name.strip().strip(".")
    if not name:
        name = fallback
    return name[:400]


def safe_storage_name(filename: str, fallback: str = "file") -> str:
    base = clean_display_filename(filename, fallback)
    base = _SAFE_NAME_RE.sub("_", base).strip("._ ") or fallback
    return base[:160]


def write_blob(paths: AppPaths, data: bytes) -> Tuple[str, Path]:
    digest = sha256_bytes(data)
    target = paths.blobs / digest
    if target.exists():
        if sha256_file(target) != digest:
            raise RuntimeError("Existing blob failed its integrity check")
        return digest, target
    tmp = paths.blobs / ("%s.part-%d" % (digest, os.getpid()))
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)
    return digest, target


def read_verified_blob(paths: AppPaths, digest: str) -> bytes:
    if not re.match(r"^[0-9a-f]{64}$", digest or ""):
        raise ValueError("Invalid blob reference")
    path = paths.blobs / digest
    data = path.read_bytes()
    if sha256_bytes(data) != digest:
        raise ValueError("Stored document failed its integrity check")
    return data


def resolve_under(base: Path, relpath: str) -> Path:
    base_resolved = base.resolve()
    candidate = (base_resolved / relpath).resolve()
    if candidate != base_resolved and base_resolved not in candidate.parents:
        raise ValueError("Path escapes storage directory")
    return candidate


def timestamp_slug() -> str:
    return datetime.utcnow().strftime("%Y%m%dT%H%M%S%fZ")
