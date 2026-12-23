"""Shared agency-agnostic loader & atomic static-publish helpers."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable, TypeVar

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
T = TypeVar("T")


def validate_sha256(value: str, label: str = "blob_sha256") -> str:
    cleaned = str(value or "").strip().lower()
    if not SHA256_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {label}: expected 64 lowercase hex chars, got {value!r}")
    return cleaned


def atomic_publish_dir(
    target_dir: Path,
    populate_fn: Callable[[Path], T],
    *,
    required_files: tuple[str, ...] = ("index.html",),
) -> T:
    """Build into a fresh sibling staging directory, verify required outputs, and swap cleanly.

    Eliminates stale orphan HTML pages left behind when records are removed between builds.
    """
    target_dir = target_dir.resolve()
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".staging-{target_dir.name}-", dir=target_dir.parent))
    backup = target_dir.parent / f".backup-{target_dir.name}-{os.getpid()}"
    try:
        result = populate_fn(staging)
        for rel in required_files:
            if not (staging / rel).is_file():
                raise RuntimeError(f"Atomic publish aborted: missing required output `{rel}`")

        if backup.exists():
            shutil.rmtree(backup)
        had_existing = target_dir.exists()
        if had_existing:
            target_dir.rename(backup)
        try:
            staging.rename(target_dir)
        except Exception:
            if had_existing and backup.exists() and not target_dir.exists():
                backup.rename(target_dir)
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        return result
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise
