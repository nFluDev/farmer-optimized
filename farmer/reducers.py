"""Reducers: the game rules, ported from the upstream module (offline_data/server_module.js).

A reducer receives (ctx, reader). It validates first, then changes ctx.save / world state, or raises Reject
(nothing changes, the client gets an empty result). It never builds table rows: the world re-syncs every
client after the reducer returns (see world.World.flush).
"""
import copy
import math
import os
import random
import re
import struct
import time
import traceback

from . import data, progress, rows, saves, wire
from .world import Reject, now_ms, MOVE_SPEED

REDUCERS = {}
GRACE_MS = 2000      # tolerance for client/server clock differences when checking "is it ripe"
FERT_NONE, FERT_REGULAR, FERT_PREMIUM, FERT_MAGIC = 0, 1, 2, 3
MAX_QUEST_ACCEPTED = 3
BOARD_SLOTS = 9
WH_BUILDING, BARN_BUILDING, SILO_BUILDING, TANKER_MACHINE = 3000, 3003, 3300, 5004
WH_SLOTS_PER_BUILDING, BARN_SLOTS_PER_BUILDING = 4, 15
TICKET_TIERS = [(7, 0, 1, 0), (32, 0, 5, 0), (120, 0, 20, 0), (500, 0, 100, 0),
                (0, 3000, 0, 1), (0, 15000, 0, 6), (0, 30000, 0, 15), (0, 60000, 0, 35)]   # gold, money, gold tickets, money tickets


def reducer(*names, saves=True):
    def deco(fn):
        for n in names:
            REDUCERS[n] = (fn, saves)
        return fn
    return deco


class Ctx:
    def __init__(self, world, conn, log):
        self.world, self.conn, self.sess, self.log = world, conn, conn.sess, log
        self.save = conn.sess.save
        self.ident = conn.sess.ident
        self.snaps = {}
        self.touch(self.sess)

    def touch(self, sess):
        """Mark another player's save as changed by this reducer (rolled back on failure, persisted on success)."""
        if sess not in self.snaps:
            self.snaps[sess] = copy.deepcopy(sess.save)

    def work_owner(self):
        """Session of the farm this player is hired to work on, or None."""
        p = self.sess.pres
        if p['location'] == rows.LOC_VISIT_FARM and p['job'] in (rows.JOB_PLOW, rows.JOB_HARVEST):
            return self.world.session_by_ident(p['farm_owner'])
        return None


def snake(name):
    return re.sub(r'(?<!^)(?=[A-Z])', '_', name).lower()


DEBUG_REDUCERS = os.environ.get("REDUCER_DEBUG") == "1"       # logs every call the client sends, to see what it really asks for


def dispatch(world, conn, req_id, name, args, log):
    """Run one reducer call under the world lock and answer the caller (always exactly once)."""
    with world.lock:
        if DEBUG_REDUCERS:
            log(f"🔍 [{name}] argümanlar: {bytes(args).hex()}")
        entry = REDUCERS.get(name) or REDUCERS.get(snake(name))
        c = Ctx(world, conn, log)
        if entry is None:
            log(f"❔ [REDUCER] uygulanmamış: {name} (boş sonuç döndü)")
            world.flush(conn, req_id)
            return
        fn, saves = entry
        c.sess.regen()
        owner = c.work_owner()
        if owner is not None:
            c.touch(owner)
        pres_snapshot = dict(c.sess.pres)
        try:
            fn(c, wire.Reader(args))
            if saves:
                for sess in c.snaps:
                    world.persist(sess)
        except Reject as e:
            log(f"⛔ [{name}] reddedildi: {e}")
            _rollback(c, pres_snapshot)
        except (struct.error, IndexError, ValueError) as e:
            log(f"⚠️ [{name}] geçersiz argüman: {e}")
            _rollback(c, pres_snapshot)
        except Exception as e:                       # a bug in one reducer must not drop the connection
            log(f"❌ [{name}] hata: {e}\n{traceback.format_exc()}")
            _rollback(c, pres_snapshot)
        world.flush(conn, req_id)


def _rollback(c, pres_snapshot):
    for sess, snap in c.snaps.items():
        sess.save.clear()
        sess.save.update(snap)
    c.sess.pres.clear()
    c.sess.pres.update(pres_snapshot)


# ---------------------------------------------------------------- helpers


def need(cond, msg):
    if not cond:
        raise Reject(msg)


def charge(c, money=0, gold=0):
    need(c.save.get('money', 0) >= money, "Not enough money")
    need(c.save.get('gold', 0) >= gold, "Not enough gold")
    if money:
        c.save['money'] -= money
        progress.track(c.save, progress.MONEY_SPENT, money)
    if gold:
        c.save['gold'] -= gold


def earn_money(c, amount):
    if amount > 0:
        c.save['money'] = c.save.get('money', 0) + amount
        progress.track(c.save, progress.MONEY_EARNED, amount)


def xp(c, amount):
    gained, gold, dust = data.add_xp_and_level(c.save, amount)
    if gained:
        c.log(f"🎉 Seviye atlandı: {c.save['level']} (+{gold} altın, +{dust} sihirli toz)")


def tiles(c):
    return c.save['farm_tiles']


def find_exact(save, row, col):
    return next((t for t in save['farm_tiles'] if t['r'] == row and t['c'] == col), None)


def find_action(save, row, col):
    """The tile a farm action targets: exact cell first, otherwise the nearest field covering it."""
    t = find_exact(save, row, col)
    if t:
        return t
    near = [x for x in save['farm_tiles'] if x.get('object_type', 0) == 0 and abs(x['r'] - row) <= 2 and abs(x['c'] - col) <= 2]
    return min(near, key=lambda x: abs(x['r'] - row) + abs(x['c'] - col)) if near else None


def exact_tile(c, row, col):
    return find_exact(c.save, row, col)


def new_tile_id(c):
    top = max([t.get('id', 1_000_000) for t in tiles(c)] + [c.save.get('last_tile_id', 1_000_000)]) + 1
    block_end = (c.save['player_id'] + 1) * saves.ID_BLOCK
    if top >= block_end:                      # ids only count up: after 10,000 purchases reuse the lowest id no tile holds
        used = {t['id'] for t in tiles(c)}
        top = next((i for i in range(block_end - saves.ID_BLOCK + 1, block_end) if i not in used), None)
        need(top is not None, "Farm has too many objects")
    c.save['last_tile_id'] = top
    return top


def require_own_farm(c):
    need(c.sess.pres['location'] == rows.LOC_OWN_FARM, "You can only do this on your own farm")


def ripe(tile):
    return now_ms() + GRACE_MS >= int(tile.get('finish_time') or 0)


def has_object(c, object_id):
    return any(t.get('object_id') == object_id for t in tiles(c))


def warehouse_delta(c, object_id, sign, level=0):
    slots = WH_SLOTS_PER_BUILDING if object_id == WH_BUILDING else BARN_SLOTS_PER_BUILDING if object_id == BARN_BUILDING else 0
    if slots:
        c.save['warehouse_slots'] = max(0, c.save.get('warehouse_slots', WH_SLOTS_PER_BUILDING) + sign * slots * (level + 1))


def quest_progress(c, obj_type):
    for q in c.save.get('quests', []):
        if 9 <= q.get('slot', 0) <= 11 and q['progress'] < q['goal']:
            ttc = q.get('type_to_collect', '')
            if ((obj_type == 0 and any(k in ttc for k in ('seed', 'crop', 'grain', 'fruit')))
                    or (obj_type == 1 and 'tree' in ttc) or (obj_type == 2 and 'animal' in ttc)):
                q['progress'] = min(q['goal'], q['progress'] + 1)


# ---------------------------------------------------------------- session / location


@reducer('register', 'complete_tutorial', 'update_badge_visibility', 'report_activity', saves=False)
def r_noop(c, r):
    pass


@reducer('set_tab_focus', saves=False)
def set_tab_focus(c, r):
    c.sess.pres['tab_focused'] = bool(r.u8())
    c.sess.pres['last_activity_at'] = now_ms()


@reducer('report_player', saves=False)
def report_player(c, r):
    target, reason = r.string(), r.string()
    c.log(f"🚩 [RAPOR] {c.sess.username} -> {target}: {reason[:80]}")


@reducer('move_player', saves=False)
def move_player(c, r):
    path = [(r.u16(), r.u16()) for _ in range(r.u32())]
    need(path, "Empty path")
    sess = c.sess
    t = now_ms()
    cur_r, cur_c = sess.estimate_pos(t)
    first = path[0]
    start_gap = max(abs(first[0] - cur_r), abs(first[1] - cur_c))
    dist = sum(1.4142 if (abs(a[0] - b[0]) + abs(a[1] - b[1])) == 2 else 1 for a, b in zip(path, path[1:])) + start_gap
    travel = int(math.ceil(dist / MOVE_SPEED * 1000))
    sess.pres.update(row=cur_r, col=cur_c, target_row=path[-1][0], target_col=path[-1][1], last_move_at=t,
                     last_activity_at=t, arrival_at=t + travel)


@reducer('join_marketplace', saves=False)
def join_marketplace(c, r):
    c.world.go_marketplace(c.sess)
    data.starter_track(c.save, 'visitMarketplace')
    c.log(f"🏬 [PAZAR] {c.sess.username} pazara gitti")


@reducer('leave_marketplace', 'leave_farm', saves=False)
def leave_to_farm(c, r):
    c.world.go_own_farm(c.sess)
    c.log(f"🏡 [ÇİFTLİK] {c.sess.username} kendi çiftliğine döndü")


@reducer('visit_farm', saves=False)
def visit_farm(c, r):
    target = c.world.find_by_nickname(r.string())
    need(target is not None, "Player not found")
    c.world.go_visit(c.sess, target)
    c.log(f"🚪 [ZİYARET] {c.sess.username} -> {target.username}")


# ---------------------------------------------------------------- chat and social


@reducer('send_chat_message', saves=False)
def send_chat_message(c, r):
    chat_type, text, recipient = r.u8(), r.string(), r.string()
    need(chat_type in (0, 1, 2, 3, 4), "Invalid chat type")
    c.world.send_chat(c.sess, chat_type, text, recipient)


@reducer('send_friend_request', saves=False)
def send_friend_request(c, r):
    c.world.send_friend_request(c.sess, r.string())


@reducer('accept_friend_request', saves=False)
def accept_friend_request(c, r):
    c.world.accept_friend(c.sess, r.u64())


@reducer('reject_friend_request', saves=False)
def reject_friend_request(c, r):
    c.world.reject_friend(c.sess, r.u64())


@reducer('remove_friend', saves=False)
def remove_friend(c, r):
    c.world.remove_friend(c.sess, r.u64())


@reducer('ignore_player')
def ignore_player(c, r):
    c.world.ignore(c.sess, r.string(), True)


@reducer('unignore_player')
def unignore_player(c, r):
    c.world.ignore(c.sess, r.string(), False)


# ---------------------------------------------------------------- settings and character


@reducer('update_settings')
def update_settings(c, r):
    lang, status, join_msg, block_fr, block_rank, sound_on, music_on = (r.u8() for _ in range(7))
    sound_vol, music_vol = struct.unpack('<ff', r.raw(8))
    tree_t, bld_t, dec_t, anim_off = (r.u8() for _ in range(4))
    c.save['language'] = lang
    c.save['status_visible'] = bool(status)
    st = c.save.setdefault('user_settings', {})
    st.update(join_msg_visible=bool(join_msg), block_friend_requests=bool(block_fr), block_ranking_visit=bool(block_rank),
              sound_enabled=bool(sound_on), music_enabled=bool(music_on), tree_transparent=bool(tree_t),
              building_transparent=bool(bld_t), decoration_transparent=bool(dec_t), animation_off=bool(anim_off),
              sound_volume=max(0.0, min(1.0, float(sound_vol))), music_volume=max(0.0, min(1.0, float(music_vol))))


@reducer('set_work_tools_default')
def set_work_tools_default(c, r):
    c.save.setdefault('user_settings', {})['work_tools_default'] = r.u8()


@reducer('set_chat_translation')
def set_chat_translation(c, r):
    c.save.setdefault('user_settings', {})['chat_translation'] = bool(r.u8())


@reducer('change_character')
def change_character(c, r):
    c.save['character'] = list(r.raw(20))


# ---------------------------------------------------------------- daily reward, wheel, farmer pass


@reducer('claim_login_reward')
def claim_login_reward(c, r):
    today = time.strftime('%Y-%m-%d', time.gmtime())
    need(c.save.get('last_login_date') != today, "Already claimed today")
    yesterday = time.strftime('%Y-%m-%d', time.gmtime(time.time() - 86400))
    streak = c.save.get('login_streak', 0) + 1 if c.save.get('last_login_date') == yesterday else 1
    day = (streak - 1) % data.DAILY_REWARD_CYCLE_DAYS + 1
    cfg = data.DAILY_REWARDS_BY_DAY.get(day)
    need(cfg is not None, "No reward config")
    amount = data.scale_login_reward(cfg['reward_type'], cfg['base_amount'], streak, c.save.get('level', 1))
    c.save['last_login_date'], c.save['login_streak'] = today, streak
    if cfg['reward_type'] == 'money':
        earn_money(c, amount)
    else:
        data.grant_reward(c.save, cfg['reward_type'], amount)
    c.log(f"🎁 [GÜNLÜK ÖDÜL] Gün {day} (seri {streak}): {amount} {cfg['reward_type']}")


@reducer('spin_wheel')
def spin_wheel(c, r):
    count, batch_id, wheel_type = r.u8(), r.string(), r.u8()
    is_gold = wheel_type == 1
    slots = data.GOLD_WHEEL_SLOTS if is_gold else data.MONEY_WHEEL_SLOTS
    key = 'spin_tickets' if is_gold else 'money_spin_tickets'
    spins = max(1, min(count, data.WHEEL_MAX_SPINS_PER_BATCH))
    need(batch_id and 0 < len(batch_id) <= 64, "Invalid spin batch id")
    need(slots and sum(s['weight'] for s in slots) > 0, "Wheel is not configured")
    need(c.save.get(key, 0) >= spins, "Not enough spin tickets")
    level = c.save.get('level', 1)
    totals, seeds = {}, {}
    sess = c.sess
    for _ in range(spins):
        slot = data.pick_wheel_slot(slots, level)
        amt = data.wheel_reward_amount(slot, level)
        if slot['reward_type'] == 'specialSeed':
            seeds[slot['reward_data']] = seeds.get(slot['reward_data'], 0) + amt
        else:
            totals[slot['reward_type']] = totals.get(slot['reward_type'], 0) + amt
        sess.spin_seq += 1
        sess.spin_rows.append(rows.make_spin_result_row(sess.spin_seq, sess.ident, batch_id,
                                                        data.REWARD_TAGS.index(slot['reward_type']), wheel_type, slot['reward_data']))
        c.log(f"🎡 [{'ALTIN' if is_gold else 'PARALI'} ÇARK] {amt} {slot['reward_type']} (slot {slot['slot']})")
    del sess.spin_rows[:-100]
    c.save[key] -= spins
    for rtype, amt in totals.items():
        if rtype == 'money':
            earn_money(c, amt)
        elif rtype == 'xp':
            xp(c, amt)
        else:
            data.grant_reward(c.save, rtype, amt)
    for crop_id, amt in seeds.items():
        inv = c.save.setdefault('special_crops', {})
        inv[str(crop_id)] = inv.get(str(crop_id), 0) + amt


@reducer('buy_spin_tickets')
def buy_spin_tickets(c, r):
    tier = r.u8()
    need(tier < len(TICKET_TIERS), "Invalid tier")
    gold_cost, money_cost, gold_tix, money_tix = TICKET_TIERS[tier]
    if money_cost:
        money_cost = int(max(money_cost, money_cost * 3 * math.log(max(1, c.save.get('level', 1))) + 7))
    charge(c, money_cost, gold_cost)
    c.save['spin_tickets'] = c.save.get('spin_tickets', 0) + gold_tix
    c.save['money_spin_tickets'] = c.save.get('money_spin_tickets', 0) + money_tix


@reducer('buy_pass_xp')
def buy_pass_xp(c, r):
    levels = r.u8()
    need(levels >= 1, "Invalid amount")
    new_xp = c.save.get('pass_xp', 0) + levels * data.BATTLE_PASS_XP_PER_LEVEL
    need(new_xp // data.BATTLE_PASS_XP_PER_LEVEL <= data.BATTLE_PASS_MAX_LEVEL, "Would exceed max pass level")
    charge(c, 0, levels * data.BATTLE_PASS_GOLD_PER_BOUGHT_LEVEL)
    c.save['pass_xp'] = new_xp


@reducer('buy_battle_pass_for_gold')
def buy_battle_pass_for_gold(c, r):
    offer = r.u8()
    need(not c.save.get('has_premium_pass'), "Premium pass already owned")
    need(offer < len(data.BATTLE_PASS_PREMIUM_OFFERS), "Invalid offer")
    gold_cost, bonus_xp = data.BATTLE_PASS_PREMIUM_OFFERS[offer]
    charge(c, 0, gold_cost)
    c.save['has_premium_pass'] = True
    c.save['pass_xp'] = c.save.get('pass_xp', 0) + bonus_xp


@reducer('claim_battle_pass_reward')
def claim_battle_pass_reward(c, r):
    level = r.u8()
    claims = c.save.setdefault('battle_pass_claims', [])
    reward = data.BATTLE_PASS_REWARDS.get(level)
    need(reward is not None, "No reward at this level")
    need(c.save.get('pass_xp', 0) // data.BATTLE_PASS_XP_PER_LEVEL >= level, "Pass level not reached")
    need(level not in claims, "Already claimed")
    need(reward['is_free'] or c.save.get('has_premium_pass'), "Premium pass required")
    kind, amount = reward['reward_type'], reward['reward_amount']
    scaled = int(math.log(c.save.get('level', 1) * .1 + 1) * amount)
    if kind == 'money':
        earn_money(c, max(data.BATTLE_PASS_MIN_REWARD, scaled))
    elif kind == 'xp':
        xp(c, max(data.BATTLE_PASS_MIN_REWARD, scaled))
    elif kind == 'background':
        bg = int(reward['reward_data'])
        owned = c.save.setdefault('owned_backgrounds', [0, 1])
        if bg not in owned:
            owned.append(bg)
    elif kind == 'badge':
        badges = c.save.setdefault('badges', [])
        if reward['reward_data'] not in badges:
            badges.append(reward['reward_data'])
    elif kind == 'passDiscount':
        c.save['pass_discount'] = max(c.save.get('pass_discount', 0), min(100, max(0, int(float(reward['reward_data'])))))
    else:
        data.grant_reward(c.save, kind, amount)
    claims.append(level)
    c.log(f"🎁 Sezon bileti ödülü alındı: seviye {level} -> {kind}")


# ---------------------------------------------------------------- shop


def buy_offer(c, category, tier=0):
    offer = data.SHOP_OFFERS.get((category, tier))
    need(offer is not None, "No offer available")
    need(c.save.get('level', 1) >= offer['required_level'], "Level too low")
    if offer['cost_type'] == 'money':
        charge(c, money=offer['cost_amount'])
    else:
        charge(c, gold=offer['cost_amount'])
    return offer['item_amount']


@reducer('buy_fertilizer')
def buy_fertilizer(c, r):
    tag = r.u8()
    spec = {FERT_REGULAR: ('fertilizer', 'fertilizer', 200), FERT_PREMIUM: ('premium_fertilizer', 'premium_fertilizer', 500),
            FERT_MAGIC: ('magic_dust', 'magic_dust', 0)}.get(tag)
    need(spec is not None, "Invalid fertilizer type")
    amount = buy_offer(c, spec[0]) + (spec[2] if has_object(c, SILO_BUILDING) else 0)
    c.save[spec[1]] = c.save.get(spec[1], 0) + amount


@reducer('buy_feed')
def buy_feed(c, r):
    tag = r.u8()
    spec = {0: ('feed', 'feed', 200), 1: ('premium_feed', 'premium_feed', 500)}.get(tag)
    need(spec is not None, "Invalid feed type")
    amount = buy_offer(c, spec[0]) + (spec[2] if has_object(c, SILO_BUILDING) else 0)
    c.save[spec[1]] = c.save.get(spec[1], 0) + amount


@reducer('buy_refresher')
def buy_refresher(c, r):
    c.save['refresher'] = c.save.get('refresher', 0) + buy_offer(c, 'refresher')


@reducer('buy_work_faster')
def buy_work_faster(c, r):
    tag = r.u8()
    need(tag in (0, 1), "Invalid work-faster type")
    key = 'wf_trees' if tag == 0 else 'wf_animals'
    c.save[key] = c.save.get(key, 0) + buy_offer(c, 'work_faster_trees' if tag == 0 else 'work_faster_animals')


@reducer('buy_fuel')
def buy_fuel(c, r):
    amount = buy_offer(c, 'fuel', r.u8())
    bonus = amount // 5 if has_object(c, TANKER_MACHINE) else 0
    c.save['fuel'] = c.save.get('fuel', 0) + amount + bonus


@reducer('buy_job_energy')
def buy_job_energy(c, r):
    c.save['job_energy'] = c.save.get('job_energy', 0) + buy_offer(c, 'job_energy', r.u8())


@reducer('buy_special_crops')
def buy_special_crops(c, r):
    crop_id = r.u16()
    cfg = data.CROPS_BY_ID.get(crop_id)
    need(cfg is not None, "Unknown crop")
    need(cfg.get('cost_gold', 0) > 0 and cfg.get('pack_size', 0) > 0, "Not a premium crop")
    charge(c, 0, cfg['cost_gold'])
    inv = c.save.setdefault('special_crops', {})
    inv[str(crop_id)] = inv.get(str(crop_id), 0) + cfg['pack_size']


@reducer('buy_background')
def buy_background(c, r):
    bg = r.u8()
    cfg = data.BACKGROUNDS_BY_ID.get(bg)
    need(cfg is not None, "Unknown background")
    owned = c.save.setdefault('owned_backgrounds', [0, 1])
    need(bg not in owned, "Already owned")
    need(not cfg['reward_only'], "This background is a Farmer Pass reward")
    charge(c, cfg['cost_money'], cfg['cost_gold'])
    owned.append(bg)


@reducer('set_background')
def set_background(c, r):
    bg = r.u8()
    need(bg in c.save.get('owned_backgrounds', [0, 1]) or bg <= 1, "Background not owned")
    c.save['background_id'] = bg


# ---------------------------------------------------------------- farm objects


def make_tile(c, tile_id, row, col, obj_id, cfg, rotation=0):
    kind = cfg['kind']
    grow_ms = cfg['grow_minutes'] * 60000
    return {"id": tile_id, "r": row, "c": col, "crop_id": 0, "field_state": 1 if kind == data.KIND_FIELD else 0,
            "object_id": obj_id, "object_type": kind, "rotation": rotation % 2, "size_row": cfg['size_row'],
            "size_col": cfg['size_col'], "finish_time": now_ms() + grow_ms if grow_ms > 0 else 0,
            "fertilizer_state": 0, "has_magic_dust": False, "expansion_level": 0}


BUY_ACHIEVEMENT = {data.KIND_BUILDING: progress.BUY_BUILDING, data.KIND_DECORATION: progress.BUY_DECORATION,
                   data.KIND_ANIMAL: progress.BUY_ANIMAL, data.KIND_TREE: progress.BUY_TREE}


@reducer('buy_object')
def buy_object(c, r):
    require_own_farm(c)
    row, col, obj_id, rot = r.u16(), r.u16(), r.u16(), r.u8()
    cfg = data.object_config(obj_id)
    need(cfg is not None, "Unknown object")
    need(c.save.get('level', 1) >= cfg['required_level'], "Level too low")
    charge(c, cfg['cost_money'], cfg['cost_gold'])
    existing = exact_tile(c, row, col)
    if existing:
        existing.update(make_tile(c, existing['id'], row, col, obj_id, cfg, rot))
    else:
        tiles(c).append(make_tile(c, new_tile_id(c), row, col, obj_id, cfg, rot))
    if cfg['kind'] == data.KIND_BUILDING:
        warehouse_delta(c, obj_id, +1)
    ach = BUY_ACHIEVEMENT.get(cfg['kind'])
    if ach is not None:
        progress.track(c.save, ach, 1, item_id=obj_id)
    goal_kind = {data.KIND_ANIMAL: 'buyAnimal', data.KIND_TREE: 'plantTree', data.KIND_DECORATION: 'placeDecoration'}.get(cfg['kind'])
    if goal_kind:
        data.starter_track(c.save, goal_kind)
    c.log(f"🏗️ Obje satın alındı: ({row},{col}) #{obj_id}")


def _remove_tile(c, tile):
    if tile.get('object_type') == data.KIND_BUILDING:
        warehouse_delta(c, tile['object_id'], -1, tile.get('expansion_level', 0))
        c.save['stall_animals'] = [a for a in c.save.get('stall_animals', []) if a['stall_tile_id'] != tile['id']]
    tiles(c).remove(tile)


@reducer('delete_object')
def delete_object(c, r):
    require_own_farm(c)
    tile = exact_tile(c, r.u16(), r.u16())
    need(tile is not None and tile.get('object_id', 0) != 0, "No object at this position")
    _remove_tile(c, tile)


@reducer('sell_object')
def sell_object(c, r):
    require_own_farm(c)
    tile = exact_tile(c, r.u16(), r.u16())
    need(tile is not None and tile.get('object_id', 0) != 0, "No object at this position")
    cfg = data.object_config(tile['object_id'])
    need(cfg is not None, "Unknown object")
    earn_money(c, cfg['sell_price'])
    c.save['gold'] = c.save.get('gold', 0) + cfg['sell_gold']
    _remove_tile(c, tile)


@reducer('store_object')
def store_object(c, r):
    require_own_farm(c)
    tile = exact_tile(c, r.u16(), r.u16())
    need(tile is not None and tile.get('object_id', 0) != 0, "No object at this position")
    need(tile.get('object_type') not in (data.KIND_FIELD, data.KIND_MACHINE), "This object cannot be stored")
    items = c.save.setdefault('warehouse_items', [])
    need(len(items) < c.save.get('warehouse_slots', WH_SLOTS_PER_BUILDING), "Warehouse is full")
    cfg = data.object_config(tile['object_id'])
    c.save['next_warehouse_id'] = c.save.get('next_warehouse_id', 0) + 1
    items.append({"id": c.save['next_warehouse_id'], "object_id": tile['object_id'], "object_type": tile['object_type'],
                  "name": cfg['name_key'] if cfg else ''})
    _remove_tile(c, tile)


@reducer('place_from_warehouse')
def place_from_warehouse(c, r):
    require_own_farm(c)
    item_id, row, col = r.u64(), r.u16(), r.u16()
    items = c.save.setdefault('warehouse_items', [])
    item = next((i for i in items if i['id'] == item_id), None)
    need(item is not None, "Item not found")
    need(exact_tile(c, row, col) is None, "Cell is occupied")
    cfg = data.object_config(item['object_id'])
    need(cfg is not None, "Unknown object")
    tiles(c).append(make_tile(c, new_tile_id(c), row, col, item['object_id'], cfg))
    if cfg['kind'] == data.KIND_BUILDING:
        warehouse_delta(c, item['object_id'], +1)
    items.remove(item)


@reducer('sell_from_warehouse')
def sell_from_warehouse(c, r):
    item_id = r.u64()
    items = c.save.setdefault('warehouse_items', [])
    item = next((i for i in items if i['id'] == item_id), None)
    need(item is not None, "Item not found")
    cfg = data.object_config(item['object_id'])
    need(cfg is not None, "Unknown object")
    earn_money(c, cfg['sell_price'])
    c.save['gold'] = c.save.get('gold', 0) + cfg['sell_gold']
    items.remove(item)


@reducer('expand_warehouse')
def expand_warehouse(c, r):
    slots = r.u16()
    need(slots >= 1, "Invalid amount")
    charge(c, 0, (slots + 1) // 2)
    c.save['warehouse_slots'] = c.save.get('warehouse_slots', WH_SLOTS_PER_BUILDING) + slots


@reducer('move_object', 'move_and_rotate_object')
def move_object(c, r):
    require_own_farm(c)
    fr, fc, tr, tc = r.u16(), r.u16(), r.u16(), r.u16()
    rotation = r.u8() if r.left() else None
    tile = exact_tile(c, fr, fc)
    need(tile is not None and tile.get('object_id', 0) != 0, "No object at source position")
    other = exact_tile(c, tr, tc)
    need(other is None or other is tile, "Cell is occupied")
    tile['r'], tile['c'] = tr, tc
    if rotation is not None:
        tile['rotation'] = rotation % 2


@reducer('rotate_object')
def rotate_object(c, r):
    require_own_farm(c)
    tile = exact_tile(c, r.u16(), r.u16())
    need(tile is not None, "No object at this position")
    tile['rotation'] = (tile.get('rotation', 0) + 1) % 2


@reducer('complete_rebuild')
def complete_rebuild(c, r):
    require_own_farm(c)
    arrays = []
    for _ in range(5):
        arrays.append([r.u32() for _ in range(r.u32())])
    old_x, old_y, new_x, new_y, rots = arrays
    n = len(old_x)
    need(n > 0 and all(len(a) == n for a in arrays), "Invalid rebuild")
    by_pos = {(t['r'], t['c']): t for t in tiles(c)}
    moves = []
    for i in range(n):
        t = by_pos.get((old_x[i], old_y[i]))
        need(t is not None, "No object at source position")
        moves.append((t, new_x[i], new_y[i], rots[i] % 2))
    targets = [(m[1], m[2]) for m in moves]
    need(len(set(targets)) == len(targets), "Cells overlap")
    moving = {id(m[0]) for m in moves}
    for pos, t in by_pos.items():
        need(id(t) in moving or pos not in targets, "Cell is occupied")
    for t, nr, nc, rot in moves:
        t['r'], t['c'], t['rotation'] = nr, nc, rot
    c.log(f"🛠️ [DÜZENLEME MODU] {n} obje yeniden yerleştirildi")


@reducer('expand_farm')
def expand_farm(c, r):
    require_own_farm(c)
    target_size, use_gold = r.u8(), bool(r.u8())
    cur = c.save.get('farm_size', 32)
    need(target_size == cur + 8, "This expansion is not available for your current farm size")
    cfg = next((e for e in data.EXPANSIONS_CONFIG if e['farm_size'] == target_size // 4 and (e['cost_gold'] > 0) == use_gold), None)
    need(cfg is not None, "No expansion config found")
    need(c.save.get('level', 1) >= cfg['required_level'], "Level too low")
    charge(c, cfg['cost_money'], cfg['cost_gold'])
    c.save['farm_size'] = target_size
    for t in tiles(c):
        t['r'] += 8
    data.starter_track(c.save, 'expandFarm')
    xp(c, cfg['xp'])


@reducer('expand_building')
def expand_building(c, r):
    require_own_farm(c)
    tile = exact_tile(c, r.u16(), r.u16())
    need(tile is not None, "No tile at this position")
    need(tile.get('object_type') == data.KIND_BUILDING, "Not a building")
    level = tile.get('expansion_level', 0)
    need(level < 2, "Building is at maximum expansion")
    cfg = data.BUILDINGS_BY_ID.get(tile['object_id'])
    need(cfg is not None, "Unknown building")
    mult = level + 1
    charge(c, int(cfg['cost_money'] * mult * .5), int(cfg['cost_gold'] * mult * .5))
    tile['expansion_level'] = level + 1
    if tile['object_id'] == WH_BUILDING:
        c.save['warehouse_slots'] = c.save.get('warehouse_slots', 0) + WH_SLOTS_PER_BUILDING
    elif tile['object_id'] == BARN_BUILDING:
        c.save['warehouse_slots'] = c.save.get('warehouse_slots', 0) + BARN_SLOTS_PER_BUILDING


# ---------------------------------------------------------------- barn animals (stalls)


def _stalls(c):
    return c.save.setdefault('stall_animals', [])


def _stall_animal(c, animal_id, owner=None):
    a = next((x for x in (owner or c.sess).save.get('stall_animals', []) if x['id'] == animal_id), None)
    need(a is not None, "Stall animal not found")
    return a


@reducer('add_animal_to_stall')
def add_animal_to_stall(c, r):
    require_own_farm(c)
    srow, scol, arow, acol, slot = r.u16(), r.u16(), r.u16(), r.u16(), r.u8()
    stall = exact_tile(c, srow, scol)
    need(stall is not None, "No stall at this position")
    need(stall.get('object_type') == data.KIND_BUILDING, "Not a stall building")
    animal = exact_tile(c, arow, acol)
    need(animal is not None and animal.get('object_type') == data.KIND_ANIMAL, "No animal at source position")
    need(animal['object_id'] in data.STALL_ALLOWED.get(stall['object_id'], []), "This animal cannot be added to this stall type")
    need(sum(1 for a in _stalls(c) if a['stall_tile_id'] == stall['id']) < data.stall_capacity(stall.get('expansion_level', 0)), "Stall is full")
    cfg = data.ANIMALS_BY_ID.get(animal['object_id'])
    need(cfg is not None, "Unknown animal")
    block = c.save['player_id'] * saves.ID_BLOCK
    c.save['next_stall_id'] = max([a['id'] for a in _stalls(c)] + [c.save.get('next_stall_id', 0), block]) + 1
    _stalls(c).append({"id": c.save['next_stall_id'], "stall_tile_id": stall['id'], "animal_id": animal['object_id'],
                       "rotation": animal.get('rotation', 0), "finish_time": now_ms() + cfg['grow_time_minutes'] * 60000,
                       "feed_state": 0, "has_magic_dust": False, "slot_index": slot})
    tiles(c).remove(animal)


def _harvest_stall(c, owner, worker, a):
    cfg = data.ANIMALS_BY_ID.get(a['animal_id'])
    need(cfg is not None, "Unknown animal config")
    need(ripe(a), "Animal is not ready")
    harvest_payout(c, owner, worker, a, cfg['harvest_money'], cfg['harvest_xp'], cfg['required_level'])
    farm_ach(c, owner, worker, progress.HARVEST_ANIMAL, 1)
    farm_ach(c, owner, worker, progress.HARVEST_DIFFERENT_ANIMAL, 1, item_id=a['animal_id'])
    a.update(finish_time=now_ms() + cfg['grow_time_minutes'] * 60000, feed_state=0, has_magic_dust=False)


@reducer('harvest_stall_animal')
def harvest_stall_animal(c, r):
    owner, worker = farm_for(c, rows.JOB_HARVEST)
    _harvest_stall(c, owner, worker, _stall_animal(c, r.u64(), owner))


@reducer('harvest_all_stall')
def harvest_all_stall(c, r):
    owner, worker = farm_for(c, rows.JOB_HARVEST)
    stall = find_exact(owner.save, r.u16(), r.u16())
    need(stall is not None, "No tile at this position")
    done = 0
    for a in [x for x in owner.save.get('stall_animals', []) if x['stall_tile_id'] == stall['id'] and ripe(x)]:
        _harvest_stall(c, owner, worker, a)
        done += 1
    need(done > 0, "No animals ready to harvest")


@reducer('feed_stall_animal')
def feed_stall_animal(c, r):
    require_own_farm(c)
    a = _stall_animal(c, r.u64())
    tag = r.u8()
    cfg = data.ANIMALS_BY_ID.get(a['animal_id'])
    need(cfg is not None, "Unknown animal config")
    if tag in (FERT_REGULAR, FERT_PREMIUM):
        need(a.get('feed_state', 0) == FERT_NONE, "Already fed")
        key = 'feed' if tag == FERT_REGULAR else 'premium_feed'
        need(c.save.get(key, 0) >= 1, "No feed")
        c.save[key] -= 1
        a['feed_state'] = tag
        a['finish_time'] -= cfg['grow_time_minutes'] * 60000 * (10 if tag == FERT_REGULAR else 50) // 100
        progress.track(c.save, progress.FERTILIZE_TIME, 1)
    elif tag == FERT_MAGIC:
        need(not a.get('has_magic_dust') and c.save.get('magic_dust', 0) >= 1, "Magic dust unavailable")
        c.save['magic_dust'] -= 1
        a['has_magic_dust'] = True
        progress.track(c.save, progress.FERTILIZE_MAGIC_DUST, 1)
    else:
        raise Reject("Invalid feed type")


@reducer('feed_all_stall')
def feed_all_stall(c, r):
    require_own_farm(c)
    stall = exact_tile(c, r.u16(), r.u16())
    tag = r.u8()
    need(stall is not None, "No tile at this position")
    need(tag in (FERT_REGULAR, FERT_PREMIUM), "Invalid feed type for batch feed")
    hungry = [a for a in _stalls(c) if a['stall_tile_id'] == stall['id'] and a.get('feed_state', 0) == FERT_NONE]
    need(hungry, "No animals to feed")
    key = 'feed' if tag == FERT_REGULAR else 'premium_feed'
    need(c.save.get(key, 0) >= len(hungry), "Not enough feed")
    c.save[key] -= len(hungry)
    for a in hungry:
        cfg = data.ANIMALS_BY_ID.get(a['animal_id'])
        if cfg:
            a['feed_state'] = tag
            a['finish_time'] -= cfg['grow_time_minutes'] * 60000 * (10 if tag == FERT_REGULAR else 50) // 100
            progress.track(c.save, progress.FERTILIZE_TIME, 1)


@reducer('move_stall_animal_to_farm')
def move_stall_animal_to_farm(c, r):
    require_own_farm(c)
    a = _stall_animal(c, r.u64())
    row, col, rot = r.u16(), r.u16(), r.u8()
    cfg = data.object_config(a['animal_id'])
    need(cfg is not None, "Unknown animal")
    existing = exact_tile(c, row, col)
    tile = make_tile(c, existing['id'] if existing else new_tile_id(c), row, col, a['animal_id'], cfg, rot)
    tile.update(finish_time=a['finish_time'], fertilizer_state=a.get('feed_state', 0), has_magic_dust=a.get('has_magic_dust', False))
    if existing:
        existing.update(tile)
    else:
        tiles(c).append(tile)
    _stalls(c).remove(a)


@reducer('remove_stall_animal')
def remove_stall_animal(c, r):
    require_own_farm(c)
    a = _stall_animal(c, r.u64())
    cfg = data.ANIMALS_BY_ID.get(a['animal_id'])
    if cfg:
        earn_money(c, cfg['cost_money'] // 2)
        c.save['gold'] = c.save.get('gold', 0) + cfg['cost_gold'] // 2
    _stalls(c).remove(a)


# ---------------------------------------------------------------- farming (own farm, or hired on someone else's)


def farm_for(c, job):
    """-> (owner session, is_worker). Own farm: you must be on it. Hired: you must be hired for exactly this job."""
    owner = c.work_owner()
    if owner is not None:
        need(c.sess.pres['job'] == job, "Not hired for this job")
        c.touch(owner)
        return owner, True
    require_own_farm(c)
    return c.sess, False


def require_tool(c, tool):
    """Hired players may be limited to hand work or machine work (workTools: 0 mixed, 1 hand, 2 machine)."""
    allowed = c.sess.pres.get('work_tools', 0)
    need(allowed == 0 or allowed == (1 if tool == 'hand' else 2), "This job is by hand only" if allowed == 1 else "This job is machines only")


def farm_ach(c, owner, worker, ach, value, item_id=None):
    """Farm achievements always count for the farm's owner (upstream trackFarmAction)."""
    progress.track(owner.save, ach, value, item_id=item_id, starter=not worker)


def neighbour_credit(c, owner):
    if not c.sess.help_credit:
        c.sess.help_credit = True
        progress.track(owner.save, progress.NEIGHBOUR_HELP, 1)


def walk_to_tile(c, tile):
    c.sess.walk_to(tile['r'], tile['c'])


def harvest_payout(c, owner, worker, tile, money, xp_gain, required_level):
    """Upstream harvestReward: the owner keeps everything; a hired worker earns half (scaled by level) for one job energy
    and the owner gets the full harvest plus a 10% bonus."""
    if tile.get('has_magic_dust'):
        money, xp_gain = int(money * 1.5), int(xp_gain * 1.5)
    if not worker:
        earn_money(c, money)
        xp(c, xp_gain)
        return
    need(c.save.get('job_energy', 0) >= 1, "No job energy")
    mult = data.worker_reward_multiplier(c.save.get('level', 1), required_level)
    worker_money = int((money // 2) * mult)
    worker_xp = max(1, int((xp_gain // 2) * mult)) if xp_gain > 0 else 0
    c.save['job_energy'] -= 1
    earn_money(c, worker_money)
    xp(c, worker_xp)
    osave = owner.save
    osave['money'] = osave.get('money', 0) + money + money // 10
    progress.track(osave, progress.MONEY_EARNED, money)
    data.add_xp_and_level(osave, xp_gain)


def is_dried(tile, cfg, at=None):
    at = now_ms() if at is None else at
    if tile.get('has_magic_dust') or cfg.get('cost_gold', 0) > 0:
        return False
    return at > int(tile['finish_time']) + cfg['grow_time_minutes'] * 60000


def do_plow(c, row, col, by_machine=False):
    owner, worker = farm_for(c, rows.JOB_PLOW)
    if worker and not by_machine:
        require_tool(c, 'hand')
    t = find_action(owner.save, row, col)
    need(t is not None and t.get('object_type', 0) == 0, "Not a field")
    need(t.get('field_state', 1) == 0, "Field is not empty")
    if not worker:
        charge(c, data.PLOW_COST)
    else:
        need(owner.save.get('money', 0) >= data.PLOW_COST, "Owner cannot afford plowing")
        need(c.save.get('job_energy', 0) >= 1, "No job energy")
        progress.track(owner.save, progress.MONEY_SPENT, data.PLOW_COST)
        level = c.save.get('level', 1)
        c.save['job_energy'] -= 1
        earn_money(c, 3 + level)
        xp(c, int(1 + level / 2 + 0.5))
        owner.save['money'] -= data.PLOW_COST
        data.add_xp_and_level(owner.save, 5)
        progress.track(c.save, progress.PLOW_JOB, 1)
        progress.track(owner.save, progress.PLOW_JOB_ON_YOUR_FARM, 1)
        neighbour_credit(c, owner)
    t['field_state'] = 1
    if not worker:
        data.starter_track(c.save, 'plowField')
    walk_to_tile(c, t)


def do_sow(c, row, col, crop_id):
    require_own_farm(c)
    t = find_action(c.save, row, col)
    need(t is not None and t.get('object_type', 0) == 0, "Not a field")
    need(t.get('field_state', 1) == 1, "Field is not plowed")
    cfg = data.CROPS_BY_ID.get(crop_id)
    need(cfg is not None, "Unknown crop")
    need(c.save.get('level', 1) >= cfg.get('required_level', 0), "Level too low")
    inv = c.save.setdefault('special_crops', {})
    if cfg.get('cost_gold', 0) > 0:
        need(inv.get(str(crop_id), 0) > 0, "No seeds in inventory")
    charge(c, cfg.get('cost_money', 0))
    if cfg.get('cost_gold', 0) > 0:
        inv[str(crop_id)] -= 1
    grow_ms = cfg.get('grow_time_minutes', 5) * 60000
    if data.beginner_boost(c.save.get('level', 1)):
        grow_ms = grow_ms * data.BEGINNER_GROW_PERCENT // 100
    t.update(field_state=2, crop_id=crop_id, finish_time=now_ms() + grow_ms, fertilizer_state=0, has_magic_dust=False)
    data.starter_track(c.save, 'sowField')
    walk_to_tile(c, t)


def do_harvest_field(c, row, col, by_machine=False):
    owner, worker = farm_for(c, rows.JOB_HARVEST)
    if worker and not by_machine:
        require_tool(c, 'hand')
    t = find_action(owner.save, row, col)
    need(t is not None and t.get('object_type', 0) == 0, "Not a field")
    need(t.get('field_state', 1) == 2, "Field is not seeded")
    need(ripe(t), "Crop is not ready")
    crop_id = t.get('crop_id', 0)
    cfg = data.CROPS_BY_ID.get(crop_id)
    need(cfg is not None, "Unknown crop config")
    money, xp_gain = cfg.get('harvest_money', 0), cfg.get('harvest_xp', 0)
    if is_dried(t, cfg) and not data.beginner_boost(owner.save.get('level', 1)):
        need(not worker, "Crop is dried")
        money = xp_gain = 0
    money, xp_gain = data.apply_layout_boost(owner.save, t, money, xp_gain, now_ms())
    harvest_payout(c, owner, worker, t, money, xp_gain, cfg.get('required_level', 0))
    farm_ach(c, owner, worker, progress.ALL_SEEDS_HARVESTED, 1)
    cat = progress.CROP_CATEGORY_ACH.get(cfg.get('category', 0))
    if cat:
        farm_ach(c, owner, worker, cat[0], 1)
        farm_ach(c, owner, worker, cat[1], 1, item_id=crop_id)
    if cfg.get('cost_gold', 0) > 0:
        farm_ach(c, owner, worker, progress.HARVEST_PREMIUM_SEED, 1)
        farm_ach(c, owner, worker, progress.HARVEST_DIFFERENT_PREMIUM_SEED, 1, item_id=crop_id)
    if worker:
        progress.track(c.save, progress.HARVEST_JOB, 1)
        progress.track(owner.save, progress.HARVEST_JOB_ON_YOUR_FARM, 1)
        neighbour_credit(c, owner)
    t.update(field_state=0, crop_id=0, finish_time=0, fertilizer_state=0, has_magic_dust=False)
    quest_progress(c, 0)
    walk_to_tile(c, t)


def do_refresh_field(c, row, col):
    require_own_farm(c)
    t = find_action(c.save, row, col)
    need(t is not None and t.get('object_type', 0) == 0 and t.get('field_state', 1) == 2, "Field is not seeded")
    cfg = data.CROPS_BY_ID.get(t.get('crop_id', 0))
    need(cfg is not None, "Unknown crop")
    need(now_ms() > int(t['finish_time']) + cfg['grow_time_minutes'] * 60000, "Crop is not dried")
    need(c.save.get('refresher', 0) >= 1, "No refresher")
    c.save['refresher'] -= 1
    t['finish_time'] = now_ms()
    walk_to_tile(c, t)


def _harvest_perennial(c, row, col, kind, cfgs, ach_count, ach_distinct):
    owner, worker = farm_for(c, rows.JOB_HARVEST)
    if worker:
        require_tool(c, 'hand')
    t = find_exact(owner.save, row, col)
    need(t is not None and t.get('object_type') == kind, "Not the right object")
    need(ripe(t), "Not ready")
    cfg = cfgs.get(t['object_id'])
    need(cfg is not None, "Unknown config")
    money, xp_gain = data.apply_layout_boost(owner.save, t, cfg['harvest_money'], cfg['harvest_xp'], now_ms())
    harvest_payout(c, owner, worker, t, money, xp_gain, cfg.get('required_level', 0))
    farm_ach(c, owner, worker, ach_count, 1)
    farm_ach(c, owner, worker, ach_distinct, 1, item_id=t['object_id'])
    if worker:
        progress.track(c.save, progress.HARVEST_JOB, 1)
        progress.track(owner.save, progress.HARVEST_JOB_ON_YOUR_FARM, 1)
        neighbour_credit(c, owner)
    t.update(finish_time=now_ms() + cfg['grow_time_minutes'] * 60000, fertilizer_state=0, has_magic_dust=False)
    quest_progress(c, kind)
    walk_to_tile(c, t)


def do_harvest_tree(c, row, col):
    _harvest_perennial(c, row, col, data.KIND_TREE, data.TREES_BY_ID, progress.HARVEST_TREE, progress.HARVEST_DIFFERENT_TREE)


def do_harvest_animal(c, row, col):
    _harvest_perennial(c, row, col, data.KIND_ANIMAL, data.ANIMALS_BY_ID, progress.HARVEST_ANIMAL, progress.HARVEST_DIFFERENT_ANIMAL)


def _boost(c, tile, tag, regular_key, premium_key, total_ms):
    """Fertilizer / feed / magic dust, exactly as upstream: speed-ups are a share of the TOTAL grow time."""
    if tag in (FERT_REGULAR, FERT_PREMIUM):
        need(tile.get('fertilizer_state', 0) == FERT_NONE, "Already used")
        key = regular_key if tag == FERT_REGULAR else premium_key
        need(c.save.get(key, 0) >= 1, "None left")
        c.save[key] -= 1
        tile['fertilizer_state'] = tag
        tile['finish_time'] = int(tile['finish_time']) - total_ms * (10 if tag == FERT_REGULAR else 50) // 100
        progress.track(c.save, progress.FERTILIZE_TIME, 1)
    elif tag == FERT_MAGIC:
        need(not tile.get('has_magic_dust'), "Magic dust already applied")
        need(c.save.get('magic_dust', 0) >= 1, "No magic dust")
        c.save['magic_dust'] -= 1
        tile['has_magic_dust'] = True
        progress.track(c.save, progress.FERTILIZE_MAGIC_DUST, 1)
    else:
        raise Reject("Invalid type")


def do_fertilize_field(c, row, col, tag):
    require_own_farm(c)
    t = find_action(c.save, row, col)
    need(t is not None and t.get('object_type', 0) == 0 and t.get('field_state', 1) == 2, "Field is not seeded")
    cfg = data.CROPS_BY_ID.get(t.get('crop_id', 0))
    need(cfg is not None, "Unknown crop config")
    _boost(c, t, tag, 'fertilizer', 'premium_fertilizer', cfg['grow_time_minutes'] * 60000)
    walk_to_tile(c, t)


def do_fertilize_tree(c, row, col, tag):
    require_own_farm(c)
    t = exact_tile(c, row, col)
    need(t is not None and t.get('object_type') == data.KIND_TREE and t.get('finish_time'), "Not a growing tree")
    cfg = data.TREES_BY_ID.get(t['object_id'])
    need(cfg is not None, "Unknown tree config")
    _boost(c, t, tag, 'fertilizer', 'premium_fertilizer', cfg['grow_time_minutes'] * 60000)
    walk_to_tile(c, t)


def do_feed_animal(c, row, col, tag):
    require_own_farm(c)
    t = exact_tile(c, row, col)
    need(t is not None and t.get('object_type') == data.KIND_ANIMAL and t.get('finish_time'), "Not a growing animal")
    cfg = data.ANIMALS_BY_ID.get(t['object_id'])
    need(cfg is not None, "Unknown animal config")
    _boost(c, t, tag, 'feed', 'premium_feed', cfg['grow_time_minutes'] * 60000)
    walk_to_tile(c, t)


@reducer('plow_field')
def plow_field(c, r):
    do_plow(c, r.u16(), r.u16())


@reducer('sow_field')
def sow_field(c, r):
    do_sow(c, r.u16(), r.u16(), r.u16())


@reducer('harvest_field')
def harvest_field(c, r):
    do_harvest_field(c, r.u16(), r.u16())


@reducer('refresh_field')
def refresh_field(c, r):
    do_refresh_field(c, r.u16(), r.u16())


@reducer('harvest_tree')
def harvest_tree(c, r):
    do_harvest_tree(c, r.u16(), r.u16())


@reducer('harvest_animal')
def harvest_animal(c, r):
    do_harvest_animal(c, r.u16(), r.u16())


@reducer('fertilize_field')
def fertilize_field(c, r):
    do_fertilize_field(c, r.u16(), r.u16(), r.u8())


@reducer('fertilize_tree')
def fertilize_tree(c, r):
    do_fertilize_tree(c, r.u16(), r.u16(), r.u8())


@reducer('feed_animal')
def feed_animal(c, r):
    do_feed_animal(c, r.u16(), r.u16(), r.u8())


@reducer('queue_farm_action', 'queue_farm_action_v2', 'queue_farm_action_v_2')   # the wire name has the extra underscore
def queue_farm_action(c, r):
    kind, row, col, crop, fert = r.u8(), r.u16(), r.u16(), r.u16(), r.u8()
    actions = {0: lambda: do_plow(c, row, col), 1: lambda: do_sow(c, row, col, crop), 2: lambda: do_harvest_field(c, row, col),
               3: lambda: do_fertilize_field(c, row, col, fert), 4: lambda: do_refresh_field(c, row, col),
               5: lambda: do_harvest_tree(c, row, col), 6: lambda: do_fertilize_tree(c, row, col, fert),
               7: lambda: do_harvest_animal(c, row, col), 8: lambda: do_feed_animal(c, row, col, fert)}
    need(kind in actions, "Unsupported farm action")
    actions[kind]()


def _batch_harvest(c, amount, kind, do, wf_key):
    require_own_farm(c)
    need(amount >= 1, "Invalid amount")
    need(c.save.get(wf_key, 0) >= amount, "Not enough work-faster items")
    done = 0
    for t in [x for x in tiles(c) if x.get('object_type') == kind and x.get('finish_time') and ripe(x)]:
        if done >= amount:
            break
        do(c, t['r'], t['c'])
        done += 1
    need(done > 0, "Nothing is ready to harvest")
    c.save[wf_key] -= done


@reducer('batch_harvest_trees')
def batch_harvest_trees(c, r):
    _batch_harvest(c, r.u16(), data.KIND_TREE, do_harvest_tree, 'wf_trees')


@reducer('batch_harvest_animals')
def batch_harvest_animals(c, r):
    _batch_harvest(c, r.u16(), data.KIND_ANIMAL, do_harvest_animal, 'wf_animals')


@reducer('cancel_action_queue', 'cancel_machine_queue', saves=False)
def cancel_queue(c, r):
    pass          # queued work is carried out the moment it is queued, so there is never anything left to cancel


# ---------------------------------------------------------------- machines (tractor, harvester, seeder, fertilizer machine)

MACHINE_JOB = {'plow': rows.JOB_PLOW, 'harvest': rows.JOB_HARVEST}
ACTION_NAMES = ['plow', 'harvest', 'sow', 'fertilize']


def owns_machine_for(save, action):
    flags = data.owned_machine_flags(save)
    return {'plow': flags['tractor'], 'harvest': flags['harvester'], 'sow': flags['seeder'], 'fertilize': flags['fertilizer']}[action]


def check_machine(c, machine_row, machine_col, action):
    """Own farm: the machine tile must be there and match. Hired: the worker needs the matching machine of their own."""
    owner = c.work_owner()
    if owner is not None:
        need(action in MACHINE_JOB and c.sess.pres['job'] == MACHINE_JOB[action], "Machine does not match the job")
        need(owns_machine_for(c.save, action), "Machine not available")
        require_tool(c, 'machine')
        return
    require_own_farm(c)
    tile = exact_tile(c, machine_row, machine_col)
    need(tile is not None, "No machine at this position")
    need(tile.get('object_type') == data.KIND_MACHINE, "Not a machine")
    need(data.MACHINE_ACTION.get(tile['object_id']) == action, "Machine type does not match action")


def machine_target_stale(c, action, tag, row, col):
    owner = c.work_owner() or c.sess
    t = find_exact(owner.save, row, col)
    if t is None or t.get('object_type', 0) != 0:
        return True
    state = t.get('field_state', 1)
    if action == 'plow':
        return state != 0
    if action == 'sow':
        return state != 1
    if action == 'harvest':
        return state != 2 or not ripe(t)
    if state != 2:
        return True
    return t.get('has_magic_dust') if tag == FERT_MAGIC else t.get('fertilizer_state', 0) != FERT_NONE


def run_machine(c, action, field_row, field_col, crop_id, fert):
    need(c.save.get('fuel', 0) >= 1, "No fuel")
    if action == 'plow':
        do_plow(c, field_row, field_col, by_machine=True)
    elif action == 'harvest':
        do_harvest_field(c, field_row, field_col, by_machine=True)
    elif action == 'sow':
        do_sow(c, field_row, field_col, crop_id)
    else:
        do_fertilize_field(c, field_row, field_col, fert)
    c.save['fuel'] -= 1
    p = c.sess.pres
    p.update(machine_type=data.MACHINE_ACTION_ORDINAL[action] + 1, machine_row=field_row, machine_col=field_col)


@reducer('use_machine')
def use_machine(c, r):
    mrow, mcol, frow, fcol, action, crop, fert = r.u16(), r.u16(), r.u16(), r.u16(), r.u8(), r.u16(), r.u8()
    need(action < len(ACTION_NAMES), "Invalid action")
    name = ACTION_NAMES[action]
    check_machine(c, mrow, mcol, name)
    run_machine(c, name, frow, fcol, crop, fert)


@reducer('queue_machine_work', 'queue_machine_work_v2', 'queue_machine_work_v_2')
def queue_machine_work(c, r):
    mrow, mcol, action, crop, fert = r.u16(), r.u16(), r.u8(), r.u16(), r.u8()
    cells = [(r.u16(), r.u16()) for _ in range(r.u32())]
    need(action < len(ACTION_NAMES), "Invalid action")
    need(cells, "No tiles to work")
    name = ACTION_NAMES[action]
    check_machine(c, mrow, mcol, name)
    done = 0
    for row, col in cells:
        if machine_target_stale(c, name, fert, row, col):
            continue
        if c.save.get('fuel', 0) < 1:
            break
        run_machine(c, name, row, col, crop, fert)
        done += 1
    need(done > 0, "Nothing to do")
    c.sess.pres.update(machine_type=0, machine_row=0, machine_col=0)      # the batch is finished at once


@reducer('clear_machine', saves=False)
def clear_machine(c, r):
    c.sess.pres.update(machine_type=0, machine_row=0, machine_col=0)


# ---------------------------------------------------------------- hiring workers (plow / harvest jobs)


def _job_response(c, inv, accepted):
    inviter = c.world.session_by_player_id(inv['inviter'])
    if inviter is not None and inviter.online:
        c.world.job_responses.append({'id': c.world.next_job_id, 'inviter': inv['inviter'], 'worker': inv['worker'],
                                      'job_type': inv['job_type'], 'accepted': accepted, 'created_us': int(time.time() * 1_000_000)})
        c.world.next_job_id += 1


@reducer('invite_job', saves=False)
def invite_job(c, r):
    nick, job, tools = r.string(), r.u8(), r.u8()
    need(job in (rows.JOB_PLOW, rows.JOB_HARVEST), "Job type must be plow or harvest")
    need(tools in (0, 1, 2), "Invalid tools")
    need(c.sess.pres['location'] in (rows.LOC_OWN_FARM, rows.LOC_MARKETPLACE), "Must be on your own farm or marketplace to invite")
    target = c.world.find_by_nickname(nick)
    need(target is not None, "Player not found")
    need(target is not c.sess, "You cannot hire yourself")
    need(target.online, "Player is offline")
    me, them = c.save['player_id'], target.save['player_id']
    need(not any(i['worker'] == them and i['inviter'] == me for i in c.world.job_invitations), "Already invited this player")
    c.world.job_invitations.append({'id': c.world.next_job_id, 'inviter': me, 'worker': them, 'job_type': job,
                                    'created_us': int(time.time() * 1_000_000), 'work_tools': tools})
    c.world.next_job_id += 1
    c.log(f"💼 [İŞ TEKLİFİ] {c.sess.username} -> {target.username} ({'sürme' if job == rows.JOB_PLOW else 'hasat'})")


def _my_invitation(c, inv_id):
    inv = next((i for i in c.world.job_invitations if i['id'] == inv_id), None)
    need(inv is not None, "Invitation not found")
    need(inv['worker'] == c.save['player_id'], "Not your invitation")
    return inv


@reducer('accept_job', saves=False)
def accept_job(c, r):
    inv = _my_invitation(c, r.u64())
    inviter = c.world.session_by_player_id(inv['inviter'])
    need(inviter is not None and inviter.online, "Inviter is no longer online")
    if inv['work_tools'] == 2:
        need(owns_machine_for(c.save, 'plow' if inv['job_type'] == rows.JOB_PLOW else 'harvest'), "This job needs your own machine")
    c.world.go_visit(c.sess, inviter, job=inv['job_type'], work_tools=inv['work_tools'], check_blocked=False)
    for other in [i for i in c.world.job_invitations if i['worker'] == inv['worker']]:
        _job_response(c, other, other['id'] == inv['id'])
        c.world.job_invitations.remove(other)
    c.sess.help_credit = False
    c.log(f"💼 [İŞ KABUL] {c.sess.username} -> {inviter.username} çiftliğinde çalışıyor")


@reducer('deny_job', saves=False)
def deny_job(c, r):
    inv = _my_invitation(c, r.u64())
    _job_response(c, inv, False)
    c.world.job_invitations.remove(inv)


@reducer('ack_job_response', saves=False)
def ack_job_response(c, r):
    resp_id = r.u64()
    resp = next((x for x in c.world.job_responses if x['id'] == resp_id), None)
    need(resp is not None, "Response not found")
    need(resp['inviter'] == c.save['player_id'], "Not your response")
    c.world.job_responses.remove(resp)


@reducer('quit_job', saves=False)
def quit_job(c, r):
    need(c.sess.pres['job'] in (rows.JOB_PLOW, rows.JOB_HARVEST), "No active job")
    c.world.go_own_farm(c.sess)


@reducer('kick_player', saves=False)
def kick_player(c, r):
    target = c.world.session_by_ident(r.raw(32))
    need(target is not None and target.online, "Target has no presence")
    need(c.sess.pres['farm_owner'] == c.ident, "You can only kick players from your own farm")
    need(target.pres['farm_owner'] == c.ident and target is not c.sess, "Target is not on your farm")
    c.world.go_own_farm(target)


# ---------------------------------------------------------------- quests


def _quest(c, qid):
    q = next((x for x in c.save.get('quests', []) if x['id'] == qid), None)
    need(q is not None, "Quest not found")
    return q


def _new_quest(c, slot):
    qid = int(time.time() * 1000) % 10_000_000 + random.randint(10, 9999)
    q = data.generate_random_quest(qid, slot, level=c.save.get('level', 1))
    c.save.setdefault('quests', []).append(q)
    return q


@reducer('refresh_quest_board')
def refresh_quest_board(c, r):
    quests = c.save.setdefault('quests', [])
    taken = {q['slot'] for q in quests}
    for slot in range(BOARD_SLOTS):
        if slot not in taken:
            _new_quest(c, slot)


@reducer('accept_quest')
def accept_quest(c, r):
    q = _quest(c, r.u64())
    need(q['slot'] < BOARD_SLOTS, "Quest is already accepted")
    used = {x['slot'] for x in c.save['quests'] if 9 <= x['slot'] <= 11}
    need(len(used) < MAX_QUEST_ACCEPTED, "Too many accepted quests")
    board_slot = q['slot']
    q['slot'] = next(s for s in (9, 10, 11) if s not in used)
    _new_quest(c, board_slot)


@reducer('reject_quest')
def reject_quest(c, r):
    q = _quest(c, r.u64())
    need(q['slot'] < BOARD_SLOTS, "Quest is already accepted")
    c.save['quests'].remove(q)
    _new_quest(c, q['slot'])


@reducer('abandon_quest')
def abandon_quest(c, r):
    c.save['quests'].remove(_quest(c, r.u64()))


@reducer('complete_quest')
def complete_quest(c, r):
    q = _quest(c, r.u64())
    need(q['slot'] >= BOARD_SLOTS and q['progress'] >= q['goal'], "Quest is not finished")
    kind = q.get('reward_type', 0)
    amount = q.get('reward_amount', 100)
    c.save['pass_xp'] = c.save.get('pass_xp', 0) + q.get('rarity', 1) * 25
    if kind == 0:
        earn_money(c, amount)
    elif kind == 2:
        xp(c, amount)
    elif kind < len(data.REWARD_TAGS):
        data.grant_reward(c.save, data.REWARD_TAGS[kind], amount)
    c.save['quests'].remove(q)
    c.log(f"🎉 [GÖREV TAMAMLANDI] #{q['id']}")


# ---------------------------------------------------------------- village


def require_feature(c, tag, label):
    need(data.feature_active(tag), f"{label} is not available")


@reducer('join_village', saves=False)
def join_village(c, r):
    require_feature(c, "villageFarm", "Village farm")
    need(c.sess.pres['location'] == rows.LOC_MARKETPLACE, "The village is entered from the marketplace")
    c.world.go_village(c.sess)
    c.log(f"🏘️ [KÖY] {c.sess.username} köye girdi")


@reducer('leave_village', saves=False)
def leave_village(c, r):
    need(c.sess.pres['location'] == rows.LOC_VILLAGE, "Not in the village")
    c.world.leave_village(c.sess)


@reducer('work_village_tile', saves=False)
def work_village_tile(c, r):
    require_feature(c, "villageFarm", "Village farm")
    tile_id = r.u16()
    need(c.sess.pres['location'] == rows.LOC_VILLAGE, "Not in the village")
    try:
        c.world.village.work_tile(c.sess, tile_id)
    except ValueError as e:
        raise Reject(str(e))
    c.world.village.save()


# ---------------------------------------------------------------- gifts (gold sent to a friend, 83% arrives)

GIFT_TIERS = [(30, 25), (60, 50), (140, 125), (330, 300), (550, 500), (1100, 1000), (2700, 2500), (8000, 7500)]
MIN_GIFT_LEVEL = 20


@reducer('send_gift')
def send_gift(c, r):
    require_feature(c, "gifts", "Gifts")
    nick, tier = r.string(), r.u8()
    need(c.save.get('level', 1) >= MIN_GIFT_LEVEL, f"You need at least level {MIN_GIFT_LEVEL}")
    need(tier < len(GIFT_TIERS), "Invalid gift tier")
    target = c.world.find_by_nickname(nick)
    need(target is not None, "Player not found")
    need(target is not c.sess, "You can't send gifts to yourself")
    need(not c.world._ignored(c.sess, target.username), "You are ignoring this player")
    need(not c.world._ignored(target, c.sess.username), "You are blocked by receiver")
    cost, amount = GIFT_TIERS[tier]
    charge(c, 0, cost)
    c.save['gifts_sent'] = c.save.get('gifts_sent', 0) + 1
    progress.track(c.save, 12, cost)                           # GOLD_SPENT_ON_GIFTS
    c.touch(target)
    if target.online:
        target.save['gold'] = target.save.get('gold', 0) + amount
        target.save['gifts_received'] = target.save.get('gifts_received', 0) + 1
    else:
        target.save.setdefault('pending_gifts', []).append({"sender": c.sess.username, "amount": amount, "created_us": int(time.time() * 1_000_000)})
    c.log(f"🎁 [HEDİYE] {c.sess.username} -> {target.username}: {amount} altın")


@reducer('claim_gifts')
def claim_gifts(c, r):
    gifts = c.save.get('pending_gifts', [])
    if not gifts:
        return
    c.save['gold'] = c.save.get('gold', 0) + sum(g['amount'] for g in gifts)
    c.save['gifts_received'] = c.save.get('gifts_received', 0) + len(gifts)
    progress.track(c.save, 13, len(gifts))                     # GIFTS_RECEIVED
    c.save['pending_gifts'] = []


# ---------------------------------------------------------------- starter goals (early game)


def pay_rewards(c, money=0, xp_gain=0, gold=0, fertilizer=0):
    c.save['gold'] = c.save.get('gold', 0) + gold
    c.save['fertilizer'] = c.save.get('fertilizer', 0) + fertilizer
    earn_money(c, money)
    xp(c, xp_gain)


@reducer('begin_starter_goals')
def begin_starter_goals(c, r):
    require_feature(c, "earlyGame", "Early game")
    if c.save.get('starter_goal'):
        return
    data.starter_enter(c.save, data.STARTER_GOALS[0] if data.STARTER_GOALS else None, now_ms())


@reducer('claim_starter_goal')
def claim_starter_goal(c, r):
    require_feature(c, "earlyGame", "Early game")
    g = c.save.get('starter_goal')
    need(g and g['goal_id'] != data.ALL_GOALS_DONE, "No starter goal")
    cfg = data.STARTER_BY_ID.get(g['goal_id'])
    need(cfg is not None, "Unknown starter goal")
    need(g['progress'] >= cfg['target'], "Starter goal not finished")
    later = [x for x in data.STARTER_GOALS if x['sort_order'] > cfg['sort_order']]
    data.starter_enter(c.save, later[0] if later else None, now_ms())
    pay_rewards(c, cfg['money'], cfg['xp'], cfg['gold'], cfg['fertilizer'])


@reducer('claim_return_gift')
def claim_return_gift(c, r):
    require_feature(c, "earlyGame", "Early game")
    g = c.save.get('starter_goal')
    need(g is not None, "No return gift")
    need(not g.get('return_gift_claimed'), "Return gift already collected")
    need(now_ms() // data.MS_PER_DAY > g['began_ms'] // data.MS_PER_DAY, "The return gift is not there yet")
    g['return_gift_claimed'] = True
    gift = data.RETURN_GIFT
    pay_rewards(c, gift['money'], gift['xp'], gift['gold'], gift['fertilizer'])


# ---------------------------------------------------------------- layout boosts


@reducer('upgrade_layout_booster')
def upgrade_layout_booster(c, r):
    require_feature(c, "layoutBoosts", "Layout boosts")
    require_own_farm(c)
    tile = exact_tile(c, r.u16(), r.u16())
    need(tile is not None, "No tile at this position")
    rule = next((x for x in data.LAYOUT_RULES if x["booster_kind"] == tile.get("object_type") and tile.get("object_id") in x["booster_ids"]), None)
    need(rule is not None, "Not a booster")
    up = next((u for u in data.LAYOUT_UPGRADES if u["rule_id"] == rule["id"] and u["level"] == tile.get("expansion_level", 0) + 1), None)
    need(up is not None, "Booster is at maximum range")
    charge(c, up["cost_money"], up["cost_gold"])
    tile["expansion_level"] = up["level"]


@reducer('buy_timed_layout_boost')
def buy_timed_layout_boost(c, r):
    require_feature(c, "layoutBoosts", "Layout boosts")
    kind, tier = r.u8(), r.u8()
    need(kind < len(data.TIMED_KINDS), "Invalid boost")
    name = data.TIMED_KINDS[kind]
    minutes = buy_offer(c, data.TIMED_CATEGORY[name], tier)
    boosts = c.save.setdefault("timed_boosts", {})
    start = max(boosts.get(name, 0), now_ms())
    boosts[name] = start + minutes * 60_000
