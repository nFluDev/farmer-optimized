"""Accounts and sessions: password hashing, signed id tokens, refresh tokens and short-lived websocket tokens.

Security model
- Passwords are stored as PBKDF2-SHA256 hashes (legacy plaintext records are upgraded on first login).
- idTokens are HS256 JWTs signed with a server secret (SERVER_SECRET env var, or a key file generated on first
  start inside offline_data/). They carry the player name and expire after a day.
- refreshTokens are random, stored only as SHA-256 hashes, and valid for 90 days; they survive restarts.
- The game websocket only accepts a token minted by /websocket-token from a valid idToken. Nothing else
  (no ?user= name, no unsigned token) can open a session.
Several devices can be logged in to one account at the same time.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

import db_manager

ID_TOKEN_TTL = 24 * 3600
REFRESH_TTL = 90 * 24 * 3600
WS_TOKEN_TTL = 24 * 3600
PBKDF2_ROUNDS = 200_000
NICK_RE = re.compile(r'^[A-Za-z0-9_]{3,20}$')

_lock = threading.Lock()
_ws_tokens = {}            # token -> (username, expires)
_refresh = None            # sha256(token) -> {user, exp}
_failures = {}             # key -> (count, first_failure_ts)


def _load_secret():
    """SERVER_SECRET env var, else a random key generated once and kept in the shared store (PostgreSQL when
    available, otherwise offline_data/world_server_secret.json) so a redeploy does not log everyone out."""
    env = os.environ.get('SERVER_SECRET')
    if env:
        return env.encode('utf-8')
    stored = db_manager.db_load_world('server_secret', None)
    if isinstance(stored, dict) and len(stored.get('key', '')) >= 32:
        return stored['key'].encode('ascii')
    key = secrets.token_hex(32)
    db_manager.db_save_world('server_secret', {'key': key})
    return key.encode('ascii')


SECRET = _load_secret()


# ---------------------------------------------------------------- passwords

def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(stored, password):
    """-> (ok, needs_rehash). Empty stored values never match (an account without a password is locked)."""
    if not stored or not password:
        return False, False
    if stored.startswith('pbkdf2_sha256$'):
        try:
            _, rounds, salt, expected = stored.split('$')
            dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), base64.b64decode(salt), int(rounds))
            return hmac.compare_digest(dk, base64.b64decode(expected)), int(rounds) < PBKDF2_ROUNDS
        except (ValueError, TypeError):
            return False, False
    ok = hmac.compare_digest(stored.encode('utf-8'), password.encode('utf-8'))   # legacy plaintext record
    return ok, ok


def validate_nickname(name):
    if not NICK_RE.match(name or ''):
        return "Kullanıcı adı 3-20 karakter olmalı ve sadece harf, rakam ve alt çizgi içerebilir."
    return None


def new_identity_hex():
    return "0xc200" + secrets.token_hex(30)


def identity_bytes(identity_hex):
    """Identity as the 32 little-endian bytes used on the wire (queries print it big-endian)."""
    return bytes.fromhex(identity_hex[2:].rjust(64, '0'))[::-1]


# ---------------------------------------------------------------- throttling

def check_login_allowed(key):
    with _lock:
        count, first = _failures.get(key, (0, 0))
        if count >= 8 and time.time() - first < 300:
            return False
        if time.time() - first >= 300:
            _failures.pop(key, None)
        return True


def record_login(key, ok):
    with _lock:
        if ok:
            _failures.pop(key, None)
        else:
            count, first = _failures.get(key, (0, time.time()))
            _failures[key] = (count + 1, first)


# ---------------------------------------------------------------- id tokens (HS256 JWT)

def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip('=')


def _unb64(s):
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def make_id_token(username, identity_hex, ttl=ID_TOKEN_TTL):
    now = int(time.time())
    head = _b64(b'{"typ":"JWT","alg":"HS256"}')
    body = _b64(json.dumps({"sub": identity_hex, "name": username, "iat": now, "exp": now + ttl}, separators=(',', ':')).encode())
    sig = _b64(hmac.new(SECRET, f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


def verify_id_token(token):
    """-> payload dict, or None when the token is malformed, forged or expired."""
    try:
        head, body, sig = token.split('.')
        good = _b64(hmac.new(SECRET, f"{head}.{body}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        payload = json.loads(_unb64(body))
        if int(payload.get('exp', 0)) < time.time() or not payload.get('name'):
            return None
        return payload
    except (ValueError, TypeError, AttributeError):
        return None


# ---------------------------------------------------------------- refresh tokens (persistent)

def _refresh_table():
    global _refresh
    if _refresh is None:
        _refresh = db_manager.db_load_world('refresh_tokens', {}) or {}
    return _refresh


def create_refresh_token(username):
    token = secrets.token_urlsafe(32)
    with _lock:
        table = _refresh_table()
        now = time.time()
        for k in [k for k, v in table.items() if v['exp'] < now]:
            del table[k]
        table[hashlib.sha256(token.encode()).hexdigest()] = {"user": username, "exp": now + REFRESH_TTL}
        db_manager.db_save_world('refresh_tokens', table)
    return token


def redeem_refresh_token(token):
    """-> username or None. The token stays valid (it is rotated by the caller on every refresh)."""
    if not token:
        return None
    with _lock:
        entry = _refresh_table().get(hashlib.sha256(token.encode()).hexdigest())
    if entry and entry['exp'] > time.time():
        return entry['user']
    return None


def revoke_refresh_token(token):
    with _lock:
        table = _refresh_table()
        if table.pop(hashlib.sha256(token.encode()).hexdigest(), None) is not None:
            db_manager.db_save_world('refresh_tokens', table)


# ---------------------------------------------------------------- websocket tokens (memory only)

def create_ws_token(username):
    token = secrets.token_urlsafe(32)
    with _lock:
        now = time.time()
        for k in [k for k, v in _ws_tokens.items() if v[1] < now]:
            del _ws_tokens[k]
        _ws_tokens[token] = (username, now + WS_TOKEN_TTL)
    return token


def resolve_ws_token(token):
    with _lock:
        entry = _ws_tokens.get(token)
    if entry and entry[1] > time.time():
        return entry[0]
    return None
