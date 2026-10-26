#!/usr/bin/env python3
"""
Farmer Reborn - Database & Cache Manager (PostgreSQL + Redis + JSON Fallback)
- Connects to PostgreSQL & Redis within Dokploy internal Docker network.
- Automatically creates tables (users, player_saves).
- Seamless zero-downtime fallback to local JSON files if DB is unreachable.
- Automatic migration from JSON files to PostgreSQL on initial connection.
- Dual-write redundancy: saves to PostgreSQL and keeps offline_data JSON in sync.
"""

import os
import sys
import json
import time
import re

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
            # Test connection health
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
    sys.stdout.write("🔌 [DB] Veritabanı ve önbellek servisleri kontrol ediliyor...\n")

    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        username VARCHAR(64) PRIMARY KEY,
                        password_hash VARCHAR(128) NOT NULL,
                        identity VARCHAR(128) NOT NULL,
                        player_id BIGINT NOT NULL,
                        created_at BIGINT NOT NULL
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
            sys.stdout.write("✅ [PostgreSQL] Bağlantı başarılı ve tablolar hazır!\n")
            migrate_json_to_postgres(conn)
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Init Error] {e}\n")
            is_postgres_active = False
    else:
        sys.stdout.write("📁 [PostgreSQL] Ulaşılamadı. Yerel JSON dosya depolaması aktif.\n")

    r = get_redis_connection()
    if r:
        sys.stdout.write("⚡ [Redis] Bağlantı başarılı! Hızlı oturum önbelleği devrede.\n")
    else:
        sys.stdout.write("📁 [Redis] Ulaşılamadı. Bellek içi oturum depolaması aktif.\n")


def migrate_json_to_postgres(conn):
    """Migrate local offline_data JSON files to PostgreSQL if tables are empty."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users;")
            count = cur.fetchone()[0]
            if count == 0 and os.path.exists(USERS_FILE):
                sys.stdout.write("📦 [Migration] JSON kullanıcıları PostgreSQL'e aktarılıyor...\n")
                with open(USERS_FILE, "r", encoding="utf-8") as f:
                    users = json.load(f)
                for u_key, u in users.items():
                    cur.execute("""
                        INSERT INTO users (username, password_hash, identity, player_id, created_at)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (username) DO NOTHING;
                    """, (u["username"], u["password_hash"], u["identity"], u["player_id"], u["created_at"]))

                # Also migrate saves
                if os.path.exists(SAVES_DIR):
                    for fname in os.listdir(SAVES_DIR):
                        if fname.endswith(".json"):
                            uname = fname[:-5]
                            fpath = os.path.join(SAVES_DIR, fname)
                            try:
                                with open(fpath, "r", encoding="utf-8") as sf:
                                    sdata = json.load(sf)
                                    ident = sdata.get("identity", "0xc200")
                                    cur.execute("""
                                        INSERT INTO player_saves (username, identity, data, updated_at)
                                        VALUES (%s, %s, %s, NOW())
                                        ON CONFLICT (username) DO UPDATE SET data = EXCLUDED.data, updated_at = NOW();
                                    """, (sdata.get("nickname", uname), ident, Json(sdata)))
                            except Exception as se:
                                sys.stdout.write(f"⚠️ Save migration error {fname}: {se}\n")
                sys.stdout.write("🎉 [Migration] Aktarım başarıyla tamamlandı!\n")
    except Exception as e:
        sys.stdout.write(f"⚠️ [Migration Error] {e}\n")


# ==============================================================================
# USER OPERATIONS
# ==============================================================================

def db_load_users():
    """Load all users from PostgreSQL or fallback to JSON."""
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT username, password_hash, identity, player_id, created_at FROM users;")
                rows = cur.fetchall()
                users = {}
                for r in rows:
                    users[r[0].lower()] = {
                        "username": r[0],
                        "password_hash": r[1],
                        "identity": r[2],
                        "player_id": r[3],
                        "created_at": r[4]
                    }
                return users
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Load Users Error] {e}\n")

    # Fallback to JSON
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def db_save_user(user_record):
    """Save user record to PostgreSQL and JSON."""
    username = user_record["username"]
    user_key = username.lower()

    # 1. Save to PostgreSQL
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO users (username, password_hash, identity, player_id, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (username) DO UPDATE SET
                        password_hash = EXCLUDED.password_hash,
                        identity = EXCLUDED.identity,
                        player_id = EXCLUDED.player_id;
                """, (
                    username,
                    user_record["password_hash"],
                    user_record["identity"],
                    user_record["player_id"],
                    user_record["created_at"]
                ))
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Save User Error] {e}\n")

    # 2. Dual-write to JSON
    try:
        users = {}
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = json.load(f)
        users[user_key] = user_record
        temp = USERS_FILE + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2, ensure_ascii=False)
        os.replace(temp, USERS_FILE)
    except Exception as e:
        sys.stdout.write(f"⚠️ [JSON Save User Error] {e}\n")


# ==============================================================================
# FARM SAVE OPERATIONS
# ==============================================================================

def db_load_farm(username):
    """Load player farm from PostgreSQL or fallback to JSON."""
    clean_user = re.sub(r'[^a-zA-Z0-9_]', '', username.lower())

    # 1. Try PostgreSQL
    conn = get_pg_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM player_saves WHERE LOWER(username) = LOWER(%s) OR LOWER(username) = LOWER(%s);", (clean_user, username))
                row = cur.fetchone()
                if row and row[0]:
                    return row[0]
        except Exception as e:
            sys.stdout.write(f"⚠️ [PostgreSQL Load Farm Error] {e}\n")

    # 2. Try JSON
    save_path = os.path.join(SAVES_DIR, f"{clean_user}.json")
    if os.path.exists(save_path):
        try:
            with open(save_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    # Fallback to savegame.json or noxaren.json ONLY for Noxaren
    if clean_user == "noxaren":
        for fb in ["savegame.json", "saves/noxaren.json", "savegame_Noxaren.json"]:
            fb_path = os.path.join(OFFLINE_DIR, fb)
            if os.path.exists(fb_path):
                try:
                    with open(fb_path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception:
                    pass

    return None


def sanitize_null_bytes(obj):
    """Recursively sanitize string NUL bytes to avoid PostgreSQL string literal errors."""
    if isinstance(obj, str):
        return obj.replace("\x00", "").replace("\u0000", "")
    elif isinstance(obj, list):
        return [sanitize_null_bytes(item) for item in obj]
    elif isinstance(obj, dict):
        return {sanitize_null_bytes(k): sanitize_null_bytes(v) for k, v in obj.items()}
    return obj

def db_save_farm(username, farm_data):
    """Save player farm to PostgreSQL and JSON."""
    clean_user = re.sub(r'[^a-zA-Z0-9_]', '', username.lower())
    farm_data = sanitize_null_bytes(farm_data)
    identity = farm_data.get("identity", "0xc200")
    nick = farm_data.get("nickname", username)
    if nick:
        nick = nick.replace("\x00", "").replace("\u0000", "").strip()

    # 1. Save to PostgreSQL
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

    # 2. Dual-write to JSON
    try:
        save_path = os.path.join(SAVES_DIR, f"{clean_user}.json")
        temp_path = save_path + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(farm_data, f, indent=2, ensure_ascii=False)
        os.replace(temp_path, save_path)
    except Exception as e:
        sys.stdout.write(f"⚠️ [JSON Save Farm Error] {e}\n")


# ==============================================================================
# REDIS SESSION & CACHING
# ==============================================================================

def redis_set_session(token, username, expire_seconds=86400*30):
    """Cache active session in Redis."""
    r = get_redis_connection()
    if r:
        try:
            r.setex(f"session:{token[:32]}", expire_seconds, username)
        except Exception:
            pass


def redis_get_session(token):
    """Retrieve username for session token from Redis."""
    r = get_redis_connection()
    if r:
        try:
            val = r.get(f"session:{token[:32]}")
            return val.decode("utf-8") if val else None
        except Exception:
            pass
    return None
