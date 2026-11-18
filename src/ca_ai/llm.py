"""Talks to the local Ollama server. Localhost only: client data never leaves the PC."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from .config import LOCAL_OPENER, require_loopback


@dataclass(frozen=True)
class ModelProfile:
    options: dict
    think: bool | None = None  # False switches thinking off on models that have it; None sends nothing
    source: str = ""


# Sampling settings from each model's official card (checked 2026-11-05; see the vault note Model Test 2026-11-05).
PROFILES = {
    "ministral-3": ModelProfile({"temperature": 0.05}, None, "Ministral 3 8B Instruct card: temperature below 0.1"),
    "qwen3.5": ModelProfile({"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}, False,
                            "Qwen3.5 card: non-thinking settings"),
    "granite4.2": ModelProfile({"temperature": 1.0, "top_p": 0.95}, False, "Granite 4.2 card: temperature 1.0 required"),
}
DEFAULT_PROFILE = ModelProfile({"temperature": 0.2}, None, "no official setting recorded")
COMMON_OPTIONS = {"num_ctx": 8192}


def profile_for(model: str) -> ModelProfile:
    return PROFILES.get(model.split(":")[0], DEFAULT_PROFILE)


@dataclass
class ChatReply:
    content: str
    tool_calls: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


class LLMError(RuntimeError):
    """The local model server couldn't answer."""


class LLM(Protocol):
    model: str

    def chat(self, messages: list[dict], *, schema: dict | None = None, tools: list[dict] | None = None,
             max_tokens: int = 512) -> ChatReply: ...


class OllamaLLM:
    def __init__(self, base_url: str, model: str, timeout: float = 900, seed: int | None = None,
                 num_ctx: int | None = None):
        self.base_url = require_loopback(base_url)
        self.num_ctx = num_ctx  # None keeps COMMON_OPTIONS' 8192
        self.model = model
        self.timeout = timeout
        self.seed = seed
        self.profile = profile_for(model)

    def _request(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with LOCAL_OPENER.open(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise LLMError(f"Ollama returned HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise LLMError(f"can't reach Ollama at {self.base_url} ({e}); is `ollama serve` running?") from None

    def chat(self, messages: list[dict], *, schema: dict | None = None, tools: list[dict] | None = None,
             max_tokens: int = 512) -> ChatReply:
        options = {**COMMON_OPTIONS, **self.profile.options, "num_predict": max_tokens}
        if self.num_ctx:
            options["num_ctx"] = self.num_ctx
        if self.seed is not None:
            options["seed"] = self.seed
        payload: dict = {"model": self.model, "messages": messages, "stream": False, "options": options}
        if self.profile.think is not None:
            payload["think"] = self.profile.think
        if schema is not None:
            payload["format"] = schema
        if tools:
            payload["tools"] = tools
        data = self._request("/api/chat", payload)
        message = data.get("message") or {}
        stats = {k: data.get(k) for k in ("prompt_eval_count", "prompt_eval_duration", "eval_count", "eval_duration",
                                          "total_duration")}
        return ChatReply(message.get("content") or "", message.get("tool_calls") or [], stats)

    def available(self) -> bool:
        try:
            self._request("/api/version", timeout=3)
            return True
        except LLMError:
            return False
