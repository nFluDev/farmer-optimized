"""Player saves: the vanilla starter farm, load-time repairs and persistence (Redis + PostgreSQL + JSON via db_manager)."""
import sys
import time

import db_manager
from . import data

STARTING_MONEY = 3000        # upstream register()
STARTING_GOLD = 5
STARTING_JOB_ENERGY = 500
WAREHOUSE_BASE_SLOTS = 4     # Limits.WAREHOUSE_SLOTS_PER_BUILDING
FIRST_PLAYER_ID = 1_000_001  # real players have small ids, so ours never collide with the world template


def now_us():
    return int(time.time() * 1_000_000)


def ensure_tile_finish_times(tiles):
    """Pin finish_time on legacy tiles that lack it. Returns True if anything changed."""
    now_ms = int(time.time() * 1000)
    changed = False
    for t in tiles:
        if 'finish_time' not in t:
            if t.get('field_state') == 2 or t.get('object_type', 0) in (1, 2):
                t['finish_time'] = now_ms + t.get('finish_offset_min', 0) * 60000
            else:
                t['finish_time'] = 0
            changed = True
    return changed


def _is_field(t):
    return t.get('object_type', 0) == 0 and t.get('object_id', 1) == 1


def _overlaps(t, existing):
    tr, tc, er, ec = t.get('r', 0), t.get('c', 0), existing.get('r', 0), existing.get('c', 0)
    t_field, e_field = _is_field(t), _is_field(existing)
    if t_field and e_field:
        return abs(tr - er) < 4 and abs(tc - ec) < 4
    if not t_field and not e_field:
        return tr == er and tc == ec
    return abs(tr - er) < 2 and abs(tc - ec) < 2


ID_BLOCK = 10_000      # farm tile / stall animal ids are unique across all players: each player owns one block of ids


def renumber_ids(save):
    """Give every tile and stall animal an id inside this player's block (older saves reused small shared numbers)."""
    lo = save['player_id'] * ID_BLOCK
    tiles = save.get('farm_tiles', [])
    changed = False
    if any(not (lo <= t['id'] < lo + ID_BLOCK) for t in tiles):
        mapping = {}
        for i, t in enumerate(sorted(tiles, key=lambda x: x['id'])):
            mapping[t['id']] = lo + i + 1
        for t in tiles:
            t['id'] = mapping[t['id']]
        for a in save.get('stall_animals', []):
            a['stall_tile_id'] = mapping.get(a['stall_tile_id'], a['stall_tile_id'])
        save['last_tile_id'] = lo + len(tiles)
        changed = True
    animals = save.get('stall_animals', [])
    if any(not (lo <= a['id'] < lo + ID_BLOCK) for a in animals):
        for i, a in enumerate(animals):
            a['id'] = lo + i + 1
        save['next_stall_id'] = lo + len(animals)
        changed = True
    return changed


def starter_save(username, identity_hex, player_id):
    now_ms = int(time.time() * 1000)
    tiles = []
    for t in data.OFFICIAL_STARTING_TILES:
        entry = dict(t)
        entry["finish_time"] = (now_ms + entry.get("finish_offset_min", 0) * 60000
                                if entry.get("field_state") == 2 or entry.get("object_type", 0) != 0 else 0)
        entry["fertilizer_state"] = 0
        entry["has_magic_dust"] = False
        tiles.append(entry)
    save = {
        "username": username, "identity": identity_hex, "player_id": player_id,
        "money": STARTING_MONEY, "gold": STARTING_GOLD, "xp": 0, "level": 1, "farm_size": 32,
        "language": 0, "status_visible": True,
        "user_settings": {
            "sound_enabled": True, "music_enabled": True, "sound_volume": 1.0, "music_volume": 1.0,
            "join_msg_visible": True, "block_friend_requests": False, "block_ranking_visit": False,
            "tree_transparent": False, "building_transparent": False, "decoration_transparent": False,
            "animation_off": False, "work_tools_default": 0, "chat_translation": False, "ignore_list": "[]",
        },
        "spin_tickets": 0, "money_spin_tickets": 0, "fuel": 0, "refresher": 0, "fertilizer": 0,
        "premium_fertilizer": 0, "feed": 0, "premium_feed": 0, "magic_dust": 0, "job_energy": STARTING_JOB_ENERGY,
        "wf_trees": 0, "wf_animals": 0, "pass_xp": 0, "has_premium_pass": False, "battle_pass_claims": [],
        "login_streak": 0, "last_login_date": "1970-01-01",
        "warehouse_items": [], "warehouse_slots": WAREHOUSE_BASE_SLOTS, "special_crops": {},
        "stall_animals": [], "next_stall_id": 0, "regen_anchor_ms": int(time.time() * 1000),
        "passive_day": 0, "passive_job_energy_today": 0, "passive_fuel_today": 0,
        "farm_tiles": tiles, "achievements": {}, "owned_backgrounds": [0, 1],
        "created_us": now_us(), "last_seen_us": now_us(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
    }
    renumber_ids(save)
    first = data.STARTER_GOALS[0] if data.STARTER_GOALS else None
    data.starter_enter(save, first, int(time.time() * 1000))
    return save


def load_user_save(username, identity_hex, player_id):
    """Load a player's save (creating the starter farm for a brand-new account) and repair known problems."""
    data_ = db_manager.db_load_farm(username)
    if not data_ or "farm_tiles" not in data_:
        data_ = starter_save(username, identity_hex, player_id)
        save_user_save(data_)
        return data_
    changed = False
    if data_.pop("password", None) is not None:      # old versions stored the plaintext password in the save
        changed = True
    for key, value in (("identity", identity_hex), ("player_id", player_id)):
        if data_.get(key) != value:
            data_[key] = value
            changed = True
    data_["username"] = username
    starter = starter_save(username, identity_hex, player_id)
    for key, value in starter.items():                # fields added by newer versions
        if key not in data_:
            data_[key] = value
            changed = True

    tiles = data_.get("farm_tiles", [])
    cleaned = []
    for t in tiles:
        if not any(_overlaps(t, e) for e in cleaned):
            cleaned.append(t)
    if len(cleaned) != len(tiles):
        data_["farm_tiles"] = cleaned
        changed = True
    if not data_["farm_tiles"]:
        data_["farm_tiles"] = [dict(t) for t in data.OFFICIAL_STARTING_TILES]
        changed = True

    max_c = max([0] + [max(t.get('r', 0), t.get('c', 0)) for t in data_["farm_tiles"]])
    size = data_.get("farm_size", 32)
    wanted = 32 + 8 * -(-max(0, max_c - 32) // 8)          # smallest farm size (32, 40, 48, ...) that holds every tile
    if wanted > size or size < 32:
        data_["farm_size"] = max(32, wanted, size)
        changed = True

    for t in data_["farm_tiles"]:          # object type follows the object id range (trees, animals, buildings, decorations, machines)
        kind = data.kind_of_object(t.get("object_id", 1))
        if kind in (None, data.KIND_FIELD) or t.get("object_type") == kind:
            continue
        t["object_type"] = kind
        if kind >= data.KIND_BUILDING:
            t.update(field_state=0, crop_id=0)
        changed = True
    if ensure_tile_finish_times(data_["farm_tiles"]):
        changed = True
    if renumber_ids(data_):
        changed = True
    if repair_warehouse(data_):
        changed = True
    if 'starter_goal' not in data_:          # accounts older than the starter goals are not "new players"
        data.starter_enter(data_, None, int(time.time() * 1000))
        changed = True
    if changed:
        save_user_save(data_)
    return data_


def _free_anchor(save, object_id):
    """First anchor cell where the object's hitbox fits inside the farm without touching any other tile (upstream hitbox rules)."""
    fr, fc = data.object_footprint(object_id)
    size = save.get("farm_size", 32)
    solid = set()
    for t in save.get("farm_tiles", []):
        r0, r1, c0, c1 = data.tile_bounds(t)
        solid.update((r, c) for r in range(max(0, r0), r1 + 1) for c in range(max(0, c0), c1 + 1))
    for row in range(fr // 2, size - fr + fr // 2 + 1):
        for col in range(fc // 2, size - fc + fc // 2 + 1):
            r0, c0 = row - fr // 2, col - fc // 2
            if not any((r, c) in solid for r in range(r0, r0 + fr) for c in range(c0, c0 + fc)):
                return row, col
    return None


def repair_warehouse(save):
    """Warehouse items carry the right category, and machines (which cannot be stored) go back onto the farm.
    Older loads mislabelled machines as decorations, which let players store them and left them unplaceable."""
    changed = False
    for item in list(save.get("warehouse_items", [])):
        kind = data.kind_of_object(item.get("object_id", 0))
        if kind is None or kind == data.KIND_FIELD:
            continue
        if item.get("object_type") != kind:
            item["object_type"] = kind
            changed = True
        if kind != data.KIND_MACHINE:
            continue
        spot = _free_anchor(save, item["object_id"])
        if spot is None:
            continue
        cfg = data.object_config(item["object_id"]) or {}
        top = max([t["id"] for t in save["farm_tiles"]] + [save.get("last_tile_id", 0), save["player_id"] * ID_BLOCK]) + 1
        save["last_tile_id"] = top
        save["farm_tiles"].append({"id": top, "r": spot[0], "c": spot[1], "crop_id": 0, "field_state": 0, "object_id": item["object_id"],
                                   "object_type": data.KIND_MACHINE, "rotation": 0, "size_row": cfg.get("size_row", 1),
                                   "size_col": cfg.get("size_col", 1), "finish_time": 0, "fertilizer_state": 0,
                                   "has_magic_dust": False, "expansion_level": 0})
        save["warehouse_items"].remove(item)
        sys.stdout.write(f"🔧 [ONARIM] {save.get('username')}: depodaki makine {item['object_id']} çiftliğe geri konuldu {spot}\n")
        changed = True
    return changed


def save_user_save(save):
    try:
        return db_manager.db_save_farm(save["username"], save)
    except Exception as e:           # a failed write must not kill the game loop
        sys.stdout.write(f"❌ [SAVE ERROR] {e}\n")
        return False
