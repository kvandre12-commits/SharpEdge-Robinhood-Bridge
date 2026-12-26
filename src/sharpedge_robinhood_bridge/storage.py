"""Bridge facade for the SharpEdge unified storage interface.

The canonical implementation lives in SharpEdge-System
(``cockpit/storage_interface.py``) so handles (``se://backend/name@hash``)
mean the same thing in both repos. This module tries the canonical
import first, then falls back to a minimal read-only resolver over the
same env-configured roots — Bridge agents can always *discover and
retrieve*; destructive archive stays SE-side (writer-guarded there).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .paths import sharpedge_home

HANDLE_RE = re.compile(r"^se://(?P<backend>[a-z]+)/(?P<name>[A-Za-z0-9][\w.\-]*)(?:@(?P<hash>[0-9a-f]{16}))?$")
DEFAULT_LOCAL = Path("/storage/emulated/0/SharpEdge-Backend")


class StorageError(RuntimeError):
    pass


def _roots() -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    local = Path(os.getenv("SHARPEDGE_STORAGE_LOCAL") or DEFAULT_LOCAL).expanduser()
    if (local / "catalog").is_dir():
        roots.append(("local", local))
    for kind, env in (("external", "SHARPEDGE_STORAGE_EXTERNAL"),
                      ("pc", "SHARPEDGE_STORAGE_PC"),
                      ("cloud", "SHARPEDGE_STORAGE_CLOUD")):
        raw = os.getenv(env)
        if raw and Path(raw).expanduser().is_dir():
            roots.append((kind, Path(raw).expanduser()))
    return roots


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical():
    """Import SE's storage_interface if reachable (same handles, same rules)."""
    import sys
    se_root = sharpedge_home()
    if str(se_root) not in sys.path:
        sys.path.insert(0, str(se_root))
    try:
        from cockpit.storage_interface import (  # type: ignore
            list_assets,
            resolve,
            retrieve,
        )
        return list_assets, resolve, retrieve
    except Exception:
        return None


def list_assets(backend: str | None = None, tier: str | None = None) -> list[dict]:
    """Discover archived assets as plain dicts (Bridge-safe, no SE types)."""
    canon = _canonical()
    if canon:
        return [a.to_dict() for a in canon[0](backend, tier)]
    out: list[dict] = []
    for kind, root in _roots():
        if backend and kind != backend:
            continue
        for entry in sorted((root / "catalog").glob("*.json")):
            try:
                m = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if tier and m.get("tier") != tier:
                continue
            sha = m.get("archive_sha256", "")
            out.append({
                "handle": f"se://{kind}/{m['name']}@{sha[:16]}" if sha else f"se://{kind}/{m['name']}",
                "name": m["name"], "tier": m.get("tier", "C"), "backend": kind,
                "archive_path": str(root / "cold" / f"{m['name']}.tar.zst"),
                "archive_bytes": int(m.get("archive_bytes", 0)),
                "source_bytes": int(m.get("source_bytes", 0)),
                "files": int(m.get("files", 0)),
                "original_path": m.get("original_path", ""),
                "archive_sha256": sha,
            })
    return out


def resolve(handle: str) -> dict:
    """Resolve + payload-verify a handle. Read-only; refuses hash mismatch."""
    m = HANDLE_RE.match(handle)
    if not m:
        raise StorageError(f"malformed handle: {handle!r}")
    canon = _canonical()
    if canon:
        return canon[1](handle).to_dict()
    for asset in list_assets():
        if asset["name"] != m.group("name"):
            continue
        if asset["backend"] != m.group("backend"):
            continue
        h16 = m.group("hash")
        if h16 and not asset["archive_sha256"].startswith(h16):
            continue
        p = Path(asset["archive_path"])
        if not p.is_file():
            raise StorageError(f"archive missing on disk: {p}")
        if asset["archive_sha256"] and _sha256_file(p) != asset["archive_sha256"]:
            raise StorageError(f"payload hash mismatch for {handle} (refusing bytes)")
        return asset
    raise StorageError(f"no asset matches handle: {handle}")


def retrieve_path(handle: str) -> Path:
    """Verified archive path (read-only). Extraction lives SE-side."""
    asset = resolve(handle)
    return Path(asset["archive_path"])
