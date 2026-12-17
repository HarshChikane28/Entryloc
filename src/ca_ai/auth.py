"""Sign-in on this PC: users with a password, and a session for each sign-in.

Everything stays in Entryloc's own database on this PC. Nothing is sent anywhere.

- Passwords are stored as scrypt hashes (Python's standard library), never as text.
- A sign-in gives a random session token. Only its SHA-256 hash is stored, so the database alone can't be used
  to sign in. A session ends after IDLE_MINUTES without use, after MAX_HOURS in all, or on sign-out.
- Five wrong passwords in a row for a name lock that name for LOCK_SECONDS.
- A forgotten password is reset on this PC with `python -m ca_ai user reset-password <name>`.

What this protects: the app and its local API (127.0.0.1:8765), so someone at the same PC, or another program on
it, can't open client data without signing in. What it doesn't protect: the data files themselves. Anyone who
can open the data folder in Windows can read them; the Windows account (and BitLocker) protects those.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone

IDLE_MINUTES = 30
MAX_HOURS = 12
MAX_TRIES = 5
LOCK_SECONDS = 60
MIN_PASSWORD = 8
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS access_keys (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_used TEXT,
    revoked_at TEXT
);
"""
KEY_PREFIX = "elk_"

USERNAME = re.compile(r"^[A-Za-z0-9._-]{3,32}$")


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "display_name": self.display_name}


# The signed-in user of the request being handled (set by the API's sign-in check).
CURRENT_USER: ContextVar[User | None] = ContextVar("entryloc_current_user", default=None)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), **_SCRYPT)
        return hmac.compare_digest(got.hex(), digest)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Users:
    def __init__(self, connect, clock=time.time):
        """connect: the Store's connection context manager (same database file)."""
        self._connect = connect
        self._clock = clock
        self._fails: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    # ---- users
    def count(self) -> int:
        with self._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def list(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT id, username, display_name, created_at, created_by FROM users ORDER BY id")
            return [dict(r) for r in rows]

    def create(self, username: str, display_name: str, password: str, created_by: str | None = None) -> User:
        username = (username or "").strip()
        display_name = " ".join((display_name or "").split())
        if not USERNAME.match(username):
            raise AuthError("The user name needs 3 to 32 letters, numbers, dots, dashes or underscores, with no spaces.")
        if not display_name:
            raise AuthError("Enter the person's name, as it should appear on reviews and approvals.")
        if len(display_name) > 60:
            raise AuthError("The name is too long (60 characters at most).")
        self._check_new_password(password, username)
        try:
            with self._connect() as conn:
                cur = conn.execute(
                    "INSERT INTO users (username, display_name, password_hash, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
                    (username, display_name, hash_password(password), _now_iso(), created_by))
                return User(cur.lastrowid, username, display_name)
        except sqlite3.IntegrityError:
            raise AuthError(f"There is already a user called {username}.", 409) from None

    def _check_new_password(self, password: str, username: str) -> None:
        if len(password or "") < MIN_PASSWORD:
            raise AuthError(f"The password needs at least {MIN_PASSWORD} characters.")
        if password.strip().lower() == username.strip().lower():
            raise AuthError("The password can't be the same as the user name.")

    def _row(self, username: str):
        with self._connect() as conn:
            return conn.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()

    def set_password(self, username: str, new_password: str) -> None:
        row = self._row(username)
        if row is None:
            raise AuthError(f"There is no user called {username}.", 404)
        self._check_new_password(new_password, row["username"])
        with self._connect() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new_password), row["id"]))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))  # signed out everywhere

    def change_password(self, user: User, old_password: str, new_password: str) -> None:
        row = self._row(user.username)
        if row is None or not check_password(old_password or "", row["password_hash"]):
            raise AuthError("The current password isn't right.", 403)
        self.set_password(user.username, new_password)

    # ---- sign-in
    def login(self, username: str, password: str) -> tuple[str, User]:
        name = (username or "").strip().lower()
        with self._lock:
            tries, until = self._fails.get(name, (0, 0.0))
            if until > self._clock():
                wait = int(until - self._clock()) + 1
                raise AuthError(f"Too many wrong passwords. Try again in {wait} seconds.", 429)
        row = self._row(username)
        ok = row is not None and check_password(password or "", row["password_hash"])
        if not ok:
            if row is None:  # same time cost as a real check, so names can't be guessed by timing
                check_password(password or "", hash_password("x"))
            with self._lock:
                tries = self._fails.get(name, (0, 0.0))[0] + 1
                self._fails[name] = (0, self._clock() + LOCK_SECONDS) if tries >= MAX_TRIES else (tries, 0.0)
            raise AuthError("The user name or password isn't right.", 401)
        with self._lock:
            self._fails.pop(name, None)
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._connect() as conn:
            conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, last_seen) VALUES (?, ?, ?, ?)",
                         (_token_hash(token), row["id"], now, now))
            conn.execute("DELETE FROM sessions WHERE last_seen < ? OR created_at < ?",
                         (now - IDLE_MINUTES * 60, now - MAX_HOURS * 3600))
        return token, User(row["id"], row["username"], row["display_name"])

    def user_for(self, token: str | None) -> User | None:
        """The user a session token belongs to, or None if it's unknown or has run out. Using it keeps it alive."""
        if not token:
            return None
        now = self._clock()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT s.token_hash, s.created_at, s.last_seen, u.id, u.username, u.display_name "
                "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?", (_token_hash(token),)).fetchone()
            if row is None:
                return None
            if row["last_seen"] < now - IDLE_MINUTES * 60 or row["created_at"] < now - MAX_HOURS * 3600:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
                return None
            if now - row["last_seen"] > 30:  # don't write on every request
                conn.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now, row["token_hash"]))
        return User(row["id"], row["username"], row["display_name"])

    def logout(self, token: str | None) -> None:
        if token:
            with self._connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    # ---- access keys (for connected tools such as the Claude plugin; read-only, enforced by the API)
    def create_key(self, user: User, name: str) -> tuple[str, dict]:
        """Returns the plain key (shown once, never stored) and the key's public row."""
        name = " ".join((name or "").split())[:60]
        if not name:
            raise AuthError("Give the key a name, such as 'Claude plugin'.")
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self._connect() as conn:
            cur = conn.execute("INSERT INTO access_keys (user_id, name, key_hash, created_at) VALUES (?, ?, ?, ?)",
                               (user.id, name, _token_hash(key), _now_iso()))
            kid = cur.lastrowid
        return key, {"id": kid, "name": name}

    def user_for_key(self, key: str | None) -> User | None:
        if not key or not key.startswith(KEY_PREFIX):
            return None
        now = self._clock()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT k.id, k.last_used, u.id AS uid, u.username, u.display_name FROM access_keys k "
                "JOIN users u ON u.id = k.user_id WHERE k.key_hash = ? AND k.revoked_at IS NULL",
                (_token_hash(key),)).fetchone()
            if row is None:
                return None
            last = row["last_used"]
            stale = True
            if last:
                try:
                    stale = now - datetime.fromisoformat(last).timestamp() > 30
                except ValueError:
                    stale = True
            if stale:  # don't write on every request
                conn.execute("UPDATE access_keys SET last_used = ? WHERE id = ?",
                             (datetime.fromtimestamp(now, timezone.utc).replace(microsecond=0).isoformat(), row["id"]))
        return User(row["uid"], row["username"], row["display_name"])

    def list_keys(self, user: User) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT id, name, created_at, last_used FROM access_keys "
                                "WHERE user_id = ? AND revoked_at IS NULL ORDER BY id", (user.id,))
            return [dict(r) for r in rows]

    def revoke_key(self, user: User, key_id: int) -> str:
        """Revokes one of the user's keys; returns its hash so callers can tell if a saved copy matches."""
        with self._connect() as conn:
            row = conn.execute("SELECT id, name, key_hash FROM access_keys WHERE id = ? AND user_id = ? "
                               "AND revoked_at IS NULL", (key_id, user.id)).fetchone()
            if row is None:
                raise AuthError("There is no such access key.", 404)
            conn.execute("UPDATE access_keys SET revoked_at = ? WHERE id = ?", (_now_iso(), key_id))
        return row["key_hash"]
