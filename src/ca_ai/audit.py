"""Tamper-evident action log: every AI step, check, approval and posting, hash-chained with SHA-256.

Each entry stores the hash of the one before it, so editing or deleting any entry breaks the chain.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64


def _canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _hash(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq: int | None = None
        self._last = GENESIS

    def _load_tail(self) -> None:
        seq, last = 0, GENESIS
        if self.path.exists():
            with self.path.open(encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        entry = json.loads(line)
                        seq, last = entry["seq"], entry["hash"]
        self._seq, self._last = seq, last

    def append(self, actor: str, action: str, details: dict | None = None) -> dict:
        """actor: 'ai', 'system' or 'ca:<name>'."""
        with self._lock:
            if self._seq is None:
                self._load_tail()
            entry = {
                "seq": self._seq + 1,
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "actor": actor,
                "action": action,
                "details": json.loads(_canonical(details or {})),  # store exactly what gets hashed
                "prev": self._last,
            }
            entry["hash"] = _hash(entry)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(_canonical(entry) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._seq, self._last = entry["seq"], entry["hash"]
            return entry

    def entries(self, limit: int | None = None, offset: int = 0) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as fh:
            items = [json.loads(line) for line in fh if line.strip()]
        items = items[offset:]
        return items if limit is None else items[:limit]

    def verify(self) -> tuple[bool, list[str]]:
        """Recompute the chain. Returns (ok, problems)."""
        problems: list[str] = []
        if not self.path.exists():
            return True, problems
        prev, expected_seq = GENESIS, 1
        with self.path.open(encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    problems.append(f"line {n}: not valid JSON")
                    break
                seq = entry.get("seq")
                if seq != expected_seq:
                    problems.append(f"entry {seq}: expected entry number {expected_seq} (an entry is missing or out of order)")
                if entry.get("prev") != prev:
                    problems.append(f"entry {seq}: chain broken (doesn't point to the entry before it)")
                if _hash(entry) != entry.get("hash"):
                    problems.append(f"entry {seq}: contents changed after it was written")
                prev = entry.get("hash")
                expected_seq = (seq if isinstance(seq, int) else expected_seq) + 1
        return not problems, problems
