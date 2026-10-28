#!/usr/bin/env python3
"""
Farmer Reborn - Database & Cache Manager (PostgreSQL + Redis + JSON Redundancy)
- Connects to PostgreSQL & Redis within Dokploy internal Docker network.
- Automatically creates and manages tables (users, player_saves).
- Seamless zero-downtime fallback to local JSON files if DB is unreachable.
- Automatic migration from local JSON files to PostgreSQL on initial connection.
- Real-time dual-write: writes to Redis and PostgreSQL immediately on every user action.
"""

import os
import sys
import json
import time
import re
import secrets

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://farmer:7bs3h2uk7xxeoz8b@gamehost-farmer-ym4kmf:5432/farmer"
)
REDIS_URL = os.environ.get(
    "REDIS_URL",
    "redis://default:hvqa9oqvosgkkxno@gamehost-farmer-aawesf:6379"
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OFFLINE_DIR = os.path.join(BASE_DIR, "offline_data")
SAVES_DIR = os.path.join(OFFLINE_DIR, "saves")
USERS_FILE = os.path.join(OFFLINE_DIR, "users.json")

os.makedirs(OFFLINE_DIR, exist_ok=True)
os.makedirs(SAVES_DIR, exist_ok=True)

# Try importing drivers
PSYCOPG2_AVAILABLE = False
REDIS_AVAILABLE = False

try:
    import psycopg2
    from psycopg2.extras import Json
    PSYCOPG2_AVAILABLE = True
except ImportError:
    pass

try:
    import redis
    REDIS_AVAILABLE = True
except ImportError:
    pass

# Global connection handles
pg_conn = None
redis_client = None
is_postgres_active = False
is_redis_active = False


def get_pg_connection():
    """Get active PostgreSQL connection or reconnect if dropped."""
    global pg_conn, is_postgres_active
    if not PSYCOPG2_AVAILABLE:
        return None

    try:
        if pg_conn and not pg_conn.closed:
            with pg_conn.cursor() as cur:
                cur.execute("SELECT 1;")
            return pg_conn
    except Exception:
        pg_conn = None

    try:
        conn = psycopg2.connect(DATABASE_URL, connect_timeout=4)
        conn.autocommit = True
        pg_conn = conn
        is_postgres_active = True
        return pg_conn
    except Exception as e:
        if is_postgres_active:
            sys.stdout.write(f"⚠️ [PostgreSQL Reconnect Failed] {e}\n")
        is_postgres_active = False
        return None


def get_redis_connection():
    """Get active Redis client."""
    global redis_client, is_redis_active
    if not REDIS_AVAILABLE:
        return None

    try:
        if redis_client:
            redis_client.ping()
            return redis_client
    except Exception:
        redis_client = None

    try:
        r = redis.from_url(REDIS_URL, socket_timeout=3, socket_connect_timeout=3)
        r.ping()
        redis_client = r
        is_redis_active = True
        return redis_client
    except Exception:
        is_redis_active = False
        return None


def init_db():
    """Initialize PostgreSQL tables and migrate existing JSON files if needed."""
    global is_postgres_active, is_redis_active
    sys.stdout.write("🔌 [DB] PostgreSQL ve Redis bağlantıları kontrol ediliyor...\n")

    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        username VARCHAR(64) PRIMARY KEY,
                        password TEXT NOT NULL,
                        identity VARCHAR(128) NOT NULL,
                        player_id BIGINT DEFAULT 1000001,
                        data JSONB DEFAULT '{}',
                        created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS player_saves (
                        username VARCHAR(64) PRIMARY KEY,
                        identity VARCHAR(128) NOT NULL,
                        data JSONB NOT NULL,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS world_state (
                        key VARCHAR(64) PRIMARY KEY,
                        data JSONB NOT NULL,
                        updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                    );
                """)
                # Ensure compatibility columns exist
                try:
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS password TEXT;")
                except Exception:
                    pass
                try:
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT;")
                    cur.execute("ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;")
                except Exception:
                    pass
                try:
                    cur.execute("ALTER TABLE users ALTER COLUMN password DROP NOT NULL;")
                except Exception:
                    pass
                try:
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS data JSONB DEFAULT '{}';")
                except Exception:
                    pass

                # Accounts and saves are never wiped automatically: a deploy must not touch them.
                # (A deliberate reset is done by hand: empty the users and player_saves tables, flush Redis, delete offline_data/saves and users.json.)
            sys.stdout.write("✅ [PostgreSQL] Bağlantı başarılı ve tablolar hazır!\n")
            migrate_json_to_postgres(conn)
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Init Error] {e}\n")
            is_postgres_active = False
    else:
        sys.stdout.write("📁 [PostgreSQL] Ulaşılamadı. Yerel dosya depolaması aktif.\n")

    r = get_redis_connection()
    if r:
        sys.stdout.write("⚡ [Redis] Bağlantı başarılı! Hızlı oturum ve veri önbelleği aktif.\n")
    else:
        sys.stdout.write("📁 [Redis] Ulaşılamadı. Bellek içi oturum depolaması aktif.\n")


def sanitize_null_bytes(obj):
    """Recursively sanitize string NUL bytes to avoid PostgreSQL string literal errors."""
    if isinstance(obj, str):
        return obj.replace("\x00", "").replace("\u0000", "")
    elif isinstance(obj, list):
        return [sanitize_null_bytes(item) for item in obj]
    elif isinstance(obj, dict):
        return {sanitize_null_bytes(k): sanitize_null_bytes(v) for k, v in obj.items()}
    return obj


def migrate_json_to_postgres(conn):
    """Copy local offline_data JSON files into PostgreSQL where PostgreSQL has no row yet (never overwrites what it holds)."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users;")
            count = cur.fetchone()[0]
            if count == 0 and os.path.exists(USERS_FILE):
                sys.stdout.write("📦 [Migration] JSON kullanıcıları PostgreSQL'e aktarılıyor...\n")
                with open(USERS_FILE, "r", encoding="utf-8") as f:
                    users = json.load(f)
                for u_key, u in users.items():
                    pwd = u.get("password") or u.get("password_hash") or ""
                    ident = u.get("identity") or ("0xc200" + secrets.token_hex(30))
                    uname = u.get("username", u_key)
                    cur.execute("""
                        INSERT INTO users (username, password, password_hash, identity, data)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (username) DO NOTHING;
                    """, (uname, pwd, pwd, ident, Json(u)))

            # Migrate saves from offline_data/savegame_*.json and offline_data/saves/*.json
            save_files = []
            if os.path.exists(OFFLINE_DIR):
                for f in os.listdir(OFFLINE_DIR):
                    if f.startswith("savegame_") and f.endswith(".json"):
                        save_files.append((f[len("savegame_"):-5], os.path.join(OFFLINE_DIR, f)))
            if os.path.exists(SAVES_DIR):
                for f in os.listdir(SAVES_DIR):
                    if f.endswith(".json"):
                        save_files.append((f[:-5], os.path.join(SAVES_DIR, f)))

            for uname, fpath in save_files:
                if uname.lower() in ("template", "guest"):
                    continue
                try:
                    with open(fpath, "r", encoding="utf-8") as sf:
                        sdata = json.load(sf)
                    ident = str(sdata.get("owner_id") or sdata.get("identity") or "0xc200")
                    sdata = sanitize_null_bytes(sdata)
                    cur.execute("""
                        INSERT INTO player_saves (username, identity, data, updated_at)
                        VALUES (%s, %s, %s, NOW())
                        ON CONFLICT (username) DO NOTHING;
                    """, (uname, ident, Json(sdata)))
                except Exception as se:
                    sys.stdout.write(f"⚠️ Save migration error {uname}: {se}\n")
    except Exception as e:
        sys.stdout.write(f"⚠️ [Migration Error] {e}\n")


# ==============================================================================
# USER OPERATIONS (PostgreSQL + Redis + JSON Redundancy)
# ==============================================================================

def _user_from_row(row):
    """users table row (username, password, identity, data, created_at) -> account record."""
    extra = row[3] if isinstance(row[3], dict) else {}
    rec = {"username": row[0], "password": row[1], "identity": row[2], "createdAt": str(row[4])}
    if extra:
        rec.update(extra)
    rec["username"], rec["password"], rec["identity"] = row[0], row[1], row[2]
    return rec


def db_load_user(username):
    """One account straight from storage: PostgreSQL (authoritative when reachable), else the JSON mirror. None if it does not exist."""
    key = (username or "").strip().lower()
    if not key:
        return None
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT username, password, identity, data, created_at FROM users WHERE LOWER(username) = %s;", (key,))
                row = cur.fetchone()
            return _user_from_row(row) if row else None
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Load User Error] {e}\n")
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get(key)
    except (OSError, ValueError, AttributeError):
        return None


def db_create_user(user_record):
    """Store a brand-new account. False when the name already exists in storage (an existing account is never overwritten)."""
    username = user_record.get("username", "").strip()
    if not username or db_load_user(username) is not None:
        return False
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO users (username, password, password_hash, identity, data)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (username) DO NOTHING;
                """, (username, user_record.get("password", ""), user_record.get("password", ""),
                      user_record.get("identity") or ("0xc200" + secrets.token_hex(30)), Json(user_record)))
                if cur.rowcount != 1:
                    return False
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Create User Error] {e}\n")
    return db_save_user(user_record)


def db_load_users():
    """Load all users from PostgreSQL, Redis, or fallback to JSON."""
    r = get_redis_connection()

    # 1. Try PostgreSQL
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT username, password, identity, data, created_at FROM users;")
                rows = cur.fetchall()
                users = {}
                for row in rows:
                    uname = row[0]
                    pwd = row[1]
                    ident = row[2]
                    extra = row[3] if isinstance(row[3], dict) else {}
                    u_dict = {
                        "username": uname,
                        "password": pwd,
                        "identity": ident,
                        "createdAt": str(row[4])
                    }
                    if extra:
                        u_dict.update(extra)
                    u_dict["username"] = uname
                    u_dict["password"] = pwd
                    u_dict["identity"] = ident
                    users[uname.lower()] = u_dict

                # Cache in Redis for fast access
                if r:
                    try:
                        r.setex("users:all", 300, json.dumps(users))
                    except Exception:
                        pass
                try:
                    with open(USERS_FILE, "w", encoding="utf-8") as f:
                        json.dump(users, f, indent=2, ensure_ascii=False)
                except Exception:
                    pass

                return users
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Load Users Error] {e}\n")

    # 2. Try Redis cache
    if r:
        try:
            cached = r.get("users:all")
            if cached:
                return json.loads(cached.decode("utf-8"))
        except Exception:
            pass

    # 3. Fallback to local JSON
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def db_save_user(user_record):
    """Save user record to PostgreSQL, Redis, and local JSON."""
    username = user_record.get("username", "").strip()
    if not username:
        return False
    user_key = username.lower()
    password = user_record.get("password") or user_record.get("password_hash") or ""
    identity = user_record.get("identity") or ("0xc200" + secrets.token_hex(30))

    # 1. Save to PostgreSQL
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO users (username, password, password_hash, identity, data)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (username) DO UPDATE SET
                        password = EXCLUDED.password,
                        password_hash = EXCLUDED.password_hash,
                        identity = EXCLUDED.identity,
                        data = EXCLUDED.data;
                """, (username, password, password, identity, Json(user_record)))
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Save User Error] {e}\n")

    # 2. Invalidate / update Redis cache
    r = get_redis_connection()
    if r:
        try:
            r.delete("users:all")
            r.setex(f"user:{user_key}", 86400, json.dumps(user_record))
        except Exception:
            pass

    # 3. Dual-write to local JSON
    try:
        users = {}
        if os.path.exists(USERS_FILE):
            try:
                with open(USERS_FILE, "r", encoding="utf-8") as f:
                    users = json.load(f)
            except Exception:
                pass
        users[user_key] = user_record
        tmp = USERS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2, ensure_ascii=False)
        os.replace(tmp, USERS_FILE)
    except Exception as e:
        sys.stdout.write(f"⚠️ [JSON Save User Error] {e}\n")
    return True


# ==============================================================================
# FARM SAVE OPERATIONS (PostgreSQL + Redis + JSON Redundancy)
# ==============================================================================

def db_load_farm(username):
    """Load player farm from Redis, PostgreSQL, or fallback to JSON."""
    if not username:
        return None
    clean_user = username.strip()

    # 1. Try Redis cache (instant response)
    r = get_redis_connection()
    if r:
        try:
            cached = r.get(f"farm:{clean_user.lower()}")
            if cached:
                return json.loads(cached.decode("utf-8"))
        except Exception:
            pass

    # 2. Try PostgreSQL
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM player_saves WHERE LOWER(username) = LOWER(%s);", (clean_user,))
                row = cur.fetchone()
                if row and row[0]:
                    farm_data = row[0]
                    # Cache in Redis for 1 hour
                    if r:
                        try:
                            r.setex(f"farm:{clean_user.lower()}", 3600, json.dumps(farm_data))
                        except Exception:
                            pass
                    return farm_data
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Load Farm Error] {e}\n")

    # 3. Fallback to Local JSON
    for pattern in [f"savegame_{clean_user}.json", f"savegame_{clean_user.lower()}.json", f"saves/{clean_user.lower()}.json"]:
        p = os.path.join(OFFLINE_DIR, pattern)
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    farm_data = json.load(f)
                    return farm_data
            except Exception:
                pass

    return None


def db_save_farm(username, farm_data):
    """Save player farm to Redis, PostgreSQL, and JSON."""
    if not username or not farm_data:
        return False
    clean_user = username.strip()
    farm_data = sanitize_null_bytes(farm_data)
    identity = str(farm_data.get("owner_id") or farm_data.get("identity") or "0xc200")

    # 1. Save to Redis (instant cache)
    r = get_redis_connection()
    if r:
        try:
            r.setex(f"farm:{clean_user.lower()}", 3600, json.dumps(farm_data))
        except Exception:
            pass

    # 2. Save to PostgreSQL (permanent persistence)
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO player_saves (username, identity, data, updated_at)
                    VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (username) DO UPDATE SET
                        identity = EXCLUDED.identity,
                        data = EXCLUDED.data,
                        updated_at = NOW();
                """, (clean_user, identity, Json(farm_data)))
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Save Farm Error] {e}\n")

    # 3. Dual-write to Local JSON
    try:
        p = os.path.join(OFFLINE_DIR, f"savegame_{clean_user}.json")
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(farm_data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception as e:
        sys.stdout.write(f"⚠️ [JSON Save Farm Error] {e}\n")
    return True


# ==============================================================================
# REDIS SESSION & CACHING
# ==============================================================================

def db_set_session(token, username, expire_seconds=86400*30):
    """Cache active session in Redis."""
    r = get_redis_connection()
    if r:
        try:
            r.setex(f"session:{token[:64]}", expire_seconds, username)
        except Exception:
            pass


def db_get_session(token):
    """Retrieve username for session token from Redis."""
    r = get_redis_connection()
    if r:
        try:
            val = r.get(f"session:{token[:64]}")
            return val.decode("utf-8") if val else None
        except Exception:
            pass
    return None


# ==============================================================================
# SHARED WORLD STATE (friend links, chat history, refresh tokens): small JSON documents
# ==============================================================================

def _world_file(key):
    return os.path.join(OFFLINE_DIR, f"world_{re.sub(r'[^a-z0-9_]', '_', key.lower())}.json")


def db_load_world(key, default=None):
    """Load a shared JSON document: PostgreSQL first, then the local file."""
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM world_state WHERE key = %s;", (key,))
                row = cur.fetchone()
                if row and row[0] is not None:
                    return row[0]
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Load World Error] {e}\n")
    try:
        with open(_world_file(key), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def db_save_world(key, data):
    """Save a shared JSON document to PostgreSQL and (atomically) to the local file."""
    data = sanitize_null_bytes(data)
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO world_state (key, data, updated_at) VALUES (%s, %s, NOW())
                    ON CONFLICT (key) DO UPDATE SET data = EXCLUDED.data, updated_at = NOW();
                """, (key, Json(data)))
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Save World Error] {e}\n")
    try:
        path = _world_file(key)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        sys.stdout.write(f"⚠️ [JSON Save World Error] {e}\n")
    return True
