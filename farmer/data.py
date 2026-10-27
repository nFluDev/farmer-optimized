"""Static game data and pure game rules: configs, XP/levels, rewards, wheel, battle pass, world template."""
import json
import os
import random
import struct
import threading

import brotli

from . import wire

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OFFLINE_DIR = os.path.join(BASE_DIR, "offline_data")


def _load_by_id(filename, key):
    out = {}
    try:
        with open(os.path.join(OFFLINE_DIR, filename), "r", encoding="utf-8") as f:
            for row in json.load(f):
                out[row[key]] = row
    except (OSError, ValueError, KeyError):
        pass
    return out


CROPS_BY_ID = _load_by_id("crop_config.json", "crop_id")
TREES_BY_ID = _load_by_id("tree_config.json", "tree_id")
ANIMALS_BY_ID = _load_by_id("animal_config.json", "animal_id")
DECORATIONS_BY_ID = _load_by_id("decoration_config.json", "decoration_id")
DAILY_REWARDS_BY_DAY = _load_by_id("daily_reward_config.json", "day")
DAILY_REWARD_CYCLE_DAYS = 252

ACHIEVEMENTS_BY_ID = {}
try:
    with open(os.path.join(OFFLINE_DIR, "achievement_config.json"), "r", encoding="utf-8") as f:
        for r in json.load(f)[0].get("rows", []):
            try:
                ths = json.loads(r[3])
            except ValueError:
                ths = []
            ACHIEVEMENTS_BY_ID[r[0]] = {"id": r[0], "name": r[1], "thresholds": ths,
                                        "distinct": bool(r[4][0]) if isinstance(r[4], list) else False}
except (OSError, ValueError, IndexError):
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



# ---------------------------------------------------------------- XP / levels


def xp_for_level(level):
    if level <= 0:
        return 0
    if level == 1:
        return 100
    steps = level - 2
    sum_k = steps * (steps + 1) // 2
    sum_k2 = steps * (steps + 1) * (2 * steps + 1) // 6
    return 100 + 500 + 815 * sum_k + 85 * sum_k2 + 500 * steps


def level_from_xp(xp):
    level = 0
    while xp >= xp_for_level(level + 1):
        level += 1
    return max(1, level)


LEVEL_GOLD_TIER_1 = 50
LEVEL_GOLD_TIER_2 = 100


def level_up_rewards(from_level, to_level):
    """Upstream levelUpRewards: gold for every level gained, magic dust on every 10th level."""
    gold = 0
    dust = 0
    for lvl in range(from_level + 1, to_level + 1):
        if lvl >= LEVEL_GOLD_TIER_2:
            gold += 15
        elif lvl > LEVEL_GOLD_TIER_1:
            gold += 10
        else:
            gold += 5
        if lvl % 10 == 0:
            dust += lvl * 50
    return gold, dust


def add_xp_and_level(save, amount):
    """Add XP and pay out level-up gold/dust (upstream addXpAndLevel). Returns (levels_gained, gold, dust)."""
    old_level = save.get('level', 1)
    save['xp'] = save.get('xp', 0) + int(amount)
    new_level = max(old_level, level_from_xp(save['xp']))
    if new_level == old_level:
        return 0, 0, 0
    gold, dust = level_up_rewards(old_level, new_level)
    save['level'] = new_level
    starter_track_level(save, new_level)
    save['gold'] = save.get('gold', 20) + gold
    save['magic_dust'] = save.get('magic_dust', 0) + dust
    return new_level - old_level, gold, dust


# ---------------------------------------------------------------- rewards

# Upstream RewardType enum order (the tag byte used in wheel / spin_result / quest rows)
REWARD_TAGS = ["money", "gold", "xp", "stardust", "fertilizer", "premiumFertilizer", "feed", "premiumFeed",
               "magicDust", "refresher", "fuel", "jobEnergy", "spinTickets", "background", "badge",
               "passDiscount", "moneySpinTickets", "specialSeed"]

# reward type -> save key for plain counter resources
RESOURCE_KEY_BY_REWARD = {
    "refresher": "refresher", "fertilizer": "fertilizer", "premiumFertilizer": "premium_fertilizer",
    "feed": "feed", "premiumFeed": "premium_feed", "magicDust": "magic_dust", "fuel": "fuel",
    "jobEnergy": "job_energy", "spinTickets": "spin_tickets", "moneySpinTickets": "money_spin_tickets",
}


def scale_login_reward(reward_type, base_amount, streak, level):
    """Upstream scaleReward for the daily login reward."""
    if reward_type in ("refresher", "fertilizer", "premiumFertilizer", "feed", "premiumFeed", "magicDust"):
        return int(base_amount * (1 + streak * .15))
    if reward_type == "xp":
        return max(330, int(300 * 1.1 * max(1, level - 2) * (streak * .05 or 1)))
    if reward_type in ("jobEnergy", "fuel"):
        return int(base_amount * (1 + 100 * streak * .05))
    if reward_type == "money":
        return max(440, int(400 * 1.1 * max(1, level - 2) * (streak * .05 or 1)))
    return base_amount


def grant_reward(save, reward_type, amount):
    """Apply one reward to a save. Returns (levels_gained, gold_from_levels, dust_from_levels)."""
    if reward_type == "xp":
        return add_xp_and_level(save, amount)
    if reward_type == "money":
        save['money'] = save.get('money', 2500) + amount
    elif reward_type == "gold":
        save['gold'] = save.get('gold', 20) + amount
    elif reward_type in RESOURCE_KEY_BY_REWARD:
        key = RESOURCE_KEY_BY_REWARD[reward_type]
        save[key] = save.get(key, 0) + amount
    return 0, 0, 0


# ---------------------------------------------------------------- world template (the snapshot the client is sent on login)

_template_lock = threading.Lock()
_template_cache = None


def template_path():
    modded = os.path.join(OFFLINE_DIR, "official_world_template_modded.bin")
    return modded if os.path.exists(modded) else os.path.join(OFFLINE_DIR, "official_world_template.bin")


def template_tables():
    """Parsed world template as {table: [rows]} (shared, read-only - copy before changing)."""
    global _template_cache
    with _template_lock:
        if _template_cache is None:
            with open(template_path(), 'rb') as f:
                body = brotli.decompress(f.read()[1:])
            _template_cache = wire.parse_applied(body)[2]
        return _template_cache


# ---------------------------------------------------------------- wheel of fortune


def _table(name):
    for n, rows in template_tables():
        if n == name:
            return rows
    return []


def _load_wheels():
    odds = {}
    try:
        with open(os.path.join(OFFLINE_DIR, "wheel_odds.json"), "r", encoding="utf-8") as f:
            odds = json.load(f)
    except (OSError, ValueError):
        pass
    gold, money = [], []
    for r in _table('gold_wheel_reward'):
        slot, rtype, amount, weight, per_level, max_amount = struct.unpack('<BBiHii', r)
        weight = int(odds.get('gold', {}).get(str(slot), weight))
        gold.append({"slot": slot, "reward_type": REWARD_TAGS[rtype], "reward_data": 0, "reward_amount": amount,
                     "weight": weight, "amount_per_level": per_level, "max_amount": max_amount})
    for r in _table('money_wheel_reward'):
        slot, rtype, data, amount, weight, per_level, max_amount = struct.unpack('<BBiiHii', r)
        weight = int(odds.get('money', {}).get(str(slot), weight))
        money.append({"slot": slot, "reward_type": REWARD_TAGS[rtype], "reward_data": data, "reward_amount": amount,
                      "weight": weight, "amount_per_level": per_level, "max_amount": max_amount})
    return sorted(gold, key=lambda x: x["slot"]), sorted(money, key=lambda x: x["slot"])


GOLD_WHEEL_SLOTS, MONEY_WHEEL_SLOTS = _load_wheels()
WHEEL_MAX_SPINS_PER_BATCH = 100


def wheel_rows():
    """gold_wheel_reward / money_wheel_reward rows with the configured weights, for the client's copy of the tables."""
    gold = [struct.pack('<BBiHii', s["slot"], REWARD_TAGS.index(s["reward_type"]), s["reward_amount"], s["weight"],
                        s["amount_per_level"], s["max_amount"]) for s in GOLD_WHEEL_SLOTS]
    money = [struct.pack('<BBiiHii', s["slot"], REWARD_TAGS.index(s["reward_type"]), s["reward_data"], s["reward_amount"],
                         s["weight"], s["amount_per_level"], s["max_amount"]) for s in MONEY_WHEEL_SLOTS]
    return gold, money


def wheel_reward_amount(slot, level):
    """Upstream getRewardAmount: level-scaled when amount_per_level > 0 (capped by max_amount unless 0)."""
    if slot["amount_per_level"] <= 0:
        return slot["reward_amount"]
    scaled = level * slot["amount_per_level"]
    return scaled if slot["max_amount"] == 0 else min(scaled, slot["max_amount"])


def pick_wheel_slot(slots, level, rng=random):
    """Weighted pick. Special seeds the player has not the level for are re-rolled, as upstream does."""
    total = sum(s['weight'] for s in slots)
    while True:
        roll = rng.randrange(total)
        acc = 0
        chosen = slots[0]
        for s in slots:
            acc += s['weight']
            if roll < acc:
                chosen = s
                break
        if chosen['reward_type'] == 'specialSeed':
            cfg = CROPS_BY_ID.get(chosen['reward_data'])
            if cfg and level < cfg.get('required_level', 0):
                continue
        return chosen


# ---------------------------------------------------------------- farmer pass

BATTLE_PASS_XP_PER_LEVEL = 100
BATTLE_PASS_MAX_LEVEL = 100
BATTLE_PASS_MIN_REWARD = 1000
BATTLE_PASS_GOLD_PER_BOUGHT_LEVEL = 10
BATTLE_PASS_PREMIUM_OFFERS = [(200, 0), (300, 2000)]   # (gold cost, bonus pass xp), upstream PREMIUM_FOR_GOLD_OFFERS


def _load_battle_pass_rewards():
    rewards = {}
    for r in _table('battle_pass_reward'):
        reward_data = None
        if r[7] == 0:  # Option<string>::Some
            ln = struct.unpack_from('<I', r, 8)[0]
            reward_data = r[12:12 + ln].decode('utf-8', 'replace')
        rewards[r[0]] = {"level": r[0], "reward_type": REWARD_TAGS[r[1]], "reward_amount": struct.unpack_from('<i', r, 2)[0],
                         "is_free": bool(r[6]), "reward_data": reward_data}
    return rewards


BATTLE_PASS_REWARDS = _load_battle_pass_rewards()


# ---------------------------------------------------------------- objects (field / tree / animal / building / decoration)

FIELD_COST = 10          # Limits.FIELD_COST and PLOW_COST
PLOW_COST = 10
GOLD_SELL_REFUND_PERCENT = 66
KIND_FIELD, KIND_TREE, KIND_ANIMAL, KIND_BUILDING, KIND_DECORATION, KIND_MACHINE = range(6)   # ObjectType enum order
FIELD_OBJECT_ID = 1


def _parse_building_config():
    out = {}
    for r in _table('building_config'):
        bid = struct.unpack_from('<H', r, 0)[0]
        ln = struct.unpack_from('<I', r, 2)[0]
        p = 6 + ln
        cost_money, cost_gold, xp, sell_price = struct.unpack_from('<iiii', r, p)
        p += 16
        required_level = struct.unpack_from('<H', r, p)[0]
        event_type, size_row, size_col = r[p + 2], r[p + 3], r[p + 4]
        out[bid] = {"building_id": bid, "cost_money": cost_money, "cost_gold": cost_gold, "xp": xp, "sell_price": sell_price,
                    "required_level": required_level, "event_type": event_type, "size_row": size_row, "size_col": size_col,
                    "footprint_rows": r[p + 5], "footprint_cols": r[p + 6]}
    return out


BUILDINGS_BY_ID = _parse_building_config()


def kind_of_object(object_id):
    if object_id == FIELD_OBJECT_ID:
        return KIND_FIELD
    for kind, lo, hi in ((KIND_TREE, 1000, 1999), (KIND_ANIMAL, 2000, 2999), (KIND_BUILDING, 3000, 3999),
                         (KIND_DECORATION, 4000, 4999), (KIND_MACHINE, 5000, 5999)):
        if lo <= object_id <= hi:
            return kind
    return None


def gold_sell_payout(cost_gold):
    return 0 if cost_gold <= 1 else int(cost_gold * GOLD_SELL_REFUND_PERCENT / 100 + 0.5)


def object_config(object_id):
    """Upstream getObjectConfig -> dict(kind, cost_money, cost_gold, required_level, sell_price, sell_gold,
    grow_minutes, size_row, size_col, name_key) or None for an unknown object."""
    kind = kind_of_object(object_id)
    if kind == KIND_FIELD:
        return {"kind": kind, "cost_money": FIELD_COST, "cost_gold": 0, "required_level": 0, "sell_price": FIELD_COST // 2,
                "sell_gold": 0, "grow_minutes": 0, "size_row": 1, "size_col": 1, "name_key": ""}
    table = {KIND_TREE: TREES_BY_ID, KIND_ANIMAL: ANIMALS_BY_ID, KIND_BUILDING: BUILDINGS_BY_ID, KIND_DECORATION: DECORATIONS_BY_ID,
             KIND_MACHINE: MACHINES_BY_ID}.get(kind)
    cfg = table.get(object_id) if table is not None else None
    if cfg is None:
        return None
    if kind in (KIND_TREE, KIND_ANIMAL, KIND_MACHINE):
        sell = cfg['cost_money'] // 2
    else:
        sell = cfg['sell_price']
    return {"kind": kind, "cost_money": cfg['cost_money'], "cost_gold": cfg['cost_gold'], "required_level": cfg['required_level'],
            "sell_price": sell, "sell_gold": gold_sell_payout(cfg['cost_gold']), "grow_minutes": cfg.get('grow_time_minutes', 0),
            "size_row": cfg.get('size_row', 1), "size_col": cfg.get('size_col', 1), "name_key": cfg.get('name_key', '')}


def _parse_machines():
    out = {}
    for r in _table('machine_config'):
        mid = struct.unpack_from('<H', r, 0)[0]
        ln = struct.unpack_from('<I', r, 2)[0]
        p = 6 + ln
        cost_money, cost_gold, xp_ = struct.unpack_from('<iii', r, p)
        required_level = struct.unpack_from('<H', r, p + 12)[0]
        out[mid] = {"machine_id": mid, "cost_money": cost_money, "cost_gold": cost_gold, "xp": xp_, "required_level": required_level,
                    "size_row": r[p + 14], "size_col": r[p + 15], "footprint_rows": r[p + 16], "footprint_cols": r[p + 17]}
    return out


MACHINES_BY_ID = _parse_machines()
TRACTOR, HARVESTER, SEEDER, FERTILIZER_MACHINE, TANKER = 5000, 5001, 5002, 5003, 5004
MACHINE_ACTION = {TRACTOR: 'plow', HARVESTER: 'harvest', SEEDER: 'sow', FERTILIZER_MACHINE: 'fertilize'}
MACHINE_ACTION_ORDINAL = {'plow': 0, 'harvest': 1, 'sow': 2, 'fertilize': 3}
SILO_BUILDING = 3300

# stall buildings (coop, piggery, cow shed, horse stable) and the animals they accept
STALL_ALLOWED = {3004: [2000, 2001, 2007, 2012, 2014, 2016, 2022, 2024], 3005: [2002], 3006: [2003, 2015, 2018, 2019],
                 3011: [2009, 2011, 2020, 2023]}
STALL_BASE_SLOTS = 15


def stall_capacity(expansion_level):
    cap = STALL_BASE_SLOTS
    if expansion_level >= 1:
        cap = round(cap * 2)
    if expansion_level >= 2:
        cap = round(cap * 1.5)
    return cap


def worker_reward_multiplier(worker_level, required_level):
    if required_level <= 0 or worker_level >= required_level:
        return 1.0
    return 0.2 + 0.8 * (worker_level / required_level) ** 1.5


def owned_machine_flags(save):
    """The machine / silo flags the client reads from my_resources, derived from what is on the farm."""
    ids = {t.get('object_id') for t in save.get('farm_tiles', [])}
    return {"tractor": TRACTOR in ids, "harvester": HARVESTER in ids, "seeder": SEEDER in ids,
            "fertilizer": FERTILIZER_MACHINE in ids, "tanker": TANKER in ids, "silo": SILO_BUILDING in ids}


# ---------------------------------------------------------------- passive regeneration of job energy and fuel

REGEN_INTERVAL_MS = 30_000
MS_PER_DAY = 86_400_000
AFK_TIMEOUT_MS = 1_200_000
MAX_PASSIVE_JOB_ENERGY_PER_DAY = 1000
MAX_PASSIVE_FUEL_PER_DAY = 300


def apply_regen(save, now_ms, last_activity_ms):
    """Upstream applyRegen: one job energy (and one fuel with any machine) per 30 s of ACTIVE time, daily caps apply."""
    anchor = save.get('regen_anchor_ms', 0)
    if anchor == 0:
        save['regen_anchor_ms'] = now_ms
        return
    if now_ms <= anchor:
        return
    elapsed = (now_ms - anchor) // REGEN_INTERVAL_MS
    if elapsed == 0:
        return
    cutoff = last_activity_ms + AFK_TIMEOUT_MS
    credited = elapsed if now_ms <= cutoff else ((cutoff - anchor) // REGEN_INTERVAL_MS if cutoff > anchor else 0)
    today = now_ms // MS_PER_DAY
    same_day = save.get('passive_day', 0) == today
    got_energy = save.get('passive_job_energy_today', 0) if same_day else 0
    got_fuel = save.get('passive_fuel_today', 0) if same_day else 0
    energy = max(0, min(credited, MAX_PASSIVE_JOB_ENERGY_PER_DAY - got_energy))
    has_machine = any(v for k, v in owned_machine_flags(save).items() if k not in ('silo',))
    fuel = max(0, min(credited if has_machine else 0, MAX_PASSIVE_FUEL_PER_DAY - got_fuel))
    save['job_energy'] = save.get('job_energy', 0) + energy
    save['fuel'] = save.get('fuel', 0) + fuel
    save['regen_anchor_ms'] = anchor + elapsed * REGEN_INTERVAL_MS
    save['passive_day'] = today
    save['passive_job_energy_today'] = got_energy + energy
    save['passive_fuel_today'] = got_fuel + fuel


# ---------------------------------------------------------------- shop (the same table the client displays prices from)


def _parse_shop():
    offers = {}
    for r in _table('shop_offer'):
        offer_id = struct.unpack_from('<H', r, 0)[0]
        ln = struct.unpack_from('<I', r, 2)[0]
        category = r[6:6 + ln].decode()
        p = 6 + ln
        tier, cost_type = r[p], r[p + 1]
        cost_amount, item_amount = struct.unpack_from('<ii', r, p + 2)
        required_level = struct.unpack_from('<H', r, p + 10)[0]
        offers[(category, tier)] = {"offer_id": offer_id, "cost_type": "gold" if cost_type == 1 else "money",
                                    "cost_amount": cost_amount, "item_amount": item_amount, "required_level": required_level}
    return offers


SHOP_OFFERS = _parse_shop()


def _parse_backgrounds():
    out = {}
    for r in _table('background_config'):
        ln = struct.unpack_from('<I', r, 1)[0]
        p = 5 + ln
        cost_money, cost_gold = struct.unpack_from('<ii', r, p)
        out[r[0]] = {"background_id": r[0], "cost_money": cost_money, "cost_gold": cost_gold, "reward_only": r[p + 8] == 1}
    return out


BACKGROUNDS_BY_ID = _parse_backgrounds()


# ---------------------------------------------------------------- feature switches

FEATURE_TAGS = ["battlePass", "wheelOfFortune", "quests", "gifts", "workerScaling", "backgroundCustomization", "workerMachines",
                "layoutBoosts", "jobBoard", "workTools", "villageFarm", "farmRebuild", "earlyGame"]
FEATURE_STATE_NAMES = ["disabled", "devOnly", "released"]


def _load_features():
    states = {tag: "disabled" for tag in FEATURE_TAGS}
    for r in _table('feature_flag'):
        states[FEATURE_TAGS[r[1]]] = FEATURE_STATE_NAMES[r[2]]
    try:
        with open(os.path.join(OFFLINE_DIR, "features.json"), "r", encoding="utf-8") as f:
            for tag, state in json.load(f).items():
                if tag in states and state in FEATURE_STATE_NAMES:
                    states[tag] = state
    except (OSError, ValueError):
        pass
    return states


FEATURES = _load_features()


def feature_rows():
    return [struct.pack('<BBB', i, i, FEATURE_STATE_NAMES.index(FEATURES[tag])) for i, tag in enumerate(FEATURE_TAGS)]


def feature_active(tag):
    return FEATURES.get(tag) == "released"


# ---------------------------------------------------------------- layout boosts (decorations / animals that raise nearby harvests)

_LB = {}
try:
    with open(os.path.join(OFFLINE_DIR, "layout_boost_config.json"), "r", encoding="utf-8") as f:
        _LB = json.load(f)
except (OSError, ValueError):
    pass
KIND_BY_TAG = {"field": 0, "tree": 1, "animal": 2, "building": 3, "decoration": 4, "machine": 5}
LAYOUT_RULES = [{"id": r["id"], "booster_kind": KIND_BY_TAG[r["boosterType"]["tag"]], "booster_ids": r["boosterObjectIds"],
                 "target_kind": KIND_BY_TAG[r["targetType"]["tag"]], "target_ids": r["targetObjectIds"], "radius": r["radius"],
                 "money_pct": r["moneyPercent"], "xp_pct": r["xpPercent"], "crop_cats": r["targetCropCategories"]} for r in _LB.get("rules", [])]
LAYOUT_UPGRADES = [{"id": u["id"], "rule_id": u["ruleId"], "level": u["level"], "radius": u["radius"], "cost_money": int(u["costMoney"]),
                    "cost_gold": int(u["costGold"])} for u in _LB.get("upgrades", [])]
BEEHIVE_RULE = 4
TIMED_KINDS = ["richHarvest", "wideReach"]
TIMED_CATEGORY = {"richHarvest": "rich_harvest", "wideReach": "wide_reach"}
RICH_HARVEST_EXTRA_PERCENT, WIDE_REACH_EXTRA_RADIUS, HIVE_MIN_BLOOMS, HIVE_PERCENT_PER_BLOOM_KIND = 50, 2, 2, 10


def layout_config_rows():
    """layout_boost_config / layout_boost_upgrade_config rows for the client (they are empty in the public snapshot)."""
    def u16s(v):
        return struct.pack('<I', len(v)) + b''.join(struct.pack('<H', x) for x in v)
    rules = [struct.pack('<B', r["id"]) + struct.pack('<B', r["booster_kind"]) + u16s(r["booster_ids"]) + struct.pack('<B', r["target_kind"])
             + u16s(r["target_ids"]) + struct.pack('<BHH', r["radius"], r["money_pct"], r["xp_pct"])
             + struct.pack('<I', len(r["crop_cats"])) + bytes(r["crop_cats"]) for r in LAYOUT_RULES]
    ups = [struct.pack('<BBBBII', u["id"], u["rule_id"], u["level"], u["radius"], u["cost_money"], u["cost_gold"]) for u in LAYOUT_UPGRADES]
    return rules, ups


def timed_offer_rows():
    return [struct.pack('<H', o["offer_id"]) + struct.pack('<I', len(o["category"])) + o["category"].encode() +
            struct.pack('<BBiiH', o["tier"], 1 if o["cost_type"] == "gold" else 0, o["cost_amount"], o["item_amount"], o["required_level"])
            for o in _LB.get("timed_offers", [])]


def object_footprint(object_id, kind=None):
    kind = kind_of_object(object_id) if kind is None else kind
    if kind == KIND_FIELD:
        return 4, 4
    table = {KIND_TREE: TREES_BY_ID, KIND_ANIMAL: ANIMALS_BY_ID, KIND_BUILDING: BUILDINGS_BY_ID, KIND_DECORATION: DECORATIONS_BY_ID,
             KIND_MACHINE: MACHINES_BY_ID}.get(kind, {})
    cfg = table.get(object_id)
    return (cfg.get("footprint_rows", 1), cfg.get("footprint_cols", 1)) if cfg else (1, 1)


def tile_bounds(tile):
    fr, fc = object_footprint(tile.get("object_id", 1), tile.get("object_type", 0))
    if tile.get("rotation", 0) == 1:
        fr, fc = fc, fr
    r0, c0 = tile["r"] - fr // 2, tile["c"] - fc // 2
    return r0, r0 + fr - 1, c0, c0 + fc - 1


def within_boost_range(brow, bcol, bounds, radius):
    r0, r1, c0, c1 = bounds
    return abs(brow - min(max(brow, r0), r1)) <= radius and abs(bcol - min(max(bcol, c0), c1)) <= radius


def timed_boost_active(save, kind, now_ms):
    return (save.get("timed_boosts") or {}).get(kind, 0) > now_ms


def collect_boosters(save, target_kind, now_ms):
    if not feature_active("layoutBoosts"):
        return []
    rules = [r for r in LAYOUT_RULES if r["target_kind"] == target_kind]
    if not rules:
        return []
    needs_blooms = any(r["id"] == BEEHIVE_RULE for r in rules)
    upgrade_radius = {(u["rule_id"], u["level"]): u["radius"] for u in LAYOUT_UPGRADES}
    boosters, blooms = [], []
    for t in save.get("farm_tiles", []):
        kind = t.get("object_type", 0)
        if needs_blooms:
            if kind == KIND_TREE:
                blooms.append((f"tree:{t['object_id']}", tile_bounds(t)))
            elif kind == KIND_FIELD and t.get("field_state") == 2 and CROPS_BY_ID.get(t.get("crop_id"), {}).get("category") == 3:
                blooms.append((f"field:{t['crop_id']}", tile_bounds(t)))
        for rule in rules:
            if rule["booster_kind"] == kind and t.get("object_id") in rule["booster_ids"]:
                boosters.append({"row": t["r"], "col": t["c"], "rule": rule, "radius": upgrade_radius.get((rule["id"], t.get("expansion_level", 0)), rule["radius"]),
                                 "money": rule["money_pct"], "xp": rule["xp_pct"]})
    if not boosters:
        return boosters
    extra_radius = WIDE_REACH_EXTRA_RADIUS if timed_boost_active(save, "wideReach", now_ms) else 0
    scale = 100 + (RICH_HARVEST_EXTRA_PERCENT if timed_boost_active(save, "richHarvest", now_ms) else 0)
    for b in boosters:
        b["radius"] += extra_radius
        if b["rule"]["id"] == BEEHIVE_RULE:
            near = [(k, bb) for k, bb in blooms if within_boost_range(b["row"], b["col"], bb, b["radius"])]
            kinds = {k for k, _ in near}
            for key, pct in (("money", b["rule"]["money_pct"]), ("xp", b["rule"]["xp_pct"])):
                b[key] = 0 if len(near) < HIVE_MIN_BLOOMS else min(pct, len(kinds) * HIVE_PERCENT_PER_BLOOM_KIND)
        b["money"] = b["money"] * scale / 100
        b["xp"] = b["xp"] * scale / 100
    return boosters


def apply_layout_boost(save, tile, money, xp_gain, now_ms):
    """Upstream layoutBoostedHarvest: the best booster per rule in range adds its percentage to money and XP."""
    kind = tile.get("object_type", 0)
    boosters = collect_boosters(save, kind, now_ms)
    if not boosters:
        return money, xp_gain
    bounds = tile_bounds(tile)
    best = {}
    for b in boosters:
        rule = b["rule"]
        cur = best.get(rule["id"])
        if cur and cur["money"] >= b["money"]:
            continue
        target_id = tile.get("crop_id") if kind == KIND_FIELD else tile.get("object_id")
        if rule["target_ids"] and target_id not in rule["target_ids"]:
            continue
        if kind == KIND_FIELD and rule["crop_cats"] and CROPS_BY_ID.get(tile.get("crop_id"), {}).get("category") not in rule["crop_cats"]:
            continue
        if not within_boost_range(b["row"], b["col"], bounds, b["radius"]):
            continue
        best[rule["id"]] = b
    money_pct = sum(b["money"] for b in best.values())
    xp_pct = sum(b["xp"] for b in best.values())
    return int(money * (100 + money_pct) / 100), int(xp_gain * (100 + xp_pct) / 100)


# ---------------------------------------------------------------- starter goals (early game)

STARTER_KINDS = ["harvestField", "plowField", "sowField", "fertilize", "buyAnimal", "plantTree", "placeDecoration", "visitMarketplace",
                 "harvestAnimal", "harvestTree", "reachLevel", "expandFarm"]
ALL_GOALS_DONE = 0
BEGINNER_BELOW_LEVEL = 3
BEGINNER_GROW_PERCENT = 25
RETURN_GIFT = {"money": 1500, "xp": 500, "gold": 3, "fertilizer": 10}


def _parse_starter_goals():
    goals = []
    for r in _table('starter_goal_config'):
        goal_id, sort_order, kind, target = struct.unpack_from('<HHBI', r, 0)
        p = 9
        for _ in range(2):                                   # titleKey, textKey
            p += 4 + struct.unpack_from('<I', r, p)[0]
        money, xp_, gold, fert = struct.unpack_from('<IIII', r, p)
        goals.append({"goal_id": goal_id, "sort_order": sort_order, "kind": STARTER_KINDS[kind], "target": target,
                      "money": money, "xp": xp_, "gold": gold, "fertilizer": fert})
    return sorted(goals, key=lambda g: g["sort_order"])


STARTER_GOALS = _parse_starter_goals()
STARTER_BY_ID = {g["goal_id"]: g for g in STARTER_GOALS}


def starter_enter(save, goal, now_ms):
    """Make `goal` the player's current starter goal (None = all done)."""
    prev = save.get('starter_goal') or {}
    save['starter_goal'] = {"goal_id": goal["goal_id"] if goal else ALL_GOALS_DONE,
                            "progress": min(goal["target"], save.get('level', 1)) if goal and goal["kind"] == "reachLevel" else 0,
                            "started_ms": now_ms, "began_ms": prev.get("began_ms", now_ms), "return_gift_claimed": prev.get("return_gift_claimed", False)}


def starter_track(save, kind, amount=1):
    """Upstream trackStarterGoal: progress on the current goal when its kind matches."""
    g = save.get('starter_goal')
    if not feature_active("earlyGame") or not g or g["goal_id"] == ALL_GOALS_DONE:
        return
    cfg = STARTER_BY_ID.get(g["goal_id"])
    if cfg and cfg["kind"] == kind:
        g["progress"] = min(cfg["target"], g["progress"] + amount)


def starter_track_level(save, level):
    g = save.get('starter_goal')
    if not feature_active("earlyGame") or not g or g["goal_id"] == ALL_GOALS_DONE:
        return
    cfg = STARTER_BY_ID.get(g["goal_id"])
    if cfg and cfg["kind"] == "reachLevel":
        g["progress"] = min(cfg["target"], level)


def beginner_boost(level):
    """New players (below level 3) grow crops at 25% of the time and their crops do not dry out."""
    return feature_active("earlyGame") and level < BEGINNER_BELOW_LEVEL


# ---------------------------------------------------------------- quests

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



# timed layout boost offers are bought through the same shop table
for _o in _LB.get('timed_offers', []):
    SHOP_OFFERS[(_o['category'], _o['tier'])] = {'offer_id': _o['offer_id'], 'cost_type': _o['cost_type'], 'cost_amount': _o['cost_amount'],
                                             'item_amount': _o['item_amount'], 'required_level': _o['required_level']}
