"""Sign-in on this PC, and Tally / QuickBooks clients kept apart."""
from __future__ import annotations

from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.auth import IDLE_MINUTES, LOCK_SECONDS, MAX_TRIES, AuthError, Users
from conftest import TEST_USER, signed_in

import pytest


def fresh(make_service):
    svc = make_service()
    return svc, TestClient(create_app(svc))


def test_nothing_opens_without_signing_in(make_service):
    svc, client = fresh(make_service)
    assert client.get("/auth/status").json() == {"has_users": False, "user": None}
    assert client.get("/health").status_code == 200  # the sign-in screen shows what's running
    for method, path in [("GET", "/companies"), ("GET", "/batches/1"), ("GET", "/audit"), ("GET", "/model"),
                         ("POST", "/companies"), ("GET", "/users"), ("GET", "/quickbooks/connections")]:
        r = client.request(method, path, json={})
        assert r.status_code == 401, (method, path, r.status_code)
    assert client.get("/companies").json()["detail"] == "Create the first user to start."
    signed_in(client)
    assert client.get("/companies").status_code == 200
    client.headers["Authorization"] = "Bearer made-up-token"
    assert client.get("/companies").json()["detail"] == "Sign in to Entryloc first."


def test_first_user_once_then_sign_in_and_out(make_service):
    svc, client = fresh(make_service)
    r = client.post("/auth/setup", json=TEST_USER)
    assert r.status_code == 201 and r.json()["user"]["display_name"] == "CA Tester" and r.json()["token"]
    assert client.post("/auth/setup", json={**TEST_USER, "username": "intruder"}).status_code == 409
    assert client.post("/auth/login", json={"username": "tester", "password": "wrong-password"}).status_code == 401
    r = client.post("/auth/login", json={"username": "TESTER", "password": TEST_USER["password"]})  # any case
    token = r.json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    assert client.get("/auth/status").json()["user"]["username"] == "tester"
    assert client.post("/auth/logout").json() == {"signed_out": True}
    assert client.get("/companies").status_code == 401
    actions = [e["action"] for e in svc.audit.entries()]
    assert {"user_created", "sign_in_failed", "signed_in", "signed_out"} <= set(actions)


def test_passwords_are_never_stored_as_text(make_service):
    svc, client = fresh(make_service)
    token = client.post("/auth/setup", json=TEST_USER).json()["token"]
    raw = svc.store.path.read_bytes()
    for wal in svc.store.path.parent.glob(svc.store.path.name + "-wal"):
        raw += wal.read_bytes()
    assert TEST_USER["password"].encode() not in raw and token.encode() not in raw
    assert "a-long-test-password" not in str(svc.users.list())


def test_weak_or_odd_users_are_refused(make_service):
    svc, _ = fresh(make_service)
    with pytest.raises(AuthError, match="at least 8"):
        svc.users.create("asha", "Asha", "short")
    with pytest.raises(AuthError, match="same as the user name"):
        svc.users.create("asha12345", "Asha", "ASHA12345")
    with pytest.raises(AuthError, match="no spaces"):
        svc.users.create("asha rao", "Asha", "long-enough-pass")
    svc.users.create("asha", "Asha", "long-enough-pass")
    with pytest.raises(AuthError, match="already a user"):
        svc.users.create("ASHA", "Asha 2", "long-enough-pass")


def test_wrong_passwords_lock_the_name_for_a_while(make_service, tmp_path):
    now = [1000.0]
    svc = make_service()
    users = Users(svc.store.connect, clock=lambda: now[0])
    users.create("asha", "Asha", "long-enough-pass")
    for _ in range(MAX_TRIES):
        with pytest.raises(AuthError) as e:
            users.login("asha", "nope-nope-nope")
        assert e.value.status == 401
    with pytest.raises(AuthError) as e:
        users.login("asha", "long-enough-pass")  # even the right password waits
    assert e.value.status == 429
    now[0] += LOCK_SECONDS + 1
    assert users.login("asha", "long-enough-pass")[1].username == "asha"


def test_sessions_end_when_idle(make_service):
    now = [1000.0]
    svc = make_service()
    users = Users(svc.store.connect, clock=lambda: now[0])
    users.create("asha", "Asha", "long-enough-pass")
    token, _ = users.login("asha", "long-enough-pass")
    now[0] += (IDLE_MINUTES - 1) * 60
    assert users.user_for(token) is not None  # use keeps it alive
    now[0] += (IDLE_MINUTES - 1) * 60
    assert users.user_for(token) is not None
    now[0] += IDLE_MINUTES * 60 + 1
    assert users.user_for(token) is None


def test_reviews_are_signed_by_the_signed_in_user_whatever_the_request_says(make_service):
    svc, client = fresh(make_service)
    signed_in(client)
    cid = client.post("/companies", json={"name": "Asha Traders"}).json()["id"]
    r = client.put(f"/companies/{cid}/voucher-numbering", json={"voucher_numbering": "batch_pattern", "reviewer": "Someone Else"})
    assert r.status_code == 200
    last = svc.audit.entries()[-1]
    assert last["actor"] == "ca:CA Tester" and "Someone Else" not in str(last)
    created = [e for e in svc.audit.entries() if e["action"] == "company_created"][-1]
    assert created["actor"] == "user:tester"


def test_more_users_and_changing_a_password(make_service):
    svc, client = fresh(make_service)
    signed_in(client)
    r = client.post("/users", json={"username": "ravi", "display_name": "CA Ravi", "password": "ravis-password"})
    assert r.status_code == 201
    assert [u["username"] for u in client.get("/users").json()] == ["tester", "ravi"]
    assert client.get("/users").json()[1]["created_by"] == "tester"
    other = TestClient(create_app(svc))
    signed_in(other, {"username": "ravi", "password": "ravis-password"})
    r = other.post("/users/me/password", json={"old_password": "wrong", "new_password": "a-new-password"})
    assert r.status_code == 403
    assert other.post("/users/me/password", json={"old_password": "ravis-password",
                                                  "new_password": "a-new-password"}).status_code == 200
    assert other.get("/companies").status_code == 401  # signed out everywhere: sign in again
    signed_in(other, {"username": "ravi", "password": "a-new-password"})
    assert client.get("/companies").status_code == 200  # the other user is still signed in


def test_tally_and_quickbooks_clients_are_kept_apart(make_service, monkeypatch, tmp_path):
    import ca_ai.quickbooks as qb
    monkeypatch.setattr(qb, "home_dir", lambda: tmp_path)
    svc, client = fresh(make_service)
    signed_in(client)
    client.post("/companies", json={"name": "Asha Traders"})
    assert client.post("/companies", json={"name": "UK Ltd", "software": "quickbooks"}).status_code == 400  # no company
    r = client.post("/companies", json={"name": "UK Ltd", "software": "quickbooks", "quickbooks_realm": "9341455"})
    assert r.status_code == 201 and r.json()["software"] == "quickbooks" and r.json()["shadow_company"] == ""
    assert client.post("/companies", json={"name": "Again", "software": "quickbooks",
                                           "quickbooks_realm": "9341455"}).status_code == 409
    assert client.post("/companies", json={"name": "X", "software": "zoho"}).status_code == 400
    assert [c["name"] for c in client.get("/companies?software=tally").json()] == ["Asha Traders"]
    assert [c["name"] for c in client.get("/companies?software=quickbooks").json()] == ["UK Ltd"]
    assert len(client.get("/companies").json()) == 2
    assert client.get("/quickbooks/connections").json()["connected"] == []
    qbid = r.json()["id"]
    r = client.post(f"/companies/{qbid}/ledgers/sync")
    assert r.status_code == 503 and "QuickBooks" in r.json()["detail"]  # reads QuickBooks (not connected in tests)


def test_old_databases_get_the_new_columns(tmp_path):
    import sqlite3
    from ca_ai.store import Store
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT NOT NULL, tally_company TEXT NOT NULL, "
                 "shadow_company TEXT NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO companies VALUES (1, 'Old', 'Old', 'Old (Shadow)', '2026-11-01')")
    conn.commit(); conn.close()
    store = Store(path)
    assert store.get_company(1).software == "tally" and store.get_company(1).quickbooks_realm is None


def test_command_line_reset_password(make_service, tmp_path):
    import argparse
    from ca_ai.__main__ import _user
    svc = make_service()
    svc.users.create("asha", "Asha", "long-enough-pass")
    token, _ = svc.users.login("asha", "long-enough-pass")
    args = argparse.Namespace(user_command="reset-password", username="asha")
    assert _user(args, svc.settings, ask_secret=lambda _: "brand-new-pass") == 0
    assert svc.users.user_for(token) is None  # signed out everywhere
    assert svc.users.login("asha", "brand-new-pass")[1].username == "asha"
    mismatched = iter(["one-password", "another-one"])
    assert _user(args, svc.settings, ask_secret=lambda _: next(mismatched)) == 1
    add = argparse.Namespace(user_command="add", username="ravi")
    assert _user(add, svc.settings, ask=lambda _: "CA Ravi", ask_secret=lambda _: "ravis-password") == 0
    assert [u["username"] for u in svc.users.list()] == ["asha", "ravi"]
    assert any(e["action"] == "password_reset" for e in svc.audit.entries())


def test_a_colleague_can_set_a_new_password(make_service):
    svc, client = fresh(make_service)
    signed_in(client)
    client.post("/users", json={"username": "tclarke", "display_name": "Tom Clarke", "password": "toms-old-password"})
    assert client.post("/users/tester/password", json={"new_password": "whatever-123"}).status_code == 400  # not yourself
    assert client.post("/users/tclarke/password", json={"new_password": "short"}).status_code == 400
    assert client.post("/users/nobody/password", json={"new_password": "long-enough-1"}).status_code == 404
    assert client.post("/users/tclarke/password", json={"new_password": "toms-new-password"}).status_code == 200
    assert svc.users.login("tclarke", "toms-new-password")[1].username == "tclarke"
    reset = [e for e in svc.audit.entries() if e["action"] == "password_reset"][-1]
    assert reset["details"] == {"username": "tclarke", "by": "tester"} and "toms-new-password" not in str(reset)
