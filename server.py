#!/usr/bin/env python3
"""
Farmer Reborn - Standalone Private Server with 60% Wheel of Fortune Boost
- 100% Vanilla Start (Level 1, 2,500 Money, 20 Gold, 6 starter plowed dry plots)
- 60.0% Exact Chance for 50 Gold on Gold Wheel (Slot 7)
- 60.0% Exact Chance for 1 Gold Spin Ticket on Money Wheel (Slot 7)
- Full local SQLite/JSON persistence & Dokploy deployment compatibility
- Multi-threaded non-blocking HTTP & RFC 6455 WebSocket engine
"""

import http.server
import os
import sys
import urllib.request
import urllib.error
import webbrowser
import re
import socket
import ssl
import select
import json
import time
import struct
import hashlib
import secrets
import base64
import random
import brotli
import db_manager

# Initialize PostgreSQL & Redis if available in Dokploy environment
db_manager.init_db()

PORT = int(os.environ.get('PORT', 5555))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GAME_DIR = os.path.join(BASE_DIR, "game")
OFFLINE_DIR = os.path.join(BASE_DIR, "offline_data")
os.makedirs(OFFLINE_DIR, exist_ok=True)
ACCOUNTS_FILE = os.path.join(OFFLINE_DIR, "accounts.json")
USERS_FILE = os.path.join(OFFLINE_DIR, "users.json")
IS_OFFLINE_MODE = True # Standalone Private Server enabled by default
REMOTE_HOST = "https://farmerreborn.de"
LAST_AUTH_HEADER = None
LAST_LOGGED_IN_USER = None
WS_TOKEN_TO_USER = {}
DEFAULT_PLAYER_IDENTITY = "0xc20036188a111d43909b0e3bb46aa5d15840c1ed8bc570dfd4660b72286fe8a9"
DEFAULT_PLAYER_IDENTITY_BYTES = bytes.fromhex("a9e86f28720b66d4df70c58bedc14058d1a56ab43b0e9b90431d118a183600c2")

def load_accounts():
    if os.path.exists(ACCOUNTS_FILE):
        try:
            with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                res = json.load(f)
                if isinstance(res, list):
                    return res
                return []
        except Exception:
            return []
    return []

def save_accounts(accs):
    try:
        with open(ACCOUNTS_FILE, "w", encoding="utf-8") as f:
            json.dump(accs, f, indent=2, ensure_ascii=False)
        return True
    except Exception as e:
        sys.stdout.write(f"❌ [ACCOUNTS SAVE ERROR] {e}\n")
        return False

def load_users():
    return db_manager.db_load_users()

def save_users(users):
    for u in users.values():
        db_manager.db_save_user(u)
    return True

CROPS_BY_ID = {}
try:
    with open(os.path.join(OFFLINE_DIR, "crop_config.json"), "r", encoding="utf-8") as f:
        for c in json.load(f):
            CROPS_BY_ID[c["crop_id"]] = c
except Exception as e:
    pass

TREES_BY_ID = {}
try:
    with open(os.path.join(OFFLINE_DIR, "tree_config.json"), "r", encoding="utf-8") as f:
        for t in json.load(f):
            TREES_BY_ID[t["tree_id"]] = t
except Exception:
    pass

ANIMALS_BY_ID = {}
try:
    with open(os.path.join(OFFLINE_DIR, "animal_config.json"), "r", encoding="utf-8") as f:
        for a in json.load(f):
            ANIMALS_BY_ID[a["animal_id"]] = a
except Exception:
    pass

DECORATIONS_BY_ID = {}
try:
    with open(os.path.join(OFFLINE_DIR, "decoration_config.json"), "r", encoding="utf-8") as f:
        for d in json.load(f):
            DECORATIONS_BY_ID[d["decoration_id"]] = d
except Exception:
    pass

ACHIEVEMENTS_BY_ID = {}
try:
    with open(os.path.join(OFFLINE_DIR, "achievement_config.json"), "r", encoding="utf-8") as f:
        ach_data = json.load(f)
        for r in ach_data[0].get("rows", []):
            try:
                ths = json.loads(r[3])
            except Exception:
                ths = []
            ACHIEVEMENTS_BY_ID[r[0]] = {
                "id": r[0],
                "name": r[1],
                "thresholds": ths
            }
except Exception:
    pass

EXPANSIONS_CONFIG = [
    {"expansion_id": 0, "cost_money": 0, "cost_gold": 3, "farm_size": 10, "xp": 100, "required_level": 1},
    {"expansion_id": 1, "cost_money": 5000, "cost_gold": 0, "farm_size": 10, "xp": 300, "required_level": 3},
    {"expansion_id": 2, "cost_money": 0, "cost_gold": 9, "farm_size": 12, "xp": 900, "required_level": 3},
    {"expansion_id": 3, "cost_money": 12500, "cost_gold": 0, "farm_size": 12, "xp": 1200, "required_level": 8},
    {"expansion_id": 4, "cost_money": 0, "cost_gold": 21, "farm_size": 14, "xp": 1800, "required_level": 5},
    {"expansion_id": 5, "cost_money": 25000, "cost_gold": 0, "farm_size": 14, "xp": 2100, "required_level": 13},
    {"expansion_id": 6, "cost_money": 0, "cost_gold": 33, "farm_size": 16, "xp": 2700, "required_level": 8},
]

OFFICIAL_STARTING_TILES = [
    {"id": 1000001, "r": 10, "c": 10, "crop_id": 0, "field_state": 1, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},
    {"id": 1000002, "r": 14, "c": 10, "crop_id": 0, "field_state": 1, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},
    {"id": 1000003, "r": 18, "c": 10, "crop_id": 0, "field_state": 0, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},
    {"id": 1000004, "r": 22, "c": 10, "crop_id": 0, "field_state": 0, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},

    {"id": 1000005, "r": 10, "c": 14, "crop_id": 1015, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},
    {"id": 1000006, "r": 14, "c": 14, "crop_id": 1015, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},
    {"id": 1000007, "r": 18, "c": 14, "crop_id": 1015, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},
    {"id": 1000008, "r": 22, "c": 14, "crop_id": 1015, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 0, "size_row": 1, "size_col": 1},

    {"id": 1000009, "r": 10, "c": 18, "crop_id": 1019, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 5, "size_row": 1, "size_col": 1},
    {"id": 1000010, "r": 14, "c": 18, "crop_id": 1019, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 5, "size_row": 1, "size_col": 1},
    {"id": 1000011, "r": 18, "c": 18, "crop_id": 1017, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 3, "size_row": 1, "size_col": 1},
    {"id": 1000012, "r": 22, "c": 18, "crop_id": 1017, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 3, "size_row": 1, "size_col": 1},

    {"id": 1000013, "r": 10, "c": 22, "crop_id": 1020, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 8, "size_row": 1, "size_col": 1},
    {"id": 1000014, "r": 14, "c": 22, "crop_id": 1020, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 8, "size_row": 1, "size_col": 1},
    {"id": 1000015, "r": 18, "c": 22, "crop_id": 1016, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 6, "size_row": 1, "size_col": 1},
    {"id": 1000016, "r": 22, "c": 22, "crop_id": 1016, "field_state": 2, "object_id": 1, "object_type": 0, "finish_offset_min": 6, "size_row": 1, "size_col": 1},

    {"id": 1000017, "r": 16, "c": 5, "crop_id": 0, "field_state": 0, "object_id": 2000, "object_type": 2, "finish_offset_min": 15, "size_row": 1, "size_col": 1},
    {"id": 1000018, "r": 25, "c": 25, "crop_id": 0, "field_state": 0, "object_id": 1000, "object_type": 1, "finish_offset_min": 15, "size_row": 1, "size_col": 1},
]

def load_user_save(username=None):
    uname = (username or "Farmer").strip()
    data = db_manager.db_load_farm(uname)
    if data and "farm_tiles" in data:
        tiles = data.get("farm_tiles", [])
        # Deduplicate and remove overlapping fields safely
        cleaned_tiles = []
        for t in tiles:
            is_field = (t.get('object_type', 0) == 0 and t.get('object_id', 1) == 1)
            tr, tc = t.get('r', 0), t.get('c', 0)
            overlap = False
            for existing in cleaned_tiles:
                ex_field = (existing.get('object_type', 0) == 0 and existing.get('object_id', 1) == 1)
                er, ec = existing.get('r', 0), existing.get('c', 0)
                if is_field and ex_field:
                    if abs(tr - er) < 4 and abs(tc - ec) < 4:
                        overlap = True
                        break
                elif not is_field and not ex_field:
                    if tr == er and tc == ec:
                        overlap = True
                        break
                elif is_field:
                    if abs(tr - er) < 2 and abs(tc - ec) < 2:
                        overlap = True
                        break
                else:
                    if abs(er - tr) < 2 and abs(ec - tc) < 2:
                        overlap = True
                        break
            if not overlap:
                cleaned_tiles.append(t)
        if len(cleaned_tiles) != len(tiles):
            data["farm_tiles"] = cleaned_tiles

        # Auto-detect expanded farm size based on tile coordinates
        max_c = 0
        for t in data["farm_tiles"]:
            max_c = max(max_c, t.get('r', 0), t.get('c', 0))
        cur_size = data.get("farm_size", 32)
        if max_c > 48 and cur_size < 56:
            cur_size = 56
        elif max_c > 40 and cur_size < 48:
            cur_size = 48
        elif max_c > 32 and cur_size < 40:
            cur_size = 40
        data["farm_size"] = max(32, cur_size)

        if not data["farm_tiles"]:
            data["farm_tiles"] = [dict(t) for t in OFFICIAL_STARTING_TILES]
            save_user_save(data, uname)
            return data

        # Correct object types for existing tiles
        migrated = False
        for t in data.get("farm_tiles", []):
            oid = t.get("object_id", 1)
            if oid >= 3000 and t.get("object_type") != 4:
                t["object_type"] = 4
                t["field_state"] = 0
                t["crop_id"] = 0
                migrated = True
            elif 2000 <= oid < 3000 and t.get("object_type") != 2:
                t["object_type"] = 2
                migrated = True
            elif 1000 <= oid < 2000 and t.get("object_type") != 1:
                t["object_type"] = 1
                migrated = True
        if migrated:
            save_user_save(data, uname)
        return data

    # 100% Vanilla Starter Farm
    ident = DEFAULT_PLAYER_IDENTITY
    now_ms = int(time.time() * 1000)
    starter_tiles = []
    for t in OFFICIAL_STARTING_TILES:
        entry = dict(t)
        if entry.get("field_state") == 2 or entry.get("object_type", 0) != 0:
            entry["finish_time"] = now_ms + (entry.get("finish_offset_min", 0) * 60000)
        else:
            entry["finish_time"] = 0
        entry["fertilizer_state"] = 0
        entry["has_magic_dust"] = False
        starter_tiles.append(entry)

    starter = {
        "username": uname,
        "identity": ident,
        "money": 2500,
        "gold": 20,
        "xp": 0,
        "level": 1,
        "farm_size": 32,
        "language": 0,
        "status_visible": True,
        "user_settings": {
            "sound_enabled": True,
            "music_enabled": True,
            "sound_volume": 1.0,
            "music_volume": 1.0,
            "join_msg_visible": True,
            "block_friend_requests": False,
            "block_ranking_visit": False,
            "tree_transparent": False,
            "building_transparent": False,
            "decoration_transparent": False,
            "animation_off": False,
            "work_tools_default": 0,
            "chat_translation": False
        },
        "spin_tickets": 0,
        "money_spin_tickets": 0,
        "fuel": 1000,
        "refresher": 0,
        "fertilizer": 0,
        "premium_fertilizer": 0,
        "feed": 0,
        "premium_feed": 0,
        "magic_dust": 0,
        "job_energy": 1500,
        "wf_trees": 0,
        "wf_animals": 0,
        "pass_xp": 0,
        "farm_tiles": starter_tiles,
        "achievements": {},
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    }
    save_user_save(starter, uname)
    return starter

def save_user_save(save_data, username=None):
    try:
        uname = username or save_data.get("username", "Farmer")
        return db_manager.db_save_farm(uname, save_data)
    except Exception as e:
        sys.stdout.write(f"❌ [SAVE ERROR] {e}\n")
        return False

def make_starter_tile(tile_id, owner_id_hex, r, c, crop_id=0, field_state=1, object_id=1, object_type=0, finish_time=0, size_row=1, size_col=1, fertilizer_state=0, has_magic_dust=False, rotation=0):
    if isinstance(owner_id_hex, (bytes, bytearray)) and len(owner_id_hex) == 32:
        id_bytes = bytes(owner_id_hex)
    else:
        clean_id = (str(owner_id_hex)[2:] if str(owner_id_hex).startswith('0x') else str(owner_id_hex)).lower().ljust(64, '0')[:64]
        id_bytes = bytes.fromhex(clean_id)[::-1]
    b = bytearray()
    b.extend(struct.pack('<Q', tile_id))           # 0: id (8)
    b.extend(id_bytes)                             # 1: owner_id (32)
    b.extend(struct.pack('<H', r))                 # 2: row (2)
    b.extend(struct.pack('<H', c))                 # 3: col (2)
    b.extend(struct.pack('<H', object_id))         # 4: object_id (2)
    b.extend(struct.pack('<B', object_type))       # 5: object_type (1)
    b.extend(struct.pack('<B', int(rotation) & 0xFF)) # 6: rotation (1)
    b.extend(struct.pack('<Q', finish_time))       # 7: finish_time (8)
    b.extend(struct.pack('<B', int(fertilizer_state))) # 8: fertilizer_state (1)
    b.extend(struct.pack('<H', crop_id))           # 9: crop_id (2)
    b.extend(struct.pack('<B', field_state))       # 10: field_state (1, 1=plowed, 2=seeded)
    b.extend(struct.pack('<B', 0))                 # 11: expansion_level (1)
    b.extend(struct.pack('<?', bool(has_magic_dust))) # 12: has_magic_dust (1)
    b.extend(struct.pack('<I', 0))                 # 13: additional_data (4)
    b.extend(struct.pack('<B', size_row))          # 14: size_row (1)
    b.extend(struct.pack('<B', size_col))          # 15: size_col (1)
    return bytes(b)

def make_achievement_row(ach_id, ident_bytes, achievement_type_id, count, level=0, distinct_ids=None):
    if distinct_ids is None:
        distinct_ids = []
    json_str = json.dumps(distinct_ids, separators=(',', ':'))
    b_str = json_str.encode('ascii')
    b = bytearray()
    b.extend(struct.pack('<Q', int(ach_id)))              # 0: id (8)
    b.extend(ident_bytes)                                # 1: identity (32)
    b.extend(struct.pack('<H', int(achievement_type_id))) # 2: achievementId (2)
    b.extend(struct.pack('<i', int(count)))              # 3: count (4)
    b.extend(struct.pack('<I', len(b_str)) + b_str)      # 4: distinctIds (4 + len)
    b.extend(struct.pack('<B', int(level)))              # 5: level (1)
    return bytes(b)

def make_background_row(bg_id, ident_bytes):
    b = bytearray()
    b.extend(struct.pack('<Q', int(bg_id) + 1))          # 0: id (8)
    b.extend(ident_bytes)                                # 1: identity (32)
    b.extend(struct.pack('<B', int(bg_id)))              # 2: backgroundId (1)
    return bytes(b)

def make_global_config_row(active_season=0, active_event=0):
    b = bytearray()
    b.append(0) # 0: id (1)
    b.append(int(active_season) & 0xFF) # 1: activeSeason (1)
    b.append(int(active_event) & 0xFF)   # 2: activeEvent (1)
    b.append(0) # 3: goldDiscountPercent (1)
    b.extend(bytes([128, 230, 224, 223, 18, 96, 6, 0, 232, 3, 0, 0, 44, 1, 0, 0])) # 4..20: battlePassEnd, maxPassiveJobEnergy, maxPassiveFuel
    return bytes(b)

def xp_for_level(level):
    if level <= 0: return 0
    if level == 1: return 100
    steps = level - 2
    sumK = steps * (steps + 1) // 2
    sumKSquared = steps * (steps + 1) * (2 * steps + 1) // 6
    return 100 + 500 + 815 * sumK + 85 * sumKSquared + 500 * steps

def level_from_xp(xp):
    level = 0
    while xp >= xp_for_level(level + 1):
        level += 1
    return max(1, level)

def update_user_achievement(user_save, ident_bytes, ach_type_id, value, item_id=None):
    achievements = user_save.setdefault('achievements', {})
    ach_str = str(ach_type_id)
    entry = achievements.setdefault(ach_str, {"count": 0, "level": 0, "distinct_ids": []})
    old_count = entry.get('count', 0)
    old_level = entry.get('level', 0)
    old_distinct = list(entry.get('distinct_ids', []))

    is_distinct = (ach_type_id in (2, 3, 22, 23, 24, 25, 26, 27, 28, 34))
    if is_distinct and item_id is not None:
        dist_list = entry.setdefault('distinct_ids', [])
        if item_id not in dist_list:
            dist_list.append(int(item_id))
            dist_list.sort()
        new_count = len(dist_list)
    else:
        new_count = old_count + value
    entry['count'] = new_count

    cfg = ACHIEVEMENTS_BY_ID.get(ach_type_id)
    if cfg and cfg.get('thresholds'):
        thresholds = cfg['thresholds']
        lvl = 0
        for idx, th in enumerate(thresholds):
            if new_count >= th:
                lvl = idx + 1
            else:
                break
        entry['level'] = lvl

    old_row = make_achievement_row(ach_type_id + 1, ident_bytes, ach_type_id, old_count, old_level, old_distinct)
    new_row = make_achievement_row(ach_type_id + 1, ident_bytes, ach_type_id, new_count, entry['level'], entry.get('distinct_ids', []))
    return (b'achievement', len(new_row), new_row, len(old_row), old_row)

def build_starter_farm_tile_packet(req_id, qid, owner_id_hex, tiles=None, presence_bytes=None):
    if tiles is None:
        now_ms = int(time.time() * 1000)
        tiles = [
            make_starter_tile(
                t['id'], owner_id_hex, t['r'], t['c'],
                crop_id=t.get('crop_id', 0),
                field_state=t.get('field_state', 1),
                object_id=t.get('object_id', 1),
                object_type=t.get('object_type', 0),
                finish_time=now_ms + (t.get('finish_offset_min', 0) * 60000) if (t.get('field_state') == 2 or t.get('object_type', 0) != 0) else t.get('finish_time', 0),
                size_row=t.get('size_row', 1),
                size_col=t.get('size_col', 1),
                fertilizer_state=t.get('fertilizer_state', 0),
                has_magic_dust=t.get('has_magic_dust', False)
            )
            for t in OFFICIAL_STARTING_TILES
        ]
    t1_name = b'farm_tile'
    t1 = bytearray()
    t1.extend(struct.pack('<I', len(t1_name)) + t1_name)
    t1.append(0x00) # format 0 (fixed-width)
    t1.extend(struct.pack('<H', 68)) # row_len = 68
    t1.extend(struct.pack('<I', len(tiles) * 68)) # total data len
    t1.extend(b''.join(tiles))

    t2_name = b'stall_animal'
    t2 = bytearray()
    t2.extend(struct.pack('<I', len(t2_name)) + t2_name)
    t2.append(0x01) # format 1
    t2.extend(struct.pack('<Q', 0))

    t3_name = b'player_presence'
    t3 = bytearray()
    t3.extend(struct.pack('<I', len(t3_name)) + t3_name)
    t3.append(0x00) # format 0 (fixed-width)
    t3.extend(struct.pack('<H', 126)) # row_len = 126
    t3.extend(struct.pack('<I', 126)) # data_len = 126
    if presence_bytes and len(presence_bytes) == 126:
        t3.extend(presence_bytes)
    else:
        pp_path = os.path.join(OFFLINE_DIR, "player_presence_template_row.bin")
        if os.path.exists(pp_path):
            with open(pp_path, 'rb') as f:
                t3.extend(f.read())
        else:
            t3.extend(bytearray(126))

    dec_pkt = bytearray()
    dec_pkt.append(0x01) # SubscribeApplied tag
    dec_pkt.extend(req_id)
    dec_pkt.extend(qid)
    dec_pkt.extend(struct.pack('<I', 3)) # 3 tables
    dec_pkt.extend(t1)
    dec_pkt.extend(t2)
    dec_pkt.extend(t3)

    return bytearray([0x01]) + brotli.compress(bytes(dec_pkt), quality=6)

def build_friend_link_packet(req_id, qid):
    pkt = bytearray([0x00, 0x01])
    pkt.extend(req_id)
    pkt.extend(qid)
    pkt.extend(struct.pack('<I', 2))
    for t_name in [b'friend_link', b'friend_link']:
        pkt.extend(struct.pack('<I', len(t_name)) + t_name)
        pkt.append(0x01)
        pkt.extend(struct.pack('<Q', 0))
    return bytes(pkt)

def make_heartbeat_packet():
    now_micros = int(time.time() * 1000000)
    pkt = bytearray([0x00, 0x04])
    pkt.extend(struct.pack('<III', 1, 1, 1))
    tname = b'server_heartbeat'
    pkt.extend(struct.pack('<I', len(tname)) + tname)
    pkt.extend(struct.pack('<I', 1))
    pkt.append(0x00)
    pkt.append(0x00)
    pkt.extend(struct.pack('<H', 9))
    pkt.extend(struct.pack('<I', 9))
    pkt.append(0x00)
    pkt.extend(struct.pack('<Q', now_micros))
    pkt.append(0x00)
    pkt.extend(struct.pack('<H', 9))
    pkt.extend(struct.pack('<I', 9))
    pkt.append(0x00)
    pkt.extend(struct.pack('<Q', now_micros - 1000000))
    return bytes(pkt)

def make_resources_row(ident_bytes, spin_tickets=0, money_spin_tickets=0, pass_xp=0, user_save=None):
    res_path = os.path.join(OFFLINE_DIR, "resources_template_row.bin")
    if os.path.exists(res_path):
        with open(res_path, 'rb') as f:
            res = bytearray(f.read())
    else:
        res = bytearray(147)
    res[:32] = ident_bytes
    if user_save is not None:
        struct.pack_into('<i', res, 32, int(user_save.get('fuel', 1000)))
        struct.pack_into('<i', res, 36, int(user_save.get('refresher', 0)))
        struct.pack_into('<i', res, 40, int(user_save.get('fertilizer', 0)))
        struct.pack_into('<i', res, 44, int(user_save.get('premium_fertilizer', 0)))
        struct.pack_into('<i', res, 48, int(user_save.get('feed', 0)))
        struct.pack_into('<i', res, 52, int(user_save.get('premium_feed', 0)))
        struct.pack_into('<i', res, 56, int(user_save.get('magic_dust', 0)))
        struct.pack_into('<i', res, 60, int(user_save.get('job_energy', 1500)))
        struct.pack_into('<i', res, 64, int(user_save.get('wf_trees', 0)))
        struct.pack_into('<i', res, 68, int(user_save.get('wf_animals', 0)))
        struct.pack_into('<i', res, 72, int(user_save.get('spin_tickets', 0)))
        struct.pack_into('<i', res, 76, int(user_save.get('pass_xp', 0)))
        struct.pack_into('<i', res, 131, int(user_save.get('money_spin_tickets', 0)))
    else:
        struct.pack_into('<i', res, 72, int(spin_tickets))
        struct.pack_into('<i', res, 76, int(pass_xp))
        struct.pack_into('<i', res, 131, int(money_spin_tickets))
    return bytes(res)

def make_wallet_row(ident_bytes, money, gold, xp):
    return ident_bytes + struct.pack('<qqq', int(money), int(gold), int(xp))

def make_player_presence(ident_bytes, username, r=16, c=16, target_r=16, target_c=16, move_time=0, travel_ms=1000, location_type=0):
    pp_path = os.path.join(OFFLINE_DIR, "player_presence_template_row.bin")
    if os.path.exists(pp_path):
        with open(pp_path, 'rb') as f:
            pp = bytearray(f.read())
    else:
        pp = bytearray(126)
    pp[:32] = ident_bytes
    pp[32] = int(location_type) & 0xFF # LocationType: 0=ownFarm, 1=visitFarm, 2=marketplace, 3=village
    pp[33:65] = ident_bytes
    name_bytes = (username or "Farmer").encode('utf-8').ljust(7, b' ')[:7]
    pp[65:69] = struct.pack('<I', 7)
    pp[69:76] = name_bytes
    struct.pack_into('<HHHH', pp, 76, r, c, target_r, target_c)
    if move_time > 0:
        arrival = move_time + max(400, travel_ms)
        struct.pack_into('<QQQ', pp, 84, move_time, move_time, arrival)
        struct.pack_into('<Q', pp, 115, move_time)
    if len(pp) >= 126:
        pp[108] = 0 if location_type == 0 else 1 # jobType: owner (0) or visitor (1)
        pp[123] = 1 if location_type == 2 else 0 # atMarketplace
        pp[125] = 1 if location_type == 3 else 0 # atVillage
    return bytes(pp)

def make_spin_result_row(spin_id, ident_bytes, batch_id, reward_type, wheel_type, reward_data=0):
    b = bytearray()
    b.extend(struct.pack('<Q', int(spin_id)))       # 0: id (8)
    b.extend(ident_bytes)                          # 1: identity (32)
    b_batch = (batch_id or "").encode('utf-8')
    b.extend(struct.pack('<I', len(b_batch)) + b_batch) # 2: batchId string (4 + len)
    b.extend(struct.pack('<B', int(reward_type)))  # 3: reward (1)
    b.extend(struct.pack('<B', int(wheel_type)))   # 4: wheelType (1)
    b.extend(struct.pack('<i', int(reward_data)))  # 5: rewardData (4)
    return bytes(b)

def make_quest_slot_row(quest_id, ident_bytes, slot, template_id, progress, goal, rarity, reward_type_tag, reward_amount, cooldown_until=0, expires_at=0):
    b = bytearray()
    b.extend(struct.pack('<Q', int(quest_id)))           # 0: id (8)
    b.extend(ident_bytes)                               # 1: identity (32)
    b.extend(struct.pack('<B', int(slot)))               # 2: slot (1)
    b.extend(struct.pack('<H', int(template_id)))        # 3: questTemplateId (2)
    b.extend(struct.pack('<i', int(progress)))           # 4: progress (4)
    b.extend(struct.pack('<I', 2) + b'[]')               # 5: progressIds: "[]" (6)
    b.extend(struct.pack('<i', int(goal)))               # 6: goal (4)
    b.extend(struct.pack('<B', int(rarity)))             # 7: rarity (1)
    b.extend(struct.pack('<B', int(reward_type_tag)))    # 8: rewardType (1)
    b.extend(struct.pack('<i', int(reward_amount)))      # 9: rewardAmount (4)
    b.extend(struct.pack('<Q', int(cooldown_until)))     # 10: cooldownUntil (8)
    b.extend(struct.pack('<Q', int(expires_at)))         # 11: expiresAt (8)
    return bytes(b)

def generate_random_quest(quest_id, slot, level=1):
    tmpl_choices = [
        # (questTemplateId, typeToCollect, rarity, rewardType, (min_goal, max_goal), (min_reward, max_reward))
        (1, 'harvest_seed', 1, 0, (10, 15), (600, 1500)),    # 🌾 Tarla / Buğday Hasadı (10-15 hasat, Para ödülü)
        (1, 'harvest_seed', 1, 2, (10, 15), (100, 250)),     # 🌾 Tarla Hasadı (10-15 hasat, XP ödülü)
        (1, 'harvest_animal', 1, 0, (4, 8), (500, 1200)),     # 🐔 Hayvan Hasadı (4-8 hasat, Para ödülü)
        (2, 'harvest_animal', 3, 1, (6, 12), (2, 5)),         # 🐔 Hayvan Hasadı (Altın ödülü)
        (5, 'harvest_tree', 2, 0, (4, 8), (700, 1600)),       # 🌳 Ağaç Hasadı (4-8 hasat, Para ödülü)
        (6, 'harvest_tree', 3, 12, (5, 10), (1, 2)),          # 🌳 Ağaç Hasadı (Bilet ödülü)
    ]
    tmpl_id, ttc, rarity, rw_type, (g_min, g_max), (r_min, r_max) = random.choice(tmpl_choices)
    goal = random.randint(g_min, g_max)
    reward_amt = random.randint(r_min, r_max)
    return {
        "id": quest_id,
        "slot": slot,
        "quest_template_id": tmpl_id,
        "progress": 0,
        "goal": goal,
        "rarity": rarity,
        "reward_type": rw_type,
        "reward_amount": reward_amt,
        "type_to_collect": ttc,
        "cooldown_until": 0,
        "expires_at": 0
    }

def make_player_row(ident_bytes, player_id=28751, nickname="Farmer", money=2500, gold=20, xp=0, level=1, online=True, rank=0, farm_size=32, background_id=0, language=0, status_visible=True):
    b = bytearray()
    b.extend(ident_bytes)
    b.extend(struct.pack('<Q', int(player_id)))
    nick_bytes = (nickname or "Farmer").encode('utf-8').ljust(7, b' ')[:7]
    b.extend(struct.pack('<I', len(nick_bytes)))
    b.extend(nick_bytes)
    b.extend(struct.pack('<q', int(money)))
    b.extend(struct.pack('<q', int(gold)))
    b.extend(struct.pack('<q', int(xp)))
    b.extend(struct.pack('<I', int(level)))
    b.append(1 if online else 0)
    b.append(int(rank) & 0xFF)
    b.append(int(farm_size) & 0xFF)
    b.append(int(background_id) & 0xFF)
    b.append(0) # hasBoughtGold
    b.append(1 if status_visible else 0) # statusVisible
    b.extend(struct.pack('<I', 0)) # friendCount
    b.extend(struct.pack('<i', 0)) # giftsSent
    b.extend(struct.pack('<i', 0)) # giftsReceived
    b.append(int(language) & 0xFF) # language (0=EN, 1=DE, 7=TR, etc.)
    now_micros = int(time.time() * 1000000)
    b.extend(struct.pack('<Q', now_micros)) # lastSeenAt
    b.extend(struct.pack('<Q', now_micros)) # createdAt
    b.append(1) # tutorialDone
    return bytes(b)

def make_player_full_row(ident_bytes, user_save, farm_size=None):
    if farm_size is None:
        farm_size = user_save.get('farm_size', 32)
    return make_player_row(
        ident_bytes,
        player_id=user_save.get('player_id', 28751),
        nickname=user_save.get('username', 'Farmer'),
        money=user_save.get('money', 2500),
        gold=user_save.get('gold', 20),
        xp=user_save.get('xp', 0),
        level=user_save.get('level', 1),
        online=True,
        rank=user_save.get('rank', 0),
        farm_size=farm_size,
        background_id=user_save.get('background_id', 0),
        language=user_save.get('language', 0),
        status_visible=user_save.get('status_visible', True)
    )

def make_player_settings_row(ident_bytes, user_save):
    st = user_save.get('user_settings')
    if not isinstance(st, dict):
        st = {}

    prefix = st.get('prefix', '')
    badge_name = st.get('badge_name', '')
    ignore_list = st.get('ignore_list', '')
    join_msg = st.get('join_msg_visible', True)
    block_fr = st.get('block_friend_requests', False)
    block_rank = st.get('block_ranking_visit', False)
    sound_enabled = st.get('sound_enabled', True)
    music_enabled = st.get('music_enabled', True)
    free_skin = st.get('free_skin_change', False)
    tree_trans = st.get('tree_transparent', False)
    bld_trans = st.get('building_transparent', False)
    dec_trans = st.get('decoration_transparent', False)
    anim_off = st.get('animation_off', False)
    bg_id = user_save.get('background_id', 0)
    last_chat = st.get('last_chat_time', 0)
    last_whisper = st.get('last_whisper_from', '')
    sound_vol = float(st.get('sound_volume', 1.0))
    music_vol = float(st.get('music_volume', 1.0))
    last_report = st.get('last_report_time', 0)
    work_tools = st.get('work_tools_default', 0)
    chat_trans = st.get('chat_translation', False)

    b = bytearray()
    b.extend(ident_bytes)                                                # 0: identity (32B)
    b.extend(struct.pack('<I', len(prefix)) + prefix.encode('utf-8'))    # 1: prefix
    b.extend(struct.pack('<I', len(badge_name)) + badge_name.encode('utf-8')) # 2: badgeName
    b.extend(struct.pack('<I', len(ignore_list)) + ignore_list.encode('utf-8')) # 3: ignoreList
    b.append(1 if join_msg else 0)                                      # 4: joinMsgVisible
    b.append(1 if block_fr else 0)                                      # 5: blockFriendRequests
    b.append(1 if block_rank else 0)                                    # 6: blockRankingVisit
    b.append(1 if sound_enabled else 0)                                  # 7: soundEnabled
    b.append(1 if music_enabled else 0)                                  # 8: musicEnabled
    b.append(1 if free_skin else 0)                                      # 9: freeSkinChange
    b.append(1 if tree_trans else 0)                                     # 10: treeTransparent
    b.append(1 if bld_trans else 0)                                      # 11: buildingTransparent
    b.append(1 if dec_trans else 0)                                      # 12: decorationTransparent
    b.append(1 if anim_off else 0)                                       # 13: animationOff
    b.append(int(bg_id) & 0xFF)                                          # 14: background
    b.extend(struct.pack('<Q', int(last_chat)))                          # 15: lastChatTime
    b.extend(struct.pack('<I', len(last_whisper)) + last_whisper.encode('utf-8')) # 16: lastWhisperFrom
    b.extend(struct.pack('<f', sound_vol))                               # 17: soundVolume
    b.extend(struct.pack('<f', music_vol))                               # 18: musicVolume
    b.extend(struct.pack('<Q', int(last_report)))                        # 19: lastReportTime
    b.append(int(work_tools) & 0xFF)                                     # 20: workToolsDefault
    b.append(1 if chat_trans else 0)                                     # 21: chatTranslation
    return bytes(b)

def encode_bsatn_row_list(chunks, explicit_offsets=None):
    """Encodes a list of byte chunks into SpacetimeDB BsatnRowList (RowSizeHint + byteArray)."""
    pkt = bytearray()
    if not chunks:
        pkt.append(0x00) # RowSizeHint::FixedSize
        pkt.extend(struct.pack('<H', 0))
        pkt.extend(struct.pack('<I', 0))
        return pkt

    if explicit_offsets is not None:
        raw_data = b''.join(chunks)
        pkt.append(0x01) # RowSizeHint::RowOffsets
        pkt.extend(struct.pack('<I', len(explicit_offsets)))
        for off in explicit_offsets:
            pkt.extend(struct.pack('<Q', off))
        pkt.extend(struct.pack('<I', len(raw_data)))
        pkt.extend(raw_data)
        return pkt

    lens = [len(c) for c in chunks]
    if len(chunks) > 1 and len(set(lens)) > 1:
        # Multiple rows with varying sizes: MUST use RowOffsets
        pkt.append(0x01) # RowSizeHint::RowOffsets
        pkt.extend(struct.pack('<I', len(chunks)))
        off = 0
        for c in chunks:
            pkt.extend(struct.pack('<Q', off))
            off += len(c)
        total_len = sum(lens)
        pkt.extend(struct.pack('<I', total_len))
        for c in chunks:
            pkt.extend(c)
    else:
        # Single row or all rows have identical length
        row_len = lens[0] if chunks else 0
        total_len = sum(lens)
        pkt.append(0x00) # RowSizeHint::FixedSize
        pkt.extend(struct.pack('<H', row_len))
        pkt.extend(struct.pack('<I', total_len))
        for c in chunks:
            pkt.extend(c)
    return pkt

def build_tag4(tables):
    if not tables:
        return b''
    pkt = bytearray()
    pkt.append(0x00) # uncompressed
    pkt.append(0x04) # Tag 4 (TransactionUpdate)

    from collections import defaultdict
    qs_map = defaultdict(lambda: defaultdict(lambda: {
        'inserts': [],
        'deletes': [],
        'ins_offsets': None,
        'del_offsets': None
    }))
    for item in tables:
        if len(item) == 3:
            tname, row_len, insert_data = item
            del_len = 0
            delete_data = b''
            offsets = None
        elif len(item) == 4:
            tname, row_len, insert_data, delete_data = item
            del_len = len(delete_data) if delete_data else row_len
            offsets = None
        elif len(item) == 5:
            if isinstance(item[4], (list, tuple)):
                tname, row_len, insert_data, delete_data, offsets = item
                del_len = len(delete_data) if delete_data else row_len
            else:
                tname, row_len, insert_data, del_len, delete_data = item
                offsets = None
        else:
            continue

        if tname == b'player_presence':
            target_qs = [1, 3]
        elif tname in (b'farm_tile', b'stall_animal'):
            target_qs = [3]
        else:
            target_qs = [1]
        for qid in target_qs:
            entry = qs_map[qid][tname]
            if offsets is not None:
                entry['ins_offsets'] = offsets
                if insert_data:
                    entry['inserts'].append(insert_data)
            else:
                if insert_data:
                    if row_len > 0 and len(insert_data) > row_len and len(insert_data) % row_len == 0:
                        for offset in range(0, len(insert_data), row_len):
                            entry['inserts'].append(insert_data[offset:offset+row_len])
                    else:
                        entry['inserts'].append(insert_data)
            if delete_data:
                if del_len > 0 and len(delete_data) > del_len and len(delete_data) % del_len == 0:
                    for offset in range(0, len(delete_data), del_len):
                        entry['deletes'].append(delete_data[offset:offset+del_len])
                else:
                    entry['deletes'].append(delete_data)

    pkt.extend(struct.pack('<I', len(qs_map)))
    for qs_id in sorted(qs_map.keys()):
        tbl_dict = qs_map[qs_id]
        pkt.extend(struct.pack('<I', qs_id))
        pkt.extend(struct.pack('<I', len(tbl_dict)))
        for tname in sorted(tbl_dict.keys()):
            entry = tbl_dict[tname]
            pkt.extend(struct.pack('<I', len(tname)) + tname)
            pkt.extend(struct.pack('<I', 1))
            pkt.append(0x00) # TableUpdateRows::PersistentTable
            # inserts:
            pkt.extend(encode_bsatn_row_list(entry['inserts'], entry['ins_offsets']))
            # deletes:
            pkt.extend(encode_bsatn_row_list(entry['deletes'], entry['del_offsets']))
    return bytes(pkt)

def build_tag6(req_id, tables=None):
    if tables is None:
        tables = []
    pkt = bytearray()
    pkt.append(0x00) # uncompressed
    pkt.append(0x06) # Tag 6 (ReducerResult)
    pkt.extend(struct.pack('<I', req_id))
    pkt.extend(struct.pack('<Q', int(time.time() * 1000000))) # micros

    if not tables:
        pkt.append(0x01) # ReducerOutcome::OkEmpty (unit)
        return bytes(pkt)

    pkt.append(0x00) # ReducerOutcome::Ok
    pkt.extend(struct.pack('<I', 0)) # retValue: empty byteArray

    from collections import defaultdict
    qs_map = defaultdict(lambda: defaultdict(lambda: {
        'inserts': [],
        'deletes': [],
        'ins_offsets': None,
        'del_offsets': None
    }))
    for item in tables:
        if len(item) == 3:
            tname, ins_len, insert_data = item
            del_len = 0
            delete_data = b''
            offsets = None
        elif len(item) == 4:
            tname, row_len, insert_data, delete_data = item
            ins_len = row_len
            del_len = len(delete_data) if delete_data else row_len
            offsets = None
        elif len(item) == 5:
            if isinstance(item[4], (list, tuple)):
                tname, row_len, insert_data, delete_data, offsets = item
                ins_len = row_len
                del_len = len(delete_data) if delete_data else row_len
            else:
                tname, ins_len, insert_data, del_len, delete_data = item
                offsets = None
        else:
            continue

        if tname == b'player_presence':
            target_qs = [1, 3]
        elif tname in (b'farm_tile', b'stall_animal'):
            target_qs = [3]
        else:
            target_qs = [1]
        for qid in target_qs:
            entry = qs_map[qid][tname]
            if offsets is not None:
                entry['ins_offsets'] = offsets
                if insert_data:
                    entry['inserts'].append(insert_data)
            else:
                if insert_data:
                    if ins_len > 0 and len(insert_data) > ins_len and len(insert_data) % ins_len == 0:
                        for offset in range(0, len(insert_data), ins_len):
                            entry['inserts'].append(insert_data[offset:offset+ins_len])
                    else:
                        entry['inserts'].append(insert_data)
            if delete_data:
                if del_len > 0 and len(delete_data) > del_len and len(delete_data) % del_len == 0:
                    for offset in range(0, len(delete_data), del_len):
                        entry['deletes'].append(delete_data[offset:offset+del_len])
                else:
                    entry['deletes'].append(delete_data)

    pkt.extend(struct.pack('<I', len(qs_map)))
    for qs_id in sorted(qs_map.keys()):
        tbl_dict = qs_map[qs_id]
        pkt.extend(struct.pack('<I', qs_id))
        pkt.extend(struct.pack('<I', len(tbl_dict)))
        for tname in sorted(tbl_dict.keys()):
            entry = tbl_dict[tname]
            pkt.extend(struct.pack('<I', len(tname)) + tname)
            pkt.extend(struct.pack('<I', 1)) # TableUpdateRows vector length is always 1
            pkt.append(0x00) # TableUpdateRows::PersistentTable
            # serialize inserts
            pkt.extend(encode_bsatn_row_list(entry['inserts'], entry['ins_offsets']))
            # serialize deletes
            pkt.extend(encode_bsatn_row_list(entry['deletes'], entry['del_offsets']))

    return bytes(pkt)

def get_user_template(username, money=2500, gold=20, xp=0, level=1, farm_size=32, background_id=0, character=None, language=0, status_visible=True):
    tmpl_path = os.path.join(OFFLINE_DIR, "official_world_template_modded.bin")
    if not os.path.exists(tmpl_path):
        tmpl_path = os.path.join(OFFLINE_DIR, "official_world_template.bin")
    with open(tmpl_path, 'rb') as f:
        raw = f.read()
    dec = bytearray(brotli.decompress(raw[1:]))
    pos = dec.find(b'Noxaren\xb8\x0b\x00\x00\x00\x00\x00\x00')
    if pos != -1:
        name_bytes = (username or "Farmer").encode('utf-8').ljust(7, b' ')[:7]
        dec[pos:pos+7] = name_bytes
        dec[pos+7:pos+15] = struct.pack('<q', int(money))
        dec[pos+15:pos+23] = struct.pack('<q', int(gold))
        dec[pos+23:pos+31] = struct.pack('<q', int(xp))
        dec[pos+31:pos+35] = struct.pack('<I', int(level))
        dec[pos+35] = 1 # online
        dec[pos+36] = 0 # rank
        dec[pos+37] = int(farm_size) & 0xFF # farmSize: u8 (32)
        dec[pos+38] = int(background_id) & 0xFF # backgroundId: u8
        dec[pos+40] = 1 if status_visible else 0 # statusVisible
        dec[pos+53] = int(language) & 0xFF # language (0=EN, 1=DE, 7=TR, etc.)

    # Patch player_character in world template
    pc_pos = dec.find(b'player_character\x004\x00')
    if pc_pos != -1:
        row_pos = dec.find(DEFAULT_PLAYER_IDENTITY_BYTES, pc_pos)
        if row_pos != -1 and character and len(character) == 20:
            dec[row_pos+32:row_pos+52] = bytes(character)

    # Patch global_config in world template
    gc_pos = dec.find(b'global_config\x00\x14\x00\x14\x00\x00\x00')
    if gc_pos != -1:
        row_pos = gc_pos + len(b'global_config\x00\x14\x00\x14\x00\x00\x00')
        active_season = 1 if background_id == 1 else (2 if background_id == 2 else 0)
        active_event = 1 if background_id == 1 else (7 if background_id == 2 else 0)
        dec[row_pos + 1] = active_season
        dec[row_pos + 2] = active_event

    return bytearray([0x01]) + brotli.compress(bytes(dec), quality=6)

def pack_ws_frame(payload, opcode=2):
    l = len(payload)
    b0 = 0x80 | opcode
    if l < 126:
        h = bytes([b0, l])
    elif l <= 65535:
        h = bytes([b0, 126]) + struct.pack('>H', l)
    else:
        h = bytes([b0, 127]) + struct.pack('>Q', l)
    return h + payload

def read_ws_frame(sock):
    header = bytearray()
    while len(header) < 2:
        try:
            chunk = sock.recv(2 - len(header))
            if not chunk: return None, None
            header.extend(chunk)
        except Exception:
            return None, None
    b0, b1 = header[0], header[1]
    opcode = b0 & 0x0f
    masked = (b1 & 0x80) != 0
    payload_len = b1 & 0x7f
    if payload_len == 126:
        ext = bytearray()
        while len(ext) < 2:
            chunk = sock.recv(2 - len(ext))
            if not chunk: return None, None
            ext.extend(chunk)
        payload_len = struct.unpack('>H', ext)[0]
    elif payload_len == 127:
        ext = bytearray()
        while len(ext) < 8:
            chunk = sock.recv(8 - len(ext))
            if not chunk: return None, None
            ext.extend(chunk)
        payload_len = struct.unpack('>Q', ext)[0]
    mask = bytearray()
    if masked:
        while len(mask) < 4:
            chunk = sock.recv(4 - len(mask))
            if not chunk: return None, None
            mask.extend(chunk)
    data = bytearray()
    while len(data) < payload_len:
        chunk = sock.recv(min(65536, payload_len - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if masked and mask:
        data = bytearray(b ^ mask[i % 4] for i, b in enumerate(data))
    return opcode, bytes(data)

def send_fragmented_ws(sock, payload, chunk_size=4096, lock=None):
    total = len(payload)
    offset = 0
    first = True
    chunks = []
    while offset < total:
        chunk = payload[offset:offset+chunk_size]
        offset += len(chunk)
        is_fin = (offset >= total)
        op = 2 if first else 0
        first = False
        b0 = (0x80 if is_fin else 0x00) | op
        l = len(chunk)
        if l < 126:
            h = bytes([b0, l])
        elif l <= 65535:
            h = bytes([b0, 126]) + struct.pack(">H", l)
        else:
            h = bytes([b0, 127]) + struct.pack(">Q", l)
        chunks.append(h + chunk)
    all_bytes = b''.join(chunks)
    if lock:
        with lock:
            sock.sendall(all_bytes)
    else:
        sock.sendall(all_bytes)

def run_spacetimedb_sql(sql_str):
    try:
        req = urllib.request.Request(
            'https://farmerreborn.de/game/spacetimedb/v1/database/ventrue-farmer-db/sql',
            data=sql_str.encode('utf-8'),
            headers={'Content-Type': 'text/plain'}
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode('utf-8'))
    except Exception as e:
        sys.stdout.write(f"❌ [SQL QUERY ERROR] {sql_str[:50]}... -> {e}\n")
        return None

def perform_offline_backup(nickname=None, identity=None):
    try:
        target_ident = identity
        target_nick = nickname
        player_data = None

        if not target_ident and not target_nick:
            save_file = os.path.join(OFFLINE_DIR, "savegame.json")
            if os.path.exists(save_file):
                try:
                    with open(save_file, "r", encoding="utf-8") as f:
                        prev = json.load(f)
                        target_ident = prev.get("identity")
                        target_nick = prev.get("nickname")
                except Exception:
                    pass

        if target_nick and not target_ident:
            res = run_spacetimedb_sql(f"SELECT * FROM player WHERE nickname = '{target_nick}'")
            if res and len(res) > 0 and len(res[0].get('rows', [])) > 0:
                player_data = res
                row = res[0]['rows'][0]
                target_ident = row[0][0] if isinstance(row[0], list) and row[0] else str(row[0])

        if target_ident and not player_data:
            player_data = run_spacetimedb_sql(f"SELECT * FROM player WHERE identity = '{target_ident}'")
            if player_data and len(player_data[0].get('rows', [])) > 0:
                row = player_data[0]['rows'][0]
                target_nick = row[2]

        if not target_ident:
            return {"status": "error", "message": "Kullanıcı verisi bulunamadı"}

        char_data = run_spacetimedb_sql(f"SELECT * FROM player_character WHERE identity = '{target_ident}'")
        tiles_data = run_spacetimedb_sql(f"SELECT * FROM farm_tile WHERE owner_id = '{target_ident}'")
        animals_data = run_spacetimedb_sql(f"SELECT * FROM stall_animal WHERE owner_id = '{target_ident}'")
        achieve_data = run_spacetimedb_sql(f"SELECT * FROM achievement WHERE identity = '{target_ident}'")

        backup = {
            "nickname": target_nick,
            "identity": target_ident,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "player": player_data,
            "player_character": char_data,
            "farm_tile": tiles_data,
            "stall_animal": animals_data,
            "achievement": achieve_data
        }

        save_path = os.path.join(OFFLINE_DIR, "savegame.json")
        with open(save_path, "w", encoding="utf-8") as f:
            json.dump(backup, f, indent=2)

        p_row = player_data[0]['rows'][0] if player_data and len(player_data) > 0 and len(player_data[0].get('rows', [])) > 0 else []
        tiles_count = len(tiles_data[0].get('rows', [])) if tiles_data and len(tiles_data) > 0 else 0

        return {
            "status": "ok",
            "message": "Çiftlik verileri diske kaydedildi",
            "nickname": target_nick,
            "identity": target_ident,
            "tiles_count": tiles_count,
            "money": p_row[3] if len(p_row) > 3 else 0,
            "gold": p_row[4] if len(p_row) > 4 else 0,
            "level": p_row[6] if len(p_row) > 6 else 1,
            "saved_at": backup["saved_at"]
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


class LocalGameHandler(http.server.SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        self.range_length = None
        super().__init__(*args, directory=GAME_DIR, **kwargs)

    def log_message(self, format, *args):
        try:
            msg = format % args
        except Exception:
            msg = " ".join(str(a) for a in args)
        sys.stdout.write(f"[{self.log_date_time_string()}] {msg}\n")

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS, HEAD')
        self.send_header('Access-Control-Allow-Headers', '*')
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        global IS_OFFLINE_MODE, LAST_LOGGED_IN_USER
        norm_path = self.path[5:] if self.path.startswith('/game/') else self.path

        # 🔑 SPACETIMEDB WEBSOCKET TOKEN EXCHANGE
        if 'websocket-token' in norm_path:
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length > 0: self.rfile.read(content_length)
            auth_hdr = self.headers.get('Authorization', '')
            token_val = secrets.token_urlsafe(32)
            username = None
            if 'Bearer ' in auth_hdr:
                id_tok = auth_hdr.split('Bearer ', 1)[1].strip()
                username = WS_TOKEN_TO_USER.get(id_tok) or db_manager.db_get_session(id_tok)
                if not username:
                    try:
                        parts = id_tok.split('.')
                        if len(parts) >= 2:
                            pad = len(parts[1]) % 4
                            p_b64 = parts[1] + ('=' * (4 - pad) if pad else '')
                            jwt_payload = json.loads(base64.urlsafe_b64decode(p_b64).decode('utf-8'))
                            username = jwt_payload.get('name') or jwt_payload.get('username')
                    except Exception:
                        pass
            if username:
                WS_TOKEN_TO_USER[token_val] = username
                db_manager.db_set_session(token_val, username)
            resp_bytes = json.dumps({"token": token_val}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            self.log_message(f"🔑 [WEBSOCKET TOKEN] websocket-token exchange başarılı (Kullanıcı: {username or 'Bilinmiyor'})")
            return

        # 🔑 AUTH REFRESH
        if 'auth/refresh' in norm_path:
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length > 0: self.rfile.read(content_length)
            now = int(time.time())
            ident = DEFAULT_PLAYER_IDENTITY
            header_b64 = base64.urlsafe_b64encode(b'{"typ":"JWT","alg":"HS256"}').decode('utf-8').rstrip('=')
            jwt_payload = {"sub": ident, "iat": now, "exp": now + 86400}
            payload_b64 = base64.urlsafe_b64encode(json.dumps(jwt_payload).encode('utf-8')).decode('utf-8').rstrip('=')
            sig = base64.urlsafe_b64encode(hashlib.sha256(f"{header_b64}.{payload_b64}".encode('utf-8')).digest()).decode('utf-8').rstrip('=')
            res = {
                "status": "ok",
                "idToken": f"{header_b64}.{payload_b64}.{sig}",
                "refreshToken": secrets.token_urlsafe(32),
                "expiresIn": 86400
            }
            resp_bytes = json.dumps(res).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            self.log_message("🔑 [AUTH REFRESH] idToken yenilendi")
            return

        # 🌾 AUTH REGISTRATION: 100% Vanilla Farm Creation
        if norm_path.startswith('/api/auth/register') or norm_path.startswith('/auth/register'):
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length) if content_length > 0 else b'{}'
                try:
                    payload = json.loads(body.decode('utf-8'))
                except Exception:
                    payload = {}
                username = (payload.get('username') or payload.get('email') or payload.get('name') or '').strip()
                if '@' in username:
                    username = username.split('@')[0]
                password = payload.get('password') or ''
                if not username or not password:
                    resp_bytes = json.dumps({"status": "error", "message": "Kullanıcı adı ve şifre zorunludur."}).encode('utf-8')
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp_bytes)))
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                users = load_users()
                save_path = os.path.join(OFFLINE_DIR, f"savegame_{username}.json")
                lower_path = os.path.join(OFFLINE_DIR, f"savegame_{username.lower()}.json")
                if username.lower() in users or os.path.exists(save_path) or os.path.exists(lower_path):
                    resp_bytes = json.dumps({"status": "error", "message": "Bu kullanıcı adı zaten alınmış. Lütfen 'Giriş Yap' sekmesini kullanın."}).encode('utf-8')
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp_bytes)))
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                ident = "0xc200" + secrets.token_hex(30)
                now = int(time.time())

                req_lang = payload.get('language')
                if req_lang is None:
                    acc_lang = self.headers.get('Accept-Language', '').lower()
                    req_lang = 7 if ('tr' in acc_lang and not acc_lang.startswith('en')) else 0

                # 100% Vanilla Starter Save
                save_data = load_user_save(username)
                save_data["password"] = password
                save_data["language"] = int(req_lang)
                save_user_save(save_data, username)

                # Store in accounts
                LAST_LOGGED_IN_USER = username
                accs = load_accounts()
                for a in accs:
                    a['isDefault'] = False
                accs.append({
                    "username": username,
                    "password": password,
                    "isDefault": True,
                    "addedAt": save_data["created_at"]
                })
                save_accounts(accs)

                # Store in users.json
                users[username.lower()] = {
                    "username": username,
                    "password": password,
                    "identity": ident,
                    "createdAt": save_data["created_at"]
                }
                save_users(users)

                header_b64 = base64.urlsafe_b64encode(b'{"typ":"JWT","alg":"HS256"}').decode('utf-8').rstrip('=')
                jwt_payload = {"sub": ident, "name": username, "iat": now, "exp": now + 86400}
                payload_b64 = base64.urlsafe_b64encode(json.dumps(jwt_payload).encode('utf-8')).decode('utf-8').rstrip('=')
                sig = base64.urlsafe_b64encode(hashlib.sha256(f"{header_b64}.{payload_b64}".encode('utf-8')).digest()).decode('utf-8').rstrip('=')
                id_token = f"{header_b64}.{payload_b64}.{sig}"
                WS_TOKEN_TO_USER[id_token] = username
                db_manager.db_set_session(id_token, username)

                res = {
                    "status": "ok",
                    "idToken": id_token,
                    "refreshToken": secrets.token_urlsafe(32),
                    "expiresIn": 86400,
                    "username": username,
                    "identity": ident
                }
                resp_bytes = json.dumps(res).encode('utf-8')
                self.log_message(f"🌾 [KAYIT TAMAMLANDI] Yeni vanilla çiftlik oluşturuldu: {username} (Seviye 1, 2.500 Para, 20 Altın, 18 Tarla/Obje)")
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)
                return
            except Exception as e:
                resp_bytes = json.dumps({"status": "error", "message": f"Kayıt işlemi başarısız: {str(e)}"}).encode('utf-8')
                self.send_response(500)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)
                return

        # 🌾 AUTH LOGIN for Private Server
        if norm_path.startswith('/api/auth/login') or norm_path.startswith('/auth/login'):
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length) if content_length > 0 else b'{}'
                try:
                    payload = json.loads(body.decode('utf-8'))
                except Exception:
                    payload = {}
                username = (payload.get('username') or payload.get('name') or '').strip()
                if '@' in username:
                    username = username.split('@')[0]
                password = payload.get('password') or ''
                if not username or not password:
                    resp_bytes = json.dumps({"status": "error", "message": "Kullanıcı adı ve şifre zorunludur."}).encode('utf-8')
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp_bytes)))
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                users = load_users()
                u_entry = users.get(username.lower())
                if not u_entry:
                    save_path = os.path.join(OFFLINE_DIR, f"savegame_{username}.json")
                    lower_path = os.path.join(OFFLINE_DIR, f"savegame_{username.lower()}.json")
                    chosen_path = save_path if os.path.exists(save_path) else (lower_path if os.path.exists(lower_path) else None)
                    if chosen_path:
                        try:
                            with open(chosen_path, "r", encoding="utf-8") as f:
                                sdata = json.load(f)
                            saved_pw = sdata.get("password")
                            if not saved_pw or saved_pw == password:
                                ident = sdata.get("owner_id") or ("0xc200" + secrets.token_hex(30))
                                u_entry = {
                                    "username": sdata.get("username", username),
                                    "password": password,
                                    "identity": ident,
                                    "createdAt": sdata.get("created_at", time.strftime("%Y-%m-%d %H:%M:%S"))
                                }
                                users[username.lower()] = u_entry
                                save_users(users)
                        except Exception:
                            pass

                if not u_entry:
                    resp_bytes = json.dumps({"status": "error", "message": "Kullanıcı bulunamadı. Lütfen kayıt olun."}).encode('utf-8')
                    self.send_response(401)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp_bytes)))
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                if u_entry.get('password') and u_entry.get('password') != password:
                    resp_bytes = json.dumps({"status": "error", "message": "Hatalı şifre."}).encode('utf-8')
                    self.send_response(401)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp_bytes)))
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                LAST_LOGGED_IN_USER = u_entry['username']
                accs = load_accounts()
                for a in accs:
                    a['isDefault'] = (a.get('username', '').lower() == u_entry['username'].lower())
                save_accounts(accs)
                now = int(time.time())
                ident = u_entry.get('identity', "0xc200" + secrets.token_hex(30))
                header_b64 = base64.urlsafe_b64encode(b'{"typ":"JWT","alg":"HS256"}').decode('utf-8').rstrip('=')
                jwt_payload = {"sub": ident, "name": u_entry['username'], "iat": now, "exp": now + 86400}
                payload_b64 = base64.urlsafe_b64encode(json.dumps(jwt_payload).encode('utf-8')).decode('utf-8').rstrip('=')
                sig = base64.urlsafe_b64encode(hashlib.sha256(f"{header_b64}.{payload_b64}".encode('utf-8')).digest()).decode('utf-8').rstrip('=')
                id_token = f"{header_b64}.{payload_b64}.{sig}"
                WS_TOKEN_TO_USER[id_token] = u_entry['username']
                db_manager.db_set_session(id_token, u_entry['username'])
                res = {
                    "status": "ok",
                    "idToken": id_token,
                    "refreshToken": secrets.token_urlsafe(32),
                    "expiresIn": 86400,
                    "username": u_entry['username'],
                    "identity": ident
                }
                resp_bytes = json.dumps(res).encode('utf-8')
                self.log_message(f"🌾 [GİRİŞ BAŞARILI] {u_entry['username']} sunucuya bağlandı")
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)
                return
            except Exception as e:
                resp_bytes = json.dumps({"status": "error", "message": f"Giriş işlemi başarısız: {str(e)}"}).encode('utf-8')
                self.send_response(500)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)
                return

        # Offline Backup API
        if norm_path.startswith('/api/offline/backup'):
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(body.decode('utf-8'))
            except Exception:
                payload = {}
            nick = payload.get('nickname')
            ident = payload.get('identity')
            res = perform_offline_backup(nick, ident)
            resp_bytes = json.dumps(res, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        if norm_path.startswith('/api/offline/toggle'):
            IS_OFFLINE_MODE = not IS_OFFLINE_MODE
            res = {"status": "ok", "offline_mode": IS_OFFLINE_MODE}
            resp_bytes = json.dumps(res).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        # Mute telemetry requests
        if norm_path.startswith('/telemetry'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return

        # VDS Accounts Storage API
        if norm_path.startswith('/api/accounts'):
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(body.decode('utf-8'))
            except Exception:
                payload = {}
            action = payload.get('action', 'save')
            username = (payload.get('username') or '').strip()
            password = payload.get('password') or ''
            is_default = payload.get('isDefault', False)

            accs = load_accounts()
            if action == 'save' and username:
                existing = next((a for a in accs if a.get('username', '').lower() == username.lower()), None)
                if existing:
                    if password:
                        existing['password'] = password
                    if is_default:
                        for a in accs:
                            a['isDefault'] = (a is existing)
                else:
                    if is_default:
                        for a in accs:
                            a['isDefault'] = False
                    accs.append({
                        "username": username,
                        "password": password,
                        "isDefault": is_default or len(accs) == 0,
                        "addedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
                    })
                save_accounts(accs)
            elif action == 'set_default' and username:
                for a in accs:
                    a['isDefault'] = (a.get('username', '').lower() == username.lower())
                save_accounts(accs)
            elif action == 'delete' and username:
                accs = [a for a in accs if a.get('username', '').lower() != username.lower()]
                if accs and not any(a.get('isDefault') for a in accs):
                    accs[0]['isDefault'] = True
                save_accounts(accs)
            elif action == 'replace_all' and isinstance(payload.get('accounts'), list):
                accs = payload['accounts']
                save_accounts(accs)

            resp_bytes = json.dumps({"status": "ok", "accounts": accs}, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        self.proxy_request('POST')

    def do_DELETE(self):
        norm_path = self.path[5:] if self.path.startswith('/game/') else self.path
        if norm_path.startswith('/api/accounts'):
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(body.decode('utf-8'))
            except Exception:
                payload = {}
            username = (payload.get('username') or '').strip()
            accs = load_accounts()
            if username:
                accs = [a for a in accs if a.get('username', '').lower() != username.lower()]
                if accs and not any(a.get('isDefault') for a in accs):
                    accs[0]['isDefault'] = True
                save_accounts(accs)
            resp_bytes = json.dumps({"status": "ok", "accounts": accs}, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return
        self.send_error(405, "Method Not Allowed")

    def do_GET(self):
        if '/root/Addressables/' in self.path:
            self.path = self.path.replace('/root/Addressables/', '/Addressables/')

        norm_path = self.path[5:] if self.path.startswith('/game/') else self.path

        # Accounts API - do not leak all users' credentials
        if norm_path.startswith('/api/accounts'):
            resp_bytes = json.dumps([], ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        # Offline Status Check
        if norm_path.startswith('/api/offline/status'):
            save_path = os.path.join(OFFLINE_DIR, "savegame.json")
            has_save = os.path.exists(save_path)
            save_info = None
            if has_save:
                try:
                    with open(save_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    save_info = {
                        "nickname": data.get("username") or data.get("nickname"),
                        "saved_at": data.get("saved_at") or data.get("created_at"),
                        "tiles_count": len(data.get("farm_tiles", [])),
                        "money": data.get("money", 2500),
                        "gold": data.get("gold", 20),
                        "level": data.get("level", 1)
                    }
                except Exception:
                    pass
            res = {
                "offline_mode": IS_OFFLINE_MODE,
                "has_savegame": has_save,
                "save_info": save_info,
                "wheel_boost": {
                    "gold_slot_7": "%60.0 (150 Ağırlık — 🔥 50 Altın Kazanma Şansı %60.0!)",
                    "money_slot_7": "%60.0 (150 Ağırlık — 🔥 1 Altın Çark Bileti Kazanma Şansı %60.0!)"
                }
            }
            resp_bytes = json.dumps(res, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        # WebSocket Upgrade Handling
        if self.headers.get('Upgrade', '').lower() == 'websocket':
            self.close_connection = True
            if IS_OFFLINE_MODE:
                self.handle_private_server_websocket()
            else:
                self.proxy_websocket()
            return

        if self.path.startswith('/telemetry/whoami'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.end_headers()
            self.wfile.write(b'127.0.0.1')
            return

        # Reverse proxy for APIs in online mode
        if not IS_OFFLINE_MODE and any(self.path.startswith(p) for p in [
            '/game/spacetimedb', '/spacetimedb',
            '/game/api', '/api',
            '/v1', '/identity', '/auth', '/oauth'
        ]):
            self.proxy_request('GET')
            return

        super().do_GET()

    def handle_private_server_websocket(self):
        """Standalone Private Server WebSocket handling with 60% Wheel Boost."""
        self.close_connection = True
        key = self.headers.get('Sec-WebSocket-Key', '')
        accept_raw = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode('utf-8')).digest()
        accept_str = base64.b64encode(accept_raw).decode('utf-8')

        handshake_resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_str}\r\n"
            "Sec-WebSocket-Protocol: v2.bsatn.spacetimedb\r\n\r\n"
        )
        self.connection.sendall(handshake_resp.encode('utf-8'))
        self.log_message("🌾 [PRIVATE SERVER] WebSocket Handshake Başarılı (v2.bsatn.spacetimedb)")

        # Determine user from query parameters, token mapping, or JWT
        username = None
        parsed_url = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed_url.query)
        if 'user' in qs:
            username = qs['user'][0]
        elif 'token' in qs:
            tok = qs['token'][0]
            username = WS_TOKEN_TO_USER.get(tok) or db_manager.db_get_session(tok)

        if not username:
            auth_hdr = self.headers.get('Authorization') or LAST_AUTH_HEADER or ''
            if 'Bearer ' in auth_hdr:
                token = auth_hdr.split('Bearer ', 1)[1].strip()
                username = WS_TOKEN_TO_USER.get(token) or db_manager.db_get_session(token)
                if not username:
                    try:
                        parts = token.split('.')
                        if len(parts) >= 2:
                            pad = len(parts[1]) % 4
                            p_b64 = parts[1] + ('=' * (4 - pad) if pad else '')
                            jwt_payload = json.loads(base64.urlsafe_b64decode(p_b64).decode('utf-8'))
                            username = jwt_payload.get('name') or jwt_payload.get('username')
                    except Exception:
                        pass

        if not username:
            username = "Guest"

        user_save = load_user_save(username)
        user_ident = DEFAULT_PLAYER_IDENTITY
        ident_bytes = DEFAULT_PLAYER_IDENTITY_BYTES
        self.log_message(f"🌾 [PRIVATE SERVER] Aktif Çiftlik: {user_save.get('username')} (Seviye {user_save.get('level')}, {user_save.get('money')} Para, {user_save.get('gold')} Altın)")

        sock = self.connection
        import threading
        ws_lock = threading.Lock()

        def safe_send(data):
            with ws_lock:
                try:
                    sock.sendall(data)
                except Exception:
                    pass

        # 1. Send InitialConnection frame (Tag 0, 440 bytes)
        init_path = os.path.join(OFFLINE_DIR, "initial_connection_template.bin")
        if os.path.exists(init_path):
            with open(init_path, 'rb') as f:
                init_data = bytearray(f.read())
            init_data[2:34] = DEFAULT_PLAYER_IDENTITY_BYTES
            safe_send(pack_ws_frame(bytes(init_data)))
            self.log_message("🌾 [PRIVATE SERVER] S2C #1 InitialConnection gönderildi (440 bayt)")

        user_presence = make_player_presence(ident_bytes, username, 16, 16, 16, 16, 0)
        player_r = 16
        player_c = 16
        target_r = 16
        target_c = 16
        last_move_at = int(time.time() * 1000)
        estimated_arrival_at = last_move_at
        spin_counter = 0
        # Store Query 3 req_id/qid for farm tile resyncs (leave_marketplace)
        q3_req_id = b'\x00\x00\x00\x03'
        q3_qid = b'\x03\x00\x00\x00'

        stop_heartbeat = False
        def heartbeat_worker():
            while not stop_heartbeat:
                time.sleep(1.5)
                try:
                    safe_send(pack_ws_frame(make_heartbeat_packet()))
                except Exception:
                    break

        hb_thread = threading.Thread(target=heartbeat_worker, daemon=True)
        hb_thread.start()

        while True:
            try:
                opcode, payload = read_ws_frame(sock)
                if opcode is None:
                    self.log_message("🌾 [PRIVATE SERVER] Socket read None (TCP kapandı)")
                    break
                if opcode == 8: # Close
                    code = int.from_bytes(payload[:2], 'big') if len(payload) >= 2 else 1005
                    reason = payload[2:].decode('utf-8', errors='ignore') if len(payload) > 2 else ''
                    self.log_message(f"🌾 [PRIVATE SERVER] Client WebSocket Close Frame gönderdi: kod {code}, neden: {reason}")
                    break
                if opcode == 9: # Ping
                    safe_send(pack_ws_frame(payload, opcode=10)) # Pong
                    continue
                if opcode != 2 or not payload:
                    continue

                # Query 1: Global configs + player
                if payload.startswith(b'\x00\x01') or b'achievement' in payload:
                    req_id = payload[1:5]
                    qid = payload[5:9]
                    self.log_message("🌾 [PRIVATE SERVER] Query 1 alındı -> 46 Tablo & %60 Çark Oranları gönderiliyor...")
                    template = get_user_template(
                        user_save.get('username', 'Farmer'),
                        money=user_save.get('money', 2500),
                        gold=user_save.get('gold', 20),
                        xp=user_save.get('xp', 0),
                        level=user_save.get('level', 1),
                        farm_size=user_save.get('farm_size', 32),
                        background_id=user_save.get('background_id', 0),
                        character=user_save.get('character'),
                        language=user_save.get('language', 0),
                        status_visible=user_save.get('status_visible', True)
                    )
                    send_fragmented_ws(sock, template, chunk_size=4096, lock=ws_lock)
                    # Initialize player wallet, spin ticket resources, achievements, backgrounds and active quests
                    init_wallet = make_wallet_row(ident_bytes, user_save.get('money', 2500), user_save.get('gold', 20), user_save.get('xp', 0))
                    init_res = make_resources_row(ident_bytes, user_save=user_save)
                    tag4_tables = [
                        (b'my_resources', 147, init_res, b''),
                        (b'player_wallet', 56, init_wallet, b'')
                    ]
                    # Pre-populate all achievements (0..38) so client local cache has every row
                    user_achs = user_save.setdefault('achievements', {})
                    all_ach_rows = []
                    ach_offsets = []
                    cur_offset = 0
                    for ach_id in range(39):
                        ach_str = str(ach_id)
                        entry = user_achs.get(ach_str, {"count": 0, "level": 0, "distinct_ids": []})
                        r_bytes = make_achievement_row(
                            ach_id + 1, ident_bytes, ach_id,
                            entry.get('count', 0), entry.get('level', 0),
                            entry.get('distinct_ids', [])
                        )
                        all_ach_rows.append(r_bytes)
                        ach_offsets.append(cur_offset)
                        cur_offset += len(r_bytes)
                    row_lens = {len(r) for r in all_ach_rows}
                    if len(row_lens) == 1:
                        tag4_tables.append((b'achievement', row_lens.pop(), b''.join(all_ach_rows), b''))
                    else:
                        tag4_tables.append((b'achievement', 0, b''.join(all_ach_rows), b'', ach_offsets))

                    # Send owned backgrounds (Normal 0 and Winter 1 are free & owned by default)
                    owned_bgs = user_save.setdefault('owned_backgrounds', [0, 1])
                    if 0 not in owned_bgs: owned_bgs.append(0)
                    if 1 not in owned_bgs: owned_bgs.append(1)
                    bg_rows = [make_background_row(bg_id, ident_bytes) for bg_id in owned_bgs]
                    tag4_tables.append((b'my_backgrounds', 41, b''.join(bg_rows), b''))

                    # Active quests with slot migration (4..6 -> 9..11)
                    if user_save.get('quests'):
                        for q in user_save['quests']:
                            if 4 <= q.get('slot', 0) <= 6:
                                q['slot'] = q['slot'] + 5
                        q_bytes = b''.join([
                            make_quest_slot_row(
                                q['id'], ident_bytes, q['slot'], q['quest_template_id'],
                                q['progress'], q['goal'], q['rarity'], q['reward_type'],
                                q['reward_amount'], q.get('cooldown_until', 0), q.get('expires_at', 0)
                            )
                            for q in user_save['quests']
                        ])
                        if q_bytes:
                            tag4_tables.append((b'my_quests', 79, q_bytes, b''))

                    # Send user settings (my_settings)
                    settings_bytes = make_player_settings_row(ident_bytes, user_save)
                    tag4_tables.append((b'my_settings', len(settings_bytes), settings_bytes, b''))

                    tag4_wallet_res = build_tag4(tag4_tables)
                    safe_send(pack_ws_frame(tag4_wallet_res))
                    self.log_message("✓ Query 1 tamamlandı (Dünya Şablonu + Cüzdan & Kaynaklar & Görevler Tag4 yüklendi)")
                    continue

                # Query 2: friend_link
                if payload.startswith(b'\x00\x02') or b'friend_link' in payload:
                    req_id = payload[1:5]
                    qid = payload[5:9]
                    friend_pkt = build_friend_link_packet(req_id, qid)
                    safe_send(pack_ws_frame(friend_pkt))
                    self.log_message("✓ Query 2 tamamlandı (friend_link)")
                    continue

                # Query 3: farm_tile + stall_animal + player_presence
                if payload.startswith(b'\x00\x03') or b'farm_tile' in payload:
                    req_id = payload[1:5]
                    qid = payload[5:9]
                    q3_req_id = req_id  # save for later resync (leave_marketplace)
                    q3_qid = qid
                    now_ms = int(time.time() * 1000)
                    tiles_data = [
                        make_starter_tile(
                            t['id'], ident_bytes, t['r'], t['c'],
                            crop_id=t.get('crop_id', 0),
                            field_state=t.get('field_state', 1),
                            object_id=t.get('object_id', 1),
                            object_type=t.get('object_type', 0),
                            finish_time=t.get('finish_time') if t.get('finish_time') else (now_ms + (t.get('finish_offset_min', 0) * 60000) if (t.get('field_state') == 2 or t.get('object_type', 0) != 0) else 0),
                            size_row=t.get('size_row', 1),
                            size_col=t.get('size_col', 1),
                            fertilizer_state=t.get('fertilizer_state', 0),
                            has_magic_dust=t.get('has_magic_dust', False),
                            rotation=t.get('rotation', 0)
                        )
                        for t in user_save.get('farm_tiles', [])
                    ]
                    farm_pkt = build_starter_farm_tile_packet(req_id, qid, ident_bytes, tiles_data, presence_bytes=user_presence)
                    safe_send(pack_ws_frame(farm_pkt))
                    self.log_message(f"✓ Query 3 tamamlandı ({len(tiles_data)} tarla ve obje gönderildi)")
                    continue

                # Reducer Calls (tag 0x03)
                if payload[0] == 0x03:
                    req_id = int.from_bytes(payload[1:5], 'little')
                    rlen = int.from_bytes(payload[6:10], 'little')
                    rname = payload[10:10+rlen].decode('ascii', errors='ignore')
                    alen = int.from_bytes(payload[10+rlen:14+rlen], 'little')
                    args = payload[14+rlen:14+rlen+alen]
                    self.log_message(f"⚡ [REDUCER CALL] {rname} (req_id={req_id}, alen={alen})")

                    # 👤 CHARACTER CUSTOMIZATION REDUCER
                    if rname in ('change_character', 'changeCharacter'):
                        if len(args) >= 20:
                            char_bytes = args[:20]
                            old_char_list = user_save.get('character', [0, 0, 0xd0, 0x07, 0, 0xb8, 0x0b, 0, 0xa0, 0x0f, 0, 0x88, 0x13, 0, 0x70, 0x17, 0, 0x58, 0x1b, 0])
                            old_char_bytes = bytes(old_char_list) if len(old_char_list) == 20 else bytes([0, 0, 0xd0, 0x07, 0, 0xb8, 0x0b, 0, 0xa0, 0x0f, 0, 0x88, 0x13, 0, 0x70, 0x17, 0, 0x58, 0x1b, 0])
                            user_save['character'] = list(char_bytes)
                            save_user_save(user_save, username)
                            self.log_message(f"👤 [KARAKTER ÖZELLEŞTİRME] Karakter görünümü kaydedildi: {username}")
                            new_char_row = ident_bytes + bytes(char_bytes)
                            old_char_row = ident_bytes + old_char_bytes
                            tag6_pkt = build_tag6(req_id, [
                                (b'player_character', 52, new_char_row, 52, old_char_row)
                            ])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # ⚙️ PLAYER SETTINGS REDUCER
                    if rname in ('update_settings', 'updateSettings'):
                        if len(args) >= 19:
                            old_player = make_player_full_row(ident_bytes, user_save)
                            old_settings = make_player_settings_row(ident_bytes, user_save)

                            lang = args[0]
                            status_vis = bool(args[1])
                            join_msg = bool(args[2])
                            block_fr = bool(args[3])
                            block_rank = bool(args[4])
                            sound_enabled = bool(args[5])
                            music_enabled = bool(args[6])
                            sound_vol = struct.unpack('<f', args[7:11])[0]
                            music_vol = struct.unpack('<f', args[11:15])[0]
                            tree_trans = bool(args[15])
                            bld_trans = bool(args[16])
                            dec_trans = bool(args[17])
                            anim_off = bool(args[18])

                            user_save['language'] = int(lang)
                            user_save['status_visible'] = status_vis
                            user_save['rank'] = 0
                            st = user_save.setdefault('user_settings', {})
                            st['join_msg_visible'] = join_msg
                            st['block_friend_requests'] = block_fr
                            st['block_ranking_visit'] = block_rank
                            st['sound_enabled'] = sound_enabled
                            st['music_enabled'] = music_enabled
                            st['sound_volume'] = max(0.0, min(1.0, float(sound_vol)))
                            st['music_volume'] = max(0.0, min(1.0, float(music_vol)))
                            st['tree_transparent'] = tree_trans
                            st['building_transparent'] = bld_trans
                            st['decoration_transparent'] = dec_trans
                            st['animation_off'] = anim_off
                            save_user_save(user_save, username)

                            new_player = make_player_full_row(ident_bytes, user_save)
                            new_settings = make_player_settings_row(ident_bytes, user_save)

                            self.log_message(f"⚙️ [AYARLAR] Güncellendi: {username} (Dil: {lang}, Ses: {sound_vol:.2f}, Müzik: {music_vol:.2f})")
                            tag6_pkt = build_tag6(req_id, [
                                (b'player', len(new_player), new_player, old_player),
                                (b'my_settings', len(new_settings), new_settings, old_settings)
                            ])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    if rname in ('set_work_tools_default', 'setWorkToolsDefault'):
                        old_settings = make_player_settings_row(ident_bytes, user_save)
                        st = user_save.setdefault('user_settings', {})
                        st['work_tools_default'] = args[0] if len(args) > 0 else 0
                        save_user_save(user_save, username)
                        new_settings = make_player_settings_row(ident_bytes, user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_settings', len(new_settings), new_settings, old_settings)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    if rname in ('set_chat_translation', 'setChatTranslation'):
                        old_settings = make_player_settings_row(ident_bytes, user_save)
                        st = user_save.setdefault('user_settings', {})
                        st['chat_translation'] = bool(args[0]) if len(args) > 0 else False
                        save_user_save(user_save, username)
                        new_settings = make_player_settings_row(ident_bytes, user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_settings', len(new_settings), new_settings, old_settings)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🎯 STARTER GOAL & RETURN GIFT REDUCERS
                    if rname in ('claim_starter_goal', 'claimStarterGoal'):
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        user_save['money'] = user_save.get('money', 2500) + 200
                        user_save['xp'] = user_save.get('xp', 0) + 50
                        user_save['starter_goal_done'] = user_save.get('starter_goal_done', 0) + 1
                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        self.log_message(f"🎯 [BAŞLANGIÇ GÖREVİ] Ödül alındı: +200 Para, +50 XP")
                        tag6_pkt = build_tag6(req_id, [
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    if rname in ('claim_return_gift', 'claimReturnGift'):
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 📦 WAREHOUSE REDUCERS (Depo ve Envanter İşlemleri)
                    if rname == 'store_object':
                        if len(args) >= 4:
                            row = int.from_bytes(args[0:2], 'little')
                            col = int.from_bytes(args[2:4], 'little')
                            tile = next((t for t in user_save.get('farm_tiles', []) if t['r'] == row and t['c'] == col), None)
                            if tile and tile.get('object_type', 0) != 0:
                                old_tile_bytes = make_starter_tile(
                                    tile['id'], ident_bytes, row, col,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                wh = user_save.setdefault('warehouse_items', [])
                                wh.append({
                                    "id": len(wh) + 1,
                                    "object_id": tile.get('object_id', 1),
                                    "object_type": tile.get('object_type', 0)
                                })
                                user_save['farm_tiles'].remove(tile)
                                save_user_save(user_save, username)
                                self.log_message(f"📦 [DEPO] Obje depoya kaldırıldı: ({row}, {col}), Obje #{tile.get('object_id')}")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'farm_tile', 68, b'', old_tile_bytes)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    if rname == 'place_from_warehouse':
                        if len(args) >= 12:
                            item_id = int.from_bytes(args[0:8], 'little')
                            row = int.from_bytes(args[8:10], 'little')
                            col = int.from_bytes(args[10:12], 'little')
                            rot = args[12] if len(args) >= 13 else 0
                            wh = user_save.setdefault('warehouse_items', [])
                            it = next((x for x in wh if x.get('id') == item_id), None)
                            if not it and wh:
                                it = wh[0]
                            if it:
                                wh.remove(it)
                                max_id = max([t.get('id', 1000000) for t in user_save.get('farm_tiles', [])], default=1000000)
                                tile_id = max(max_id, user_save.get('last_tile_id', 1000000)) + 1
                                user_save['last_tile_id'] = tile_id
                                new_tile = {
                                    "id": tile_id, "r": row, "c": col,
                                    "crop_id": 0, "field_state": 0,
                                    "object_id": it.get('object_id', 1), "object_type": it.get('object_type', 0),
                                    "rotation": rot % 2, "size_row": 1, "size_col": 1, "finish_time": 0,
                                    "fertilizer_state": 0, "has_magic_dust": False
                                }
                                user_save.setdefault('farm_tiles', []).append(new_tile)
                                save_user_save(user_save, username)
                                new_tile_bytes = make_starter_tile(
                                    tile_id, ident_bytes, row, col,
                                    crop_id=0, field_state=0,
                                    object_id=it.get('object_id', 1), object_type=it.get('object_type', 0),
                                    finish_time=0, size_row=1, size_col=1,
                                    fertilizer_state=0, has_magic_dust=False, rotation=rot % 2
                                )
                                self.log_message(f"📦 [DEPO] Obje depodan çiftliğe yerleştirildi: ({row}, {col})")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'farm_tile', 68, new_tile_bytes, b'')
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    if rname in ('sell_from_warehouse', 'expand_warehouse'):
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🚶 PLAYER MOVEMENT REDUCER
                    if rname == 'move_player':
                        if len(args) >= 8:
                            step_count = int.from_bytes(args[:4], 'little')
                            last_off = 4 + (step_count - 1) * 4
                            if len(args) >= last_off + 4:
                                new_target_r = int.from_bytes(args[last_off:last_off+2], 'little')
                                new_target_c = int.from_bytes(args[last_off+2:last_off+4], 'little')
                                now_ms = int(time.time() * 1000)

                                total_dist = abs(player_r - target_r) + abs(player_c - target_c)
                                if total_dist == 0 or now_ms >= estimated_arrival_at:
                                    cur_r, cur_c = target_r, target_c
                                else:
                                    elapsed_sec = max(0.0, (now_ms - last_move_at) / 1000.0)
                                    max_traveled = elapsed_sec * 3.0
                                    if max_traveled >= total_dist:
                                        cur_r, cur_c = target_r, target_c
                                    else:
                                        ratio = max_traveled / total_dist
                                        cur_r = int(round(player_r + (target_r - player_r) * ratio))
                                        cur_c = int(round(player_c + (target_c - player_c) * ratio))

                                dist = max(abs(new_target_r - cur_r), abs(new_target_c - cur_c), step_count)
                                travel_ms = max(400, int((dist / 3.0) * 1000))

                                old_presence = bytes(user_presence)
                                user_presence = make_player_presence(ident_bytes, username, cur_r, cur_c, new_target_r, new_target_c, move_time=now_ms, travel_ms=travel_ms)
                                player_r = cur_r
                                player_c = cur_c
                                target_r = new_target_r
                                target_c = new_target_c
                                last_move_at = now_ms
                                estimated_arrival_at = now_ms + travel_ms

                                self.log_message(f"🚶 Karakter Yürüyor: ({cur_r}, {cur_c}) -> ({new_target_r}, {new_target_c}), süre: {travel_ms}ms")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'player_presence', 126, user_presence, old_presence)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue

                    # 🎁 CLAIM LOGIN REWARD REDUCER
                    if rname == 'claim_login_reward':
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)

                        user_save['spin_tickets'] = user_save.get('spin_tickets', 0) + 1
                        user_save['money'] = user_save.get('money', 2500) + 100
                        save_user_save(user_save, username)

                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)
                        self.log_message("🎁 [GÜNLÜK ÖDÜL] 1 Altın Çark Bileti ve 100 Para verildi!")
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🎡 WHEEL OF FORTUNE REDUCER: Realistic & Profitable Drop Rates
                    if rname == 'spin_wheel':
                        spin_counter += 1
                        count = args[0] if len(args) > 0 else 1
                        batch_len = int.from_bytes(args[1:5], 'little') if len(args) >= 5 else 0
                        if batch_len > 0 and len(args) >= 5 + batch_len:
                            batch_id = args[5:5+batch_len].decode('ascii', errors='ignore')
                            wheel_type = args[5+batch_len] if len(args) > 5 + batch_len else 1
                        else:
                            batch_id = ""
                            wheel_type = args[-1] if len(args) > 0 else 1

                        is_gold_wheel = (wheel_type == 1)
                        roll = random.random()

                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)

                        reward_type = 0
                        reward_data = 0
                        reward_amount = 0

                        if is_gold_wheel:
                            if user_save.get('spin_tickets', 0) > 0:
                                user_save['spin_tickets'] -= 1
                            # Gold wheel:
                            # 35% Gold (50) [slot 7]
                            # 20% Gold Spin Ticket (1) [slot 2]
                            # 15% Money (10,000) [slot 6]
                            # 15% XP (5,000) [slot 0]
                            # 5% Premium Fertilizer (500) [slot 1]
                            # 5% Premium Feed (500) [slot 5]
                            # 3% Job Energy (1,000) [slot 4]
                            # 2% Magic Dust (250) [slot 3]
                            if roll < 0.35:
                                reward_type = 1 # gold
                                reward_amount = 50
                                user_save['gold'] = user_save.get('gold', 20) + reward_amount
                                self.log_message(f"🎡💰 [ALTIN ÇARKI] 50 ALTIN KAZANILDI! (Roll: {roll:.3f})")
                            elif roll < 0.55: # +20%
                                reward_type = 12 # spinTickets
                                reward_amount = 1
                                user_save['spin_tickets'] = user_save.get('spin_tickets', 0) + reward_amount
                                self.log_message(f"🎡🎟️ [ALTIN ÇARKI] 1 Altın Çark Bileti Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.70: # +15%
                                reward_type = 0 # money
                                reward_amount = 10000
                                user_save['money'] = user_save.get('money', 2500) + reward_amount
                                self.log_message(f"🎡💵 [ALTIN ÇARKI] 10.000 Para Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.85: # +15%
                                reward_type = 2 # xp
                                u_lvl = user_save.get('level', 1)
                                reward_amount = max(100, int(xp_for_level(u_lvl + 1) - xp_for_level(u_lvl)))
                                user_save['xp'] = user_save.get('xp', 0) + reward_amount
                                user_save['level'] = level_from_xp(user_save['xp'])
                                self.log_message(f"🎡⭐ [ALTIN ÇARKI] {reward_amount:,} XP Kazanıldı! (Seviye: {user_save['level']})")
                            elif roll < 0.90: # +5%
                                reward_type = 5 # premiumFertilizer
                                reward_amount = 500
                                user_save['premium_fertilizer'] = user_save.get('premium_fertilizer', 0) + reward_amount
                                self.log_message(f"🎡🧪 [ALTIN ÇARKI] 500 Altın Gübre Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.95: # +5%
                                reward_type = 7 # premiumFeed
                                reward_amount = 500
                                user_save['premium_feed'] = user_save.get('premium_feed', 0) + reward_amount
                                self.log_message(f"🎡🌾 [ALTIN ÇARKI] 500 Altın Yem Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.98: # +3%
                                reward_type = 11 # jobEnergy
                                reward_amount = 1000
                                user_save['job_energy'] = user_save.get('job_energy', 1500) + reward_amount
                                self.log_message(f"🎡⚡ [ALTIN ÇARKI] 1.000 İş Enerjisi Kazanıldı! (Roll: {roll:.3f})")
                            else: # +2%
                                reward_type = 8 # magicDust
                                reward_amount = 250
                                user_save['magic_dust'] = user_save.get('magic_dust', 0) + reward_amount
                                self.log_message(f"🎡✨ [ALTIN ÇARKI] 250 Sihirli Toz Kazanıldı! (Roll: {roll:.3f})")
                        else:
                            if user_save.get('money_spin_tickets', 0) > 0:
                                user_save['money_spin_tickets'] -= 1
                            # Money wheel:
                            # 30% Gold Ticket (1) [slot 7]
                            # 25% Money Ticket (1) [slot 3]
                            # 15% Job Energy (250) [slot 1]
                            # 6% Special Seed (Wheat 1010, 50) [slot 6]
                            # 6% Special Seed (Corn 1011, 100) [slot 5]
                            # 6% Special Seed (Carrot 1012, 75) [slot 4]
                            # 6% Special Seed (Cucumber 1013, 25) [slot 2]
                            # 6% Special Seed (Strawberry 1014, 50) [slot 0]
                            if roll < 0.30:
                                reward_type = 12 # spinTickets
                                reward_amount = 1
                                user_save['spin_tickets'] = user_save.get('spin_tickets', 0) + reward_amount
                                self.log_message(f"🎡🎟️🔥 [PARALI ÇARK] 1 ALTIN ÇARK BİLETİ KAZANILDI! (Roll: {roll:.3f})")
                            elif roll < 0.55: # +25%
                                reward_type = 16 # moneySpinTickets
                                reward_amount = 1
                                user_save['money_spin_tickets'] = user_save.get('money_spin_tickets', 0) + reward_amount
                                self.log_message(f"🎡🎫 [PARALI ÇARK] 1 Paralı Çark Bileti Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.70: # +15%
                                reward_type = 11 # jobEnergy
                                reward_amount = 250
                                user_save['job_energy'] = user_save.get('job_energy', 1500) + reward_amount
                                self.log_message(f"🎡⚡ [PARALI ÇARK] 250 İş Enerjisi Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.76: # +6%
                                reward_type = 17
                                reward_data = 1010
                                reward_amount = 50
                                self.log_message(f"🎡🌾 [PARALI ÇARK] 50 Buğday Tohumu Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.82: # +6%
                                reward_type = 17
                                reward_data = 1011
                                reward_amount = 100
                                self.log_message(f"🎡🌽 [PARALI ÇARK] 100 Mısır Tohumu Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.88: # +6%
                                reward_type = 17
                                reward_data = 1012
                                reward_amount = 75
                                self.log_message(f"🎡🥕 [PARALI ÇARK] 75 Havuç Tohumu Kazanıldı! (Roll: {roll:.3f})")
                            elif roll < 0.94: # +6%
                                reward_type = 17
                                reward_data = 1013
                                reward_amount = 25
                                self.log_message(f"🎡🥒 [PARALI ÇARK] 25 Salatalık Tohumu Kazanıldı! (Roll: {roll:.3f})")
                            else: # +6%
                                reward_type = 17
                                reward_data = 1014
                                reward_amount = 50
                                self.log_message(f"🎡🍓 [PARALI ÇARK] 50 Çilek Tohumu Kazanıldı! (Roll: {roll:.3f})")

                        save_user_save(user_save, username)

                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)

                        spin_id = int(time.time() * 1000) % 100000000
                        spin_row = make_spin_result_row(spin_id, ident_bytes, batch_id, reward_type, wheel_type, reward_data)

                        tag6_pkt = build_tag6(req_id, [
                            (b'my_spin_results', len(spin_row), spin_row, b''),
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🎟️ BUY SPIN TICKETS REDUCER
                    if rname == 'buy_spin_tickets':
                        tier = args[0] if len(args) > 0 else 0
                        TIERS = [
                            (7, 0, 1, 0),      # Tier 0: 7 Gold -> 1 Gold Ticket
                            (32, 0, 5, 0),     # Tier 1: 32 Gold -> 5 Gold Tickets
                            (120, 0, 20, 0),   # Tier 2: 120 Gold -> 20 Gold Tickets
                            (500, 0, 100, 0),  # Tier 3: 500 Gold -> 100 Gold Tickets
                            (0, 3000, 0, 1),   # Tier 4: 3000 Money -> 1 Money Ticket
                            (0, 15000, 0, 6),  # Tier 5: 15000 Money -> 6 Money Tickets
                            (0, 30000, 0, 15), # Tier 6: 30000 Money -> 15 Money Tickets
                        ]
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)

                        if 0 <= tier < len(TIERS):
                            g_cost, m_cost, g_tix, m_tix = TIERS[tier]
                            if user_save.get('gold', 0) >= g_cost and user_save.get('money', 0) >= m_cost:
                                user_save['gold'] -= g_cost
                                user_save['money'] -= m_cost
                                user_save['spin_tickets'] = user_save.get('spin_tickets', 0) + g_tix
                                user_save['money_spin_tickets'] = user_save.get('money_spin_tickets', 0) + m_tix
                                self.log_message(f"🎟️ Bilet Satın Alındı: Tier {tier} (+{g_tix} Altın Bilet, +{m_tix} Para Bilet)")

                        save_user_save(user_save, username)

                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)

                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🏗️ BUY OBJECT / FIELD REDUCER
                    if rname == 'buy_object':
                        if len(args) >= 7:
                            row = int.from_bytes(args[0:2], 'little')
                            col = int.from_bytes(args[2:4], 'little')
                            obj_id = int.from_bytes(args[4:6], 'little')
                            rot = args[6]

                            now_ms = int(time.time() * 1000)
                            cost_money = 20
                            cost_gold = 0
                            obj_type = 0
                            size_row = 1
                            size_col = 1
                            field_st = 1
                            finish_time = 0

                            if obj_id == 1:
                                cost_money = 20
                                obj_type = 0 # field
                                field_st = 1
                                finish_time = 0
                            elif 1000 <= obj_id < 2000:
                                obj_type = 1 # tree
                                cfg = TREES_BY_ID.get(obj_id, {})
                                cost_money = cfg.get('cost_money', 200)
                                cost_gold = cfg.get('cost_gold', 0)
                                size_row = cfg.get('size_row', 5)
                                size_col = cfg.get('size_col', 6)
                                field_st = 0
                                grow_min = cfg.get('grow_time_minutes', 60)
                                finish_time = now_ms + (grow_min * 60 * 1000)
                            elif 2000 <= obj_id < 3000:
                                obj_type = 2 # animal
                                cfg = ANIMALS_BY_ID.get(obj_id, {})
                                cost_money = cfg.get('cost_money', 250)
                                cost_gold = cfg.get('cost_gold', 0)
                                size_row = cfg.get('size_row', 1)
                                size_col = cfg.get('size_col', 1)
                                field_st = 0
                                grow_min = cfg.get('grow_time_minutes', 30)
                                finish_time = now_ms + (grow_min * 60 * 1000)
                            elif 3000 <= obj_id < 4000:
                                obj_type = 3 # building
                                cost_money = 500
                                cost_gold = 0
                                size_row = 2
                                size_col = 2
                                field_st = 0
                                finish_time = 0
                            elif obj_id >= 4000:
                                obj_type = 4 # decoration (enum value 4!)
                                cfg = DECORATIONS_BY_ID.get(obj_id, {})
                                cost_money = cfg.get('cost_money', 100)
                                cost_gold = cfg.get('cost_gold', 0)
                                size_row = cfg.get('size_row', 1)
                                size_col = cfg.get('size_col', 1)
                                field_st = 0
                                finish_time = 0

                            old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                            user_save['money'] = max(0, user_save.get('money', 2500) - cost_money)
                            user_save['gold'] = max(0, user_save.get('gold', 20) - cost_gold)

                            ach_updates = []
                            if cost_money > 0:
                                upd_sp = update_user_achievement(user_save, ident_bytes, 1, cost_money)
                                if upd_sp: ach_updates.append(upd_sp)
                            if obj_type == 1: # Tree
                                upd_t = update_user_achievement(user_save, ident_bytes, 32, 1, item_id=obj_id)
                                if upd_t: ach_updates.append(upd_t)
                            elif obj_type == 2: # Animal
                                upd_a = update_user_achievement(user_save, ident_bytes, 4, 1, item_id=obj_id)
                                if upd_a: ach_updates.append(upd_a)
                            elif obj_type == 4: # Decoration
                                upd_d = update_user_achievement(user_save, ident_bytes, 3, 1, item_id=obj_id)
                                if upd_d: ach_updates.append(upd_d)
                            elif obj_type == 3: # Building
                                upd_b = update_user_achievement(user_save, ident_bytes, 2, 1, item_id=obj_id)
                                if upd_b: ach_updates.append(upd_b)

                            existing_tile = next((t for t in user_save.get('farm_tiles', []) if t['r'] == row and t['c'] == col), None)
                            old_tile_bytes = b''
                            if existing_tile:
                                old_tile_bytes = make_starter_tile(
                                    existing_tile['id'], ident_bytes, row, col,
                                    crop_id=existing_tile.get('crop_id', 0), field_state=existing_tile.get('field_state', 1),
                                    object_id=existing_tile.get('object_id', 1), object_type=existing_tile.get('object_type', 0),
                                    finish_time=existing_tile.get('finish_time', 0), size_row=existing_tile.get('size_row', 1), size_col=existing_tile.get('size_col', 1),
                                    fertilizer_state=existing_tile.get('fertilizer_state', 0), has_magic_dust=existing_tile.get('has_magic_dust', False),
                                    rotation=existing_tile.get('rotation', 0)
                                )
                                existing_tile['object_id'] = obj_id
                                existing_tile['object_type'] = obj_type
                                existing_tile['rotation'] = rot % 2
                                existing_tile['size_row'] = size_row
                                existing_tile['size_col'] = size_col
                                existing_tile['field_state'] = field_st
                                existing_tile['finish_time'] = finish_time
                                existing_tile['fertilizer_state'] = 0
                                existing_tile['has_magic_dust'] = False
                                tile_id = existing_tile['id']
                            else:
                                max_id = max([t.get('id', 1000000) for t in user_save.get('farm_tiles', [])], default=1000000)
                                tile_id = max(max_id, user_save.get('last_tile_id', 1000000)) + 1
                                user_save['last_tile_id'] = tile_id
                                new_tile = {
                                    "id": tile_id, "r": row, "c": col,
                                    "crop_id": 0, "field_state": field_st,
                                    "object_id": obj_id, "object_type": obj_type,
                                    "rotation": rot % 2,
                                    "size_row": size_row, "size_col": size_col,
                                    "finish_time": finish_time,
                                    "fertilizer_state": 0,
                                    "has_magic_dust": False
                                }
                                user_save['farm_tiles'].append(new_tile)

                            save_user_save(user_save, username)
                            tile_bytes = make_starter_tile(
                                tile_id, ident_bytes, row, col,
                                crop_id=0, field_state=field_st,
                                object_id=obj_id, object_type=obj_type,
                                finish_time=finish_time, size_row=size_row, size_col=size_col,
                                fertilizer_state=0, has_magic_dust=False, rotation=rot % 2
                            )
                            new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                            self.log_message(f"🏗️ Obje Satın Alındı: ({row}, {col}), Obje {obj_id} (Tip {obj_type}) (-{cost_money} Para, -{cost_gold} Altın)")

                            tbls_to_send = [
                                (b'farm_tile', 68, tile_bytes, old_tile_bytes),
                                (b'player_wallet', 56, new_wallet, old_wallet)
                            ]
                            if ach_updates:
                                tbls_to_send.extend(ach_updates)
                            tag6_pkt = build_tag6(req_id, tbls_to_send)
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue

                    # 🗑️ DELETE OBJECT REDUCER (Tarla kaldırma / obje silme)
                    if rname == 'delete_object':
                        if len(args) >= 4:
                            row = int.from_bytes(args[0:2], 'little')
                            col = int.from_bytes(args[2:4], 'little')
                            tile = next((t for t in user_save.get('farm_tiles', []) if t['r'] == row and t['c'] == col), None)
                            if tile:
                                old_tile_bytes = make_starter_tile(
                                    tile['id'], ident_bytes, row, col,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                user_save['farm_tiles'].remove(tile)
                                save_user_save(user_save, username)
                                self.log_message(f"🗑️ Obje Silindi / Tarla Kaldırıldı: ({row}, {col})")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'farm_tile', 68, b'', old_tile_bytes)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue
                            tag6_pkt = build_tag6(req_id, [])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue

                    # 🧪 BUY FERTILIZER REDUCER
                    if rname == 'buy_fertilizer':
                        fert_type = args[0] if len(args) > 0 else 1
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)
                        if fert_type == 1: # regular: 30,000 money -> +1,000 fertilizer
                            if user_save.get('money', 0) >= 30000:
                                user_save['money'] -= 30000
                                user_save['fertilizer'] = user_save.get('fertilizer', 0) + 1000
                                self.log_message("🧪 Normal Gübre Alındı (+1000 Gübre, -30000 Para)")
                        elif fert_type == 2: # premium (Altın Gübre): 8 gold -> +2,500 premium_fertilizer
                            if user_save.get('gold', 0) >= 8:
                                user_save['gold'] -= 8
                                user_save['premium_fertilizer'] = user_save.get('premium_fertilizer', 0) + 2500
                                self.log_message("🧪 Altın Gübre Alındı (+2500 Altın Gübre, -8 Altın)")
                        elif fert_type == 3: # magic dust: 5 gold -> +250 magic dust
                            if user_save.get('gold', 0) >= 5:
                                user_save['gold'] -= 5
                                user_save['magic_dust'] = user_save.get('magic_dust', 0) + 250
                                self.log_message("✨ Sihirli Toz Alındı (+250 Toz, -5 Altın)")
                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🌾 BUY FEED REDUCER
                    if rname == 'buy_feed':
                        feed_type = args[0] if len(args) > 0 else 0
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)
                        if feed_type == 0: # regular: 30,000 money -> +1,000 feed
                            if user_save.get('money', 0) >= 30000:
                                user_save['money'] -= 30000
                                user_save['feed'] = user_save.get('feed', 0) + 1000
                                self.log_message("🌾 Hayvan Yemi Alındı (+1000 Yem, -30000 Para)")
                        elif feed_type == 1: # premium: 8 gold -> +2,500 premium feed
                            if user_save.get('gold', 0) >= 8:
                                user_save['gold'] -= 8
                                user_save['premium_feed'] = user_save.get('premium_feed', 0) + 2500
                                self.log_message("🌾 Altın Hayvan Yemi Alındı (+2500 Altın Yem, -8 Altın)")
                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # ⚡ BUY WORK FASTER REDUCER (Daha Hızlı Çalış)
                    if rname == 'buy_work_faster':
                        wf_type = args[0] if len(args) > 0 else 0
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)
                        if user_save.get('gold', 0) >= 1:
                            user_save['gold'] -= 1
                            if wf_type == 0: # trees
                                user_save['wf_trees'] = user_save.get('wf_trees', 0) + 200
                                self.log_message("⚡ Daha Hızlı Ağaç Çalışması Alındı (+200, -1 Altın)")
                            else: # animals
                                user_save['wf_animals'] = user_save.get('wf_animals', 0) + 200
                                self.log_message("⚡ Daha Hızlı Hayvan Çalışması Alındı (+200, -1 Altın)")
                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🔄 BUY REFRESHER REDUCER
                    if rname == 'buy_refresher':
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)
                        if user_save.get('gold', 0) >= 25:
                            user_save['gold'] -= 25
                            user_save['refresher'] = user_save.get('refresher', 0) + 5000
                            self.log_message("🔄 Tazeleme Alındı (+5000, -25 Altın)")
                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🎟️ BUY PASS XP REDUCER (1 Pass Level = 10 Gold = 100 Pass XP)
                    if rname == 'buy_pass_xp':
                        levels = args[0] if len(args) > 0 else 1
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)
                        cost_g = levels * 10
                        gain_xp = levels * 100
                        if user_save.get('gold', 0) >= cost_g:
                            user_save['gold'] -= cost_g
                            user_save['pass_xp'] = user_save.get('pass_xp', 0) + gain_xp
                            self.log_message(f"🎟️ Sezon Bileti {levels} Seviye Alındı (+{gain_xp} Pass XP, -{cost_g} Altın)")
                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)
                        tag6_pkt = build_tag6(req_id, [
                            (b'my_resources', 147, new_res, old_res),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🏪 SELL OBJECT REDUCER
                    if rname == 'sell_object':
                        if len(args) >= 4:
                            row = int.from_bytes(args[0:2], 'little')
                            col = int.from_bytes(args[2:4], 'little')
                            tile = next((t for t in user_save.get('farm_tiles', []) if t['r'] == row and t['c'] == col), None)
                            if tile:
                                old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                                old_tile_bytes = make_starter_tile(
                                    tile['id'], ident_bytes, row, col,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                sell_money = 10
                                if tile.get('object_id') in TREES_BY_ID:
                                    sell_money = TREES_BY_ID[tile['object_id']].get('sell_price', 50)
                                elif tile.get('object_id') in ANIMALS_BY_ID:
                                    sell_money = ANIMALS_BY_ID[tile['object_id']].get('sell_price', 60)
                                elif tile.get('object_id') in DECORATIONS_BY_ID:
                                    sell_money = DECORATIONS_BY_ID[tile['object_id']].get('sell_price', 25)
                                user_save['money'] = user_save.get('money', 2500) + sell_money
                                user_save['farm_tiles'].remove(tile)
                                save_user_save(user_save, username)
                                new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                                self.log_message(f"🏪 Obje Satıldı: ({row}, {col}) (+{sell_money} Para)")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'farm_tile', 68, b'', old_tile_bytes),
                                    (b'player_wallet', 56, new_wallet, old_wallet)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue

                    # 🚚 MOVE OBJECT REDUCER
                    if rname in ('move_object', 'move_and_rotate_object'):
                        if len(args) >= 8:
                            from_r = int.from_bytes(args[0:2], 'little')
                            from_c = int.from_bytes(args[2:4], 'little')
                            to_r = int.from_bytes(args[4:6], 'little')
                            to_c = int.from_bytes(args[6:8], 'little')
                            new_rot = (args[8] % 2) if (rname == 'move_and_rotate_object' and len(args) >= 9) else None
                            tile = next((t for t in user_save.get('farm_tiles', []) if t['r'] == from_r and t['c'] == from_c), None)
                            if tile:
                                old_tile_bytes = make_starter_tile(
                                    tile['id'], ident_bytes, from_r, from_c,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                tile['r'] = to_r
                                tile['c'] = to_c
                                if new_rot is not None:
                                    tile['rotation'] = new_rot
                                save_user_save(user_save, username)
                                new_tile_bytes = make_starter_tile(
                                    tile['id'], ident_bytes, to_r, to_c,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                self.log_message(f"🚚 Obje Taşındı: ({from_r}, {from_c}) -> ({to_r}, {to_c})")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'farm_tile', 68, new_tile_bytes, old_tile_bytes)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue

                    # 🔄 ROTATE OBJECT REDUCER
                    if rname == 'rotate_object':
                        if len(args) >= 4:
                            r = int.from_bytes(args[0:2], 'little')
                            c = int.from_bytes(args[2:4], 'little')
                            tile = next((t for t in user_save.get('farm_tiles', []) if t['r'] == r and t['c'] == c), None)
                            if tile:
                                old_tb = make_starter_tile(
                                    tile['id'], ident_bytes, r, c,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                tile['rotation'] = (tile.get('rotation', 0) + 1) % 2
                                save_user_save(user_save, username)
                                new_tb = make_starter_tile(
                                    tile['id'], ident_bytes, r, c,
                                    crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                    object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                    finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                    fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                    rotation=tile.get('rotation', 0)
                                )
                                tag6_pkt = build_tag6(req_id, [
                                    (b'farm_tile', 68, new_tb, old_tb)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue

                    # 🛠️ COMPLETE REBUILD REDUCER (Çiftlik Düzenleme Modu Tamamlandı)
                    if rname == 'complete_rebuild':
                        def _read_u32_array(buf, off):
                            if off + 4 > len(buf):
                                return [], off
                            cnt = int.from_bytes(buf[off:off+4], 'little')
                            off += 4
                            arr = []
                            for _ in range(cnt):
                                if off + 4 <= len(buf):
                                    arr.append(int.from_bytes(buf[off:off+4], 'little'))
                                    off += 4
                            return arr, off

                        old_x, off = _read_u32_array(args, 0)
                        old_y, off = _read_u32_array(args, off)
                        new_x, off = _read_u32_array(args, off)
                        new_y, off = _read_u32_array(args, off)
                        rots, off = _read_u32_array(args, off)

                        count = len(old_x)
                        if count > 0 and len(old_y) == count and len(new_x) == count and len(new_y) == count and len(rots) == count:
                            moved_inserts = bytearray()
                            moved_deletes = bytearray()
                            tiles_map = {(t['r'], t['c']): t for t in user_save.get('farm_tiles', [])}
                            for i in range(count):
                                src_coord = (old_x[i], old_y[i])
                                tile = tiles_map.get(src_coord)
                                if tile:
                                    old_tb = make_starter_tile(
                                        tile['id'], ident_bytes, tile['r'], tile['c'],
                                        crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                        object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                        finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                        fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                        rotation=tile.get('rotation', 0)
                                    )
                                    tile['r'] = new_x[i]
                                    tile['c'] = new_y[i]
                                    tile['rotation'] = rots[i] % 2
                                    new_tb = make_starter_tile(
                                        tile['id'], ident_bytes, tile['r'], tile['c'],
                                        crop_id=tile.get('crop_id', 0), field_state=tile.get('field_state', 1),
                                        object_id=tile.get('object_id', 1), object_type=tile.get('object_type', 0),
                                        finish_time=tile.get('finish_time', 0), size_row=tile.get('size_row', 1), size_col=tile.get('size_col', 1),
                                        fertilizer_state=tile.get('fertilizer_state', 0), has_magic_dust=tile.get('has_magic_dust', False),
                                        rotation=tile.get('rotation', 0)
                                    )
                                    moved_inserts.extend(new_tb)
                                    moved_deletes.extend(old_tb)
                            save_user_save(user_save, username)
                            self.log_message(f"🛠️ [DÜZENLEME MODU] {count} obje yeniden yerleştirildi ve kaydedildi")
                            tag6_pkt = build_tag6(req_id, [
                                (b'farm_tile', 68, bytes(moved_inserts), bytes(moved_deletes))
                            ])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🎨 BUY BACKGROUND REDUCER
                    if rname == 'buy_background':
                        if len(args) >= 1:
                            bg_id = args[0]
                            cost_m = 0
                            cost_g = 10 if bg_id == 2 else (15 if bg_id >= 3 else 0) # 0=Normal, 1=Winter, 2=Valentine, 3=City, 4=Chinese, 5=Alien
                            owned = user_save.setdefault('owned_backgrounds', [0, 1])
                            if 0 not in owned: owned.append(0)
                            if 1 not in owned: owned.append(1)
                            if bg_id not in owned and user_save.get('gold', 0) >= cost_g and user_save.get('money', 0) >= cost_m:
                                old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                                user_save['gold'] -= cost_g
                                user_save['money'] -= cost_m
                                owned.append(bg_id)
                                save_user_save(user_save, username)
                                new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                                new_bg_row = make_background_row(bg_id, ident_bytes)
                                self.log_message(f"🎨 Arka Plan Satın Alındı: ID {bg_id} (-{cost_g} Altın, -{cost_m} Para)")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'my_backgrounds', 41, new_bg_row, b''),
                                    (b'player_wallet', 56, new_wallet, old_wallet)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🎨 SET BACKGROUND REDUCER
                    if rname == 'set_background':
                        if len(args) >= 1:
                            bg_id = args[0]
                            owned = user_save.setdefault('owned_backgrounds', [0, 1])
                            if 0 not in owned: owned.append(0)
                            if 1 not in owned: owned.append(1)
                            if bg_id in owned or bg_id <= 1:
                                old_player = make_player_full_row(ident_bytes, user_save)
                                old_bg = user_save.get('background_id', 0)
                                user_save['background_id'] = bg_id
                                save_user_save(user_save, username)
                                new_player = make_player_full_row(ident_bytes, user_save)

                                old_season = 1 if old_bg == 1 else (2 if old_bg == 2 else 0)
                                old_event = 1 if old_bg == 1 else (7 if old_bg == 2 else 0)
                                new_season = 1 if bg_id == 1 else (2 if bg_id == 2 else 0)
                                new_event = 1 if bg_id == 1 else (7 if bg_id == 2 else 0)

                                old_gc = make_global_config_row(old_season, old_event)
                                new_gc = make_global_config_row(new_season, new_event)

                                self.log_message(f"🎨 Arka Plan Seçildi: ID {bg_id} (Season: {new_season}, Event: {new_event})")
                                tag6_pkt = build_tag6(req_id, [
                                    (b'player', len(new_player), new_player, old_player),
                                    (b'global_config', 20, new_gc, old_gc)
                                ])
                                safe_send(pack_ws_frame(tag6_pkt))
                                continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 📜 REFRESH QUEST BOARD REDUCER
                    if rname == 'refresh_quest_board':
                        if 'quests' not in user_save:
                            user_save['quests'] = []
                        existing_slots = {q['slot'] for q in user_save['quests']}
                        new_quests = []
                        now_id_base = int(time.time() * 1000) % 10000000
                        for s in range(9): # Board slots: 0 to 8 (9 total slots)
                            if s not in existing_slots:
                                q_id = now_id_base + s + 1
                                q = generate_random_quest(q_id, s, level=user_save.get('level', 1))
                                user_save['quests'].append(q)
                                new_quests.append(q)

                        save_user_save(user_save, username)
                        if new_quests:
                            new_quest_bytes = b''.join([
                                make_quest_slot_row(
                                    q['id'], ident_bytes, q['slot'], q['quest_template_id'],
                                    q['progress'], q['goal'], q['rarity'], q['reward_type'],
                                    q['reward_amount'], q.get('cooldown_until', 0), q.get('expires_at', 0)
                                )
                                for q in new_quests
                            ])
                            tag6_pkt = build_tag6(req_id, [
                                (b'my_quests', 79, new_quest_bytes, b'')
                            ])
                        else:
                            tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        self.log_message(f"📜 [GÖREV PANOSU YENİLENDİ] {len(new_quests)} yeni görev yüklendi (Toplam: {len(user_save['quests'])})")
                        continue

                    # 📜 ACCEPT QUEST REDUCER
                    if rname == 'accept_quest':
                        q_id = int.from_bytes(args[:8], 'little') if len(args) >= 8 else 0
                        quest = next((q for q in user_save.get('quests', []) if q['id'] == q_id), None)
                        if quest and quest['slot'] < 9:
                            taken_accepted = {q['slot'] for q in user_save.get('quests', []) if 9 <= q['slot'] <= 11}
                            if len(taken_accepted) < 3:
                                next_slot = next((s for s in (9, 10, 11) if s not in taken_accepted), None)
                                if next_slot is not None:
                                    old_board_slot = quest['slot']
                                    old_quest_bytes = make_quest_slot_row(
                                        quest['id'], ident_bytes, quest['slot'], quest['quest_template_id'],
                                        quest['progress'], quest['goal'], quest['rarity'], quest['reward_type'],
                                        quest['reward_amount'], quest.get('cooldown_until', 0), quest.get('expires_at', 0)
                                    )
                                    quest['slot'] = next_slot
                                    new_quest_bytes = make_quest_slot_row(
                                        quest['id'], ident_bytes, quest['slot'], quest['quest_template_id'],
                                        quest['progress'], quest['goal'], quest['rarity'], quest['reward_type'],
                                        quest['reward_amount'], quest.get('cooldown_until', 0), quest.get('expires_at', 0)
                                    )

                                    replacement_id = int(time.time() * 1000) % 10000000 + random.randint(10, 9999)
                                    replacement = generate_random_quest(replacement_id, old_board_slot, level=user_save.get('level', 1))
                                    user_save['quests'].append(replacement)
                                    repl_bytes = make_quest_slot_row(
                                        replacement['id'], ident_bytes, replacement['slot'], replacement['quest_template_id'],
                                        replacement['progress'], replacement['goal'], replacement['rarity'], replacement['reward_type'],
                                        replacement['reward_amount'], replacement.get('cooldown_until', 0), replacement.get('expires_at', 0)
                                    )

                                    save_user_save(user_save, username)
                                    self.log_message(f"📜 [GÖREV KABUL EDİLDİ] Görev #{quest['id']} slot {next_slot}'e alındı, pano slot {old_board_slot} yenilendi!")
                                    tag6_pkt = build_tag6(req_id, [
                                        (b'my_quests', 79, new_quest_bytes + repl_bytes, old_quest_bytes)
                                    ])
                                    safe_send(pack_ws_frame(tag6_pkt))
                                    continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 📜 REJECT QUEST REDUCER (Delete board quest & refresh slot)
                    if rname == 'reject_quest':
                        q_id = int.from_bytes(args[:8], 'little') if len(args) >= 8 else 0
                        quest = next((q for q in user_save.get('quests', []) if q['id'] == q_id), None)
                        if quest and quest['slot'] < 9:
                            board_slot = quest['slot']
                            old_quest_bytes = make_quest_slot_row(
                                quest['id'], ident_bytes, quest['slot'], quest['quest_template_id'],
                                quest['progress'], quest['goal'], quest['rarity'], quest['reward_type'],
                                quest['reward_amount'], quest.get('cooldown_until', 0), quest.get('expires_at', 0)
                            )
                            user_save['quests'].remove(quest)

                            replacement_id = int(time.time() * 1000) % 10000000 + random.randint(10, 9999)
                            replacement = generate_random_quest(replacement_id, board_slot, level=user_save.get('level', 1))
                            user_save['quests'].append(replacement)
                            new_quest_bytes = make_quest_slot_row(
                                replacement['id'], ident_bytes, replacement['slot'], replacement['quest_template_id'],
                                replacement['progress'], replacement['goal'], replacement['rarity'], replacement['reward_type'],
                                replacement['reward_amount'], replacement.get('cooldown_until', 0), replacement.get('expires_at', 0)
                            )

                            save_user_save(user_save, username)
                            self.log_message(f"📜 [GÖREV SİLİNDİ/YENİLENDİ] Pano slot {board_slot} yenilendi!")
                            tag6_pkt = build_tag6(req_id, [
                                (b'my_quests', 79, new_quest_bytes, old_quest_bytes)
                            ])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 📜 ABANDON QUEST REDUCER
                    if rname == 'abandon_quest':
                        q_id = int.from_bytes(args[:8], 'little') if len(args) >= 8 else 0
                        quest = next((q for q in user_save.get('quests', []) if q['id'] == q_id), None)
                        if quest:
                            old_quest_bytes = make_quest_slot_row(
                                quest['id'], ident_bytes, quest['slot'], quest['quest_template_id'],
                                quest['progress'], quest['goal'], quest['rarity'], quest['reward_type'],
                                quest['reward_amount'], quest.get('cooldown_until', 0), quest.get('expires_at', 0)
                            )
                            user_save['quests'].remove(quest)
                            save_user_save(user_save, username)
                            self.log_message(f"📜 [GÖREV TERK EDİLDİ] Görev #{quest['id']} iptal edildi.")
                            tag6_pkt = build_tag6(req_id, [
                                (b'my_quests', 79, b'', old_quest_bytes)
                            ])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 📜 COMPLETE QUEST REDUCER
                    if rname == 'complete_quest':
                        q_id = int.from_bytes(args[:8], 'little') if len(args) >= 8 else 0
                        quest = next((q for q in user_save.get('quests', []) if q['id'] == q_id), None)
                        if quest:
                            old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                            old_res = make_resources_row(ident_bytes, user_save=user_save)
                            old_quest_bytes = make_quest_slot_row(
                                quest['id'], ident_bytes, quest['slot'], quest['quest_template_id'],
                                quest['progress'], quest['goal'], quest['rarity'], quest['reward_type'],
                                quest['reward_amount'], quest.get('cooldown_until', 0), quest.get('expires_at', 0)
                            )

                            rw_tag = quest.get('reward_type', 0)
                            amt = quest.get('reward_amount', 100)
                            pass_gain = quest.get('rarity', 1) * 25
                            user_save['pass_xp'] = user_save.get('pass_xp', 0) + pass_gain

                            ach_updates = []
                            if rw_tag == 0: # money
                                user_save['money'] = user_save.get('money', 2500) + amt
                                upd_m = update_user_achievement(user_save, ident_bytes, 0, amt)
                                if upd_m: ach_updates.append(upd_m)
                                self.log_message(f"🎉 [GÖREV TAMAMLANDI] +{amt} Para ve +{pass_gain} Sezon Bileti XP!")
                            elif rw_tag == 1: # gold
                                user_save['gold'] = user_save.get('gold', 20) + amt
                                self.log_message(f"🎉 [GÖREV TAMAMLANDI] +{amt} Altın ve +{pass_gain} Sezon Bileti XP!")
                            elif rw_tag == 2: # xp
                                user_save['xp'] = user_save.get('xp', 0) + amt
                                old_lvl = user_save.get('level', 1)
                                new_lvl = level_from_xp(user_save['xp'])
                                if new_lvl > old_lvl:
                                    user_save['level'] = new_lvl
                                    self.log_message(f"🎉 TEBRİKLER! Seviye Atlandı: Seviye {new_lvl}!")
                                self.log_message(f"🎉 [GÖREV TAMAMLANDI] +{amt} XP ve +{pass_gain} Sezon Bileti XP!")
                            elif rw_tag == 12: # spinTickets
                                user_save['spin_tickets'] = user_save.get('spin_tickets', 0) + amt
                                self.log_message(f"🎉 [GÖREV TAMAMLANDI] +{amt} Çark Bileti ve +{pass_gain} Sezon Bileti XP!")

                            user_save['quests'].remove(quest)
                            save_user_save(user_save, username)

                            new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                            new_res = make_resources_row(ident_bytes, user_save=user_save)

                            tbls_send = [
                                (b'my_quests', 79, b'', old_quest_bytes),
                                (b'my_resources', 147, new_res, old_res),
                                (b'player_wallet', 56, new_wallet, old_wallet)
                            ]
                            if ach_updates:
                                tbls_send.extend(ach_updates)
                            tag6_pkt = build_tag6(req_id, tbls_send)
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue
                        tag6_pkt = build_tag6(req_id, [])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🏞️ EXPAND FARM REDUCER
                    if rname == 'expand_farm':
                        target_size = args[0] if len(args) > 0 else 40
                        use_gold = bool(args[1]) if len(args) > 1 else False
                        logical_size = target_size // 4

                        exp_cfg = next((e for e in EXPANSIONS_CONFIG if e['farm_size'] == logical_size and (e['cost_gold'] > 0) == use_gold), None)
                        cost_m = exp_cfg.get('cost_money', 0) if exp_cfg else 0
                        cost_g = exp_cfg.get('cost_gold', 0) if exp_cfg else 0
                        exp_xp = exp_cfg.get('xp', 100) if exp_cfg else 100

                        old_farm_size = user_save.get('farm_size', 32)
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_player = make_player_full_row(ident_bytes, user_save, farm_size=old_farm_size)

                        user_save['farm_size'] = target_size
                        user_save['money'] = max(0, user_save.get('money', 2500) - cost_m)
                        user_save['gold'] = max(0, user_save.get('gold', 20) - cost_g)
                        user_save['xp'] = user_save.get('xp', 0) + exp_xp
                        if user_save['xp'] >= user_save.get('level', 1) * 100:
                            user_save['level'] = user_save.get('level', 1) + 1

                        # In official SpacetimeDB engine, expanding farm adds 8 rows to grid and shifts all tiles: row += 8
                        moved_inserts = bytearray()
                        moved_deletes = bytearray()
                        for t in user_save.get('farm_tiles', []):
                            old_r = t['r']
                            old_tb = make_starter_tile(
                                t['id'], ident_bytes, old_r, t['c'],
                                crop_id=t.get('crop_id', 0), field_state=t.get('field_state', 1),
                                object_id=t.get('object_id', 1), object_type=t.get('object_type', 0),
                                finish_time=t.get('finish_time', 0), size_row=t.get('size_row', 1),
                                size_col=t.get('size_col', 1), fertilizer_state=t.get('fertilizer_state', 0),
                                has_magic_dust=t.get('has_magic_dust', False), rotation=t.get('rotation', 0)
                            )
                            t['r'] = old_r + 8
                            new_tb = make_starter_tile(
                                t['id'], ident_bytes, t['r'], t['c'],
                                crop_id=t.get('crop_id', 0), field_state=t.get('field_state', 1),
                                object_id=t.get('object_id', 1), object_type=t.get('object_type', 0),
                                finish_time=t.get('finish_time', 0), size_row=t.get('size_row', 1),
                                size_col=t.get('size_col', 1), fertilizer_state=t.get('fertilizer_state', 0),
                                has_magic_dust=t.get('has_magic_dust', False), rotation=t.get('rotation', 0)
                            )
                            moved_inserts.extend(new_tb)
                            moved_deletes.extend(old_tb)

                        save_user_save(user_save, username)
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_player = make_player_full_row(ident_bytes, user_save, farm_size=target_size)
                        self.log_message(f"🏞️ Çiftlik Genişletildi: Hedef Boyut {target_size} (+{exp_xp} XP, {len(user_save.get('farm_tiles', []))} obje kaydırıldı)")

                        tbls = [
                            (b'player', len(new_player), new_player, old_player),
                            (b'player_wallet', 56, new_wallet, old_wallet)
                        ]
                        if moved_inserts:
                            tbls.append((b'farm_tile', 68, bytes(moved_inserts), bytes(moved_deletes)))
                        tag6_pkt = build_tag6(req_id, tbls)
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # 🏬 MARKETPLACE REDUCERS
                    if rname == 'join_marketplace':
                        self.log_message(f"🏬 [PAZAR] Pazara gidildi: {username}")
                        old_presence = bytes(user_presence)
                        user_presence = make_player_presence(ident_bytes, username, 16, 16, 16, 16, location_type=2)
                        tag6_pkt = build_tag6(req_id, [
                            (b'player_presence', 126, user_presence, old_presence)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    if rname == 'leave_marketplace':
                        self.log_message(f"🏡 [ÇİFTLİK] Çiftliğe dönüldü: {username}")
                        cur_farm_size = user_save.get('farm_size', 32)
                        p_row = make_player_full_row(ident_bytes, user_save, farm_size=cur_farm_size)
                        old_presence = bytes(user_presence)
                        user_presence = make_player_presence(ident_bytes, username, 16, 16, 16, 16, location_type=0)
                        tag6_pkt = build_tag6(req_id, [
                            (b'player', len(p_row), p_row, p_row),
                            (b'player_presence', 126, user_presence, old_presence)
                        ])
                        safe_send(pack_ws_frame(tag6_pkt))

                        # 🔄 Farm tile resync: SubscribeApplied ile tüm tile'ları client'a fresh gönder
                        # Bu, expand_farm sonrası multiplicity sorununu ortadan kaldırır (F5 etkisi)
                        now_ms = int(time.time() * 1000)
                        resync_tiles = [
                            make_starter_tile(
                                t['id'], ident_bytes, t['r'], t['c'],
                                crop_id=t.get('crop_id', 0),
                                field_state=t.get('field_state', 1),
                                object_id=t.get('object_id', 1),
                                object_type=t.get('object_type', 0),
                                finish_time=t.get('finish_time') if t.get('finish_time') else (now_ms + (t.get('finish_offset_min', 0) * 60000) if (t.get('field_state') == 2 or t.get('object_type', 0) != 0) else 0),
                                size_row=t.get('size_row', 1),
                                size_col=t.get('size_col', 1),
                                fertilizer_state=t.get('fertilizer_state', 0),
                                has_magic_dust=t.get('has_magic_dust', False),
                                rotation=t.get('rotation', 0)
                            )
                            for t in user_save.get('farm_tiles', [])
                        ]
                        resync_pkt = build_starter_farm_tile_packet(q3_req_id, q3_qid, ident_bytes, resync_tiles, presence_bytes=user_presence)
                        safe_send(pack_ws_frame(resync_pkt))
                        self.log_message(f"🔄 [RESYNC] Çiftliğe dönüş: {len(resync_tiles)} tile fresh gönderildi")
                        continue

                    # 🌱 FARMING ACTIONS: queue_farm_action_v2, plow, sow, harvest, fertilize, feed
                    if any(x in rname for x in ('farm_action', 'plow', 'sow', 'harvest', 'fertilize', 'feed')):
                        act_type = 0 # 0=plow, 1=sow, 2=harvest, 3=fertilizeField, 5=harvestTree, 6=fertilizeTree, 7=harvestAnimal, 8=feedAnimal
                        r = 0
                        c = 0
                        crop = 0
                        fert = 0
                        if 'sow' in rname:
                            act_type = 1
                            r = int.from_bytes(args[0:2], 'little')
                            c = int.from_bytes(args[2:4], 'little')
                            crop = int.from_bytes(args[4:6], 'little') if len(args) >= 6 else 0
                        elif 'plow' in rname:
                            act_type = 0
                            r = int.from_bytes(args[0:2], 'little')
                            c = int.from_bytes(args[2:4], 'little')
                        elif 'harvest' in rname:
                            act_type = 2
                            r = int.from_bytes(args[0:2], 'little')
                            c = int.from_bytes(args[2:4], 'little')
                        elif 'fertilize' in rname:
                            act_type = 3
                            r = int.from_bytes(args[0:2], 'little')
                            c = int.from_bytes(args[2:4], 'little')
                            fert = args[4] if len(args) >= 5 else 1
                        elif 'feed' in rname:
                            act_type = 8
                            r = int.from_bytes(args[0:2], 'little')
                            c = int.from_bytes(args[2:4], 'little')
                            fert = args[4] if len(args) >= 5 else 0
                        elif len(args) >= 5:
                            act_type = args[0]
                            r = int.from_bytes(args[1:3], 'little')
                            c = int.from_bytes(args[3:5], 'little')
                            crop = int.from_bytes(args[5:7], 'little') if len(args) >= 7 else 0
                            fert = args[7] if len(args) >= 8 else 0

                        # Match tile: exact or field coverage
                        def tile_matches(t, cr, cc):
                            if t['r'] == cr and t['c'] == cc:
                                return True
                            if t.get('object_type', 0) == 0:
                                return abs(t['r'] - cr) <= 2 and abs(t['c'] - cc) <= 2
                            return False

                        target_tile = next((t for t in user_save.get('farm_tiles', []) if tile_matches(t, r, c)), None)
                        if not target_tile:
                            tag6_pkt = build_tag6(req_id, [])
                            safe_send(pack_ws_frame(tag6_pkt))
                            continue

                        tr = target_tile['r']
                        tc = target_tile['c']

                        now_ms = int(time.time() * 1000)
                        old_tile_bytes = make_starter_tile(
                            target_tile['id'], ident_bytes, tr, tc,
                            crop_id=target_tile.get('crop_id', 0),
                            field_state=target_tile.get('field_state', 1),
                            object_id=target_tile.get('object_id', 1),
                            object_type=target_tile.get('object_type', 0),
                            finish_time=target_tile.get('finish_time', 0),
                            size_row=target_tile.get('size_row', 1),
                            size_col=target_tile.get('size_col', 1),
                            fertilizer_state=target_tile.get('fertilizer_state', 0),
                            has_magic_dust=target_tile.get('has_magic_dust', False),
                            rotation=target_tile.get('rotation', 0)
                        )
                        old_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        old_res = make_resources_row(ident_bytes, user_save=user_save)
                        old_presence = bytes(user_presence)

                        # Update player movement visually towards the action tile
                        dist = max(abs(tr - player_r), abs(tc - player_c), 1)
                        travel_ms = max(400, int((dist / 3.0) * 1000))
                        user_presence = make_player_presence(ident_bytes, username, player_r, player_c, tr, tc, move_time=now_ms, travel_ms=travel_ms)
                        player_r, player_c = tr, tc
                        target_r, target_c = tr, tc
                        last_move_at = now_ms
                        estimated_arrival_at = now_ms + travel_ms

                        q_updates = []
                        ach_updates = []
                        res_changed = False

                        if act_type == 0: # plow
                            target_tile['field_state'] = 1
                            target_tile['crop_id'] = 0
                            target_tile['finish_time'] = 0
                            target_tile['fertilizer_state'] = 0
                            user_save['money'] = max(0, user_save.get('money', 2500) - 10)
                            upd_p = update_user_achievement(user_save, ident_bytes, 1, 10)
                            if upd_p: ach_updates.append(upd_p)
                            self.log_message(f"🚜 Tarla sürüldü: ({r},{c}) (-10 Para)")
                        elif act_type == 1: # sow
                            target_tile['field_state'] = 2
                            target_tile['crop_id'] = crop
                            crop_cfg = CROPS_BY_ID.get(crop, {})
                            grow_min = crop_cfg.get('grow_time_minutes', 5)
                            seed_cost = crop_cfg.get('cost_money', 0)
                            finish_time = now_ms + (grow_min * 60 * 1000)
                            target_tile['finish_time'] = finish_time
                            user_save['money'] = max(0, user_save.get('money', 2500) - seed_cost)
                            if seed_cost > 0:
                                upd_sow = update_user_achievement(user_save, ident_bytes, 1, seed_cost)
                                if upd_sow: ach_updates.append(upd_sow)
                            self.log_message(f"🌱 Tohum ekildi: Tarla ({r},{c}), Ürün {crop} (-{seed_cost} Para, Büyüme: {grow_min} dk, Bitiş: {time.strftime('%H:%M:%S', time.localtime(finish_time/1000))})")
                        elif act_type in (2, 5, 7): # harvest (field, tree, or animal)
                            obj_type = target_tile.get('object_type', 0)
                            h_money = 25
                            h_xp = 5
                            if obj_type == 1: # Tree
                                tree_cfg = TREES_BY_ID.get(target_tile.get('object_id', 1000), {})
                                h_money = tree_cfg.get('harvest_money', 120)
                                h_xp = tree_cfg.get('harvest_xp', 25)
                                grow_min = tree_cfg.get('grow_time_minutes', 60)
                                target_tile['finish_time'] = now_ms + (grow_min * 60 * 1000)
                                target_tile['fertilizer_state'] = 0
                                self.log_message(f"🌳 Ağaç hasat edildi: ({r},{c}) (+{h_xp} XP, +{h_money} Para, Sonraki hasat: {grow_min} dk)")
                                upd_t = update_user_achievement(user_save, ident_bytes, 10, 1)
                                if upd_t: ach_updates.append(upd_t)
                                upd_dt = update_user_achievement(user_save, ident_bytes, 26, 1)
                                if upd_dt: ach_updates.append(upd_dt)
                                upd_mc = update_user_achievement(user_save, ident_bytes, 28, 1)
                                if upd_mc: ach_updates.append(upd_mc)
                            elif obj_type == 2: # Animal
                                animal_cfg = ANIMALS_BY_ID.get(target_tile.get('object_id', 2000), {})
                                h_money = animal_cfg.get('harvest_money', 80)
                                h_xp = animal_cfg.get('harvest_xp', 20)
                                grow_min = animal_cfg.get('grow_time_minutes', 30)
                                target_tile['finish_time'] = now_ms + (grow_min * 60 * 1000)
                                self.log_message(f"🐔 Hayvan hasat edildi: ({r},{c}) (+{h_xp} XP, +{h_money} Para, Sonraki hasat: {grow_min} dk)")
                                upd_a = update_user_achievement(user_save, ident_bytes, 11, 1)
                                if upd_a: ach_updates.append(upd_a)
                                upd_da = update_user_achievement(user_save, ident_bytes, 27, 1)
                                if upd_da: ach_updates.append(upd_da)
                                upd_mc = update_user_achievement(user_save, ident_bytes, 28, 1)
                                if upd_mc: ach_updates.append(upd_mc)
                            else: # Field crop
                                crop_id = target_tile.get('crop_id', crop)
                                crop_cfg = CROPS_BY_ID.get(crop_id, {})
                                h_money = crop_cfg.get('harvest_money', 25)
                                h_xp = crop_cfg.get('harvest_xp', 5)
                                target_tile['field_state'] = 0
                                target_tile['crop_id'] = 0
                                target_tile['finish_time'] = 0
                                target_tile['fertilizer_state'] = 0
                                self.log_message(f"🌾 Hasat yapıldı: Tarla ({r},{c}) (+{h_xp} XP, +{h_money} Para)")
                                upd_s = update_user_achievement(user_save, ident_bytes, 5, 1)
                                if upd_s: ach_updates.append(upd_s)
                                cat = crop_cfg.get('category', 0)
                                cat_str = str(cat).lower()
                                if cat == 2 or 'grain' in cat_str or crop_id in (1010, 1017, 1019):
                                    upd_c = update_user_achievement(user_save, ident_bytes, 8, 1)
                                    if upd_c: ach_updates.append(upd_c)
                                    upd_d = update_user_achievement(user_save, ident_bytes, 22, 1, item_id=crop_id)
                                    if upd_d: ach_updates.append(upd_d)
                                elif cat == 0 or 'fruit' in cat_str or crop_id in (1014, 1015):
                                    upd_c = update_user_achievement(user_save, ident_bytes, 6, 1)
                                    if upd_c: ach_updates.append(upd_c)
                                    upd_d = update_user_achievement(user_save, ident_bytes, 23, 1, item_id=crop_id)
                                    if upd_d: ach_updates.append(upd_d)
                                elif cat == 1 or 'veg' in cat_str or crop_id in (1012, 1013, 1016, 1020):
                                    upd_c = update_user_achievement(user_save, ident_bytes, 7, 1)
                                    if upd_c: ach_updates.append(upd_c)
                                    upd_d = update_user_achievement(user_save, ident_bytes, 25, 1, item_id=crop_id)
                                    if upd_d: ach_updates.append(upd_d)
                                else:
                                    upd_c = update_user_achievement(user_save, ident_bytes, 9, 1)
                                    if upd_c: ach_updates.append(upd_c)
                                    upd_d = update_user_achievement(user_save, ident_bytes, 24, 1, item_id=crop_id)
                                    if upd_d: ach_updates.append(upd_d)
                                upd_mc = update_user_achievement(user_save, ident_bytes, 28, 1, item_id=crop_id)
                                if upd_mc: ach_updates.append(upd_mc)

                            upd_m = update_user_achievement(user_save, ident_bytes, 0, h_money)
                            if upd_m: ach_updates.append(upd_m)

                            user_save['xp'] = user_save.get('xp', 0) + h_xp
                            user_save['money'] = user_save.get('money', 2500) + h_money
                            old_lvl = user_save.get('level', 1)
                            new_lvl = level_from_xp(user_save['xp'])
                            if new_lvl > old_lvl:
                                user_save['level'] = new_lvl
                                self.log_message(f"🎉 TEBRİKLER! Seviye Atlandı: Seviye {new_lvl}!")

                            # Quest tracking: accepted quests are slots 9, 10, 11
                            for q in user_save.get('quests', []):
                                if 9 <= q.get('slot', 0) <= 11 and q['progress'] < q['goal']:
                                    is_match = False
                                    ttc = q.get('type_to_collect', '')
                                    if obj_type == 0 and ('seed' in ttc or 'crop' in ttc or 'grain' in ttc or 'fruit' in ttc):
                                        is_match = True
                                    elif obj_type == 1 and 'tree' in ttc:
                                        is_match = True
                                    elif obj_type == 2 and 'animal' in ttc:
                                        is_match = True
                                    if is_match:
                                        old_q_bytes = make_quest_slot_row(
                                            q['id'], ident_bytes, q['slot'], q['quest_template_id'],
                                            q['progress'], q['goal'], q['rarity'], q['reward_type'],
                                            q['reward_amount'], q.get('cooldown_until', 0), q.get('expires_at', 0)
                                        )
                                        q['progress'] = min(q['goal'], q['progress'] + 1)
                                        new_q_bytes = make_quest_slot_row(
                                            q['id'], ident_bytes, q['slot'], q['quest_template_id'],
                                            q['progress'], q['goal'], q['rarity'], q['reward_type'],
                                            q['reward_amount'], q.get('cooldown_until', 0), q.get('expires_at', 0)
                                        )
                                        q_updates.append((b'my_quests', 79, new_q_bytes, old_q_bytes))
                                        self.log_message(f"📜 [GÖREV İLERLEMESİ] Görev #{q['id']}: {q['progress']}/{q['goal']}")

                        elif act_type in (3, 6): # fertilize (field or tree)
                            if target_tile.get('fertilizer_state', 0) > 0:
                                self.log_message(f"⚠️ Tarla ({r},{c}) zaten gübreli, tekrar uygulanamaz!")
                            else:
                                res_changed = True
                                target_tile['fertilizer_state'] = fert
                                cur_finish = target_tile.get('finish_time', now_ms)
                                rem_ms = max(0, cur_finish - now_ms)
                                reduction = int(rem_ms * 0.5) if fert == 2 else int(rem_ms * 0.1)
                                target_tile['finish_time'] = max(now_ms, cur_finish - reduction)
                                if fert == 2:
                                    user_save['premium_fertilizer'] = max(0, user_save.get('premium_fertilizer', 0) - 1)
                                    self.log_message(f"🧪 Altın Gübre uygulandı: ({r},{c}) (-%50 süre)")
                                    upd_f = update_user_achievement(user_save, ident_bytes, 21, 1)
                                else:
                                    user_save['fertilizer'] = max(0, user_save.get('fertilizer', 0) - 1)
                                    self.log_message(f"🧪 Gübre uygulandı: ({r},{c}) (-%10 süre)")
                                    upd_f = update_user_achievement(user_save, ident_bytes, 20, 1)
                                if upd_f: ach_updates.append(upd_f)
                        elif act_type == 8: # feed animal
                            res_changed = True
                            cur_finish = target_tile.get('finish_time', now_ms)
                            rem_ms = max(0, cur_finish - now_ms)
                            reduction = int(rem_ms * 0.5) if fert == 1 else int(rem_ms * 0.1)
                            target_tile['finish_time'] = max(now_ms, cur_finish - reduction)
                            if fert == 1:
                                user_save['premium_feed'] = max(0, user_save.get('premium_feed', 0) - 1)
                                self.log_message(f"🌾 Altın Yem verildi: ({r},{c}) (-%50 süre)")
                            else:
                                user_save['feed'] = max(0, user_save.get('feed', 0) - 1)
                                self.log_message(f"🌾 Yem verildi: ({r},{c}) (-%10 süre)")
                            upd_fd = update_user_achievement(user_save, ident_bytes, 11, 1)
                            if upd_fd: ach_updates.append(upd_fd)

                        save_user_save(user_save, username)
                        new_tile_bytes = make_starter_tile(
                            target_tile['id'], ident_bytes, tr, tc,
                            crop_id=target_tile.get('crop_id', 0),
                            field_state=target_tile.get('field_state', 1),
                            object_id=target_tile.get('object_id', 1),
                            object_type=target_tile.get('object_type', 0),
                            finish_time=target_tile.get('finish_time', 0),
                            size_row=target_tile.get('size_row', 1),
                            size_col=target_tile.get('size_col', 1),
                            fertilizer_state=target_tile.get('fertilizer_state', 0),
                            has_magic_dust=target_tile.get('has_magic_dust', False),
                            rotation=target_tile.get('rotation', 0)
                        )
                        new_wallet = make_wallet_row(ident_bytes, user_save['money'], user_save['gold'], user_save['xp'])
                        new_res = make_resources_row(ident_bytes, user_save=user_save)

                        tbl_updates = [
                            (b'farm_tile', 68, new_tile_bytes, old_tile_bytes),
                            (b'player_wallet', 56, new_wallet, old_wallet),
                            (b'player_presence', 126, user_presence, old_presence)
                        ]
                        if res_changed:
                            tbl_updates.append((b'my_resources', 147, new_res, old_res))
                        if q_updates:
                            tbl_updates.extend(q_updates)
                        if ach_updates:
                            tbl_updates.extend(ach_updates)
                        tag6_pkt = build_tag6(req_id, tbl_updates)
                        safe_send(pack_ws_frame(tag6_pkt))
                        continue

                    # Default acknowledgment for all other reducers
                    tag6_pkt = build_tag6(req_id, [])
                    safe_send(pack_ws_frame(tag6_pkt))
            except (BrokenPipeError, ConnectionResetError):
                break
            except Exception as e:
                import traceback
                self.log_message(f"❌ [PRIVATE SERVER ERROR] {e}\n{traceback.format_exc()}")
                break

        stop_heartbeat = True
        self.log_message("🌾 [PRIVATE SERVER] WebSocket Bağlantısı Kapatıldı.")

    def proxy_websocket(self):
        """Bidirectional WebSocket proxy for SpacetimeDB with Origin spoofing."""
        self.close_connection = True
        remote_path = self.path
        if remote_path.startswith('/spacetimedb/'):
            remote_path = '/game' + remote_path
        elif remote_path.startswith('/api/'):
            remote_path = '/game' + remote_path
        remote_ssl = None
        try:
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.settimeout(15.0)
            context = ssl.create_default_context()
            remote_ssl = context.wrap_socket(raw_sock, server_hostname='farmerreborn.de')
            remote_ssl.connect(('farmerreborn.de', 443))
            remote_ssl.settimeout(None)

            lines = [f"{self.command} {remote_path} HTTP/1.1"]
            lines.append("Host: farmerreborn.de")
            lines.append("Origin: https://farmerreborn.de")
            lines.append("Referer: https://farmerreborn.de/game/")

            skip_headers = {'host', 'origin', 'referer', 'content-length'}
            for k, v in self.headers.items():
                if k.lower() not in skip_headers:
                    lines.append(f"{k}: {v}")
            lines.append("\r\n")

            req_data = "\r\n".join(lines).encode('utf-8')
            remote_ssl.sendall(req_data)

            resp_header = b""
            while b"\r\n\r\n" not in resp_header:
                chunk = remote_ssl.recv(4096)
                if not chunk:
                    break
                resp_header += chunk

            header_part, _, remaining = resp_header.partition(b"\r\n\r\n")
            header_str = header_part.decode('utf-8', errors='ignore')
            first_line = header_str.split('\r\n')[0] if header_str else "No Response"
            self.log_message(f"📡 WebSocket Handshake ({remote_path[:60]}...): {first_line}")

            if "101" not in first_line:
                self.log_message(f"⚠️ Remote WebSocket Handshake Failed: {first_line}")
                try:
                    self.connection.sendall(resp_header)
                except Exception:
                    pass
                return

            self.connection.sendall(header_part + b"\r\n\r\n")
            if remaining:
                self.connection.sendall(remaining)

            client_sock = self.connection
            sockets = [client_sock, remote_ssl]

            while True:
                r, _, x = select.select(sockets, [], sockets, 60.0)
                if x:
                    break
                if not r:
                    continue
                for s in r:
                    is_s2c = (s is remote_ssl)
                    other = client_sock if is_s2c else remote_ssl
                    try:
                        while True:
                            data = s.recv(65536)
                            if not data:
                                return
                            other.sendall(data)
                            if not (hasattr(s, 'pending') and s.pending() > 0):
                                break
                    except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                        return
        except Exception as e:
            self.log_message(f"WebSocket Proxy Error: {e}")
        finally:
            if remote_ssl:
                try:
                    remote_ssl.close()
                except Exception:
                    pass

    def proxy_request(self, method):
        path = self.path
        if path.startswith('/auth/'):
            path = '/game/api' + path
        elif path.startswith('/api/') or path.startswith('/spacetimedb/'):
            path = '/game' + path
        elif path == '/api':
            path = '/game/api'
        elif path == '/spacetimedb':
            path = '/game/spacetimedb'
        target_url = REMOTE_HOST + path

        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length) if content_length > 0 else None

        # 🎡 60% BOOST INTERCEPTOR for Wheel of Fortune Drop Rates in SQL queries
        if body and '/sql' in path:
            body_str = body.decode('utf-8', errors='ignore')
            self.log_message(f"🔍 [SQL REQ] {body_str[:120]}")
            if 'gold_wheel_reward' in body_str:
                sql_file = os.path.join(OFFLINE_DIR, "gold_wheel_reward_sql.json")
                if os.path.exists(sql_file):
                    self.log_message("🎡 [60% BOOST] Serving gold_wheel_reward 60% Gold Drop Rates!")
                    with open(sql_file, 'rb') as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                    return
            elif 'money_wheel_reward' in body_str:
                sql_file = os.path.join(OFFLINE_DIR, "money_wheel_reward_sql.json")
                if os.path.exists(sql_file):
                    self.log_message("🎡 [60% BOOST] Serving money_wheel_reward 60% Ticket Drop Rates!")
                    with open(sql_file, 'rb') as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                    return

        headers = {
            'User-Agent': self.headers.get('User-Agent', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
            'Origin': 'https://farmerreborn.de',
            'Referer': 'https://farmerreborn.de/game/',
            'Host': 'farmerreborn.de',
        }
        for k, v in self.headers.items():
            k_lower = k.lower()
            if k_lower not in ['host', 'origin', 'referer', 'content-length', 'connection']:
                headers[k] = v
                if k_lower == 'authorization':
                    global LAST_AUTH_HEADER
                    LAST_AUTH_HEADER = v

        req = urllib.request.Request(target_url, data=body, headers=headers, method=method)
        skip_resp_headers = {'transfer-encoding', 'content-length', 'access-control-allow-origin', 'connection', 'server', 'date'}
        is_secure = (self.headers.get('X-Forwarded-Proto', '').lower() == 'https' or
                     os.environ.get('DOCKER_CONTAINER') == '1' or
                     self.headers.get('Host', '').endswith('.dev') or
                     self.headers.get('Host', '').endswith('.com'))
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_body = resp.read()
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    k_lower = k.lower()
                    if k_lower not in skip_resp_headers:
                        if k_lower == 'set-cookie':
                            v_clean = re.sub(r'Domain=[^;]+;?\s*', '', v, flags=re.IGNORECASE)
                            if not is_secure:
                                v_clean = re.sub(r'Secure;?\s*', '', v_clean, flags=re.IGNORECASE)
                            self.send_header('Set-Cookie', v_clean)
                        else:
                            self.send_header(k, v)
                self.send_header('Content-Length', str(len(resp_body)))
                self.end_headers()
                try:
                    self.wfile.write(resp_body)
                except (BrokenPipeError, ConnectionResetError):
                    return
        except (BrokenPipeError, ConnectionResetError):
            return
        except urllib.error.HTTPError as e:
            err_body = e.read()
            self.send_response(e.code)
            for k, v in e.headers.items():
                k_lower = k.lower()
                if k_lower not in skip_resp_headers:
                    if k_lower == 'set-cookie':
                        v_clean = re.sub(r'Domain=[^;]+;?\s*', '', v, flags=re.IGNORECASE)
                        if not is_secure:
                            v_clean = re.sub(r'Secure;?\s*', '', v_clean, flags=re.IGNORECASE)
                        self.send_header('Set-Cookie', v_clean)
                    else:
                        self.send_header(k, v)
            self.send_header('Content-Length', str(len(err_body)))
            self.end_headers()
            try:
                self.wfile.write(err_body)
            except (BrokenPipeError, ConnectionResetError):
                return
        except Exception as e:
            try:
                self.send_error(502, f"Proxy error: {e}")
            except (BrokenPipeError, ConnectionResetError):
                return

    def fetch_remote_file(self, clean_rel, local_path):
        rel = clean_rel
        if rel.startswith('.') or '/.' in rel or '..' in rel:
            return False

        if rel.startswith('root/Addressables/'):
            rel = rel.replace('root/Addressables/', 'Addressables/')

        if rel.startswith('game/'):
            remote_url = f"{REMOTE_HOST}/{rel}"
        else:
            remote_url = f"{REMOTE_HOST}/game/{rel}"

        self.log_message(f"📦 Uzak sunucudan indiriliyor: {rel}")
        try:
            req = urllib.request.Request(
                remote_url,
                headers={'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status == 200:
                    data = resp.read()
                    if b'<!doctype html' in data[:50].lower() or b'<html' in data[:50].lower():
                        return False
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    with open(local_path, 'wb') as f:
                        f.write(data)
                    self.log_message(f"✓ İndirildi ve kaydedildi ({len(data)} bayt): {rel}")
                    return True
        except Exception as e:
            try:
                fallback_url = f"{REMOTE_HOST}/{rel.lstrip('/')}"
                req = urllib.request.Request(fallback_url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    if resp.status == 200:
                        data = resp.read()
                        if b'<!doctype html' in data[:50].lower() or b'<html' in data[:50].lower():
                            return False
                        os.makedirs(os.path.dirname(local_path), exist_ok=True)
                        with open(local_path, 'wb') as f:
                            f.write(data)
                        self.log_message(f"✓ İndirildi ve kaydedildi ({len(data)} bayt): {rel}")
                        return True
            except Exception:
                pass
            self.log_message(f"✗ Uzak dosya indirilemedi ({remote_url}): {e}")
        return False

    def guess_type(self, path):
        if path.endswith('.wasm') or path.endswith('.wasm.unityweb'):
            return 'application/wasm'
        if path.endswith('.js') or path.endswith('.framework.js.unityweb') or path.endswith('.loader.js'):
            return 'application/javascript'
        if path.endswith('.data') or path.endswith('.data.unityweb'):
            return 'application/octet-stream'
        if path.endswith('.bundle') or path.endswith('.bin'):
            return 'application/octet-stream'
        if path.endswith('.json'):
            return 'application/json'
        if path.endswith('.hash') or path.endswith('.txt'):
            return 'text/plain'
        return super().guess_type(path)

    def send_head(self):
        clean_path = self.path.split('?')[0]
        if '/root/Addressables/' in clean_path:
            clean_path = clean_path.replace('/root/Addressables/', '/Addressables/')

        if clean_path in ['/', '/game']:
            self.send_response(302)
            self.send_header('Location', '/game/')
            self.end_headers()
            return None

        if clean_path == '/game/':
            local_path = os.path.join(GAME_DIR, 'index.html')
        elif clean_path.startswith('/game/'):
            rel_sub = clean_path[len('/game/'):]
            local_path = os.path.join(GAME_DIR, rel_sub)
        else:
            rel_sub = clean_path.lstrip('/')
            local_path = os.path.join(GAME_DIR, rel_sub)

        if os.path.isdir(local_path):
            local_path = os.path.join(local_path, 'index.html')

        if not os.path.exists(local_path):
            rel_to_game = os.path.relpath(local_path, GAME_DIR)
            self.fetch_remote_file(rel_to_game, local_path)

        if not os.path.isfile(local_path):
            self.send_error(404, "File not found")
            return None

        ctype = self.guess_type(local_path)
        try:
            f = open(local_path, 'rb')
        except OSError:
            self.send_error(404, "File not found")
            return None

        try:
            fs = os.fstat(f.fileno())
            file_len = fs.st_size
            etag = f'"{int(fs.st_mtime)}-{file_len}"'

            if_none_match = self.headers.get('If-None-Match')
            if if_none_match and if_none_match == etag:
                self.send_response(304)
                self.end_headers()
                f.close()
                return None

            range_header = self.headers.get('Range')
            start = 0
            end = file_len - 1

            if range_header and range_header.startswith('bytes='):
                ranges = re.findall(r'(\d*)-(\d*)', range_header[6:])
                if ranges:
                    r_start, r_end = ranges[0]
                    if r_start:
                        start = int(r_start)
                    if r_end:
                        end = min(int(r_end), file_len - 1)
                
                self.send_response(206, 'Partial Content')
                self.send_header('Content-Range', f'bytes {start}-{end}/{file_len}')
                content_length = end - start + 1
            else:
                self.send_response(200)
                content_length = file_len

            self.range_length = content_length
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(content_length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)

            if any(local_path.endswith(ext) for ext in ['.bundle', '.wasm', '.unityweb', '.bin', '.hash', '.png']):
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            else:
                self.send_header("Cache-Control", "no-cache")

            if local_path.endswith('.unityweb') or local_path.endswith('.br'):
                self.send_header("Content-Encoding", "br")

            self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
            self.end_headers()

            if start > 0:
                f.seek(start)

            return f
        except Exception:
            f.close()
            raise

    def copyfile(self, source, outputfile):
        length = self.range_length
        try:
            bufsize = 512 * 1024
            if length is not None:
                remaining = length
                while remaining > 0:
                    read_len = min(bufsize, remaining)
                    buf = source.read(read_len)
                    if not buf:
                        break
                    outputfile.write(buf)
                    remaining -= len(buf)
            else:
                while True:
                    buf = source.read(bufsize)
                    if not buf:
                        break
                    outputfile.write(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass


def clean_corrupted_cache():
    addr_dir = os.path.join(GAME_DIR, 'Addressables')
    if not os.path.exists(addr_dir):
        return

    for root, _, files in os.walk(addr_dir):
        for fname in files:
            fpath = os.path.join(root, fname)
            try:
                sz = os.path.getsize(fpath)
                if sz < 10000:
                    with open(fpath, 'rb') as f:
                        header = f.read(100).lower()
                        if b'<!doctype' in header or b'<html' in header or b'404 not found' in header:
                            print(f"🗑️ Bozuk/HTML önbellek dosyası temizlendi: {fname}")
                            os.remove(fpath)
            except Exception as e:
                print(f"Uyarı (önbellek kontrolü): {e}")

    cat_bin = os.path.join(addr_dir, 'catalog_20261020102358.bin')
    cat_hash = os.path.join(addr_dir, 'catalog_20261020102358.hash')
    if not os.path.exists(cat_bin) or os.path.getsize(cat_bin) < 50000:
        print("⬇️ ContentCatalog eksik veya bozuk, uzak sunucudan indiriliyor...")
        try:
            req = urllib.request.Request(
                f"{REMOTE_HOST}/game/Addressables/catalog_20261020102358.bin",
                headers={'User-Agent': 'Mozilla/5.0'}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                if len(data) > 50000 and not (b'<!doctype' in data[:50].lower()):
                    with open(cat_bin, 'wb') as f:
                        f.write(data)
                    print(f"✓ ContentCatalog başarıyla indirildi ({len(data)} bayt)")
        except Exception as e:
            print(f"ContentCatalog indirilemedi: {e}")

    if not os.path.exists(cat_hash) or os.path.getsize(cat_hash) != 32:
        try:
            req = urllib.request.Request(
                f"{REMOTE_HOST}/game/Addressables/catalog_20261020102358.hash",
                headers={'User-Agent': 'Mozilla/5.0'}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
                if len(data) == 32:
                    with open(cat_hash, 'wb') as f:
                        f.write(data)
        except Exception:
            pass


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    clean_corrupted_cache()
    
    url = f"http://localhost:{port}/game/"
    print("=" * 65)
    print(" 🌾 Farmer Reborn - Özel Sunucu (%100 Vanilla + Gerçekçi & Kazançlı Çark)")
    print("=" * 65)
    print(f" Sunucu adresi: {url}")
    print(" Standalone Private Server (Çiftlik & Çark yerel kontrol altında)")
    print(" %100 Vanilla Başlangıç: Seviye 1, 2.500 Para, 20 Altın, 18 Tarla/Obje")
    print(" Çarkıfelek Oranları: Altın Çark (Altın > Altın Bilet > Para > XP)")
    print("                      Paralı Çark (Altın Bilet > Paralı Bilet > XP > Tohum)")
    print(" Çıkmak için: Ctrl+C")
    print("=" * 65)

    try:
        webbrowser.open(url)
    except Exception:
        pass

    server = http.server.ThreadingHTTPServer(("", port), LocalGameHandler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nSunucu kapatıldı.")

if __name__ == '__main__':
    main()
