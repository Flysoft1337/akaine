from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import weakref
from pathlib import Path
from typing import Optional


_guard = threading.Lock()
_locks = weakref.WeakValueDictionary()


def render_lock(key):
    with _guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


class RenderDiskCache:
    """Atomic disk cache for rendered B30 / score card images."""

    def __init__(self, cache_dir: Path, max_entries: int = 200) -> None:
        self.cache_dir = Path(cache_dir)
        self.max_entries = max(1, int(max_entries))

    @staticmethod
    def make_key(kind: str, payload: object) -> str:
        raw = json.dumps([kind, payload], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _entry_path(self, key: str, ext: str) -> Path:
        clean_ext = ext.lstrip(".").lower()
        return self.cache_dir / f"{key}.{clean_ext}"

    def get(self, key: str, ext: str) -> Optional[bytes]:
        path = self._entry_path(key, ext)
        try:
            if not path.is_file():
                return None
            data = path.read_bytes()
            os.utime(path, None)
            return data
        except OSError:
            return None

    def put(self, key: str, ext: str, data: bytes) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self._entry_path(key, ext)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_render_", dir=str(self.cache_dir))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        self._prune()

    def _prune(self) -> None:
        try:
            entries = [p for p in self.cache_dir.iterdir() if p.is_file() and not p.name.startswith(".tmp_")]
            if len(entries) <= self.max_entries:
                return
            entries.sort(key=lambda p: p.stat().st_mtime)
            for p in entries[: len(entries) - self.max_entries]:
                try:
                    p.unlink()
                except OSError:
                    pass
        except OSError:
            pass
