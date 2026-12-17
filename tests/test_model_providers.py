"""Bring your own model: the OpenAI-style provider, model switching, the compatibility check and the report card.

A fake model server on localhost stands in for llama.cpp / LM Studio / vLLM; no real model runs in these tests.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from ca_ai.agent import Agent, Tool, ToolRegistry
from ca_ai.api import create_app
from ca_ai.audit import AuditLog
from ca_ai.config import EgressBlocked, Settings
from ca_ai.evaluate import load_golden
from ca_ai.llm import ChatReply, LLMError, OllamaLLM, OpenAICompatLLM, _openai_messages, make_llm
from ca_ai.mapping import LedgerMapper
from ca_ai.model_check import check_model, check_summary
from ca_ai.report_card import render_markdown, run_report_card
from ca_ai.service import Service
from ca_ai.store import Store

from conftest import LEDGERS, FakeLLM, keyword_mapper, signed_in


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
        self._send(*self.server.respond("GET", self.path, None))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
        self.server.requests.append({"method": "POST", "path": self.path, "body": body, "headers": dict(self.headers)})
        self._send(*self.server.respond("POST", self.path, body))

    def _send(self, status, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def _completion(content="", tool_calls=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 11, "completion_tokens": 3}}


@pytest.fixture
def fake_server():
    """An OpenAI-style server on 127.0.0.1. Set server.chat = fn(body) -> (status, json) to script it."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.requests = []
    server.chat = lambda body: (200, _completion("ready"))

    def respond(method, path, body):
        if method == "GET" and path.endswith("/models"):
            return 200, {"object": "list", "data": [{"id": "my-model"}, {"id": "other-model"}]}
        if method == "GET" and path == "/api/tags":
            return 200, {"models": [{"name": "ministral-3:8b"}]}
        if method == "POST" and path.endswith("/chat/completions"):
            return server.chat(body)
        return 404, {"error": "not found"}

    server.respond = respond
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield server
    server.shutdown()


def posts(server):
    return [r for r in server.requests if r["method"] == "POST"]


# ---- the provider itself
def test_plain_chat_sends_openai_shape_and_only_known_sampling_keys(fake_server):
    llm = OpenAICompatLLM(fake_server.url, "qwen3.5:9b", seed=7, api_key="local-key")
    reply = llm.chat([{"role": "user", "content": "hi"}], max_tokens=33)
    assert reply.content == "ready" and reply.tool_calls == []
    assert reply.stats == {"prompt_eval_count": 11, "eval_count": 3}
    req = posts(fake_server)[0]
    body = req["body"]
    assert req["path"] == "/v1/chat/completions"
    assert body["model"] == "qwen3.5:9b" and body["max_tokens"] == 33 and body["seed"] == 7 and body["stream"] is False
    assert body["temperature"] == 0.7 and body["top_p"] == 0.8 and body["presence_penalty"] == 1.5
    assert "top_k" not in body and "response_format" not in body  # top_k isn't part of the OpenAI-style API
    assert req["headers"]["Authorization"] == "Bearer local-key"


def test_schema_uses_json_schema_then_falls_back_when_the_server_refuses(fake_server):
    seen = []

    def chat(body):
        fmt = (body.get("response_format") or {}).get("type")
        seen.append(fmt)
        if fmt == "json_schema":
            return 400, {"error": "response_format json_schema not supported"}
        return 200, _completion('{"ledger": "Rent", "reason": "rent"}')

    fake_server.chat = chat
    llm = OpenAICompatLLM(fake_server.url, "m")
    schema = {"type": "object", "properties": {"ledger": {"type": "string"}}}
    assert json.loads(llm.chat([{"role": "user", "content": "x"}], schema=schema).content)["ledger"] == "Rent"
    assert seen == ["json_schema", "json_object"]
    llm.chat([{"role": "user", "content": "y"}], schema=schema)  # remembers what the server accepts
    assert seen == ["json_schema", "json_object", "json_object"]


def test_schema_falls_back_to_the_prompt_when_no_json_mode_works(fake_server):
    def chat(body):
        if "response_format" in body:
            return 422, {"error": "no structured output here"}
        assert "JSON object" in body["messages"][-1]["content"]  # the schema is asked for in words instead
        return 200, _completion('{"ledger": "Rent"}')

    fake_server.chat = chat
    llm = OpenAICompatLLM(fake_server.url, "m")
    assert llm.chat([{"role": "user", "content": "x"}], schema={"type": "object"}).content == '{"ledger": "Rent"}'


def test_other_errors_are_not_retried(fake_server):
    fake_server.chat = lambda body: (500, {"error": "boom"})
    llm = OpenAICompatLLM(fake_server.url, "m")
    with pytest.raises(LLMError, match="HTTP 500"):
        llm.chat([{"role": "user", "content": "x"}], schema={"type": "object"})
    assert len(posts(fake_server)) == 1


def test_tool_calls_come_back_in_the_engines_shape(fake_server):
    fake_server.chat = lambda body: (200, _completion("", [{"id": "call_a", "type": "function", "function": {
        "name": "get_ledger_balance", "arguments": '{"ledger": "Rent"}'}}]))
    reply = OpenAICompatLLM(fake_server.url, "m").chat([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert reply.tool_calls == [{"id": "call_a", "function": {"name": "get_ledger_balance", "arguments": {"ledger": "Rent"}}}]


def test_conversation_is_converted_with_ids_for_tool_results():
    msgs = [{"role": "user", "content": "q"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "a", "arguments": {"x": 1}}},
                {"id": "given", "function": {"name": "b", "arguments": '{"y": 2}'}}]},
            {"role": "tool", "content": "{}", "tool_name": "a"},
            {"role": "tool", "content": "{}", "tool_name": "b"}]
    out = _openai_messages(msgs)
    calls = out[1]["tool_calls"]
    assert calls[0]["function"]["arguments"] == '{"x": 1}' and calls[1]["function"]["arguments"] == '{"y": 2}'
    assert [m["tool_call_id"] for m in out[2:]] == [calls[0]["id"], "given"]
    assert all("tool_name" not in m for m in out)


def test_agent_runs_a_tool_loop_through_the_openai_provider(fake_server):
    rounds = []

    def chat(body):
        rounds.append(body["messages"])
        if len(rounds) == 1:
            return 200, _completion("", [{"id": "c1", "type": "function", "function": {
                "name": "echo", "arguments": '{"text": "hello"}'}}])
        assert body["messages"][-1] == {"role": "tool", "tool_call_id": "c1", "content": '{"echo": "hello"}'}
        return 200, _completion("done: hello")

    fake_server.chat = chat
    class EchoArgs(BaseModel):
        text: str

    registry = ToolRegistry([Tool("echo", "Echo text back.", EchoArgs, lambda a: {"echo": a.text}, "read")])
    result = Agent(OpenAICompatLLM(fake_server.url, "m"), registry).run("say hello")
    assert result.answer == "done: hello" and [s.tool for s in result.steps] == ["echo"]


def test_mapping_works_through_the_openai_provider(fake_server, tmp_path):
    fake_server.chat = lambda body: (200, _completion('{"ledger": "Electricity Charges", "reason": "power bill"}'))
    from ca_ai.memory import Memory
    store = Store(tmp_path / "m.sqlite3")
    company = store.create_company("C", "C", "C (Shadow)")
    store.set_ledgers(company.id, LEDGERS)
    mapper = LedgerMapper(OpenAICompatLLM(fake_server.url, "m"), Memory(store), company.id, "C", LEDGERS, "HDFC Bank")
    from datetime import date
    from decimal import Decimal
    from ca_ai.statements import StatementLine
    m = mapper.map_line(StatementLine(1, date(2026, 10, 1), "UPI-STATE POWER-BILL 88", debit=Decimal("4320.00")))
    assert m.ledger == "Electricity Charges" and m.source == "model"
    assert posts(fake_server)[0]["body"]["response_format"]["type"] == "json_schema"


def test_list_models_and_availability(fake_server):
    llm = OpenAICompatLLM(fake_server.url, "m")
    assert llm.available() and llm.list_models() == ["my-model", "other-model"]
    down = OpenAICompatLLM("http://127.0.0.1:9/v1", "m", timeout=2)
    assert down.available() is False
    with pytest.raises(LLMError, match="can't reach"):
        down.chat([{"role": "user", "content": "x"}])


def test_model_servers_must_be_on_this_pc():
    for provider in ("ollama", "openai"):
        with pytest.raises(EgressBlocked):
            make_llm(provider, "http://10.0.0.5:8080/v1", "m")
        with pytest.raises(EgressBlocked):
            make_llm(provider, "https://api.example.com/v1", "m")
    with pytest.raises(ValueError, match="unknown model provider"):
        make_llm("cloud", None, "m")
    assert isinstance(make_llm("ollama", None, "m"), OllamaLLM)
    assert make_llm("openai", None, "m").base_url == "http://127.0.0.1:8080/v1"


def test_settings_pick_the_providers_usual_address(tmp_path):
    assert Settings(data_dir=tmp_path).model_url == "http://127.0.0.1:11434"
    assert Settings(data_dir=tmp_path, model_provider="openai").model_url == "http://127.0.0.1:8080/v1"
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, model_provider="nope")
    with pytest.raises(EgressBlocked):
        Settings(data_dir=tmp_path, model_provider="openai", model_url="http://192.168.1.20:8000/v1")


# ---- compatibility check
def _good_model(messages, schema, tools):
    if tools:
        return ChatReply("", [{"function": {"name": "get_ledger_balance", "arguments": {"ledger": "Rent"}}}])
    if schema:
        return {"ledger": "Electricity Charges", "reason": "electricity bill"}
    return "ready"


def test_check_passes_for_a_model_that_does_everything():
    llm = FakeLLM(_good_model)
    summary = check_summary(llm, check_model(llm))
    assert summary["ok"] and [c["name"] for c in summary["checks"]] == ["answers", "mapping", "tools"]
    assert "expected ledger" in summary["checks"][1]["detail"]


def test_check_flags_a_model_without_tool_calls_or_json():
    def weak(messages, schema, tools):
        return "I think it is electricity" if schema or tools else "ready"

    checks = {c.name: c for c in check_model(FakeLLM(weak))}
    assert checks["answers"].ok and not checks["mapping"].ok and not checks["tools"].ok
    assert "no tool call" in checks["tools"].detail


def test_check_stops_early_when_the_server_is_down():
    def down(messages, schema, tools):
        raise LLMError("can't reach the model server")

    results = check_model(FakeLLM(down))
    assert [r.name for r in results] == ["answers"] and not results[0].ok
    assert check_summary(FakeLLM(down), results)["ok"] is False


# ---- switching models in the app
def test_model_api_saves_the_choice_and_logs_it(tmp_path, fake_server):
    settings = Settings(data_dir=tmp_path)
    svc = Service.from_settings(settings)
    client = signed_in(TestClient(create_app(svc)))
    info = client.get("/model").json()
    assert info["provider"] == "ollama" and info["model"] == "ministral-3:8b" and info["source"] == "environment"
    assert {p["id"] for p in info["providers"]} == {"ollama", "openai"}

    r = client.get("/model/server-models", params={"provider": "openai", "url": fake_server.url})
    assert r.json()["running"] and r.json()["models"] == ["my-model", "other-model"]

    r = client.put("/model", json={"provider": "openai", "url": fake_server.url, "model": "my-model", "reviewer": "Dev Test"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "openai" and body["model"] == "my-model" and body["source"] == "app" and body["running"]
    assert client.get("/health").json()["model"] == "my-model"
    assert client.get("/health").json()["model_provider"] == "openai"
    saved = json.loads(settings.model_choice_path.read_text(encoding="utf-8"))
    assert saved == {"provider": "openai", "url": fake_server.url, "model": "my-model"}
    entry = [e for e in AuditLog(settings.audit_path).entries() if e["action"] == "model_changed"][-1]
    assert entry["actor"] == "ca:CA Tester" and entry["details"]["to"]["model"] == "my-model"

    # A restart keeps the app's choice.
    again = Service.from_settings(Settings(data_dir=tmp_path))
    assert again.llm.model == "my-model" and isinstance(again.llm, OpenAICompatLLM)

    r = client.post("/model/reset", json={"reviewer": "Dev Test"})
    assert r.json()["model"] == "ministral-3:8b" and r.json()["source"] == "environment"
    assert not settings.model_choice_path.exists()


def test_model_api_refuses_bad_choices(tmp_path):
    client = signed_in(TestClient(create_app(Service.from_settings(Settings(data_dir=tmp_path)))))
    r = client.put("/model", json={"provider": "openai", "url": "https://api.example.com/v1", "model": "m", "reviewer": "A"})
    assert r.status_code == 400 and "this PC" in r.json()["detail"]
    r = client.put("/model", json={"provider": "magic", "model": "m", "reviewer": "A"})
    assert r.status_code == 400
    # The name recorded is the signed-in user's, never the one the request sends (or leaves out).
    r = client.put("/model", json={"provider": "ollama", "model": "m"})
    assert r.status_code != 422  # no reviewer field needed: the signed-in user signs it
    r = client.post("/model/check", json={"provider": "openai"})
    assert r.status_code == 400


def test_a_broken_or_off_pc_saved_choice_is_ignored(tmp_path):
    settings = Settings(data_dir=tmp_path)
    settings.model_choice_path.write_text(json.dumps({"provider": "openai", "url": "http://8.8.8.8/v1", "model": "m"}))
    assert Service.from_settings(settings).model_choice["source"] == "environment"
    settings.model_choice_path.write_text("{not json")
    assert Service.from_settings(settings).llm.model == "ministral-3:8b"


def test_check_endpoint_runs_against_a_server(tmp_path, fake_server):
    def chat(body):
        if body.get("tools"):
            return 200, _completion("", [{"id": "t", "type": "function", "function": {
                "name": "get_ledger_balance", "arguments": '{"ledger": "Rent"}'}}])
        if body.get("response_format"):
            return 200, _completion('{"ledger": "Electricity Charges", "reason": "bill"}')
        return 200, _completion("ready")

    fake_server.chat = chat
    client = signed_in(TestClient(create_app(Service.from_settings(Settings(data_dir=tmp_path)))))
    r = client.post("/model/check", json={"provider": "openai", "url": fake_server.url, "model": "my-model"})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert client.get("/model").json()["model"] == "ministral-3:8b"  # checking doesn't switch the model


# ---- report card
def test_report_card_scores_a_model_and_compares_with_a_baseline(tmp_path):
    folder = tmp_path / "golden"
    folder.mkdir()
    (folder / "ledgers.csv").write_text("Name,Group\n" + "".join(f"{l.name},{l.group}\n" for l in LEDGERS), encoding="utf-8")
    (folder / "bank_lines.csv").write_text(
        "Date,Narration,Withdrawal Amt.,Deposit Amt.,correct_ledger\n"
        "01/10/2026,UPI-STATE POWER-ELEC BILL,4320.00,,Electricity Charges\n"
        "02/10/2026,NEFT-SALARY NOV26,42000.00,,Salaries\n"
        "31/10/2026,UNKNOWN TRANSFER 99,500.00,,ASK CA\n", encoding="utf-8")
    ledgers, lines = load_golden(folder)
    llm = FakeLLM(keyword_mapper({"ELEC": "Electricity Charges", "SALARY": "Office Expenses"}))
    out, result = run_report_card(llm, ledgers, lines, "HDFC Bank", tmp_path / "runs", data_label="tiny golden set")
    s = result["summary"]
    assert s["lines"] == 3 and s["accuracy_pct"] == 66.7 and s["wrong_pct"] == 33.3
    assert s["by_source"] == {"model": 3} and s["scored"] == "model only"
    assert (out / "summary.json").exists() and (out / "lines.jsonl").exists() and (out / "check.json").exists()
    md = render_markdown(s, result["check"], {**s, "model": "ministral-3:8b", "accuracy_pct": 90.0})
    assert "| Right (incl. correctly asked the CA) | 66.7% | 90.0% |" in md
    assert "ministral-3:8b (baseline)" in md


def test_product_flow_scoring_lets_name_matches_answer_first(tmp_path):
    folder = tmp_path / "golden"
    folder.mkdir()
    (folder / "ledgers.csv").write_text("ledger,group\nRent,Indirect Expenses\nHDFC Bank,Bank Accounts\n", encoding="utf-8")
    (folder / "bank_lines.csv").write_text("date,narration,debit,credit,correct_ledger\n"
                                           "2026-10-01,Cheque - Rent,50000.00,,Rent\n", encoding="utf-8")
    ledgers, lines = load_golden(folder)
    llm = FakeLLM(lambda m, s, t: {"ledger": "Rent", "reason": "rent"})
    _, flow = run_report_card(llm, ledgers, lines, "HDFC Bank", tmp_path / "a", skip_check=True, model_only=False)
    assert flow["summary"]["by_source"] == {"name": 1} and llm.calls == []
    _, alone = run_report_card(llm, ledgers, lines, "HDFC Bank", tmp_path / "b", skip_check=True)
    assert alone["summary"]["by_source"] == {"model": 1} and len(llm.calls) == 1
