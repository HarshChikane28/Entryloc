"""Settings, and the zero-egress guard: the backend may only talk to programs on this PC."""
from __future__ import annotations

import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


class EgressBlocked(RuntimeError):
    """Raised when code tries to reach a machine other than this PC."""


def require_loopback(url: str) -> str:
    """Return the URL without a trailing slash, or raise if it points off this PC (zero egress, DECIDED 2026-11-04)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in LOOPBACK_HOSTS:
        raise EgressBlocked(f"{url!r} is not on this PC; the app may only talk to localhost (zero-egress rule)")
    return url.rstrip("/")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # a redirect could lead off the PC
        return None


# No proxies (a proxy would carry the data off the PC) and no redirects.
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())


@dataclass
class Settings:
    data_dir: Path
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "ministral-3:8b"  # default model, DECIDED by the 2026-11-05 head-to-head test
    tally_url: str = "http://127.0.0.1:9000"
    tally_educational_mode: bool = True  # TallyPrime educational mode: only the 1st, 2nd and 31st (it refused 30 April, 2026-11-07)

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        self.ollama_url = require_loopback(self.ollama_url)
        self.tally_url = require_loopback(self.tally_url)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            data_dir=Path(os.environ.get("CA_AI_DATA_DIR", "data")).resolve(),
            ollama_url=os.environ.get("CA_AI_OLLAMA_URL", "http://127.0.0.1:11434"),
            model=os.environ.get("CA_AI_MODEL", "ministral-3:8b"),
            tally_url=os.environ.get("CA_AI_TALLY_URL", "http://127.0.0.1:9000"),
            tally_educational_mode=os.environ.get("CA_AI_TALLY_EDUCATIONAL", "1") != "0",
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ca_ai.sqlite3"

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"
