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


# Model servers the engine can use, and where each usually listens on this PC (see llm.PROVIDERS).
MODEL_PROVIDERS = ("ollama", "openai")
DEFAULT_MODEL_URLS = {"ollama": "http://127.0.0.1:11434", "openai": "http://127.0.0.1:8080/v1"}

# No proxies (a proxy would carry the data off the PC) and no redirects.
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())


@dataclass
class Settings:
    data_dir: Path
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "ministral-3:8b"  # default model, DECIDED by the 2026-11-05 head-to-head test
    tally_url: str = "http://127.0.0.1:9000"
    tally_educational_mode: bool = True  # TallyPrime educational mode: only the 1st, 2nd and 31st (it refused 30 April, 2026-11-07)
    model_provider: str = "ollama"  # "ollama", or "openai" for any OpenAI-style server on this PC (bring your own model)
    model_url: str | None = None  # None: ollama_url for Ollama, DEFAULT_MODEL_URLS["openai"] otherwise
    model_api_key: str | None = None  # only for local servers that ask for one (vLLM --api-key); never leaves the PC
    model_keep_alive: str = "30m"  # Ollama: keep the model loaded this long after a request (default there: 5m)
    audit_live: tuple = ("quickbooks",)  # books audit mode may read directly: "tally", "quickbooks". QuickBooks is on (its probe passed on the sandbox and the recorded answers tie); Tally stays off until a probe passes

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        self.ollama_url = require_loopback(self.ollama_url)
        self.tally_url = require_loopback(self.tally_url)
        if self.model_provider not in MODEL_PROVIDERS:
            raise ValueError(f"unknown model provider {self.model_provider!r}; use one of: {', '.join(MODEL_PROVIDERS)}")
        if not self.model_url:
            self.model_url = self.ollama_url if self.model_provider == "ollama" else DEFAULT_MODEL_URLS[self.model_provider]
        self.model_url = require_loopback(self.model_url)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            data_dir=Path(os.environ.get("CA_AI_DATA_DIR", "data")).resolve(),
            ollama_url=os.environ.get("CA_AI_OLLAMA_URL", "http://127.0.0.1:11434"),
            model=os.environ.get("CA_AI_MODEL", "ministral-3:8b"),
            tally_url=os.environ.get("CA_AI_TALLY_URL", "http://127.0.0.1:9000"),
            tally_educational_mode=os.environ.get("CA_AI_TALLY_EDUCATIONAL", "1") != "0",
            model_provider=os.environ.get("CA_AI_MODEL_PROVIDER", "ollama"),
            model_url=os.environ.get("CA_AI_MODEL_URL") or None,
            model_api_key=os.environ.get("CA_AI_MODEL_API_KEY") or None,
            model_keep_alive=os.environ.get("CA_AI_MODEL_KEEP_ALIVE") or "30m",
            audit_live=tuple(x.strip() for x in os.environ.get("CA_AI_AUDIT_LIVE", "quickbooks").split(",") if x.strip()),
        )

    @property
    def model_choice_path(self) -> Path:
        """The model picked in the app (provider, address, model); it wins over the environment variables."""
        return self.data_dir / "model.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ca_ai.sqlite3"

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"
