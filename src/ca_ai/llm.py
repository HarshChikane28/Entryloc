"""Talks to the model server on this PC. Localhost only: client data never leaves the PC.

Two kinds of model server are supported (a "provider"):
  ollama  Ollama's own API (the default; Ministral 3 8B).
  openai  any server on this PC that speaks the OpenAI-style chat API: llama.cpp's llama-server,
          LM Studio, vLLM, LocalAI, or Ollama's own /v1 endpoint. Developers use this to bring their own model.
Both return the same ChatReply, so the rest of the engine doesn't care which one is in use.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from .config import DEFAULT_MODEL_URLS, LOCAL_OPENER, require_loopback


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


class LLMRequestRejected(LLMError):
    """The server answered with an HTTP error (it is running, but refused this request)."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class LLM(Protocol):
    model: str

    def chat(self, messages: list[dict], *, schema: dict | None = None, tools: list[dict] | None = None,
             max_tokens: int = 512) -> ChatReply: ...


class OllamaLLM:
    def __init__(self, base_url: str, model: str, timeout: float = 900, seed: int | None = None,
                 num_ctx: int | None = None, keep_alive: str | None = None):
        self.base_url = require_loopback(base_url)
        self.num_ctx = num_ctx  # None keeps COMMON_OPTIONS' 8192
        self.keep_alive = keep_alive  # how long Ollama keeps the model (and its prompt cache) loaded, e.g. "30m"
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
            raise LLMRequestRejected(f"Ollama returned HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}",
                                     e.code) from None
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
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive
        if self.profile.think is not None:
            payload["think"] = self.profile.think
        if schema is not None:
            payload["format"] = schema
        if tools:
            payload["tools"] = tools
        data = self._request("/api/chat", payload)
        message = data.get("message") or {}
        stats = {k: data.get(k) for k in ("prompt_eval_count", "prompt_eval_duration", "eval_count", "eval_duration",
                                          "load_duration", "total_duration")}
        return ChatReply(message.get("content") or "", message.get("tool_calls") or [], stats)

    provider = "ollama"

    def available(self) -> bool:
        try:
            self._request("/api/version", timeout=3)
            return True
        except LLMError:
            return False

    def list_models(self) -> list[str]:
        return sorted(m.get("name", "") for m in self._request("/api/tags", timeout=10).get("models", []) if m.get("name"))


# Sampling settings an OpenAI-style server accepts. top_k isn't part of that API, and strict servers refuse unknown keys.
OPENAI_SAMPLING_KEYS = ("temperature", "top_p", "presence_penalty", "frequency_penalty")


def _openai_messages(messages: list[dict]) -> list[dict]:
    """The engine keeps a conversation in Ollama's shape (tool-call arguments as a dict, tool results with tool_name).
    OpenAI-style servers want arguments as a JSON string, an id on each call and tool_call_id on each result."""
    out: list[dict] = []
    pending: list[str] = []  # ids of the last assistant message's calls, answered in order
    counter = 0
    for msg in messages:
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            calls = []
            pending = []
            for call in msg["tool_calls"]:
                fn = call.get("function") or {}
                args = fn.get("arguments", {})
                counter += 1
                call_id = call.get("id") or f"call_{counter}"
                pending.append(call_id)
                calls.append({"id": call_id, "type": "function",
                              "function": {"name": fn.get("name", ""),
                                           "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)}})
            out.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        elif role == "tool":
            call_id = msg.get("tool_call_id") or (pending.pop(0) if pending else f"call_{counter}")
            out.append({"role": "tool", "tool_call_id": call_id, "content": msg.get("content") or ""})
        else:
            out.append({"role": role, "content": msg.get("content") or ""})
    return out


def _engine_tool_calls(calls: list[dict] | None) -> list[dict]:
    """OpenAI-style tool calls → the engine's shape (arguments parsed into a dict when they are valid JSON)."""
    result = []
    for call in calls or []:
        fn = call.get("function") or {}
        args = fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                pass  # left as text: the tool registry reports the bad JSON back to the model
        result.append({"id": call.get("id"), "function": {"name": fn.get("name", ""), "arguments": args}})
    return result


class OpenAICompatLLM:
    """Any model server on this PC with an OpenAI-style API (llama.cpp, LM Studio, vLLM, LocalAI, Ollama's /v1).

    base_url is the server's API root, usually ending in /v1, e.g. http://127.0.0.1:8080/v1 for llama-server.
    """

    provider = "openai"

    def __init__(self, base_url: str, model: str, timeout: float = 900, seed: int | None = None,
                 api_key: str | None = None, num_ctx: int | None = None):
        self.base_url = require_loopback(base_url)
        self.model = model
        self.timeout = timeout
        self.seed = seed
        self.api_key = api_key  # some local servers (vLLM --api-key, LocalAI) ask for one; it never leaves the PC
        self.num_ctx = num_ctx  # set on the server itself (e.g. llama-server -c); kept for the same signature
        self.profile = profile_for(model)
        self._json_mode = "json_schema"  # falls back to "json_object", then to the prompt alone, if the server refuses

    def _request(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers)
        try:
            with LOCAL_OPENER.open(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise LLMRequestRejected(f"the model server returned HTTP {e.code}: "
                                     f"{e.read().decode('utf-8', 'replace')[:300]}", e.code) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise LLMError(f"can't reach the model server at {self.base_url} ({e}); is it running?") from None
        except json.JSONDecodeError:
            raise LLMError(f"the model server at {self.base_url} didn't answer with JSON") from None

    def _payload(self, messages: list[dict], schema: dict | None, tools: list[dict] | None, max_tokens: int) -> dict:
        payload: dict = {"model": self.model, "messages": _openai_messages(messages), "stream": False,
                         "max_tokens": max_tokens}
        payload.update({k: v for k, v in self.profile.options.items() if k in OPENAI_SAMPLING_KEYS})
        if self.seed is not None:
            payload["seed"] = self.seed
        if tools:
            payload["tools"] = tools
        if schema is not None and self._json_mode == "json_schema":
            payload["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": "answer", "schema": schema}}
        elif schema is not None and self._json_mode == "json_object":
            payload["response_format"] = {"type": "json_object"}
        return payload

    def chat(self, messages: list[dict], *, schema: dict | None = None, tools: list[dict] | None = None,
             max_tokens: int = 512) -> ChatReply:
        if schema is not None and self._json_mode == "prompt":
            messages = [*messages, {"role": "user", "content": "Answer with one JSON object that matches this schema, "
                                    "and nothing else:\n" + json.dumps(schema, ensure_ascii=False)}]
        while True:
            try:
                data = self._request("/chat/completions", self._payload(messages, schema, tools, max_tokens))
                break
            except LLMRequestRejected as e:
                # A 400 or 422 on a structured request usually means the server doesn't support that JSON mode.
                if schema is None or e.status not in (400, 422) or self._json_mode == "prompt":
                    raise
                self._json_mode = "json_object" if self._json_mode == "json_schema" else "prompt"
                if self._json_mode == "prompt":
                    messages = [*messages, {"role": "user", "content": "Answer with one JSON object that matches "
                                            "this schema, and nothing else:\n" + json.dumps(schema, ensure_ascii=False)}]
        choices = data.get("choices") or [{}]
        message = choices[0].get("message") or {}
        usage = data.get("usage") or {}
        stats = {"prompt_eval_count": usage.get("prompt_tokens"), "eval_count": usage.get("completion_tokens")}
        return ChatReply(message.get("content") or "", _engine_tool_calls(message.get("tool_calls")), stats)

    def available(self) -> bool:
        try:
            self._request("/models", timeout=3)
            return True
        except LLMError:
            return False

    def list_models(self) -> list[str]:
        return sorted(m.get("id", "") for m in self._request("/models", timeout=10).get("data", []) if m.get("id"))


PROVIDERS = {
    "ollama": {"label": "Ollama", "default_url": DEFAULT_MODEL_URLS["ollama"],
               "hint": "Ollama's own API. Run `ollama serve`, then `ollama pull <model>`."},
    "openai": {"label": "OpenAI-compatible server on this PC", "default_url": DEFAULT_MODEL_URLS["openai"],
               "hint": "llama.cpp's llama-server (port 8080), LM Studio (http://127.0.0.1:1234/v1), "
                       "vLLM (http://127.0.0.1:8000/v1), or Ollama's /v1 (http://127.0.0.1:11434/v1)."},
}


def make_llm(provider: str, base_url: str | None, model: str, **kwargs):
    """Build the model client for a provider. Raises ValueError for an unknown provider and EgressBlocked
    for an address that isn't on this PC."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown model provider {provider!r}; use one of: {', '.join(PROVIDERS)}")
    url = base_url or PROVIDERS[provider]["default_url"]
    if provider == "ollama":
        kwargs.pop("api_key", None)
        return OllamaLLM(url, model, **kwargs)
    kwargs.pop("keep_alive", None)  # set on the server itself
    return OpenAICompatLLM(url, model, **kwargs)
