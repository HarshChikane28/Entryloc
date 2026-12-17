"""Access keys for connected tools (the Claude plugin): read-only, shown once, stored only as a hash."""
from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from conftest import signed_in

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "entryloc" / "server" / "entryloc_mcp.py"
NO_WRITE = "Access keys can only read. Sign in to the app to make changes."


@pytest.fixture
def env(make_service, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("ENTRYLOC_HOME", str(home))
    svc = make_service()
    client = signed_in(TestClient(create_app(svc)))
    return svc, client, home


def key_client(app_client_like, key):
    c = TestClient(app_client_like.app)
    c.headers["Authorization"] = f"Bearer {key}"
    return c


def test_create_list_revoke(env):
    svc, client, home = env
    r = client.post("/users/me/keys", json={"name": "Office laptop"})
    assert r.status_code == 201
    made = r.json()
    assert made["key"].startswith("elk_") and len(made["key"]) > 40 and made["saved_to"] is None
    assert not (home / "claude-plugin-key").exists()
    rows = client.get("/users/me/keys").json()
    assert [(k["id"], k["name"], k["last_used"]) for k in rows] == [(made["id"], "Office laptop", None)]
    assert "key" not in rows[0]
    assert client.delete(f"/users/me/keys/{made['id']}").json()["revoked"] is True
    assert client.get("/users/me/keys").json() == []
    assert client.delete(f"/users/me/keys/{made['id']}").status_code == 404
    actions = [e["action"] for e in svc.audit.entries()]
    assert "key_created" in actions and "key_revoked" in actions
    assert made["key"] not in json.dumps(svc.audit.entries())


def test_plugin_key_file_saved_and_removed_on_revoke(env):
    svc, client, home = env
    made = client.post("/users/me/keys", json={"name": "Claude plugin", "save_for_plugin": True}).json()
    path = home / "claude-plugin-key"
    assert made["saved_to"] == str(path) and path.read_text(encoding="utf-8") == made["key"]
    other = client.post("/users/me/keys", json={"name": "Other"}).json()
    client.delete(f"/users/me/keys/{other['id']}")
    assert path.exists()  # a different key was revoked
    assert client.delete(f"/users/me/keys/{made['id']}").json()["plugin_file_removed"] is True
    assert not path.exists()


def test_key_reads_but_never_writes(env):
    svc, client, _ = env
    key = client.post("/users/me/keys", json={"name": "Reader"}).json()["key"]
    kc = key_client(client, key)
    assert kc.get("/companies").status_code == 200
    assert kc.get("/audit/verify").status_code == 200
    for method, path in [("POST", "/companies"), ("PATCH", "/companies/1"), ("DELETE", "/companies/1"),
                         ("PUT", "/model"), ("POST", "/users"), ("POST", "/auth/logout")]:
        r = kc.request(method, path, json={})
        assert r.status_code == 403 and r.json()["detail"] == NO_WRITE, (method, path, r.status_code)
    assert kc.get("/users/me/keys").status_code == 403  # keys are managed from a signed-in session only
    assert kc.post("/users/me/keys", json={"name": "Sneaky"}).status_code == 403
    assert kc.delete("/users/me/keys/1").status_code == 403
    assert len(client.get("/users/me/keys").json()) == 1
    assert [e for e in svc.audit.entries() if e["action"] == "key_created"].__len__() == 1


def test_revoked_or_unknown_key_is_refused(env):
    svc, client, _ = env
    made = client.post("/users/me/keys", json={"name": "Temp"}).json()
    kc = key_client(client, made["key"])
    assert kc.get("/companies").status_code == 200
    client.delete(f"/users/me/keys/{made['id']}")
    assert kc.get("/companies").status_code == 401
    assert key_client(client, "elk_not-a-real-key").get("/companies").status_code == 401
    assert key_client(client, "elk_").get("/companies").status_code == 401


def test_last_used_is_recorded(env):
    svc, client, _ = env
    key = client.post("/users/me/keys", json={"name": "Reader"}).json()["key"]
    key_client(client, key).get("/companies")
    assert client.get("/users/me/keys").json()[0]["last_used"]


def test_key_is_never_stored_in_plain_text(env):
    svc, client, home = env
    key = client.post("/users/me/keys", json={"name": "Claude plugin", "save_for_plugin": True}).json()["key"]
    for f in Path(svc.settings.data_dir).rglob("*"):
        if f.is_file() and f != home / "claude-plugin-key":
            assert key.encode() not in f.read_bytes(), f
    key_file = home / "claude-plugin-key"
    assert key_file.read_text(encoding="utf-8") == key  # the one deliberate local copy


# ---- the plugin's sign-in logic

def load_plugin():
    spec = importlib.util.spec_from_file_location("entryloc_mcp_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def stub():
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            auth = self.headers.get("Authorization")
            seen.append(auth)
            ok = auth == "Bearer elk_good"
            if self.path == "/forbidden":
                code, body = 403, {"detail": NO_WRITE}
            else:
                code, body = (200, [{"id": 1, "name": "Acme Ltd"}]) if ok else (401, {"detail": "Sign in"})
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", seen
    srv.shutdown()


def test_plugin_sends_key_from_env_then_file(stub, tmp_path, monkeypatch):
    url, seen = stub
    mod = load_plugin()
    mod.API = url
    monkeypatch.delenv("ENTRYLOC_KEY", raising=False)
    monkeypatch.setattr(mod.Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / ".entryloc").mkdir()
    (tmp_path / ".entryloc" / "claude-plugin-key").write_text("elk_good\n", encoding="utf-8")
    assert mod._call_tool("list_clients", {})["isError"] is False
    assert seen[-1] == "Bearer elk_good"
    monkeypatch.setenv("ENTRYLOC_KEY", "elk_other")  # the environment wins over the file
    assert mod._call_tool("list_clients", {})["isError"] is True
    assert seen[-1] == "Bearer elk_other"


def test_plugin_tells_you_how_to_connect_and_never_shows_the_key(stub, tmp_path, monkeypatch, capsys):
    url, seen = stub
    mod = load_plugin()
    mod.API = url
    monkeypatch.delenv("ENTRYLOC_KEY", raising=False)
    monkeypatch.setattr(mod.Path, "home", classmethod(lambda cls: tmp_path))
    out = mod._call_tool("list_clients", {})  # no key at all
    assert out["isError"] and out["content"][0]["text"] == mod.KEY_HELP and seen[-1] is None
    assert "Connected tools" in mod.KEY_HELP and "Connect the Claude plugin on this PC" in mod.KEY_HELP
    monkeypatch.setenv("ENTRYLOC_KEY", "elk_secret_value")  # wrong key -> 401
    out = mod._call_tool("list_clients", {})
    assert out["content"][0]["text"] == mod.KEY_HELP
    assert "elk_secret_value" not in json.dumps(out)
    assert "elk_secret_value" not in capsys.readouterr().err
    assert mod.SERVER_VERSION == "0.1.2"
    assert json.loads((PLUGIN.parents[1] / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.1.2"
