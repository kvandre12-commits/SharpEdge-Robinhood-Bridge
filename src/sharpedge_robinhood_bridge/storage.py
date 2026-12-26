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


def search(query: str = "", backend: str | None = None, tier: str | None = None) -> list[dict]:
    """VSN search delegation: canonical SE search when reachable,
    else name/path substring over the fallback resolver."""
    canon = _canonical()
    if canon:
        try:
            from cockpit.virtual_storage import search as _vsn_search  # type: ignore
            return [a.to_dict() for a in _vsn_search(query, backend=backend, tier=tier)]
        except Exception:
            pass
    out = list_assets(backend=backend, tier=tier)
    if not query:
        return out
    q = query.lower()
    return [a for a in out if q in a["name"].lower() or q in a["original_path"].lower()]


def fetch_member(handle: str, relpath: str) -> Path:
    """Lazy member retrieval via SE VSN cache (canonical path).

    Falls back to StorageError if SE is unreachable — Bridge never
    extracts unverified bytes itself."""
    canon = _canonical()
    if not canon:
        raise StorageError("SE virtual_storage unreachable; cannot fetch members from Bridge")
    from cockpit.virtual_storage import fetch as _vsn_fetch  # type: ignore
    return _vsn_fetch(handle, relpath)


# --- Virtual Compute Network delegation (discover/submit only) -----------

def _vcn():
    canon = _canonical()
    if not canon:
        raise StorageError("SE virtual_compute unreachable from Bridge")
    from cockpit.virtual_compute import discover, submit_job, get_job  # type: ignore
    return discover, submit_job, get_job


def discover_workers(capability: str | None = None, gpu: bool = False) -> list[dict]:
    """Discover VCN workers (canonical SE registry)."""
    discover_fn, _, _ = _vcn()
    return [{k: w.get(k) for k in ("worker_id", "os", "arch", "cpu_count",
                                    "capabilities", "gpu", "status")}
            for w in discover_fn(capability, gpu=gpu)]


def submit_compute_job(kind: str, payload: dict | None = None,
                       needs_gpu: bool = False, title: str = "") -> str:
    """Submit a VCN job; returns job_id. Execution happens on workers."""
    _, submit_fn, _ = _vcn()
    return submit_fn(kind, payload=payload, title=title,
                     needs={"gpu": True, "capabilities": ["gpu-render"]} if needs_gpu else {})


def compute_job(job_id: str) -> dict:
    _, _, get_fn = _vcn()
    return get_fn(job_id)
