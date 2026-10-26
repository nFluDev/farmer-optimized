#!/usr/bin/env python3
"""
Farmer Reborn - Dedicated Standalone Private Server ("Yol 2")
- 100% Isolated, Local VDS Server - Zero external dependencies or remote connections.
- Full In-Memory & Persistent On-Disk Multi-User System (users.json + isolated saves/<user>.json).
- Standalone Register & Login with SHA-256 hashing & RFC 7519 HMAC-SHA256 JWT tokens.
- RFC 6455 WebSocket Server handling SpacetimeDB protocol, binary handshake & ping/pong keepalives.
- SpacetimeDB SQL Interceptor serving 14+ game config tables, player farms, and 5x Boosted Wheel of Fortune.
- Real-time live economy APIs (+Altın, +Para, Backup, Restore).
- High-performance ThreadingHTTPServer with HTTP 206 Range & .unityweb gzip/brotli support.
"""

import http.server
import os
import sys
import socket
import select
import json
import time
import base64
import hashlib
import hmac
import uuid
import re
import copy
import collections
import struct
from urllib.parse import urlparse, parse_qs
import db_manager

# Global in-memory log buffer for /api/offline/logs
LOG_BUFFER = collections.deque(maxlen=300)

PORT = int(os.environ.get('PORT', 5555))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GAME_DIR = os.path.join(BASE_DIR, "game")
OFFLINE_DIR = os.path.join(BASE_DIR, "offline_data")
SAVES_DIR = os.path.join(OFFLINE_DIR, "saves")
USERS_FILE = os.path.join(OFFLINE_DIR, "users.json")
JWT_SECRET = b"farmer_reborn_vds_private_key_2026_super_secure"

# SpacetimeDB Server Identity & Verified Handshake Template Token
SPACETIME_SERVER_IDENTITY = "0xc200c40f45cc0c8e8d1903ecc65e0556fcfd34294e5e320a13a80c6ecd9a7a50"
SPACETIME_TEMPLATE_TOKEN = "eyJ0eXAiOiJKV1QiLCJhbGciOiJFUzI1NiJ9.eyJoZXhfaWRlbnRpdHkiOiJjMjAwYzQwZjQ1Y2MwYzhlOGQxOTAzZWNjNjVlMDU1NmZjZmQzNDI5NGU1ZTMyMGExM2E4MGM2ZWNkOWE3YTUwIiwic3ViIjoiNGNmMGE2MjUtZmViYi00MWJkLWJkMzItNjU4YjMzYjcyNDZkIiwiaXNzIjoibG9jYWxob3N0IiwiYXVkIjpbInNwYWNldGltZWRiIl0sImlhdCI6MTc5Mjk1Mjk2NywiZXhwIjpudWxsfQ.kQxuY1BGlgfl13xvTSkenPCAT7wGQ21r6brQuSOo6CnxtJVrgR5MMY_V2zIX3wVXJtAh2HOWlrzvFlCz0eSETA"

os.makedirs(OFFLINE_DIR, exist_ok=True)
os.makedirs(SAVES_DIR, exist_ok=True)

# Cache for config tables
CONFIG_CACHE = {}

# ==============================================================================
# 1. USER & ACCOUNT MANAGEMENT
# ==============================================================================

def load_users():
    """Load all registered users from database (PostgreSQL) or fallback to disk."""
    return db_manager.db_load_users()

def save_users(users_dict):
    """Save registered users to database (PostgreSQL) and disk atomically."""
    for u in users_dict.values():
        db_manager.db_save_user(u)

def hash_password(password, salt="farmer_reborn_salt"):
    """Hash password using salted SHA-256."""
    return hashlib.sha256(f"{salt}_{password}".encode("utf-8")).hexdigest()

def base64url_encode(data: bytes) -> str:
    """Base64 URL-safe encode without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("utf-8")

def create_jwt_token(username, identity=SPACETIME_SERVER_IDENTITY):
    """Generate RFC 7519 HMAC-SHA256 JWT Token for SpacetimeDB & Unity auth."""
    hex_clean = identity[2:] if identity.startswith("0x") else identity
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {
        "hex_identity": hex_clean,
        "sub": f"farmer-{username.lower()}",
        "preferred_username": username,
        "name": username,
        "iss": "localhost",
        "aud": ["spacetimedb"],
        "iat": int(time.time()),
        "exp": int(time.time()) + 86400 * 365 # 1 year validity
    }
    h_b64 = base64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = base64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    msg = f"{h_b64}.{p_b64}".encode("utf-8")
    sig = base64url_encode(hmac.new(JWT_SECRET, msg, hashlib.sha256).digest())
    return f"{h_b64}.{p_b64}.{sig}"

# Ensure default users exist
def init_default_accounts():
    users = load_users()
    changed = False
    
    if "noxaren" not in users:
        users["noxaren"] = {
            "username": "Noxaren",
            "password_hash": hash_password("123456"),
            "identity": SPACETIME_SERVER_IDENTITY,
            "player_id": 28751,
            "created_at": 1792870813
        }
        changed = True
    elif users["noxaren"].get("identity") != SPACETIME_SERVER_IDENTITY:
        users["noxaren"]["identity"] = SPACETIME_SERVER_IDENTITY
        changed = True
        
    if "ciftcimehmet" not in users:
        users["ciftcimehmet"] = {
            "username": "CiftciMehmet",
            "password_hash": hash_password("123456"),
            "identity": SPACETIME_SERVER_IDENTITY,
            "player_id": 10002,
            "created_at": int(time.time())
        }
        changed = True
    elif users["ciftcimehmet"].get("identity") != SPACETIME_SERVER_IDENTITY:
        users["ciftcimehmet"]["identity"] = SPACETIME_SERVER_IDENTITY
        changed = True

    if changed:
        save_users(users)

# ==============================================================================
# 2. FARM SAVE FILE GENERATOR & STORAGE
# ==============================================================================

def get_user_save_path(username):
    """Return file path for a user's isolated farm save."""
    clean_name = re.sub(r'[^a-zA-Z0-9_]', '', username.lower())
    return os.path.join(SAVES_DIR, f"{clean_name}.json")

def create_starter_farm(username, identity, player_id):
    """Create a brand new starter farm for a registered user (Normal vanilla start)."""
    now_micros = int(time.time() * 1_000_000)
    now_millis = int(time.time() * 1_000)

    # 6 classic Goodgame Farmer starter plots (3 wheat seeded, 3 plowed)
    starter_tiles = [
        # [id, [identity], row, col, object_id, object_type, rotation, finish_time, fertilizer_state, crop_id, field_state, expansion_level, has_magic_dust, additional_data, size_row, size_col]
        [player_id * 1000 + 0, [identity], 26, 6, 1, [0, []], 0, now_millis + 1800000, [0, []], 1017, [2, []], 0, False, "", 1, 1],
        [player_id * 1000 + 1, [identity], 2, 10, 1, [0, []], 0, now_millis + 1800000, [0, []], 1017, [2, []], 0, False, "", 1, 1],
        [player_id * 1000 + 2, [identity], 10, 6, 1, [0, []], 0, now_millis + 1800000, [0, []], 1017, [2, []], 0, False, "", 1, 1],
        [player_id * 1000 + 3, [identity], 2, 14, 1, [0, []], 0, 0, [0, []], 0, [1, []], 0, False, "", 1, 1],
        [player_id * 1000 + 4, [identity], 2, 18, 1, [0, []], 0, 0, [0, []], 0, [1, []], 0, False, "", 1, 1],
        [player_id * 1000 + 5, [identity], 2, 22, 1, [0, []], 0, 0, [0, []], 0, [1, []], 0, False, "", 1, 1],
    ]

    save = {
        "nickname": username,
        "identity": identity,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "player": [{
            "schema": {"elements": []},
            "rows": [[
                [identity], player_id, username,
                2500,  # money (2,500 Para)
                20,    # gold (20 Altın)
                0,     # xp (0 XP)
                1,     # level (1)
                False, # online
                1,     # rank (1)
                20,    # farm_size (20 tarla sınırı)
                1,     # background_id (1)
                False, # has_bought_gold
                True,  # status_visible
                0,     # friend_count
                0,     # gifts_sent
                0,     # gifts_received
                7,     # language (7 = TR)
                [now_micros], # last_seen_at
                [now_micros], # created_at
                True   # tutorial_done
            ]]
        }],
        "player_character": [{
            "schema": {"elements": []},
            "rows": [[
                [identity], [0, []], 0, 2000, 0, 3000, 0, 4000, 0, 5000, 0, 6000, 0, 7000, 0
            ]]
        }],
        "farm_tile": [{
            "schema": {"elements": []},
            "rows": starter_tiles
        }],
        "stall_animal": [{
            "schema": {"elements": []},
            "rows": []
        }],
        "achievement": [{
            "schema": {"elements": []},
            "rows": []
        }]
    }

    # Save to database (PostgreSQL) and disk
    save_user_farm(username, save)
    return save

def load_user_farm(username):
    """Load user save from database (PostgreSQL) or fallback to disk."""
    return db_manager.db_load_farm(username)

def save_user_farm(username, save_data):
    """Save player farm data to database (PostgreSQL) and disk."""
    db_manager.db_save_farm(username, save_data)

# ==============================================================================
# 3. SPACETIMEDB SQL RESPONSE FORMATTER
# ==============================================================================

def dicts_to_spacetimedb_sql(items):
    """Convert an array of Python dicts to SpacetimeDB SQL schema+rows structure."""
    if not items:
        return [{"schema": {"elements": []}, "rows": [], "total_duration_micros": 50, "stats": {"rows_inserted": 0, "rows_deleted": 0, "rows_updated": 0}}]
    sample = items[0]
    elements = []
    for k, v in sample.items():
        if isinstance(v, str):
            t = {"String": []}
        elif isinstance(v, bool):
            t = {"Bool": []}
        elif isinstance(v, float):
            t = {"F64": []}
        else:
            t = {"I64": []}
        elements.append({"name": {"some": k}, "algebraic_type": t})
    
    rows = []
    for item in items:
        rows.append([item.get(k) for k in sample.keys()])
        
    return [{"schema": {"elements": elements}, "rows": rows, "total_duration_micros": 85, "stats": {"rows_inserted": 0, "rows_deleted": 0, "rows_updated": 0}}]

def handle_private_sql(sql_str, active_username="Noxaren"):
    """Handle all SpacetimeDB SQL queries entirely from local disk."""
    sql_clean = sql_str.lower().strip()
    
    # 🎡 5X Boosted Wheel Tables
    if "gold_wheel_reward" in sql_clean:
        fpath = os.path.join(OFFLINE_DIR, "gold_wheel_reward_sql.json")
        if os.path.exists(fpath):
            with open(fpath, "r", encoding="utf-8") as f:
                return json.load(f)

    if "money_wheel_reward" in sql_clean:
        fpath = os.path.join(OFFLINE_DIR, "money_wheel_reward_sql.json")
        if os.path.exists(fpath):
            with open(fpath, "r", encoding="utf-8") as f:
                return json.load(f)

    # Config Tables with full schema
    for cfg in ["achievement_config", "background_config"]:
        if cfg in sql_clean:
            fpath = os.path.join(OFFLINE_DIR, f"{cfg}.json")
            if os.path.exists(fpath):
                with open(fpath, "r", encoding="utf-8") as f:
                    return json.load(f)

    # Config Tables with object arrays
    for cfg in ["crop_config", "tree_config", "animal_config", "decoration_config", "village_npc", "village_project", "village_state"]:
        if cfg in sql_clean:
            if cfg in CONFIG_CACHE:
                return CONFIG_CACHE[cfg]
            fpath = os.path.join(OFFLINE_DIR, f"{cfg}.json")
            if os.path.exists(fpath):
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    formatted = dicts_to_spacetimedb_sql(data)
                    CONFIG_CACHE[cfg] = formatted
                    return formatted

    # Player-specific Farm Tables
    user_save = load_user_farm(active_username)
    if user_save:
        # Guarantee identity always matches SPACETIME_SERVER_IDENTITY so client queries never fail
        if "player" in user_save and user_save["player"] and "rows" in user_save["player"][0]:
            for row in user_save["player"][0]["rows"]:
                if len(row) > 0:
                    row[0] = [SPACETIME_SERVER_IDENTITY]
        if "player_character" in user_save and user_save["player_character"]:
            for row in user_save["player_character"][0].get("rows", []):
                if len(row) > 0:
                    row[0] = [SPACETIME_SERVER_IDENTITY]
        if "farm_tile" in user_save and user_save["farm_tile"]:
            for row in user_save["farm_tile"][0].get("rows", []):
                if len(row) > 1:
                    row[1] = [SPACETIME_SERVER_IDENTITY]
        if "stall_animal" in user_save and user_save["stall_animal"]:
            for row in user_save["stall_animal"][0].get("rows", []):
                if len(row) > 1:
                    row[1] = [SPACETIME_SERVER_IDENTITY]
        if "achievement" in user_save and user_save["achievement"]:
            for row in user_save["achievement"][0].get("rows", []):
                if len(row) > 1:
                    row[1] = [SPACETIME_SERVER_IDENTITY]

        if "from player_character" in sql_clean:
            return user_save.get("player_character", [])
        if "from farm_tile" in sql_clean:
            return user_save.get("farm_tile", [])
        if "from stall_animal" in sql_clean:
            return user_save.get("stall_animal", [])
        if "from achievement" in sql_clean and "config" not in sql_clean:
            return user_save.get("achievement", [])
        if "from player" in sql_clean and "character" not in sql_clean:
            return user_save.get("player", [])

    return [{"schema": {"elements": []}, "rows": [], "total_duration_micros": 50, "stats": {"rows_inserted": 0, "rows_deleted": 0, "rows_updated": 0}}]

# ==============================================================================
# 3.1 BSATN ROW SERIALIZER FOR SPACETIMEDB V2
# ==============================================================================

def serialize_player_row(identity_hex, player_id, nickname, money, gold, xp, level, rank=1, farm_size=20, bg_id=1):
    """Serialize a player row into SpacetimeDB v2 BSATN binary format."""
    clean_id = (identity_hex[2:] if identity_hex.startswith("0x") else identity_hex).lower().ljust(64, '0')[:64]
    id_bytes = bytes.fromhex(clean_id)[::-1]
    
    nick_bytes = nickname.encode("utf-8")
    nick_len = len(nick_bytes)
    now_micros = int(time.time() * 1_000_000)
    
    row = bytearray()
    row.extend(id_bytes)                     # 32 bytes Identity (LE)
    row.extend(struct.pack("<Q", player_id)) # 8 bytes U64
    row.extend(struct.pack("<I", nick_len))  # 4 bytes String length
    row.extend(nick_bytes)                   # String UTF-8 bytes
    row.extend(struct.pack("<q", money))     # 8 bytes I64
    row.extend(struct.pack("<q", gold))      # 8 bytes I64
    row.extend(struct.pack("<q", xp))        # 8 bytes I64
    row.extend(struct.pack("<I", level))     # 4 bytes U32
    row.extend(struct.pack("<B", 0))         # 1 byte online (Bool)
    row.extend(struct.pack("<B", rank))      # 1 byte rank (U8)
    row.extend(struct.pack("<B", farm_size)) # 1 byte farm_size (U8)
    row.extend(struct.pack("<B", bg_id))     # 1 byte background_id (U8)
    row.extend(struct.pack("<?", False))     # 1 byte has_bought_gold (Bool)
    row.extend(struct.pack("<?", True))      # 1 byte status_visible (Bool)
    row.extend(struct.pack("<I", 0))         # 4 bytes friend_count (U32)
    row.extend(struct.pack("<i", 0))         # 4 bytes gifts_sent (I32)
    row.extend(struct.pack("<i", 0))         # 4 bytes gifts_received (I32)
    row.extend(struct.pack("<B", 7))         # 1 byte language (U8, 7 = Turkish)
    row.extend(struct.pack("<q", now_micros))# 8 bytes last_seen_at (I64)
    row.extend(struct.pack("<q", now_micros))# 8 bytes created_at (I64)
    row.extend(struct.pack("<?", True))      # 1 byte tutorial_done (Bool)
    return bytes(row)

def serialize_player_character_row(identity_hex, character_row=None):
    """Serialize a player_character row into SpacetimeDB v2 BSATN binary format."""
    clean_id = (identity_hex[2:] if identity_hex.startswith("0x") else identity_hex).lower().ljust(64, '0')[:64]
    id_bytes = bytes.fromhex(clean_id)[::-1]
    
    gender_id = 0
    gender_var = 0
    skin_id = 2000
    skin_var = 0
    hat_id = 3000
    hat_var = 0
    hair_id = 4000
    hair_var = 0
    tshirt_id = 5000
    tshirt_var = 0
    pants_id = 6000
    pants_var = 0
    shoe_id = 7000
    shoe_var = 0

    if character_row and len(character_row) >= 15:
        try:
            g_val = character_row[1]
            gender_id = int(g_val[0]) if isinstance(g_val, list) else int(g_val)
            gender_var = int(character_row[2])
            skin_id = int(character_row[3])
            skin_var = int(character_row[4])
            hat_id = int(character_row[5])
            hat_var = int(character_row[6])
            hair_id = int(character_row[7])
            hair_var = int(character_row[8])
            tshirt_id = int(character_row[9])
            tshirt_var = int(character_row[10])
            pants_id = int(character_row[11])
            pants_var = int(character_row[12])
            shoe_id = int(character_row[13])
            shoe_var = int(character_row[14])
        except Exception:
            pass
    
    row = bytearray()
    row.extend(id_bytes)                    # 32 bytes Identity (LE)
    row.append(gender_id)                   # gender_id: male (tag 0)
    row.append(gender_var)                  # gender_variant (U8)
    row.extend(struct.pack("<H", skin_id))  # skin_id (U16)
    row.append(skin_var)                    # skin_variant (U8)
    row.extend(struct.pack("<H", hat_id))   # hat_id (U16)
    row.append(hat_var)                     # hat_variant (U8)
    row.extend(struct.pack("<H", hair_id))  # hair_id (U16)
    row.append(hair_var)                    # hair_variant (U8)
    row.extend(struct.pack("<H", tshirt_id))# tshirt_id (U16)
    row.append(tshirt_var)                  # tshirt_variant (U8)
    row.extend(struct.pack("<H", pants_id)) # pants_id (U16)
    row.append(pants_var)                   # pants_variant (U8)
    row.extend(struct.pack("<H", shoe_id))  # shoe_id (U16)
    row.append(shoe_var)                    # shoe_variant (U8)
    return bytes(row)

def serialize_farm_tile_row(tile, identity_hex):
    """Serialize a farm_tile row into SpacetimeDB v2 BSATN binary format (68 bytes for standard plots)."""
    clean_id = (identity_hex[2:] if identity_hex.startswith("0x") else identity_hex).lower().ljust(64, '0')[:64]
    id_bytes = bytes.fromhex(clean_id)[::-1]
    
    t_id = int(tile[0])
    row = int(tile[2])
    col = int(tile[3])
    obj_id = int(tile[4])
    
    obj_type_val = tile[5]
    if isinstance(obj_type_val, list):
        obj_type = int(obj_type_val[0]) if len(obj_type_val) > 0 else 0
    else:
        obj_type = int(obj_type_val) if obj_type_val is not None else 0
        
    rotation = int(tile[6])
    finish_time = int(tile[7])
    
    fert_val = tile[8]
    if isinstance(fert_val, list):
        fert = int(fert_val[0]) if len(fert_val) > 0 else 0
    else:
        fert = int(fert_val) if fert_val is not None else 0
        
    crop_id = int(tile[9])
    
    state_val = tile[10]
    if isinstance(state_val, list):
        field_state = int(state_val[0]) if len(state_val) > 0 else 0
    else:
        field_state = int(state_val) if state_val is not None else 0
        
    exp_lvl = int(tile[11])
    magic = bool(tile[12])
    add_data = (tile[13] if isinstance(tile[13], str) else "").encode("utf-8")
    sz_r = int(tile[14]) if len(tile) > 14 else 1
    sz_c = int(tile[15]) if len(tile) > 15 else 1
    
    b = bytearray()
    b.extend(struct.pack("<Q", t_id))
    b.extend(id_bytes)
    b.extend(struct.pack("<H", row))
    b.extend(struct.pack("<H", col))
    b.extend(struct.pack("<H", obj_id))
    b.extend(struct.pack("<B", obj_type))
    b.extend(struct.pack("<B", rotation))
    b.extend(struct.pack("<Q", finish_time))
    b.extend(struct.pack("<B", fert))
    b.extend(struct.pack("<H", crop_id))
    b.extend(struct.pack("<B", field_state))
    b.extend(struct.pack("<B", exp_lvl))
    b.extend(struct.pack("<?", magic))
    b.extend(struct.pack("<I", len(add_data)))
    b.extend(add_data)
    b.extend(struct.pack("<B", sz_r))
    b.extend(struct.pack("<B", sz_c))
    return bytes(b)

def serialize_stall_animal_row(animal, identity_hex):
    """Serialize a stall_animal row into SpacetimeDB v2 BSATN binary format (62 bytes)."""
    clean_id = (identity_hex[2:] if identity_hex.startswith("0x") else identity_hex).lower().ljust(64, '0')[:64]
    id_bytes = bytes.fromhex(clean_id)[::-1]
    
    a_id = int(animal[0])
    stall_tile_id = int(animal[1])
    animal_id = int(animal[3])
    rotation = int(animal[4])
    finish_time = int(animal[5])
    feed_val = animal[6]
    if isinstance(feed_val, list):
        feed_state = int(feed_val[0]) if len(feed_val) > 0 else 0
    else:
        feed_state = int(feed_val) if feed_val is not None else 0
    has_magic = bool(animal[7])
    slot_index = int(animal[8]) if len(animal) > 8 else 0
    
    b = bytearray()
    b.extend(struct.pack("<Q", a_id))
    b.extend(struct.pack("<Q", stall_tile_id))
    b.extend(id_bytes)
    b.extend(struct.pack("<H", animal_id))
    b.extend(struct.pack("<B", rotation))
    b.extend(struct.pack("<Q", finish_time))
    b.extend(struct.pack("<B", feed_state))
    b.extend(struct.pack("<?", has_magic))
    b.extend(struct.pack("<B", slot_index))
    return bytes(b)

def serialize_crop_config_row(c):
    """Serialize crop_config row into SpacetimeDB BSATN (36 bytes for standard rows)."""
    cid = int(c.get("crop_id", 0))
    name = (c.get("name_key") or "").encode("utf-8")
    cost_m = int(c.get("cost_money", 0))
    grow_t = int(c.get("grow_time_minutes", 0))
    harv_m = int(c.get("harvest_money", 0))
    harv_xp = int(c.get("harvest_xp", 0))
    req_lvl = int(c.get("required_level", 0))
    cat = int(c.get("category", 0))
    evt = int(c.get("event_type", 0))
    cost_g = int(c.get("cost_gold", 0))
    pack_sz = int(c.get("pack_size", 0))
    
    b = bytearray()
    b.extend(struct.pack("<H", cid))
    b.extend(struct.pack("<I", len(name)) + name)
    b.extend(struct.pack("<i", cost_m))
    b.extend(struct.pack("<i", grow_t))
    b.extend(struct.pack("<i", harv_m))
    b.extend(struct.pack("<i", harv_xp))
    b.extend(struct.pack("<H", req_lvl))
    b.extend(struct.pack("<B", cat))
    b.extend(struct.pack("<B", evt))
    b.extend(struct.pack("<i", cost_g))
    b.extend(struct.pack("<H", pack_sz))
    return bytes(b)

def serialize_tree_config_row(t):
    """Serialize tree_config row into SpacetimeDB BSATN (37 bytes for standard rows)."""
    tid = int(t.get("tree_id", 0))
    name = (t.get("name_key") or "").encode("utf-8")
    cost_m = int(t.get("cost_money", 0))
    cost_g = int(t.get("cost_gold", 0))
    grow_t = int(t.get("grow_time_minutes", 0))
    harv_m = int(t.get("harvest_money", 0))
    harv_xp = int(t.get("harvest_xp", 0))
    req_lvl = int(t.get("required_level", 0))
    evt = int(t.get("event_type", 0))
    sz_r = int(t.get("size_row", 2))
    sz_c = int(t.get("size_col", 2))
    fp_r = int(t.get("footprint_rows", 2))
    fp_c = int(t.get("footprint_cols", 2))
    
    b = bytearray()
    b.extend(struct.pack("<H", tid))
    b.extend(struct.pack("<I", len(name)) + name)
    b.extend(struct.pack("<i", cost_m))
    b.extend(struct.pack("<i", cost_g))
    b.extend(struct.pack("<i", grow_t))
    b.extend(struct.pack("<i", harv_m))
    b.extend(struct.pack("<i", harv_xp))
    b.extend(struct.pack("<H", req_lvl))
    b.extend(struct.pack("<B", evt))
    b.extend(struct.pack("<B", sz_r))
    b.extend(struct.pack("<B", sz_c))
    b.extend(struct.pack("<B", fp_r))
    b.extend(struct.pack("<B", fp_c))
    return bytes(b)

def serialize_animal_config_row(a):
    """Serialize animal_config row into SpacetimeDB BSATN (37 bytes for standard rows)."""
    aid = int(a.get("animal_id", 0))
    name = (a.get("name_key") or "").encode("utf-8")
    cost_m = int(a.get("cost_money", 0))
    cost_g = int(a.get("cost_gold", 0))
    grow_t = int(a.get("grow_time_minutes", 0))
    harv_m = int(a.get("harvest_money", 0))
    harv_xp = int(a.get("harvest_xp", 0))
    req_lvl = int(a.get("required_level", 0))
    evt = int(a.get("event_type", 0))
    sz_r = int(a.get("size_row", 2))
    sz_c = int(a.get("size_col", 2))
    fp_r = int(a.get("footprint_rows", 2))
    fp_c = int(a.get("footprint_cols", 2))
    
    b = bytearray()
    b.extend(struct.pack("<H", aid))
    b.extend(struct.pack("<I", len(name)) + name)
    b.extend(struct.pack("<i", cost_m))
    b.extend(struct.pack("<i", cost_g))
    b.extend(struct.pack("<i", grow_t))
    b.extend(struct.pack("<i", harv_m))
    b.extend(struct.pack("<i", harv_xp))
    b.extend(struct.pack("<H", req_lvl))
    b.extend(struct.pack("<B", evt))
    b.extend(struct.pack("<B", sz_r))
    b.extend(struct.pack("<B", sz_c))
    b.extend(struct.pack("<B", fp_r))
    b.extend(struct.pack("<B", fp_c))
    return bytes(b)

def serialize_decoration_config_row(d):
    """Serialize decoration_config row into SpacetimeDB BSATN (33 bytes for standard rows)."""
    did = int(d.get("decoration_id", 0))
    name = (d.get("name_key") or "").encode("utf-8")
    cost_m = int(d.get("cost_money", 0))
    cost_g = int(d.get("cost_gold", 0))
    xp = int(d.get("xp", 0))
    sell_p = int(d.get("sell_price", 0))
    req_lvl = int(d.get("required_level", 0))
    evt = int(d.get("event_type", 0))
    sz_r = int(d.get("size_row", 1))
    sz_c = int(d.get("size_col", 1))
    fp_r = int(d.get("footprint_rows", 1))
    fp_c = int(d.get("footprint_cols", 1))
    
    b = bytearray()
    b.extend(struct.pack("<H", did))
    b.extend(struct.pack("<I", len(name)) + name)
    b.extend(struct.pack("<i", cost_m))
    b.extend(struct.pack("<i", cost_g))
    b.extend(struct.pack("<i", xp))
    b.extend(struct.pack("<i", sell_p))
    b.extend(struct.pack("<H", req_lvl))
    b.extend(struct.pack("<B", evt))
    b.extend(struct.pack("<B", sz_r))
    b.extend(struct.pack("<B", sz_c))
    b.extend(struct.pack("<B", fp_r))
    b.extend(struct.pack("<B", fp_c))
    return bytes(b)

def serialize_gold_wheel_reward_row(r):
    """Serialize gold_wheel_reward row into SpacetimeDB BSATN (16 bytes)."""
    slot = int(r[0])
    reward_type = int(r[1][0]) if isinstance(r[1], list) else int(r[1])
    reward_amt = int(r[2])
    weight = int(r[3])
    amt_per_lvl = int(r[4])
    max_amt = int(r[5])
    return struct.pack("<BBiHi i", slot, reward_type, reward_amt, weight, amt_per_lvl, max_amt)

def serialize_money_wheel_reward_row(r):
    """Serialize money_wheel_reward row into SpacetimeDB BSATN (20 bytes)."""
    slot = int(r[0])
    reward_type = int(r[1][0]) if isinstance(r[1], list) else int(r[1])
    reward_data = int(r[2])
    reward_amt = int(r[3])
    weight = int(r[4])
    amt_per_lvl = int(r[5])
    max_amt = int(r[6])
    return struct.pack("<BBi iHi i", slot, reward_type, reward_data, reward_amt, weight, amt_per_lvl, max_amt)

def serialize_background_config_row(r):
    """Serialize background_config row into SpacetimeDB BSATN."""
    bg_id = int(r[0])
    name = (r[1] or "").encode("utf-8")
    cost_m = int(r[2])
    cost_g = int(r[3])
    unlock_type = int(r[4][0]) if isinstance(r[4], list) else int(r[4])
    return struct.pack("<B", bg_id) + struct.pack("<I", len(name)) + name + struct.pack("<iiB", cost_m, cost_g, unlock_type)

def serialize_achievement_config_row(r):
    """Serialize achievement_config row into SpacetimeDB BSATN."""
    aid = int(r[0])
    name = (r[1] or "").encode("utf-8")
    desc = (r[2] or "").encode("utf-8")
    thresholds = (r[3] or "").encode("utf-8")
    atype = int(r[4][0]) if isinstance(r[4], list) else int(r[4])
    item_ids = (r[5] or "").encode("utf-8")
    obtainable = bool(r[6])
    b = bytearray()
    b.extend(struct.pack("<H", aid))
    b.extend(struct.pack("<I", len(name)) + name)
    b.extend(struct.pack("<I", len(desc)) + desc)
    b.extend(struct.pack("<I", len(thresholds)) + thresholds)
    b.extend(struct.pack("<B", atype))
    b.extend(struct.pack("<I", len(item_ids)) + item_ids)
    b.extend(struct.pack("<?", obtainable))
    return bytes(b)

def serialize_achievement_row(ach, identity_hex):
    """Serialize achievement row into SpacetimeDB BSATN."""
    clean_id = (identity_hex[2:] if identity_hex.startswith("0x") else identity_hex).lower().ljust(64, '0')[:64]
    id_bytes = bytes.fromhex(clean_id)[::-1]
    aid = int(ach[0])
    ach_id = int(ach[2])
    count = int(ach[3])
    distinct = (ach[4] or "").encode("utf-8")
    lvl = int(ach[5]) if len(ach) > 5 else 0
    b = bytearray()
    b.extend(struct.pack("<Q", aid))
    b.extend(id_bytes)
    b.extend(struct.pack("<H", ach_id))
    b.extend(struct.pack("<i", count))
    b.extend(struct.pack("<I", len(distinct)) + distinct)
    b.extend(struct.pack("<B", lvl))
    return bytes(b)

PRE_SERIALIZED_CONFIGS = {}

def init_pre_serialized_configs():
    """Load and pre-serialize static config tables into binary BSATN for instant client delivery."""
    global PRE_SERIALIZED_CONFIGS
    try:
        with open(os.path.join(OFFLINE_DIR, "crop_config.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["crop_config"] = [serialize_crop_config_row(c) for c in json.load(f)]
        with open(os.path.join(OFFLINE_DIR, "tree_config.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["tree_config"] = [serialize_tree_config_row(t) for t in json.load(f)]
        with open(os.path.join(OFFLINE_DIR, "animal_config.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["animal_config"] = [serialize_animal_config_row(a) for a in json.load(f)]
        with open(os.path.join(OFFLINE_DIR, "decoration_config.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["decoration_config"] = [serialize_decoration_config_row(d) for d in json.load(f)]
        with open(os.path.join(OFFLINE_DIR, "gold_wheel_reward_sql.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["gold_wheel_reward"] = [serialize_gold_wheel_reward_row(r) for r in json.load(f)[0]["rows"]]
        with open(os.path.join(OFFLINE_DIR, "money_wheel_reward_sql.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["money_wheel_reward"] = [serialize_money_wheel_reward_row(r) for r in json.load(f)[0]["rows"]]
        with open(os.path.join(OFFLINE_DIR, "background_config.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["background_config"] = [serialize_background_config_row(r) for r in json.load(f)[0]["rows"]]
        with open(os.path.join(OFFLINE_DIR, "achievement_config.json"), "r", encoding="utf-8") as f:
            PRE_SERIALIZED_CONFIGS["achievement_config"] = [serialize_achievement_config_row(r) for r in json.load(f)[0]["rows"]]
        print(f"📦 [SPACETIMEDB] 8 statik konfigürasyon tablosu ({len(PRE_SERIALIZED_CONFIGS['crop_config'])} tarım, {len(PRE_SERIALIZED_CONFIGS['tree_config'])} ağaç, {len(PRE_SERIALIZED_CONFIGS['animal_config'])} hayvan, {len(PRE_SERIALIZED_CONFIGS['decoration_config'])} dekor) BSATN önbelleğe alındı.")
    except Exception as e:
        print(f"⚠️ [SPACETIMEDB] Konfigürasyon tabloları önbellekleme hatası: {e}")

# Pre-serialize static configs at import
init_pre_serialized_configs()

def build_subscribe_applied(req_id_bytes, qid_bytes, tables_data=None):
    """Build exact SpacetimeDB v2 BSATN ServerMessage::SubscribeApplied frame."""
    packet = bytearray([0x00, 0x01]) # envelope: 0x00 (uncompressed), tag: 0x01 (SubscribeApplied)
    packet.extend(req_id_bytes)
    packet.extend(qid_bytes)
    
    if not tables_data:
        packet.extend(b"\x00\x00\x00\x00")
        return bytes(packet)
        
    packet.extend(struct.pack("<I", len(tables_data))) # count of tables
    for tbl_name, rows in tables_data:
        tbl_bytes = tbl_name.encode("utf-8")
        packet.extend(struct.pack("<I", len(tbl_bytes)))
        packet.extend(tbl_bytes)
        
        # RowsData: RowSizeHint::RowOffsets (tag 0x01)
        rows_data = bytearray()
        offsets = []
        cur_off = 0
        for r in rows:
            offsets.append(cur_off)
            cur_off += len(r)
            rows_data.extend(r)
            
        packet.append(0x01) # tag: RowOffsets
        packet.extend(struct.pack("<I", len(offsets)))
        for o in offsets:
            packet.extend(struct.pack("<Q", o)) # 8-byte uint64 LE (Fixes ArgumentOutOfRangeException)
        packet.extend(struct.pack("<I", len(rows_data)))
        packet.extend(rows_data)
        
    return bytes(packet)

def build_transaction_update(qid_bytes, tables_data):
    """Build exact SpacetimeDB v2 BSATN ServerMessage::TransactionUpdate frame."""
    packet = bytearray([0x00, 0x04]) # envelope: 0x00, tag: 0x04 (TransactionUpdate)
    packet.extend(struct.pack("<I", 1)) # count of query_sets: 1
    packet.extend(qid_bytes) # query_set_id (4B)
    packet.extend(struct.pack("<I", len(tables_data))) # count of tables
    
    for tbl_name, rows in tables_data:
        tbl_bytes = tbl_name.encode("utf-8")
        packet.extend(struct.pack("<I", len(tbl_bytes)))
        packet.extend(tbl_bytes)
        
        packet.extend(struct.pack("<I", 1)) # 1 TableUpdateRows
        packet.append(0x00) # TableUpdateRows::PersistentTable (variant 0)
        
        # PersistentTableRows: inserts
        rows_data = bytearray()
        offsets = []
        cur_off = 0
        for r in rows:
            offsets.append(cur_off)
            cur_off += len(r)
            rows_data.extend(r)
            
        packet.append(0x01) # tag: RowOffsets
        packet.extend(struct.pack("<I", len(offsets)))
        for o in offsets:
            packet.extend(struct.pack("<Q", o)) # 8-byte u64 LE!
        packet.extend(struct.pack("<I", len(rows_data)))
        packet.extend(rows_data)
        
        # PersistentTableRows: deletes (empty)
        packet.append(0x01) # tag: RowOffsets
        packet.extend(struct.pack("<I", 0)) # 0 offsets
        packet.extend(struct.pack("<I", 0)) # 0 bytes
        
    return bytes(packet)

# ==============================================================================
# 4. RFC 6455 WEBSOCKET ENGINE
# ==============================================================================

def send_ws_frame(sock, opcode, payload):
    """Send an unmasked RFC 6455 WebSocket frame from server to client."""
    length = len(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length <= 125:
        header.append(length)
    elif length <= 65535:
        header.append(126)
        header.extend(length.to_bytes(2, "big"))
    else:
        header.append(127)
        header.extend(length.to_bytes(8, "big"))
    sock.sendall(header + payload)

def recv_exact(sock, n):
    """Receive exact n bytes from socket."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)

def read_ws_frame(sock):
    """Read and unmask a client RFC 6455 WebSocket frame."""
    b0_b1 = recv_exact(sock, 2)
    if not b0_b1:
        return None, None
    b0, b1 = b0_b1[0], b0_b1[1]
    fin = (b0 & 0x80) != 0
    opcode = b0 & 0x0F
    is_masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    
    if length == 126:
        len_bytes = recv_exact(sock, 2)
        if not len_bytes:
            return None, None
        length = int.from_bytes(len_bytes, "big")
    elif length == 127:
        len_bytes = recv_exact(sock, 8)
        if not len_bytes:
            return None, None
        length = int.from_bytes(len_bytes, "big")
        
    mask = recv_exact(sock, 4) if is_masked else None
    payload = recv_exact(sock, length) if length > 0 else b""
    if payload is None:
        return None, None
        
    if mask and length > 0:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload

# ==============================================================================
# 5. DEDICATED HTTP REQUEST HANDLER
# ==============================================================================

class StandalonePrivateServerHandler(http.server.SimpleHTTPRequestHandler):
    """Dedicated Standalone Private Server Request Handler."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=GAME_DIR, **kwargs)

    def translate_path(self, path):
        """Map URL paths so that /game, /game/, /game/Build/..., /root/Addressables/ map directly to GAME_DIR."""
        clean = path.split('?', 1)[0].split('#', 1)[0]
        if clean in ['/game', '/game/', '/']:
            return os.path.join(GAME_DIR, 'index.html')
        elif clean.startswith('/game/'):
            clean = '/' + clean[6:]
        elif clean.startswith('/root/Addressables/'):
            clean = '/Addressables/' + clean[19:]
            
        return super().translate_path(clean)

    def log_message(self, fmt, *args):
        msg = f"[{time.strftime('%H:%M:%S')}] {fmt % args}"
        LOG_BUFFER.append(msg)
        sys.stdout.write(msg + "\n")
        sys.stdout.flush()

    def get_auth_username(self):
        """Extract username from Authorization Bearer JWT, Cookie, query param, or Redis."""
        # 1. Authorization header
        auth = self.headers.get("Authorization", "")
        token = ""
        if auth.startswith("Bearer "):
            token = auth[7:].strip()
        
        # 2. Query parameter
        if not token and "?" in self.path:
            try:
                q = parse_qs(urlparse(self.path).query)
                token = q.get("token", [""])[0]
                if q.get("username"):
                    return q["username"][0]
            except Exception:
                pass

        # 3. Cookie header
        cookies_str = self.headers.get("Cookie", "")
        if cookies_str:
            for pair in cookies_str.split(";"):
                parts = pair.strip().split("=", 1)
                if len(parts) == 2:
                    k, v = parts[0].strip(), parts[1].strip()
                    if k == "active_user" and v:
                        return v
                    if k == "auth_token" and v and not token:
                        token = v

        if token:
            cached_name = db_manager.redis_get_session(token)
            if cached_name:
                return cached_name
            parts = token.split(".")
            if len(parts) >= 2:
                try:
                    p_b64 = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
                    payload = json.loads(base64.urlsafe_b64decode(p_b64.encode()).decode("utf-8"))
                    name = payload.get("preferred_username") or payload.get("name")
                    if name:
                        db_manager.redis_set_session(token, name)
                        return name
                except Exception:
                    pass

        # Default fallback if no session or cookie present
        return "Noxaren"

    def do_OPTIONS(self):
        """Handle CORS pre-flight requests."""
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, PUT, DELETE")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_POST(self):
        """Handle Auth, SpacetimeDB SQL, and Economy API requests."""
        path = self.path.split("?")[0]
        if path.startswith("/beta/"):
            path = path[5:]
        elif path.startswith("/game/beta/"):
            path = "/game/" + path[11:]
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length > 0 else b""
        
        # ---------------------------------------------------------
        # AUTH: Email & Code Verification Bypass (Zero Verification Required)
        # ---------------------------------------------------------
        if any(path.endswith(ep) for ep in ["/verify-email", "/confirm-email", "/send-code", "/check-email", "/email"]):
            self.send_json_response({
                "status": "ok",
                "success": True,
                "verified": True,
                "confirmed": True,
                "code": "123456",
                "message": "Doğrulama adımı otomatik onaylandı."
            })
            return

        # ---------------------------------------------------------
        # AUTH: Register New Player
        # ---------------------------------------------------------
        if path in ["/game/api/auth/register", "/api/auth/register"]:
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
                username = (data.get("username") or data.get("name") or data.get("nickname") or "").strip()
                if not username and data.get("email"):
                    username = data["email"].split("@")[0].strip()
                password = (data.get("password") or "").strip()

                if not username or len(username) < 3:
                    self.send_json_response({"message": "Kullanıcı adı en az 3 karakter olmalıdır."}, status=400)
                    return
                if not password or len(password) < 4:
                    self.send_json_response({"message": "Şifre en az 4 karakter olmalıdır."}, status=400)
                    return

                users = load_users()
                user_key = username.lower()

                # If user already exists, reject registration strictly
                if user_key in users:
                    self.log_message(f"⚠️ [REGISTER REJECTED] Kullanıcı adı zaten kullanımda: {username}")
                    self.send_json_response({"message": "Bu kullanıcı adı zaten alınmış. Lütfen başka bir kullanıcı adı seçin veya Giriş Yap sekmesini kullanın."}, status=400)
                    return

                # Create new identity and player ID
                new_identity = SPACETIME_SERVER_IDENTITY
                new_player_id = 10000 + len(users) + 1

                users[user_key] = {
                    "username": username,
                    "password_hash": hash_password(password),
                    "identity": new_identity,
                    "player_id": new_player_id,
                    "created_at": int(time.time())
                }
                save_users(users)

                # Initialize dedicated starter farm with 6 starter plots
                create_starter_farm(username, new_identity, new_player_id)
                jwt_token = create_jwt_token(username, new_identity)
                db_manager.redis_set_session(jwt_token, username)

                self.log_message(f"🎉 [REGISTER] Yeni oyuncu kaydedildi: {username} (ID: {new_player_id})")
                auth_cookies = {
                    "Set-Cookie": [
                        f"active_user={username}; Path=/; SameSite=Lax; Max-Age=2592000",
                        f"auth_token={jwt_token}; Path=/; SameSite=Lax; Max-Age=2592000"
                    ]
                }
                self.send_json_response({
                    "idToken": jwt_token,
                    "refreshToken": jwt_token,
                    "expiresIn": 86400 * 30,
                    "tokenType": "Bearer",
                    "username": username
                }, extra_headers=auth_cookies)
                return
            except Exception as e:
                self.send_json_response({"message": f"Kayıt hatası: {str(e)}"}, status=500)
                return

        # ---------------------------------------------------------
        # AUTH: Login Existing Player (Strict Authentication)
        # ---------------------------------------------------------
        if path in ["/game/api/auth/login", "/api/auth/login"]:
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
                username = (data.get("username") or data.get("name") or data.get("nickname") or "").strip()
                if not username and data.get("email"):
                    username = data["email"].split("@")[0].strip()
                password = (data.get("password") or "").strip()

                if not username:
                    self.send_json_response({"message": "Kullanıcı adı girilmedi."}, status=400)
                    return
                if not password:
                    self.send_json_response({"message": "Şifre girilmedi."}, status=400)
                    return

                users = load_users()
                user_key = username.lower()
                user_record = users.get(user_key)

                # Strict check: Do NOT auto-create user on login
                if not user_record:
                    self.log_message(f"⛔ [LOGIN REJECTED] Kullanıcı bulunamadı: {username}")
                    self.send_json_response({"message": "Kullanıcı bulunamadı. Lütfen önce Yeni Hesap sekmesinden kayıt olun."}, status=401)
                    return

                # Strict check: Verify password hash
                pass_hash = hash_password(password)
                legacy_hash = hashlib.sha256(password.encode()).hexdigest()
                stored_hash = user_record.get("password_hash")

                if stored_hash != pass_hash and stored_hash != legacy_hash:
                    self.log_message(f"⛔ [LOGIN REJECTED] Hatalı şifre: {username}")
                    self.send_json_response({"message": "Hatalı şifre. Lütfen şifrenizi kontrol edip tekrar deneyin."}, status=401)
                    return

                # Auto-upgrade legacy unsalted hash to salted hash if needed
                if stored_hash == legacy_hash and stored_hash != pass_hash:
                    user_record["password_hash"] = pass_hash
                    save_users(users)

                identity = SPACETIME_SERVER_IDENTITY
                user_record["identity"] = identity
                jwt_token = create_jwt_token(user_record["username"], identity)
                db_manager.redis_set_session(jwt_token, user_record["username"])

                self.log_message(f"🔑 [LOGIN] Giriş başarılı: {user_record['username']}")
                auth_cookies = {
                    "Set-Cookie": [
                        f"active_user={user_record['username']}; Path=/; SameSite=Lax; Max-Age=2592000",
                        f"auth_token={jwt_token}; Path=/; SameSite=Lax; Max-Age=2592000"
                    ]
                }
                self.send_json_response({
                    "idToken": jwt_token,
                    "refreshToken": jwt_token,
                    "expiresIn": 86400 * 30,
                    "tokenType": "Bearer",
                    "username": user_record["username"]
                }, extra_headers=auth_cookies)
                return
            except Exception as e:
                self.send_json_response({"message": f"Giriş hatası: {str(e)}"}, status=500)
                return

        # ---------------------------------------------------------
        # AUTH: Reset Password / Reclaim Account
        # ---------------------------------------------------------
        if path in ["/game/api/auth/reset_password", "/api/auth/reset_password", "/game/api/auth/claim_account"]:
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
                username = (data.get("username") or data.get("name") or data.get("nickname") or "").strip()
                new_password = (data.get("password") or data.get("new_password") or "").strip()
                if not username or len(username) < 3:
                    self.send_json_response({"message": "Geçersiz kullanıcı adı (en az 3 karakter)."}, status=400)
                    return
                if not new_password or len(new_password) < 4:
                    self.send_json_response({"message": "Şifre en az 4 karakter olmalıdır."}, status=400)
                    return

                users = load_users()
                user_key = username.lower()
                user_record = users.get(user_key)
                if not user_record:
                    # User does not exist yet: create brand new user
                    new_identity = SPACETIME_SERVER_IDENTITY
                    new_player_id = 10000 + len(users) + 1
                    user_record = {
                        "username": username,
                        "password_hash": hash_password(new_password),
                        "identity": new_identity,
                        "player_id": new_player_id,
                        "created_at": int(time.time())
                    }
                    users[user_key] = user_record
                    save_users(users)
                    create_starter_farm(username, new_identity, new_player_id)
                else:
                    # User exists: update password hash while keeping farm/inventory/levels intact
                    user_record["password_hash"] = hash_password(new_password)
                    save_users(users)

                identity = user_record.get("identity", SPACETIME_SERVER_IDENTITY)
                jwt_token = create_jwt_token(user_record["username"], identity)
                db_manager.redis_set_session(jwt_token, user_record["username"])
                self.log_message(f"🔄 [AUTH] Şifre güncellendi / hesap devralındı: {user_record['username']}")

                auth_cookies = {
                    "Set-Cookie": [
                        f"active_user={user_record['username']}; Path=/; SameSite=Lax; Max-Age=2592000",
                        f"auth_token={jwt_token}; Path=/; SameSite=Lax; Max-Age=2592000"
                    ]
                }
                self.send_json_response({
                    "idToken": jwt_token,
                    "refreshToken": jwt_token,
                    "expiresIn": 86400 * 30,
                    "tokenType": "Bearer",
                    "username": user_record["username"],
                    "message": "Hesap şifresi başarıyla güncellendi ve giriş yapıldı!"
                }, extra_headers=auth_cookies)
                return
            except Exception as e:
                self.send_json_response({"message": f"İşlem hatası: {str(e)}"}, status=500)
                return

        # ---------------------------------------------------------
        # SpacetimeDB WebSocket Token Exchange Endpoint
        # ---------------------------------------------------------
        if path.endswith("/identity/websocket-token") or "websocket-token" in path:
            active_user = self.get_auth_username()
            self.log_message(f"🔑 [WS-TOKEN] Token teslim edildi ({active_user})")
            self.send_json_response({
                "token": SPACETIME_TEMPLATE_TOKEN,
                "identity": SPACETIME_SERVER_IDENTITY
            })
            return

        # ---------------------------------------------------------
        # SpacetimeDB SQL Interceptor
        # ---------------------------------------------------------
        if path.endswith("/sql") or "/spacetimedb/" in path:
            sql_str = body.decode("utf-8", errors="ignore")
            active_user = self.get_auth_username()
            res_data = handle_private_sql(sql_str, active_user)
            self.send_json_response(res_data)
            return

        # ---------------------------------------------------------
        # Live Economy API: Add Gold, Money & XP (Test Endpoints)
        # ---------------------------------------------------------
        if path in ["/api/offline/gold", "/api/offline/add_gold", "/api/offline/money", "/api/offline/add_money", "/api/offline/xp", "/api/offline/add_xp"]:
            try:
                req_data = json.loads(body.decode("utf-8")) if body else {}
                add_gold = int(req_data.get("gold", req_data.get("amount", 5000 if path.endswith("gold") else 0)))
                add_money = int(req_data.get("money", req_data.get("amount", 25000 if "money" in path else 0)))
                add_xp = int(req_data.get("xp", req_data.get("amount", 1000 if "xp" in path else 0)))
                active_user = req_data.get("username") or req_data.get("nickname") or self.get_auth_username()
                
                farm = load_user_farm(active_user)
                if farm and "player" in farm and farm["player"]:
                    p_row = farm["player"][0]["rows"][0]
                    if add_gold > 0:
                        p_row[4] = int(p_row[4]) + add_gold
                    if add_money > 0:
                        p_row[3] = int(p_row[3]) + add_money
                    if add_xp > 0:
                        p_row[5] = int(p_row[5]) + add_xp
                        # Auto-calculate level if XP threshold reached
                        curr_lvl = int(p_row[6])
                        while p_row[5] >= (curr_lvl * 500):
                            curr_lvl += 1
                        p_row[6] = curr_lvl
                        p_row[8] = max(1, curr_lvl // 3 + 1)
                    save_user_farm(active_user, farm)
                    self.log_message(f"💰 [ECONOMY] +{add_gold} Altın, +{add_money} Para, +{add_xp} XP! ({active_user})")
                    self.send_json_response({
                        "status": "ok",
                        "total_gold": p_row[4],
                        "total_money": p_row[3],
                        "total_xp": p_row[5],
                        "level": p_row[6],
                        "username": active_user
                    })
                    return
                self.send_json_response({"status": "error", "message": "Çiftlik verisi bulunamadı"}, status=404)
                return
            except Exception as e:
                self.send_json_response({"status": "error", "message": str(e)}, status=500)
                return

        # ---------------------------------------------------------
        # Farm Backup & Restore
        # ---------------------------------------------------------
        if path == "/api/offline/backup":
            try:
                req_data = json.loads(body.decode("utf-8")) if body else {}
                active_user = req_data.get("nickname") or req_data.get("username") or self.get_auth_username()
                farm = load_user_farm(active_user)
                if req_data.get("tiles"):
                    farm["farm_tile"][0]["rows"] = req_data["tiles"]
                if farm:
                    save_user_farm(active_user, farm)
                    self.send_json_response({"status": "ok", "message": "Kayıt başarıyla diske yazıldı.", "username": active_user})
                    return
                self.send_json_response({"status": "error", "message": "Kayıt bulunamadı"}, status=404)
                return
            except Exception as e:
                self.send_json_response({"status": "error", "message": str(e)}, status=500)
                return

        if path == "/api/offline/toggle":
            self.send_json_response({"status": "ok", "offline_mode": True, "mode": "standalone_private"})
            return

        # Default fallback
        self.send_json_response({"status": "ok", "message": "Standby"})

    def do_GET(self):
        """Handle WebSockets, Telemetry, and Static Assets."""
        path = self.path.split("?")[0]

        # ---------------------------------------------------------
        # Status Query
        # ---------------------------------------------------------
        if path == "/api/offline/status":
            active_user = self.get_auth_username()
            farm = load_user_farm(active_user)
            p_row = farm.get("player", [{}])[0].get("rows", [[]])[0] if farm and farm.get("player") else []
            res = {
                "status": "ok",
                "mode": "standalone_private",
                "database": "PostgreSQL" if db_manager.is_postgres_active else "JSON",
                "redis": "connected" if db_manager.is_redis_active else "offline",
                "has_savegame": farm is not None,
                "save_info": {
                    "nickname": active_user,
                    "saved_at": farm.get("saved_at") if farm else None,
                    "tiles_count": len(farm.get("farm_tile", [{}])[0].get("rows", [])) if farm and farm.get("farm_tile") else 0,
                    "money": p_row[3] if len(p_row) > 3 else 0,
                    "gold": p_row[4] if len(p_row) > 4 else 0,
                    "level": p_row[6] if len(p_row) > 6 else 1,
                } if farm else None,
                "wheel_boost": {
                    "gold_slot_7": "25 ağırlık (5 Kat Artırıldı! %23.8)",
                    "gold_ticket_slot_7": "25 ağırlık (5 Kat Artırıldı! %19.2)",
                    "money_ticket_slot_3": "25 ağırlık (2.5 Kat Artırıldı! %19.2)"
                }
            }
            self.send_json_response(res)
            return

        # ---------------------------------------------------------
        # WebSocket Upgrade Handling (SpacetimeDB Standalone Engine)
        # ---------------------------------------------------------
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self.handle_private_websocket()
            return

        # ---------------------------------------------------------
        # Telemetry / Health Check
        # ---------------------------------------------------------
        if path.startswith("/telemetry/whoami"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b"127.0.0.1")
            return

        # ---------------------------------------------------------
        # Live Server Logs Query
        # ---------------------------------------------------------
        if path in ["/api/offline/logs", "/api/logs"]:
            self.send_json_response({"logs": list(LOG_BUFFER)})
            return

        # ---------------------------------------------------------
        # Single-Player Save Query
        # ---------------------------------------------------------
        if path == "/api/offline/restore":
            active_user = self.get_auth_username()
            save = load_user_farm(active_user)
            if save:
                self.send_json_response(save)
                return
            self.send_json_response({"status": "error"}, status=404)
            return

        # Serve static game files through super handler
        super().do_GET()

    def handle_private_websocket(self):
        """Handle RFC 6455 SpacetimeDB WebSocket with 101 Switching Protocols & dynamic binary frames."""
        try:
            key = self.headers.get("Sec-WebSocket-Key", "")
            magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            accept = base64.b64encode(hashlib.sha1((key + magic).encode()).digest()).decode()
            proto = self.headers.get("Sec-WebSocket-Protocol", "v2.bsatn.spacetimedb")

            handshake = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                f"Sec-WebSocket-Protocol: {proto}\r\n"
                "\r\n"
            )
            self.connection.sendall(handshake.encode("utf-8"))
            self.log_message("📡 [WEBSOCKET] 101 Switching Protocols başarıyla tamamlandı (Yerel VDS Sunucu)!")

            # Parse query params from self.path: connection_id, token, etc.
            parsed_url = urlparse(self.path)
            q_params = parse_qs(parsed_url.query)
            conn_id_param = q_params.get("connection_id", [""])[0]
            token_param = q_params.get("token", [""])[0]

            active_user = self.get_auth_username()
            users = load_users()
            user_record = users.get(active_user.lower())

            # If user not found via auth cookie/session, check token_param
            if not user_record and token_param:
                try:
                    payload_b64 = token_param.split(".")[1]
                    payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
                    jwt_data = json.loads(base64.urlsafe_b64decode(payload_b64.encode()))
                    uname = jwt_data.get("preferred_username") or jwt_data.get("name")
                    if uname and uname.lower() in users:
                        user_record = users[uname.lower()]
                        active_user = user_record["username"]
                    elif jwt_data.get("hex_identity"):
                        active_user = uname or "Farmer"
                        user_record = {"username": active_user, "identity": jwt_data["hex_identity"]}
                except Exception:
                    pass

            if not user_record:
                if users:
                    user_record = next(iter(users.values()))
                    active_user = user_record.get("username", "Farmer")
                else:
                    active_user = "Farmer"
                    user_record = {"username": active_user, "identity": SPACETIME_SERVER_IDENTITY}

            identity = SPACETIME_SERVER_IDENTITY
            token = token_param if token_param else create_jwt_token(active_user, identity)

            # Build exact BSATN ServerMessage::InitialConnection for v2.bsatn.spacetimedb
            # Tag 0x00 (variant 0: InitialConnection)
            # Field 1: identity (32 bytes raw LE)
            # Field 2: connection_id (16 bytes u128 LE)
            # Field 3: token (uint32 LE length + UTF-8 string bytes)
            clean_id = (identity[2:] if identity.startswith("0x") else identity).lower().ljust(64, '0')[:64]
            id_bytes = bytes.fromhex(clean_id)[::-1]

            if conn_id_param and len(conn_id_param) == 32:
                try:
                    cid_bytes = bytes.fromhex(conn_id_param)[::-1]
                except Exception:
                    cid_bytes = bytes.fromhex("908f7e6d5c4b3a291807f6e5d4c3b2a1")
            else:
                cid_bytes = bytes.fromhex("908f7e6d5c4b3a291807f6e5d4c3b2a1")

            token_bytes = token.encode("utf-8")
            token_len_bytes = len(token_bytes).to_bytes(4, "little")

            # SpacetimeDB v2 WebSocket wire format:
            # [0x00 (envelope: uncompressed), 0x00 (ServerMessage tag: InitialConnection)]
            # + identity (32 bytes raw LE)
            # + connection_id (16 bytes u128 LE)
            # + token_len (4 bytes uint32 LE)
            # + token_bytes (UTF-8)
            initial_payload = bytes([0x00, 0x00]) + id_bytes + cid_bytes + token_len_bytes + token_bytes
            send_ws_frame(self.connection, 2, initial_payload)
            send_ws_frame(self.connection, 9, b"")
            self.log_message(f"📦 [WEBSOCKET] SpacetimeDB v2 InitialConnection paketi iletildi ({len(initial_payload)} bayt, {active_user}, cid: {conn_id_param or 'default'})")

            client_sock = self.connection
            client_sock.settimeout(60.0)

            # Frame event loop
            while True:
                r, _, x = select.select([client_sock], [], [client_sock], 25.0)
                if x:
                    break
                if not r:
                    # Send keepalive ping frame
                    try:
                        send_ws_frame(client_sock, 9, b"heartbeat")
                    except Exception:
                        break
                    continue

                opcode, payload = read_ws_frame(client_sock)
                if opcode is None:
                    break

                if opcode == 8: # Close Frame
                    self.log_message("🔌 [WEBSOCKET] İstemci bağlantıyı kapattı (Clean Close 1000)")
                    try:
                        send_ws_frame(client_sock, 8, payload if payload else b"")
                    except Exception:
                        pass
                    break
                elif opcode == 9: # Ping Frame
                    send_ws_frame(client_sock, 10, payload)
                elif opcode == 10: # Pong Frame
                    self.log_message("🏓 [WEBSOCKET] Pong alındı (İstemci bağlantısı canlı)")
                elif opcode in [1, 2]: # Text or Binary (Reducer / Subscription message)
                    self.log_message(f"📥 [WEBSOCKET RECV] Opcode: {opcode}, Len: {len(payload) if payload else 0}, Hex: {payload.hex() if payload else ''}")
                    if payload and len(payload) >= 1 and opcode == 2:
                        try:
                            msg_tag = payload[0]
                            # SpacetimeDB ClientMessage variants:
                            # 0: Subscribe
                            # 1: Unsubscribe
                            # 2: OneOffQuery
                            # 3: CallReducer
                            # 4: CallProcedure
                            if msg_tag == 0: # Subscribe
                                req_id = payload[1:5] if len(payload) >= 5 else b"\x01\x00\x00\x00"
                                qid = payload[5:9] if len(payload) >= 9 else req_id
                                num_queries = int.from_bytes(payload[9:13], "little") if len(payload) >= 13 else 0
                                pos = 13
                                queries = []
                                for _ in range(num_queries):
                                    if pos + 4 <= len(payload):
                                        qlen = int.from_bytes(payload[pos:pos+4], "little")
                                        pos += 4
                                        qstr = payload[pos:pos+qlen].decode("utf-8", errors="ignore")
                                        pos += qlen
                                        queries.append(qstr)
                                qid_num = int.from_bytes(qid, "little")
                                req_id_num = int.from_bytes(req_id, "little")
                                self.log_message(f"📋 [WEBSOCKET SUB] qid={qid_num}, req_id={req_id_num}, queries={queries}")

                                # Fetch user farm
                                user_save = load_user_farm(active_user)
                                users = load_users()
                                u_rec = users.get(active_user.lower(), {})
                                p_id = u_rec.get("player_id", 28751)

                                if not user_save:
                                    user_save = create_starter_farm(active_user, identity, p_id)

                                has_farm_query = any("farm_tile" in q.lower() or "stall_animal" in q.lower() for q in queries)
                                has_player_query = (qid_num == 1 or any("player" in q.lower() for q in queries)) and not has_farm_query

                                if has_farm_query:
                                    raw_tiles = user_save.get("farm_tile", [{}])[0].get("rows", [])
                                    if not raw_tiles:
                                        starter_farm = create_starter_farm(active_user, identity, p_id)
                                        raw_tiles = starter_farm.get("farm_tile", [{}])[0].get("rows", [])
                                        user_save["farm_tile"] = starter_farm["farm_tile"]
                                        save_user_farm(active_user, user_save)

                                    serialized_tiles = [serialize_farm_tile_row(t, identity) for t in raw_tiles]
                                    raw_animals = user_save.get("stall_animal", [{}])[0].get("rows", [])
                                    serialized_animals = [serialize_stall_animal_row(a, identity) for a in raw_animals]

                                    tables_data = [("farm_tile", serialized_tiles)]
                                    if any("stall_animal" in q.lower() for q in queries) or serialized_animals:
                                        tables_data.append(("stall_animal", serialized_animals))

                                    sub_applied = build_subscribe_applied(req_id, qid, tables_data)
                                    send_ws_frame(client_sock, 2, sub_applied)
                                    self.log_message(f"✅ [WEBSOCKET] SubscribeApplied (Farm Tiles: {len(serialized_tiles)}, Animals: {len(serialized_animals)}, qid: {qid_num}, req_id: {req_id_num}, user: {active_user}) iletildi")

                                elif has_player_query:
                                    # Check if user already has a registered player in DB
                                    has_player = False
                                    nick = active_user
                                    if user_save:
                                        p_rows = user_save.get("player", [{}])[0].get("rows", [])
                                        if p_rows and len(p_rows[0]) > 2 and p_rows[0][2]:
                                            has_player = True
                                            nick = p_rows[0][2]
                                        elif user_save.get("nickname"):
                                            has_player = True
                                            nick = user_save.get("nickname")

                                    if has_player:
                                        p_rows = user_save.get("player", [{}])[0].get("rows", [])
                                        if p_rows and len(p_rows[0]) > 0:
                                            p_row_data = p_rows[0]
                                            p_id = p_row_data[1] if len(p_row_data) > 1 else p_id
                                            nick = p_row_data[2] if len(p_row_data) > 2 else nick
                                            money = p_row_data[3] if len(p_row_data) > 3 else 2500
                                            gold = p_row_data[4] if len(p_row_data) > 4 else 20
                                            xp = p_row_data[5] if len(p_row_data) > 5 else 0
                                            level = p_row_data[6] if len(p_row_data) > 6 else 1
                                            rank = p_row_data[8] if len(p_row_data) > 8 else 1
                                            farm_sz = p_row_data[9] if len(p_row_data) > 9 else 20
                                            bg_id = p_row_data[10] if len(p_row_data) > 10 else 1
                                        else:
                                            money = 2500
                                            gold = 20
                                            xp = 0
                                            level = 1
                                            rank = 1
                                            farm_sz = 20
                                            bg_id = 1

                                        serialized_player = serialize_player_row(
                                            identity, p_id, nick, money, gold, xp, level, rank, farm_sz, bg_id
                                        )
                                        pc_rows = user_save.get("player_character", [{}])[0].get("rows", [])
                                        pc_row = pc_rows[0] if pc_rows else None
                                        serialized_pc = serialize_player_character_row(identity, pc_row)

                                        ach_rows = user_save.get("achievement", [{}])[0].get("rows", [])
                                        serialized_ach = [serialize_achievement_row(a, identity) for a in ach_rows]

                                        tables_data = [
                                            ("player", [serialized_player]),
                                            ("player_character", [serialized_pc]),
                                            ("crop_config", PRE_SERIALIZED_CONFIGS.get("crop_config", [])),
                                            ("tree_config", PRE_SERIALIZED_CONFIGS.get("tree_config", [])),
                                            ("animal_config", PRE_SERIALIZED_CONFIGS.get("animal_config", [])),
                                            ("decoration_config", PRE_SERIALIZED_CONFIGS.get("decoration_config", [])),
                                            ("gold_wheel_reward", PRE_SERIALIZED_CONFIGS.get("gold_wheel_reward", [])),
                                            ("money_wheel_reward", PRE_SERIALIZED_CONFIGS.get("money_wheel_reward", [])),
                                            ("background_config", PRE_SERIALIZED_CONFIGS.get("background_config", [])),
                                            ("achievement_config", PRE_SERIALIZED_CONFIGS.get("achievement_config", [])),
                                        ]
                                        if serialized_ach:
                                            tables_data.append(("achievement", serialized_ach))

                                        sub_applied = build_subscribe_applied(req_id, qid, tables_data)
                                        send_ws_frame(client_sock, 2, sub_applied)
                                        self.log_message(f"✅ [WEBSOCKET] SubscribeApplied (Kayıtlı Oyuncu: {nick}, 8 Konfig Tablosu Aktarıldı, qid: {qid_num}, req_id: {req_id_num}) iletildi")
                                    else:
                                        tables_data = [
                                            ("crop_config", PRE_SERIALIZED_CONFIGS.get("crop_config", [])),
                                            ("tree_config", PRE_SERIALIZED_CONFIGS.get("tree_config", [])),
                                            ("animal_config", PRE_SERIALIZED_CONFIGS.get("animal_config", [])),
                                            ("decoration_config", PRE_SERIALIZED_CONFIGS.get("decoration_config", [])),
                                            ("gold_wheel_reward", PRE_SERIALIZED_CONFIGS.get("gold_wheel_reward", [])),
                                            ("money_wheel_reward", PRE_SERIALIZED_CONFIGS.get("money_wheel_reward", [])),
                                            ("background_config", PRE_SERIALIZED_CONFIGS.get("background_config", [])),
                                            ("achievement_config", PRE_SERIALIZED_CONFIGS.get("achievement_config", [])),
                                        ]
                                        sub_applied = build_subscribe_applied(req_id, qid, tables_data)
                                        send_ws_frame(client_sock, 2, sub_applied)
                                        self.log_message(f"✅ [WEBSOCKET] SubscribeApplied (Yeni Kayıt, 8 Konfig Tablosu Aktarıldı, qid: {qid_num}, req_id: {req_id_num}, user: {active_user}) iletildi")
                                else:
                                    tables_data = []
                                    if any("wheel" in q.lower() for q in queries):
                                        tables_data.append(("gold_wheel_reward", PRE_SERIALIZED_CONFIGS.get("gold_wheel_reward", [])))
                                        tables_data.append(("money_wheel_reward", PRE_SERIALIZED_CONFIGS.get("money_wheel_reward", [])))
                                    sub_applied = build_subscribe_applied(req_id, qid, tables_data)
                                    send_ws_frame(client_sock, 2, sub_applied)
                                    self.log_message(f"✅ [WEBSOCKET] SubscribeApplied (Diğer, Tables: {len(tables_data)}, qid: {qid_num}, req_id: {req_id_num}) iletildi")

                            elif msg_tag == 1: # Unsubscribe
                                req_id = payload[1:5] if len(payload) >= 5 else b"\x01\x00\x00\x00"
                                qid = payload[5:9] if len(payload) >= 9 else req_id
                                unsub_applied = bytes([0x00, 0x02]) + req_id + qid
                                send_ws_frame(client_sock, 2, unsub_applied)
                                self.log_message(f"✅ [WEBSOCKET] UnsubscribeApplied iletildi (qid: {int.from_bytes(qid, 'little')})")

                            elif msg_tag == 2: # OneOffQuery
                                req_id = payload[1:5] if len(payload) >= 5 else b"\x01\x00\x00\x00"
                                # ServerMessage::OneOffQueryResult (tag 0x05)
                                # [0x00 (envelope), 0x05 (tag), req_id (4B), 0x00 (Result::Ok), 0x00, 0x00, 0x00, 0x00 (QueryRows: 0 tables)]
                                oneoff_result = bytes([0x00, 0x05]) + req_id + bytes([0x00, 0x00, 0x00, 0x00, 0x00])
                                send_ws_frame(client_sock, 2, oneoff_result)
                                self.log_message(f"✅ [ONE-OFF QUERY] OneOffQueryResult iletildi (req_id: {int.from_bytes(req_id, 'little')})")

                            elif msg_tag == 3: # CallReducer
                                req_id = payload[1:5] if len(payload) >= 5 else b"\x01\x00\x00\x00"
                                flags = payload[5] if len(payload) >= 6 else 0
                                reducer_name_len = int.from_bytes(payload[6:10], "little") if len(payload) >= 10 else 0
                                pos = 10
                                reducer_name = payload[pos:pos+reducer_name_len].decode("utf-8", errors="ignore")
                                pos += reducer_name_len
                                args_data = payload[pos:]
                                self.log_message(f"⚡ [CALL REDUCER] Reducer: '{reducer_name}', req_id: {int.from_bytes(req_id, 'little')}, user: '{active_user}'")

                                if reducer_name == "register":
                                    # Extract nickname properly without NUL bytes or length-byte artifacts
                                    if len(args_data) >= 8:
                                        str_len = int.from_bytes(args_data[4:8], "little")
                                        chosen_nick = args_data[8:8+str_len].decode("utf-8", errors="ignore").replace("\x00", "").strip()
                                    elif len(args_data) >= 4:
                                        str_len = int.from_bytes(args_data[:4], "little")
                                        chosen_nick = args_data[4:4+str_len].decode("utf-8", errors="ignore").replace("\x00", "").strip()
                                    else:
                                        chosen_nick = active_user
                                    if not chosen_nick:
                                        chosen_nick = active_user

                                    self.log_message(f"📝 [REGISTER REDUCER] Nickname seçildi: '{chosen_nick}' (Kullanıcı: {active_user})")
                                    
                                    # Save player nickname in DB
                                    user_save = load_user_farm(active_user)
                                    if not user_save:
                                        user_save = create_starter_farm(active_user, identity, 28751)
                                    user_save["nickname"] = chosen_nick
                                    if "player" in user_save and user_save["player"] and "rows" in user_save["player"][0]:
                                        if len(user_save["player"][0]["rows"]) > 0:
                                            user_save["player"][0]["rows"][0][2] = chosen_nick
                                    save_user_farm(active_user, user_save)

                                    # Build serialized player & character rows with chosen nickname
                                    p_id = 28751
                                    ser_p = serialize_player_row(
                                        identity, p_id, chosen_nick, 2500, 20, 0, 1, 1, 20, 1
                                    )
                                    ser_pc = serialize_player_character_row(identity)

                                    # Send TransactionUpdate (tag 0x04) inserting the player and character rows!
                                    tx_update = build_transaction_update(b"\x01\x00\x00\x00", [
                                        ("player", [ser_p]),
                                        ("player_character", [ser_pc])
                                    ])
                                    send_ws_frame(client_sock, 2, tx_update)
                                    self.log_message(f"📦 [TRANSACTION UPDATE] Player & Character satırları iletildi ({chosen_nick})")

                                # Reply with exact SpacetimeDB v2 ServerMessage::ReducerResult (tag 0x06):
                                # [0x00 (envelope: uncompressed), 0x06 (tag: ReducerResult), req_id (4B), timestamp (8B i64 nanos), 0x01 (tag: OkEmpty)]
                                now_nanos = int(time.time() * 1_000_000_000)
                                reducer_result = bytes([0x00, 0x06]) + req_id + struct.pack("<q", now_nanos) + bytes([0x01])
                                send_ws_frame(client_sock, 2, reducer_result)
                                self.log_message(f"✅ [REDUCER RESULT] ReducerResult (OkEmpty) iletildi (req_id: {int.from_bytes(req_id, 'little')})")

                            else:
                                self.log_message(f"ℹ️ [WEBSOCKET] Diğer ClientMessage (tag: {msg_tag}, len: {len(payload)})")

                        except Exception as ex:
                            self.log_message(f"⚠️ [WEBSOCKET ERROR] Frame işleme hatası: {ex}")

        except Exception as e:
            self.log_message(f"⚠️ [WEBSOCKET ERROR] {e}")
        finally:
            try:
                self.connection.close()
            except Exception:
                pass

    def send_json_response(self, data, status=200, extra_headers=None):
        """Send formatted JSON HTTP response."""
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Access-Control-Allow-Origin", "*")
        if extra_headers:
            for k, v in extra_headers.items():
                if isinstance(v, list):
                    for item in v:
                        self.send_header(k, item)
                else:
                    self.send_header(k, v)
        self.end_headers()
        self.wfile.write(content)

    def guess_type(self, path):
        """Set correct MIME types for Unity WebGL files."""
        if path.endswith(".wasm") or path.endswith(".wasm.unityweb"):
            return "application/wasm"
        if path.endswith(".js") or path.endswith(".framework.js.unityweb") or path.endswith(".loader.js"):
            return "application/javascript"
        if path.endswith(".data") or path.endswith(".data.unityweb") or path.endswith(".bundle") or path.endswith(".bin"):
            return "application/octet-stream"
        if path.endswith(".json"):
            return "application/json"
        if path.endswith(".hash") or path.endswith(".txt"):
            return "text/plain"
        return super().guess_type(path)

    def end_headers(self):
        """Add brotli Content-Encoding and CORS headers for Unity WebGL files."""
        req_path = self.path.split("?")[0]
        if req_path.endswith(".unityweb") or req_path.endswith(".br"):
            self.send_header("Content-Encoding", "br")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

# ==============================================================================
# 6. MULTI-THREADED SERVER STARTUP
# ==============================================================================

class ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def run():
    db_manager.init_db()
    init_default_accounts()
    server_address = ("0.0.0.0", PORT)
    httpd = ThreadingHTTPServer(server_address, StandalonePrivateServerHandler)
    sys.stdout.write("=" * 65 + "\n")
    sys.stdout.write(f"🌾 FARMER REBORN - STANDALONE PRIVATE SERVER (YOL 2)\n")
    sys.stdout.write(f"🚀 Port: {PORT} (http://0.0.0.0:{PORT})\n")
    sys.stdout.write(f"💾 Kayıt Dizini: {OFFLINE_DIR}\n")
    sys.stdout.write(f"👥 Oyuncu Hesapları: {len(load_users())} kayıtlı oyuncu\n")
    sys.stdout.write(f"🎡 Çarkıfelek: 5X Boosted Altın & Altın Bilet devrede!\n")
    sys.stdout.write(f"🔒 Tamamen İzole: farmerreborn.de bağlantısı 0% (Bağımsız VDS Modu)\n")
    sys.stdout.write("=" * 65 + "\n")
    sys.stdout.flush()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        sys.stdout.write("\nSunucu kapatılıyor...\n")
        httpd.server_close()

if __name__ == "__main__":
    run()
