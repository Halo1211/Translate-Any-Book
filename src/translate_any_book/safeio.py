"""Atomic writes and path containment."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

_WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³"
}


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, obj) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def contained(base: Path, *parts: str) -> Path:
    """Join parts under base, refusing anything that escapes it."""
    base = Path(base).resolve()
    target = base.joinpath(*parts).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"path escapes workspace: {target}")
    return target


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def safe_slug(name: str, limit: int = 80, max_bytes: int = 240) -> str:
    keep = []
    for ch in name:
        if ch.isalnum() or ch in "-_ .":
            keep.append(ch)
        else:
            keep.append("_")
    slug = "".join(keep).strip(" .") or "book"
    slug = slug[:limit].rstrip(" .") or "book"
    data = slug.encode("utf-8")
    if len(data) > max_bytes:
        # ext4/NTFS limit one path component to 255 bytes; 80 emoji would be 320 bytes (finding 47).
        slug = data[:max_bytes].decode("utf-8", "ignore").rstrip(" .") or "book"
    if slug.split(".", 1)[0].rstrip().upper() in _WINDOWS_DEVICE_NAMES:
        slug = "_" + slug[:limit - 1].encode("utf-8")[:max_bytes - 1].decode("utf-8", "ignore").rstrip(" .")
    return slug
