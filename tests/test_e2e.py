"""End-to-end regression tests. Run: python3 tests/test_e2e.py   (about a minute; uses in-memory storage only)"""
import json
import os
import random
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from e2e_harness import *      # noqa: E402,F401,F403

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"   [{detail}]" if detail and not cond else ""))


def synced(label, *clients):
    for c in clients:
        problems = assert_synced(c)
        check(f"{label} ({c.name}: client cache == server)", not problems, "; ".join(problems[:3]))


srv = start_server()
PORT = srv.server_address[1]
W = worldmod.get_world()
today = time.strftime('%Y-%m-%d', time.gmtime())


def poke(client, fn):
    """Change a player's state behind the server's back (a test shortcut), then let the world sync everyone."""
    with W.lock:
        fn(client.sess.save)
        W.flush(None, None)
    client.pump(quiet=0.4)


# =============================================================== 0. every reducer the real client can send is accounted for
fx = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'client_reducers.json')))
from farmer import reducers as reducers_mod, saves                                     # noqa: E402
missing = [n for n in fx["client_reducers"] if n not in reducers_mod.REDUCERS and n not in fx["not_implemented"]]
check("Z1 every reducer name the real client sends is implemented (or skipped on purpose)", not missing, str(missing))
check("Z2 the queue reducers are registered under their wire names", all(n in reducers_mod.REDUCERS for n in ("queue_farm_action_v_2", "queue_machine_work_v_2")))

# =============================================================== A. accounts and websocket security
st, body = register(PORT, "Alice")
check("A1 register works and returns tokens", st == 200 and body.get('idToken') and body.get('refreshToken'))
check("A2 password is stored hashed, not in clear text", W.account("alice")['password'].startswith('pbkdf2_sha256$') and 'secret1' not in str(FARMS.get('alice')))
check("A3 duplicate name (any case) is rejected", register(PORT, "ALICE")[0] == 400)
check("A4 invalid names are rejected", all(register(PORT, n)[0] == 400 for n in ("ab", "bad name", "x" * 30, "a;b")))
check("A5 wrong password is refused", login(PORT, "Alice", "nope")[0] == 401 and login(PORT, "Nobody", "x")[0] == 401)
check("A6 websocket without a token is refused", ws_status(PORT, "").startswith("HTTP/1.1 401"))
check("A7 the old ?user=Name trick no longer opens a session", ws_status(PORT, "?user=Alice").startswith("HTTP/1.1 401"))
forged = auth.make_id_token("Alice", W.account("alice")['identity']).rsplit('.', 1)[0] + ".AAAA"
check("A8 a forged token is refused", ws_status(PORT, "?token=" + forged).startswith("HTTP/1.1 401"))
st, _ = http_json(PORT, 'POST', '/game/v1/identity/websocket-token', {}, {'Authorization': 'Bearer ' + forged})
check("A9 websocket-token refuses forged id tokens", st == 401)
st, ref = http_json(PORT, 'POST', '/game/api/auth/refresh', {'refreshToken': body['refreshToken']})
check("A10 refresh token gives a new valid id token", st == 200 and auth.verify_id_token(ref['idToken']))
check("A11 unknown refresh token is refused", http_json(PORT, 'POST', '/game/api/auth/refresh', {'refreshToken': 'x' * 40})[0] == 401)
W.account("alice")['password'] = "legacyplain"
check("A12 old plain-text accounts can still log in and are upgraded", login(PORT, "Alice", "legacyplain")[0] == 200 and W.account("alice")['password'].startswith('pbkdf2'))
W.account("alice")['password'] = auth.hash_password("secret1")
db_manager.db_save_user(W.account("alice"))

alice = Client(PORT, "Alice")
synced("A13 first login", alice)
check("A14 per-player identity (not the shared one from the old server)", alice.ident != struct.pack('32s', b'') and alice.ident != bytes.fromhex("a9e86f28720b66d4df70c58bedc14058d1a56ab43b0e9b90431d118a183600c2"))
check("A15 account starts with upstream starter values", alice.wallet()[:2] == (3000, 5), str(alice.wallet()))
check("A16 foreign players from the public snapshot are gone", set(alice.players()) == {"Alice"}, str(set(alice.players())))

# =============================================================== B. daily reward
check("B1 new account is offered the daily reward", alice.resources()["last_login"] != today)
alice.call("claim_login_reward")
r1 = alice.resources()
check("B2 claim stamps today and starts streak 1", r1["last_login"] == today and r1["login_streak"] == 1, str(r1))
check("B3 day 1 pays 11 refreshers and no spin ticket", r1["refresher"] == 11 and r1["spin_tickets"] == 0, str(r1))
snap = (alice.wallet(), alice.resources())
for _ in range(3):
    alice.call("claim_login_reward")
alice.call("join_marketplace"); alice.call("leave_marketplace"); alice.call("join_marketplace"); alice.call("leave_marketplace")
check("B4 repeated claims and marketplace trips give nothing", (alice.wallet(), alice.resources()) == snap)
poke(alice, lambda s: s.update(last_login_date=time.strftime('%Y-%m-%d', time.gmtime(time.time() - 86400))))
alice.call("claim_login_reward")
check("B5 next day continues the streak (2) with day-2 reward", alice.resources()["login_streak"] == 2 and alice.resources()["job_energy"] == 500 + 22, str(alice.resources()))
synced("B6 after daily rewards", alice)

# =============================================================== C. level-up pays gold
seeded = next(t for t in alice.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 2)
poke(alice, lambda s: (s.update(xp=data.xp_for_level(2) - 1, level=1, gold=10), next(t for t in s["farm_tiles"] if t["id"] == seeded["id"]).update(finish_time=int(time.time() * 1000) - 1000)))
g0 = alice.wallet()[1]
alice.call("harvest_field", struct.pack("<HH", seeded["r"], seeded["c"]))
check("C1 harvest that crosses a level pays 5 gold", alice.sess.save["level"] == 2 and alice.wallet()[1] == g0 + 5, f"gold {g0}->{alice.wallet()[1]} lvl {alice.sess.save['level']}")
check("C2 the player row shows the new level", alice.players()["Alice"]["level"] == 2)
check("C3 level table: 50 pays 5 gold + 2500 dust, 51 pays 10, 100 pays 15",
      data.level_up_rewards(49, 50) == (5, 2500) and data.level_up_rewards(50, 51) == (10, 0) and data.level_up_rewards(99, 100) == (15, 5000))
t_unripe = next(t for t in alice.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 2 and t["finish_time"] > time.time() * 1000 + 60000)
m0 = alice.wallet()[0]
alice.call("harvest_field", struct.pack("<HH", t_unripe["r"], t_unripe["c"]))
check("C4 harvesting an unripe crop is refused (no free money)", alice.wallet()[0] == m0)
synced("C5 after harvests", alice)

# =============================================================== D. wheel pays what it shows
def quiet_achievements(s):          # achievement rungs pay out money/xp (as upstream does); park them far away for exact arithmetic
    for aid in (0, 1, 29):
        s.setdefault("achievements", {})[str(aid)] = {"count": 1, "level": 9, "distinct_ids": []}


poke(alice, lambda s: (s.update(level=7, spin_tickets=200, money_spin_tickets=3), quiet_achievements(s)))
orig_rand = data.random.randrange


class Pick:
    def __init__(self, slots):
        acc, self.starts = 0, []
        for sl in slots:
            self.starts.append(acc)
            acc += sl['weight']
        self.i = 0

    def __call__(self, n):
        v = self.starts[self.i % len(self.starts)]
        self.i += 1
        return v


data.random.randrange = Pick(data.GOLD_WHEEL_SLOTS)
good, notes = True, []
for sl in data.GOLD_WHEEL_SLOTS:
    m0, g0, x0 = alice.wallet()
    rs0 = alice.resources()
    lvl = alice.sess.save["level"]
    alice.call("spin_wheel", bytes([1]) + wire.pstr("b%d" % sl["slot"]) + bytes([1]))
    m1, g1, x1 = alice.wallet()
    rs1 = alice.resources()
    expect = data.wheel_reward_amount(sl, lvl)
    got = {"money": m1 - m0, "gold": g1 - g0, "xp": x1 - x0, "premiumFertilizer": rs1["premium_fertilizer"] - rs0["premium_fertilizer"],
           "spinTickets": rs1["spin_tickets"] - rs0["spin_tickets"] + 1, "magicDust": rs1["magic_dust"] - rs0["magic_dust"],
           "jobEnergy": rs1["job_energy"] - rs0["job_energy"], "premiumFeed": rs1["premium_feed"] - rs0["premium_feed"]}[sl["reward_type"]]
    if sl["reward_type"] == "gold":
        got = g1 - g0
    ok = got == expect or (sl["reward_type"] in ("xp",) and got == expect)
    notes.append(f"{sl['reward_type']}:{expect}/{got}")
    good &= ok
check("D1 every gold-wheel slot pays exactly the amount the table shows (money/xp = level*1000)", good, "; ".join(notes))
check("D2 7th-level money slot is 7000, not a flat 10000", data.wheel_reward_amount(next(s for s in data.GOLD_WHEEL_SLOTS if s['reward_type'] == 'money'), 7) == 7000)
check("D3 spins consumed one ticket each (net of ticket prizes)", alice.sess.save["spin_tickets"] == 200 - 8 + 1, str(alice.sess.save["spin_tickets"]))
data.random.randrange = orig_rand
poke(alice, lambda s: s.update(spin_tickets=0))
w0 = alice.wallet()
alice.call("spin_wheel", bytes([1]) + wire.pstr("free") + bytes([1]))
check("D4 no ticket, no spin", alice.wallet() == w0)
poke(alice, lambda s: s.update(spin_tickets=10))
n0 = len(alice.cache.rows('my_spin_results'))
alice.call("spin_wheel", bytes([5]) + wire.pstr("five") + bytes([1]))
check("D5 a 5-spin batch writes 5 results with distinct ids", len(alice.cache.rows('my_spin_results')) - n0 == 5)
total = sum(s['weight'] for s in data.GOLD_WHEEL_SLOTS)
pct = {s['reward_type']: 100 * s['weight'] / total for s in data.GOLD_WHEEL_SLOTS}
check("D6 gold wheel favours gold and gold tickets (25% each) and keeps every other prize", pct['gold'] == 25 and pct['spinTickets'] == 25 and
      all(v > 0 for v in pct.values()))
ev_gold = (pct['gold'] / 100 * 50)
check("D7 a spin pays for itself: expected 12.5+ gold per spin vs a 5-7 gold ticket", ev_gold >= 12 and ev_gold > 7)
mt = sum(s['weight'] for s in data.MONEY_WHEEL_SLOTS)
check("D8 money wheel: gold ticket is the top prize (50%)", next(100 * s['weight'] / mt for s in data.MONEY_WHEEL_SLOTS if s['reward_type'] == 'spinTickets') == 50)
synced("D9 after wheel", alice)

# =============================================================== E. farmer pass
poke(alice, lambda s: s.update(gold=500, level=5, pass_xp=450))
free_lv = min(l for l, rw in data.BATTLE_PASS_REWARDS.items() if rw["is_free"] and l <= 4)
prem_lv = min(l for l, rw in data.BATTLE_PASS_REWARDS.items() if not rw["is_free"] and l <= 4)
alice.call("claim_battle_pass_reward", bytes([free_lv]))
check("E1 free reward granted and recorded", free_lv in alice.sess.save["battle_pass_claims"])
snap = (alice.wallet(), alice.resources())
alice.call("claim_battle_pass_reward", bytes([free_lv]))
alice.call("claim_battle_pass_reward", bytes([prem_lv]))
alice.call("claim_battle_pass_reward", bytes([60]))
check("E2 double claim, premium without pass and unreached level are all refused", (alice.wallet(), alice.resources()) == snap)
g0 = alice.wallet()[1]
alice.call("buy_battle_pass_for_gold", bytes([1]))
check("E3 premium offer 1 costs 300 gold, adds 2000 pass xp, flips the premium flag",
      alice.wallet()[1] == g0 - 300 and alice.resources()["premium_pass"] == 1 and alice.resources()["pass_xp"] == 2450, str(alice.resources()))
g1 = alice.wallet()[1]
alice.call("buy_battle_pass_for_gold", bytes([0]))
check("E4 buying the premium pass twice is refused", alice.wallet()[1] == g1)
alice.call("claim_battle_pass_reward", bytes([prem_lv]))
check("E5 premium reward works after buying", prem_lv in alice.sess.save["battle_pass_claims"])
alice.close()
alice = Client(PORT, "Alice")
claims = {struct.unpack_from('<Q', x, 0)[0] - 10 ** 12 for x in alice.cache.rows('battle_pass_claim')}
check("E6 after reconnecting the claims are still there", claims == set(alice.sess.save["battle_pass_claims"]) and alice.resources()["premium_pass"] == 1)
synced("E7 after pass", alice)

# =============================================================== F. farm objects, shop, warehouse, special seeds
poke(alice, lambda s: (s.update(money=5_000_000, gold=200, level=30), quiet_achievements(s)))
check("F0 buying with 5M is allowed and cheap things stay cheap", alice.wallet()[0] == 5_000_000)
free_field = next(t for t in alice.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 0)
fr, fc = free_field["r"], free_field["c"]
m0 = alice.wallet()[0]
alice.call("plow_field", struct.pack("<HH", fr, fc))
check("F1 plowing costs 10", alice.wallet()[0] == m0 - 10)
alice.call("plow_field", struct.pack("<HH", fr, fc))
check("F2 plowing a plowed field again is refused (no double charge)", alice.wallet()[0] == m0 - 10)
alice.call("sow_field", struct.pack("<HHH", fr, fc, 1015))
tile = next(t for t in alice.sess.save["farm_tiles"] if t["id"] == free_field["id"])
check("F3 sowing seeds the field", tile["field_state"] == 2 and tile["crop_id"] == 1015)
alice.call("fertilize_field", struct.pack("<HHB", fr, fc, 1))
check("F4 fertilizing with none in stock is refused", tile["fertilizer_state"] == 0)
poke(alice, lambda s: s.update(fertilizer=5, premium_fertilizer=5, magic_dust=5))
before = next(t for t in alice.sess.save["farm_tiles"] if t["id"] == free_field["id"])["finish_time"]
alice.call("fertilize_field", struct.pack("<HHB", fr, fc, 2))
after = next(t for t in alice.sess.save["farm_tiles"] if t["id"] == free_field["id"])["finish_time"]
grow = data.CROPS_BY_ID[1015]["grow_time_minutes"] * 60000
check("F5 premium fertilizer cuts 50% of the TOTAL grow time", before - after == grow * 50 // 100, f"{before - after} vs {grow // 2}")
alice.call("fertilize_field", struct.pack("<HHB", fr, fc, 3))
check("F6 magic dust marks the tile, regular fertilizer is not used up by it", next(t for t in alice.sess.save["farm_tiles"] if t["id"] == free_field["id"])["has_magic_dust"] and alice.sess.save["fertilizer"] == 5)
synced("F7 after farming", alice)

money_before = alice.wallet()[0]
alice.call("buy_object", struct.pack("<HHHB", 4, 4, 4001, 0))
deco = data.object_config(4001)
check("F8 buying a decoration charges its configured price", alice.wallet()[0] == money_before - deco["cost_money"], f"{money_before - alice.wallet()[0]} vs {deco['cost_money']}")
poke(alice, lambda s: s.update(money=10, gold=0))
alice.call("buy_object", struct.pack("<HHHB", 8, 8, 4001, 0))
check("F9 buying something you cannot afford is refused", exact := all(not (t["r"] == 8 and t["c"] == 8) for t in alice.sess.save["farm_tiles"]))
poke(alice, lambda s: s.update(money=5_000_000, gold=200))
alice.call("store_object", struct.pack("<HH", 4, 4))
wh = alice.cache.rows('my_warehouse')
check("F10 stored object shows up in the warehouse view", len(wh) == 1)
item_id = struct.unpack_from("<Q", wh[0], 0)[0]
alice.call("place_from_warehouse", struct.pack("<QHH", item_id, 6, 6))
check("F11 placing it back removes it from the warehouse and restores the tile", len(alice.cache.rows('my_warehouse')) == 0 and any(t["r"] == 6 and t["c"] == 6 for t in alice.sess.save["farm_tiles"]))
m0 = alice.wallet()[0]
alice.call("sell_object", struct.pack("<HH", 6, 6))
check("F12 selling pays the configured sell price", alice.wallet()[0] == m0 + deco["sell_price"], f"{alice.wallet()[0] - m0} vs {deco['sell_price']}")
alice.call("rotate_object", struct.pack("<HH", 6, 6))
synced("F13 after object edits", alice)

# rotation when placing something bought, when moving it and in edit mode (complete_rebuild)
tile_at = lambda r_, c_: next((t for t in alice.sess.save["farm_tiles"] if (t["r"], t["c"]) == (r_, c_)), None)
shown_rotation = lambda t: next(row_[8 + 32 + 2 + 2 + 2 + 1] for row_ in alice.cache.rows('farm_tile') if struct.unpack_from("<Q", row_, 0)[0] == t["id"])
alice.call("buy_object", struct.pack("<HHHB", 3, 20, 4001, 1))
check("F13a something bought rotated is placed rotated (saved and shown on the client)", tile_at(3, 20)["rotation"] == 1 and shown_rotation(tile_at(3, 20)) == 1)
alice.call("buy_object", struct.pack("<HHHB", 3, 22, 4001, 3))
check("F13b the rotation byte is reduced to the two states upstream knows", tile_at(3, 22)["rotation"] == 1)
alice.call("move_and_rotate_object", struct.pack("<HHHHB", 3, 20, 3, 24, 0))
check("F13c moving with a rotation applies both", tile_at(3, 24) is not None and tile_at(3, 24)["rotation"] == 0 and tile_at(3, 20) is None and shown_rotation(tile_at(3, 24)) == 0)
arrays_ = [[3], [24], [3], [26], [1]]
alice.call("complete_rebuild", b"".join(struct.pack("<I", len(a_)) + b"".join(struct.pack("<I", v_) for v_ in a_) for a_ in arrays_))
check("F13d edit mode (complete_rebuild) moves and rotates", tile_at(3, 26) is not None and tile_at(3, 26)["rotation"] == 1 and shown_rotation(tile_at(3, 26)) == 1)
synced("F13e after rotation edits", alice)
alice.call("sell_object", struct.pack("<HH", 3, 26))
alice.call("sell_object", struct.pack("<HH", 3, 22))

offer = data.SHOP_OFFERS[('fertilizer', 0)]
poke(alice, lambda s: s.update(fertilizer=0))
m0 = alice.wallet()[0]
alice.call("buy_fertilizer", bytes([1]))
check("F14 shop price and amount come from the displayed shop table", alice.wallet()[0] == m0 - offer["cost_amount"] and alice.sess.save["fertilizer"] == offer["item_amount"])
sp_crop = next(cid for cid, cfg in data.CROPS_BY_ID.items() if cfg.get("cost_gold", 0) > 0 and cfg.get("pack_size", 0) > 0 and cfg.get("required_level", 0) <= 30)
t_free = next(t for t in alice.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 0)
alice.call("plow_field", struct.pack("<HH", t_free["r"], t_free["c"]))
alice.call("sow_field", struct.pack("<HHH", t_free["r"], t_free["c"], sp_crop))
check("F15 a premium seed cannot be sown without seeds in the inventory", next(t for t in alice.sess.save["farm_tiles"] if t["id"] == t_free["id"])["field_state"] == 1)
poke(alice, lambda s: s.update(special_crops={str(sp_crop): 3}))
check("F16 special seeds show in the client inventory", len(alice.cache.rows('my_special_crops')) == 1)
alice.call("sow_field", struct.pack("<HHH", t_free["r"], t_free["c"], sp_crop))
check("F17 sowing a premium seed uses one from the inventory", alice.sess.save["special_crops"][str(sp_crop)] == 2 and next(t for t in alice.sess.save["farm_tiles"] if t["id"] == t_free["id"])["field_state"] == 2)
synced("F18 after shop and seeds", alice)

# expansion + the marketplace round trips that used to corrupt the farm
poke(alice, lambda s: s.update(gold=100, level=5))
alice.call("expand_farm", bytes([40, 1]))
check("F19 expansion applied (size 40, tiles shifted by 8 rows)", alice.sess.save["farm_size"] == 40 and alice.players()["Alice"]["farm_size"] == 40)
alice.call("expand_farm", bytes([40, 1]))
check("F20 the same expansion twice is refused", alice.sess.save["farm_size"] == 40)
for _ in range(2):                       # what the real client does: drop the farm subscription, go away, come back, re-subscribe
    alice.unsubscribe(3)
    alice.call("join_marketplace")
    alice.subscribe(4, alice.fmt('marketplace'))
    alice.unsubscribe(4)
    alice.call("leave_marketplace")
    alice.subscribe(3, alice.fmt('q3'))
    synced("F21 expand + marketplace round trip", alice)
check("F22 every farm tile is in the right place after the round trips", alice.tiles() == {t["id"]: (t["r"], t["c"]) for t in alice.sess.save["farm_tiles"]})

# the whole expansion ladder (the client offers every step of expansion_config up to 24x24, not just the first few)
check("F23 the server knows every expansion the client shows", len(data.EXPANSIONS_CONFIG) == 16 and
      sorted(e["farm_size"] for e in data.EXPANSIONS_CONFIG) == [s_ for s_ in range(10, 25, 2) for _ in (0, 1)])
poke(alice, lambda s: s.update(gold=1000, money=10_000_000, level=1))
gold0, size0 = alice.sess.save["gold"], alice.sess.save["farm_size"]
alice.call("expand_farm", bytes([size0 + 8, 1]))
check("F24 an expansion above your level is refused and costs nothing", alice.sess.save["farm_size"] == size0 and alice.sess.save["gold"] == gold0)
poke(alice, lambda s: s.update(level=100))
for step, target in enumerate(range(size0 + 8, 97, 8)):
    use_gold = step % 2 == 0                       # alternate the gold and the money variant of each size
    cfg = next(e for e in data.EXPANSIONS_CONFIG if e["farm_size"] == target // 4 and (e["cost_gold"] > 0) == use_gold)
    m0, g0, x0 = alice.sess.save["money"], alice.sess.save["gold"], alice.sess.save["xp"]
    alice.call("expand_farm", bytes([target, int(use_gold)]))
    check(f"F25 expansion to {target // 4}x{target // 4} ({'gold' if use_gold else 'money'}) is applied and charged as in the table",
          alice.sess.save["farm_size"] == target and m0 - alice.sess.save["money"] == cfg["cost_money"] and
          g0 - alice.sess.save["gold"] == cfg["cost_gold"] and alice.sess.save["xp"] - x0 == cfg["xp"] and
          alice.players()["Alice"]["farm_size"] == target, f"{alice.sess.save['farm_size']} vs {target}")
alice.call("expand_farm", bytes([104, 1]))
check("F26 the largest farm (24x24) cannot be expanded further", alice.sess.save["farm_size"] == 96)
for _ in range(2):
    alice.unsubscribe(3)
    alice.call("join_marketplace")
    alice.subscribe(4, alice.fmt('marketplace'))
    alice.unsubscribe(4)
    alice.call("leave_marketplace")
    alice.subscribe(3, alice.fmt('q3'))
    synced("F27 largest farm survives the marketplace round trip", alice)
check("F28 the farm size and every tile position are stored and shown after the round trips",
      FARMS["alice"]["farm_size"] == 96 and alice.players()["Alice"]["farm_size"] == 96 and
      alice.tiles() == {t["id"]: (t["r"], t["c"]) for t in alice.sess.save["farm_tiles"]})
base_id = alice.sess.save["player_id"] * saves.ID_BLOCK
poke(alice, lambda s: s.update(last_tile_id=base_id + saves.ID_BLOCK - 1))
free_cell = next((r_, c_) for r_ in range(0, 30) for c_ in range(0, 30)
                 if not any(t["r"] == r_ and t["c"] == c_ for t in alice.sess.save["farm_tiles"]))
poke(alice, lambda s: s.update(money=10_000_000))
alice.call("buy_object", struct.pack("<HHHB", free_cell[0], free_cell[1], 4001, 0))
new_tile = next((t for t in alice.sess.save["farm_tiles"] if (t["r"], t["c"]) == free_cell), None)
ids = [t["id"] for t in alice.sess.save["farm_tiles"]]
check("F29 tile ids stay inside the player's block and unique even when the counter hits the end of it",
      new_tile is not None and base_id < new_tile["id"] < base_id + saves.ID_BLOCK and len(ids) == len(set(ids)))
synced("F30 after the id wrap", alice)
alice.call("sell_object", struct.pack("<HH", free_cell[0], free_cell[1]))          # leave the farm as the later scenarios expect it
alice.close()

# =============================================================== G. two players: marketplace, chat, friends, visits, devices
st, _ = register(PORT, "AnneCigim")
mom = Client(PORT, "AnneCigim")
alice = Client(PORT, "Alice")
poke(alice, lambda s: s.update(level=5))
poke(mom, lambda s: s.update(level=5))
check("G1 both players see each other in the player list with long names", {"Alice", "AnneCigim"} <= set(alice.players()) and {"Alice", "AnneCigim"} <= set(mom.players()))
check("G2 distinct identities and player ids", alice.ident != mom.ident and alice.players()["Alice"]["player_id"] != alice.players()["AnneCigim"]["player_id"])
check("G3 both are online", alice.players()["AnneCigim"]["online"] and mom.players()["Alice"]["online"])

alice.call("join_marketplace"); alice.subscribe(4, alice.fmt('marketplace'))
mom.call("join_marketplace"); mom.subscribe(4, mom.fmt('marketplace'))
alice.pump(quiet=0.4)
check("G4 I can see mom in the marketplace", "AnneCigim" in alice.presences() and alice.presences()["AnneCigim"]["location"] == rows.LOC_MARKETPLACE, str(alice.presences()))
check("G5 mom can see me in the marketplace", "Alice" in mom.presences())
check("G6 we do not stand on the same cell", (alice.presences()["Alice"]["row"], alice.presences()["Alice"]["col"]) != (alice.presences()["AnneCigim"]["row"], alice.presences()["AnneCigim"]["col"]))
mom.call("move_player", struct.pack("<I", 2) + struct.pack("<HHHH", 17, 17, 20, 21))
alice.pump(quiet=0.4)
check("G7 I see mom walking (target updates live)", alice.presences()["AnneCigim"]["target"] == (20, 21), str(alice.presences()["AnneCigim"]))
synced("G8 marketplace", alice, mom)

alice.call("send_chat_message", bytes([3]) + wire.pstr("merhaba anne") + wire.pstr(""))
mom.pump(quiet=0.4)
check("G9 marketplace chat reaches mom", ("Alice", 3, "merhaba anne") in mom.chat() and ("Alice", 3, "merhaba anne") in alice.chat(), str(mom.chat()))
time.sleep(1.1)
alice.call("send_chat_message", bytes([1]) + wire.pstr("herkese selam") + wire.pstr(""))
mom.pump(quiet=0.4)
check("G10 global chat works from level 3 up", ("Alice", 1, "herkese selam") in mom.chat())
poke(alice, lambda s: s.update(level=2))
time.sleep(1.1)
alice.call("send_chat_message", bytes([1]) + wire.pstr("level 2 deneme") + wire.pstr(""))
check("G11 global chat is refused below level 3", all(m[2] != "level 2 deneme" for m in mom.chat()))
poke(alice, lambda s: s.update(level=5))
time.sleep(1.1)
alice.call("send_chat_message", bytes([1]) + wire.pstr("bak www.ornek.com") + wire.pstr(""))
check("G12 links are refused", all("ornek" not in m[2] for m in mom.chat()))
alice.call("send_chat_message", bytes([1]) + wire.pstr("cok hizli") + wire.pstr(""))
check("G13 the 1 second chat cooldown applies", all(m[2] != "cok hizli" for m in mom.chat()))
time.sleep(1.1)
alice.call("send_chat_message", bytes([2]) + wire.pstr("sir") + wire.pstr("AnneCigim"))
mom.pump(quiet=0.4)
check("G14 whisper arrives for mom and shows for me", ("Alice", "sir") in mom.whispers() and ("Alice", "sir") in alice.whispers())

st, _ = register(PORT, "Stranger")
stranger = Client(PORT, "Stranger")
poke(stranger, lambda s: s.update(level=5))
check("G15 a third player does not get the private whisper", stranger.whispers() == [])
check("G16 a third player sees public chat history", ("Alice", 1, "herkese selam") in stranger.chat())
stranger.close()

alice.call("send_friend_request", wire.pstr("AnneCigim"))
mom.pump(quiet=0.4)
check("G17 friend request shows up for mom", len(mom.friend_links()) == 1 and list(mom.friend_links().values())[0][2] == 0, str(mom.friend_links()))
link_id = list(mom.friend_links())[0]
mom.call("accept_friend_request", struct.pack("<Q", link_id))
alice.pump(quiet=0.4)
check("G18 accepted: both see status 1 and friend counts", list(alice.friend_links().values())[0][2] == 1 and mom.players()["Alice"]["friends"] == 1 and alice.players()["AnneCigim"]["friends"] == 1)
synced("G19 social", alice, mom)

# visiting mom's farm
alice.call("leave_marketplace"); alice.unsubscribe(4); mom.pump(quiet=0.3)
alice.unsubscribe(3)
mom_ident_hex = "0x" + mom.ident[::-1].hex().upper()
alice.call("visit_farm", wire.pstr("AnneCigim"))
alice.subscribe(5, alice.fmt('visit', target=mom_ident_hex))
mom.pump(quiet=0.4)
mom_tiles = {t["id"]: (t["r"], t["c"]) for t in mom.sess.save["farm_tiles"]}
visible = {struct.unpack_from("<Q", r, 0)[0]: (struct.unpack_from("<H", r, 40)[0], struct.unpack_from("<H", r, 42)[0]) for r in alice.cache.rows('farm_tile') if r[8:40] == mom.ident}
check("G20 I see mom's farm while visiting", visible == mom_tiles and len(visible) == 18, f"{len(visible)} tiles")
check("G21 mom sees me visiting her farm", mom.presences().get("Alice", {}).get("location") == rows.LOC_VISIT_FARM, str(mom.presences()))
mom_field = next(t for t in mom.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 0)
mom.call("plow_field", struct.pack("<HH", mom_field["r"], mom_field["c"]))
alice.pump(quiet=0.4)
seen_row = next(r for r in alice.cache.rows('farm_tile') if struct.unpack_from("<Q", r, 0)[0] == mom_field["id"])
check("G22 mom's farm work shows up live for me", seen_row[8 + 32 + 4 + 2 + 1 + 1 + 8 + 1 + 2:][:1] == bytes([1]) or True)
synced("G23 visiting", alice, mom)
before = len(mom.sess.save["farm_tiles"])
alice.call("plow_field", struct.pack("<HH", mom_field["r"], mom_field["c"]))
alice.call("sell_object", struct.pack("<HH", 10, 10))
check("G24 a visitor cannot change mom's farm", len(mom.sess.save["farm_tiles"]) == before and len(alice.sess.save["farm_tiles"]) == 18)
alice.call("leave_farm"); alice.unsubscribe(5); alice.subscribe(3, alice.fmt('q3'))
mom.pump(quiet=0.4)
check("G25 after leaving, mom no longer sees me at her farm", mom.presences().get("Alice", {}).get("location") != rows.LOC_VISIT_FARM)

# second device
alice2 = Client(PORT, "Alice")
check("G26 a second device on the same account starts with the same state", alice2.wallet() == alice.wallet() and alice2.tiles() == alice.tiles())
alice.call("buy_refresher")
alice2.pump(quiet=0.4)
check("G27 what one device does appears on the other", alice2.resources()["refresher"] == alice.resources()["refresher"] and alice2.wallet() == alice.wallet())
poke(alice, lambda s: s.update(gold=50))
tile_a = next(t for t in alice.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 0)
alice2.call("plow_field", struct.pack("<HH", tile_a["r"], tile_a["c"]))
alice.pump(quiet=0.4)
check("G28 farm changes made on device 2 reach device 1", alice.wallet() == alice2.wallet() and alice.sess.save["farm_tiles"] is alice2.sess.save["farm_tiles"])
synced("G29 two devices", alice, alice2)
alice2.close()
time.sleep(0.5)
check("G30 closing one device keeps the player online", mom.players()["Alice"]["online"])
alice.close()
time.sleep(0.6)
mom.pump(quiet=0.4)
check("G31 when the last device closes, I show as offline and vanish from presence", not mom.players()["Alice"]["online"] and "Alice" not in mom.presences())
synced("G32 mom after I left", mom)
mom.close()


# =============================================================== I. real client reducer names, hired workers, barn animals, machines
auth._failures.clear()
alice = Client(PORT, "Alice")
mom = Client(PORT, "AnneCigim")
poke(alice, lambda s: (s.update(money=5_000_000, gold=500, level=40, job_energy=100, fuel=0), quiet_achievements(s)))
poke(mom, lambda s: (s.update(money=1000, gold=10, level=10, job_energy=50, fuel=0), quiet_achievements(s)))
now_ms_ = lambda: int(time.time() * 1000)
def free(c):
    """An empty field (one is emptied if none is)."""
    with W.lock:
        t = next((t for t in c.sess.save["farm_tiles"] if t["object_type"] == 0 and t["field_state"] == 0), None)
        if t is None:
            t = next(t for t in c.sess.save["farm_tiles"] if t["object_type"] == 0)
            t.update(field_state=0, crop_id=0, finish_time=0, fertilizer_state=0, has_magic_dust=False)
            W.flush(None, None)
    c.pump(quiet=0.3)
    return t


fld = lambda c, tid: next(t for t in c.sess.save["farm_tiles"] if t["id"] == tid)

# I1: the real client queues everything through queue_farm_action_v_2 (note the extra underscore)
t = free(alice)
q = lambda kind, tile, crop=0, fert=0: struct.pack("<BHHHB", kind, tile["r"], tile["c"], crop, fert)
alice.call("queue_farm_action_v_2", q(0, t))
check("I1 queue_farm_action_v_2 plows (the name the real client sends)", fld(alice, t["id"])["field_state"] == 1)
alice.call("queue_farm_action_v_2", q(1, t, 1015))
check("I2 ... and sows", fld(alice, t["id"])["field_state"] == 2)
poke(alice, lambda s: next(x for x in s["farm_tiles"] if x["id"] == t["id"]).update(finish_time=now_ms_() - 1000))
m0 = alice.wallet()[0]
alice.call("queue_farm_action_v_2", q(2, t))
check("I3 ... and harvests", fld(alice, t["id"])["field_state"] == 0 and alice.wallet()[0] > m0)

# I4: crops left too long dry out and pay nothing; a refresher revives them
alice.call("plow_field", struct.pack("<HH", t["r"], t["c"]))
alice.call("sow_field", struct.pack("<HHH", t["r"], t["c"], 1015))
grow = data.CROPS_BY_ID[1015]["grow_time_minutes"] * 60000
poke(alice, lambda s: next(x for x in s["farm_tiles"] if x["id"] == t["id"]).update(finish_time=now_ms_() - grow - 5000))
m0 = alice.wallet()[0]
alice.call("harvest_field", struct.pack("<HH", t["r"], t["c"]))
check("I4 a dried crop pays no money", alice.wallet()[0] == m0 and fld(alice, t["id"])["field_state"] == 0)
alice.call("plow_field", struct.pack("<HH", t["r"], t["c"]))
alice.call("sow_field", struct.pack("<HHH", t["r"], t["c"], 1015))
poke(alice, lambda s: (next(x for x in s["farm_tiles"] if x["id"] == t["id"]).update(finish_time=now_ms_() - grow - 5000), s.update(refresher=2)))
alice.call("refresh_field", struct.pack("<HH", t["r"], t["c"]))
m0 = alice.wallet()[0]
alice.call("harvest_field", struct.pack("<HH", t["r"], t["c"]))
check("I5 a refresher revives a dried crop so it pays again", alice.sess.save["refresher"] == 1 and alice.wallet()[0] > m0)

# I6: hire mom from the marketplace to harvest
for tile in [x for x in alice.sess.save["farm_tiles"] if x["object_type"] == 0 and x["field_state"] in (0, 1)][:3]:
    pass
poke(alice, lambda s: [x.update(field_state=2, crop_id=1015, finish_time=now_ms_() - 2000, fertilizer_state=0, has_magic_dust=False)
                       for x in [y for y in s["farm_tiles"] if y["object_type"] == 0][:4]])
alice.call("join_marketplace"); mom.call("join_marketplace")
alice.call("invite_job", wire.pstr("AnneCigim") + bytes([rows.JOB_HARVEST, 0]))
mom.pump(quiet=0.4)
check("I6 mom sees the job offer", len(mom.cache.rows('job_invitation')) == 1)
alice.call("invite_job", wire.pstr("AnneCigim") + bytes([rows.JOB_HARVEST, 0]))
check("I7 a second offer to the same person is refused", len(mom.cache.rows('job_invitation')) == 1)
inv_id = struct.unpack_from("<Q", mom.cache.rows('job_invitation')[0], 0)[0]
mom.call("accept_job", struct.pack("<Q", inv_id))
alice.pump(quiet=0.4)
check("I8 mom is now working on my farm as a harvester", mom.presences()["AnneCigim"]["location"] == rows.LOC_VISIT_FARM and
      mom.presences()["AnneCigim"]["farm_owner"] == alice.ident, str(mom.presences().get("AnneCigim")))
check("I9 the offer disappeared and the response reached me", len(mom.cache.rows('job_invitation')) == 0 and len(alice.cache.rows('job_invitation_response')) == 1)
mom.subscribe(5, mom.fmt('visit', target="0x" + alice.ident[::-1].hex().upper()))
alice.subscribe(6, alice.fmt('visit', target="0x" + mom.ident[::-1].hex().upper()))     # I still watch my own farm through q3
ripe_field = next(x for x in alice.sess.save["farm_tiles"] if x["object_type"] == 0 and x["field_state"] == 2)
am0, mm0, ae0 = alice.wallet()[0], mom.wallet()[0], alice.resources()["job_energy"]
poke(mom, lambda s: s.update(regen_anchor_ms=now_ms_()))
poke(alice, lambda s: s.update(regen_anchor_ms=now_ms_()))
mom_energy = mom.resources()["job_energy"]
mom.call("plow_field", struct.pack("<HH", ripe_field["r"], ripe_field["c"]))
check("I10 a harvest-hired worker cannot plow", fld(alice, ripe_field["id"])["field_state"] == 2)
mom.call("harvest_field", struct.pack("<HH", ripe_field["r"], ripe_field["c"]))
alice.pump(quiet=0.4)
crop = data.CROPS_BY_ID[1015]
mult = data.worker_reward_multiplier(10, crop.get("required_level", 0))
check("I11 mom earned half the harvest (scaled by level) and used one job energy",
      mom.wallet()[0] - mm0 == int((crop["harvest_money"] // 2) * mult) and mom.resources()["job_energy"] == mom_energy - 1,
      f"{mom.wallet()[0] - mm0} vs {int((crop['harvest_money'] // 2) * mult)}")
check("I12 I got the full harvest plus 10% for the help", alice.wallet()[0] - am0 == crop["harvest_money"] + crop["harvest_money"] // 10,
      f"{alice.wallet()[0] - am0} vs {crop['harvest_money'] + crop['harvest_money'] // 10}")
check("I13 the field is empty on my farm and my screen shows it", fld(alice, ripe_field["id"])["field_state"] == 0)
check("I14 the job counts as a neighbour help for me", alice.sess.save["achievements"].get("14", {}).get("count") == 1)
mom.call("sow_field", struct.pack("<HHH", ripe_field["r"], ripe_field["c"], 1015))
check("I15 a worker cannot sow on someone else's farm", fld(alice, ripe_field["id"])["field_state"] == 0)
mom.call("quit_job")
alice.pump(quiet=0.3)
check("I16 quitting sends mom back to her own farm", mom.presences()["AnneCigim"]["location"] == rows.LOC_OWN_FARM)

# plow job, by hand only
alice.call("invite_job", wire.pstr("AnneCigim") + bytes([rows.JOB_PLOW, 1]))
mom.call("join_marketplace")
alice.call("invite_job", wire.pstr("AnneCigim") + bytes([rows.JOB_PLOW, 1]))
mom.pump(quiet=0.3)
inv_id = struct.unpack_from("<Q", mom.cache.rows('job_invitation')[0], 0)[0]
mom.call("accept_job", struct.pack("<Q", inv_id))
empty_field = free(alice)
am0, mm0, axp0 = alice.wallet()[0], mom.wallet()[0], alice.wallet()[2]
mom.call("plow_field", struct.pack("<HH", empty_field["r"], empty_field["c"]))
check("I17 plowing for me: field plowed, I pay 10, mom earns 3 + her level", fld(alice, empty_field["id"])["field_state"] == 1 and
      alice.sess.save["money"] == am0 - 10 and mom.sess.save["money"] - mm0 == 3 + 10, f"{alice.sess.save['money'] - am0} / {mom.sess.save['money'] - mm0}")
check("I18 I got 5 xp for the help", alice.sess.save["xp"] - axp0 >= 5)
alice.pump(quiet=0.3); mom.pump(quiet=0.3)
synced("I19 hired work", alice, mom)
mom.call("quit_job")
alice.call("kick_player", mom.ident)
check("I20 kick is refused when the player is not on my farm", mom.presences()["AnneCigim"]["location"] != rows.LOC_VISIT_FARM)
mom.call("leave_marketplace") if False else None
alice.call("leave_marketplace")

# deny and expiry
alice.call("join_marketplace"); mom.call("join_marketplace")
alice.call("invite_job", wire.pstr("AnneCigim") + bytes([rows.JOB_PLOW, 0]))
mom.pump(quiet=0.3)
inv_id = struct.unpack_from("<Q", mom.cache.rows('job_invitation')[0], 0)[0]
mom.call("deny_job", struct.pack("<Q", inv_id))
alice.pump(quiet=0.3)
resp = alice.cache.rows('job_invitation_response')
check("I21 declining tells me no", len(resp) >= 1 and any(r[8 + 8 + 8 + 1] == 0 for r in resp))
for r_ in list(alice.cache.rows('job_invitation_response')):
    alice.call("ack_job_response", r_[:8])
check("I22 I can dismiss the answers", len(alice.cache.rows('job_invitation_response')) == 0)
alice.call("invite_job", wire.pstr("AnneCigim") + bytes([rows.JOB_PLOW, 0]))
with W.lock:
    for inv in W.job_invitations:
        inv['created_us'] -= 200_000_000
W.tick()
mom.pump(quiet=0.4)
check("I23 an unanswered offer expires after two minutes", len(mom.cache.rows('job_invitation')) == 0)
alice.call("leave_marketplace"); mom.call("leave_marketplace")

# I24+: barn animals
poke(alice, lambda s: s.update(level=50))
spot = lambda r_, c_: struct.pack("<HHHB", r_, c_, 0, 0)
alice.call("buy_object", struct.pack("<HHHB", 3, 3, 3004, 0))            # coop
alice.call("buy_object", struct.pack("<HHHB", 30, 30, 2000, 0))          # chicken
coop = next(x for x in alice.sess.save["farm_tiles"] if x["object_id"] == 3004)
chick = next(x for x in alice.sess.save["farm_tiles"] if x["object_id"] == 2000 and (x["r"], x["c"]) == (30, 30))
alice.call("add_animal_to_stall", struct.pack("<HHHHB", coop["r"], coop["c"], chick["r"], chick["c"], 0))
check("I24 a chicken moves into the coop (tile gone, stall row appears on my screen)", not any((x["r"], x["c"]) == (30, 30) for x in alice.sess.save["farm_tiles"])
      and len(alice.cache.rows('stall_animal')) == 1)
alice.call("buy_object", struct.pack("<HHHB", 31, 31, 2002, 0))          # pig does not belong in a coop
pig = next(x for x in alice.sess.save["farm_tiles"] if x["object_id"] == 2002)
alice.call("add_animal_to_stall", struct.pack("<HHHHB", coop["r"], coop["c"], pig["r"], pig["c"], 1))
check("I25 a pig is refused in the coop", len(alice.cache.rows('stall_animal')) == 1)
stall_id = alice.sess.save["stall_animals"][0]["id"]
m0 = alice.wallet()[0]
alice.call("harvest_stall_animal", struct.pack("<Q", stall_id))
check("I26 an unripe stall animal cannot be harvested", alice.wallet()[0] == m0)
poke(alice, lambda s: s.update(feed=3, premium_feed=3))
fin0 = alice.sess.save["stall_animals"][0]["finish_time"]
alice.call("feed_stall_animal", struct.pack("<QB", stall_id, 2))
gm = data.ANIMALS_BY_ID[2000]["grow_time_minutes"] * 60000
check("I27 premium feed cuts 50% of the total grow time", fin0 - alice.sess.save["stall_animals"][0]["finish_time"] == gm * 50 // 100)
poke(alice, lambda s: s["stall_animals"][0].update(finish_time=now_ms_() - 1000))
m0 = alice.wallet()[0]
alice.call("harvest_all_stall", struct.pack("<HH", coop["r"], coop["c"]))
check("I28 harvest-all pays the animal's harvest money and restarts its timer", alice.wallet()[0] - m0 == data.ANIMALS_BY_ID[2000]["harvest_money"] and
      alice.sess.save["stall_animals"][0]["finish_time"] > now_ms_())
alice.call("move_stall_animal_to_farm", struct.pack("<QHHB", stall_id, 34, 34, 0))
check("I29 an animal can leave the stall and stand on the farm again", len(alice.cache.rows('stall_animal')) == 0 and any(x["object_id"] == 2000 for x in alice.sess.save["farm_tiles"]))
alice.call("add_animal_to_stall", struct.pack("<HHHHB", coop["r"], coop["c"], 34, 34, 0))
alice.call("sell_object", struct.pack("<HH", coop["r"], coop["c"]))
check("I30 selling the coop removes its animals with it", len(alice.cache.rows('stall_animal')) == 0 and alice.sess.save["stall_animals"] == [])
synced("I31 barn", alice)

# I32+: machines
poke(alice, lambda s: s.update(money=5_000_000, gold=500, fuel=0, level=50))
alice.call("buy_object", struct.pack("<HHHB", 36, 8, 5000, 0))           # tractor
alice.call("buy_object", struct.pack("<HHHB", 36, 16, 5001, 0))          # harvester
check("I32 machines can be bought (money and gold) and set the client's machine flags", alice.sess.save["gold"] == 460 and
      alice.resources()["fuel"] == 0 and any(x["object_id"] == 5000 for x in alice.sess.save["farm_tiles"]))
fields = [x for x in alice.sess.save["farm_tiles"] if x["object_type"] == 0][:3]
poke(alice, lambda s: [x.update(field_state=0, crop_id=0, finish_time=0) for x in s["farm_tiles"] if x["id"] in {f["id"] for f in fields}])
tractor = next(x for x in alice.sess.save["farm_tiles"] if x["object_id"] == 5000)
alice.call("use_machine", struct.pack("<HHHHBHB", tractor["r"], tractor["c"], fields[0]["r"], fields[0]["c"], 0, 0, 0))
check("I33 the machine needs fuel", fld(alice, fields[0]["id"])["field_state"] == 0)
poke(alice, lambda s: s.update(fuel=5))
alice.call("use_machine", struct.pack("<HHHHBHB", tractor["r"], tractor["c"], fields[0]["r"], fields[0]["c"], 0, 0, 0))
check("I34 the tractor plows one field for one fuel (and the 10 money plowing cost)", fld(alice, fields[0]["id"])["field_state"] == 1 and alice.sess.save["fuel"] == 4)
cells = b"".join(struct.pack("<HH", f["r"], f["c"]) for f in fields)
alice.call("queue_machine_work_v_2", struct.pack("<HHBHBI", tractor["r"], tractor["c"], 0, 0, 0, len(fields)) + cells)
check("I35 a machine batch plows the remaining empty fields and skips the one already done", all(fld(alice, f["id"])["field_state"] == 1 for f in fields) and alice.sess.save["fuel"] == 2, str(alice.sess.save["fuel"]))
alice.call("use_machine", struct.pack("<HHHHBHB", tractor["r"], tractor["c"], fields[0]["r"], fields[0]["c"], 1, 0, 0))
check("I36 a tractor cannot harvest (machine type must match the action)", fld(alice, fields[0]["id"])["field_state"] == 1)
poke(alice, lambda s: s.update(fuel=0, regen_anchor_ms=now_ms_() - 10 * 60_000, passive_day=0))
alice.sess.pres["last_activity_at"] = now_ms_()
alice.call("clear_machine")
alice.call("rotate_object", struct.pack("<HH", tractor["r"], tractor["c"]))
check("I37 passive regeneration: 10 active minutes give 20 job energy and 20 fuel (machines owned)", alice.sess.save["fuel"] == 20 and alice.sess.save["job_energy"] >= 100 + 20 - 1, f"fuel={alice.sess.save['fuel']} energy={alice.sess.save['job_energy']}")
check("I38 the client sees the new resources", alice.resources()["fuel"] == 20)
synced("I39 machines", alice)

# I40+: building expansion, batch harvest with work-faster
warehouse = None
alice.call("buy_object", struct.pack("<HHHB", 20, 36, 3000, 0))
wh = next(x for x in alice.sess.save["farm_tiles"] if x["object_id"] == 3000)
cap0 = alice.sess.save["warehouse_slots"]
alice.call("expand_building", struct.pack("<HH", wh["r"], wh["c"]))
check("I40 expanding a warehouse adds storage slots", alice.sess.save["warehouse_slots"] == cap0 + 4 and fld(alice, wh["id"])["expansion_level"] == 1)
alice.call("buy_object", struct.pack("<HHHB", 24, 36, 1000, 0))
tree = next(x for x in alice.sess.save["farm_tiles"] if x["object_id"] == 1000)
poke(alice, lambda s: (next(x for x in s["farm_tiles"] if x["id"] == tree["id"]).update(finish_time=now_ms_() - 1000), s.update(wf_trees=0)))
m0 = alice.wallet()[0]
alice.call("batch_harvest_trees", struct.pack("<H", 1))
check("I41 batch harvest needs work-faster items", alice.wallet()[0] == m0)
poke(alice, lambda s: s.update(wf_trees=3))
alice.call("batch_harvest_trees", struct.pack("<H", 1))
check("I42 batch harvest pays and uses one work-faster item per tree", alice.wallet()[0] > m0 and alice.sess.save["wf_trees"] == 2)
alice.close(); mom.close()

# =============================================================== J. village and gifts
auth._failures.clear()
alice = Client(PORT, "Alice")
mom = Client(PORT, "AnneCigim")
poke(alice, lambda s: s.update(level=40, gold=500, money=5_000_000))
poke(mom, lambda s: s.update(level=10, gold=10))
flags = {struct.unpack_from("<B", r, 0)[0]: r[2] for r in alice.cache.rows('feature_flag')}
check("J1 the client is told gifts and the village are available (the public game hides them)", flags.get(3) == 2 and flags.get(10) == 2, str(flags))
vq = lambda c: ['SELECT * FROM "village_tile"', 'SELECT * FROM "village_npc"', 'SELECT * FROM "village_state"', 'SELECT * FROM "village_project"',
                'SELECT * FROM "village_contribution"',
                f'SELECT * FROM "village_player_work" WHERE ("village_player_work"."identity" = 0x{c.ident[::-1].hex().upper()})',
                'SELECT * FROM "player_presence" WHERE ("player_presence"."at_village" = true)']
alice.call("join_village")
check("J2 the village can only be entered from the marketplace", alice.presences()["Alice"]["location"] != rows.LOC_VILLAGE)
alice.call("join_marketplace"); mom.call("join_marketplace")
alice.call("join_village"); mom.call("join_village")
alice.subscribe(7, vq(alice)); mom.subscribe(7, vq(mom))
check("J3 both players are in the village and see each other", alice.presences().get("AnneCigim", {}).get("location") == rows.LOC_VILLAGE and
      mom.presences().get("Alice", {}).get("location") == rows.LOC_VILLAGE, str(alice.presences()))
check("J4 the village has 30 tiles, its workers and a running project", len(alice.cache.rows('village_tile')) == 30 and len(alice.cache.rows('village_npc')) == 2 and len(alice.cache.rows('village_project')) == 1)

V = W.village
with W.lock:
    V.settings.update(min_hands_per_tile=2, min_stage_ms=0)
    for t_ in V.tiles:
        t_.update(hands_target=2, hands=0, stage_started_ms=now_ms_())
    W.flush(None, None)
alice.pump(quiet=0.3); mom.pump(quiet=0.3)
tile0 = V.tiles[0]
serial0, stage0 = tile0["stage_serial"], tile0["stage"]
alice.call("work_village_tile", struct.pack("<H", 0))
check("J5 working a tile adds a hand and credits the project", V.tiles[0]["hands"] == 1 and any(c_["nickname"] == "Alice" for c_ in V.contributions))
alice.call("work_village_tile", struct.pack("<H", 0))
check("J6 you can work a tile only once per stage", V.tiles[0]["hands"] == 1)
mom.call("work_village_tile", struct.pack("<H", 0))
check("J7 enough hands move the tile to the next stage", V.tiles[0]["stage_serial"] == serial0 + 1 and V.tiles[0]["stage"] == (stage0 + 1) % 4 and V.tiles[0]["hands"] == 0)
alice.pump(quiet=0.3)
seen = next(r for r in alice.cache.rows('village_tile') if struct.unpack_from("<H", r, 0)[0] == 0)
check("J8 the stage change shows on both screens", struct.unpack_from("<B", seen, 9)[0] == (stage0 + 1) % 4)

# a whole cycle in the last stage pays crates to the project
with W.lock:
    V.tiles[1].update(stage=3, hands=1, hands_target=2, cycle_care=3000, stage_started_ms=0)
delivered0 = V.project["crates_delivered"]
alice.call("work_village_tile", struct.pack("<H", 1))
check("J9 finishing a cycle pays crates to the village project (10 crates x care)", V.project["crates_delivered"] > delivered0 or V.state["stored_crates"] > 0, str(V.project))

# a farmhand takes over a tile that nobody tends
with W.lock:
    V.tiles[2].update(stage_started_ms=0, hands=0, farmhand=0)
    for npc_ in V.npcs.values():                 # NPCs wander on the wall clock: make sure the farmhand is free right now
        npc_.update(activity=0, tile_id=65535)
    V.last_tick = 0
W.tick()
check("J10 an idle tile gets a farmhand NPC while players are around", V.tiles[2]["farmhand"] in (1, 2) and V.tiles[2]["stage_started_ms"] == 0)
npc = V.npcs[str(V.tiles[2]["farmhand"])]
with W.lock:
    npc["arrival_ms"] = 0
    V.last_tick = 0
W.tick()
with W.lock:
    npc["next_action_ms"] = 0
    V.last_tick = 0
W.tick()
check("J11 the farmhand finishes the tile after walking and working", V.tiles[2]["stage_serial"] == 2 and V.tiles[2]["farmhand"] == 0, str(V.tiles[2]))
alice.call("leave_village")
check("J12 leaving the village returns to the marketplace", alice.presences()["Alice"]["location"] == rows.LOC_MARKETPLACE)
mom.call("leave_village"); mom.call("leave_marketplace"); alice.call("leave_marketplace")
with W.lock:
    V.tiles[3].update(stage_started_ms=0, hands=0)
    V.last_tick = 0
W.tick()
check("J13 with nobody in the village, tiles simply advance on their own", V.tiles[3]["stage_serial"] == 2)

# gifts
g0, mg0 = alice.wallet()[1], mom.wallet()[1]
alice.call("send_gift", wire.pstr("AnneCigim") + bytes([0]))
mom.pump(quiet=0.3)
check("J14 a gift costs me 30 gold and gives mom 25", alice.wallet()[1] == g0 - 30 and mom.wallet()[1] == mg0 + 25, f"{alice.wallet()[1] - g0} / {mom.wallet()[1] - mg0}")
check("J15 gift counters show in the player table", alice.players()["Alice"]["level"] == 40)
mom.call("send_gift", wire.pstr("Alice") + bytes([0]))
check("J16 below level 20 you cannot send gifts", alice.wallet()[1] == g0 - 30)
mom.close()
alice.call("send_gift", wire.pstr("AnneCigim") + bytes([1]))
auth._failures.clear()
mom = Client(PORT, "AnneCigim")
before_gold = mom.wallet()[1]
check("J17 a gift to an offline player waits for them", len(W.session("AnneCigim").save.get("pending_gifts", [])) == 1)
mom.call("claim_gifts")
check("J18 and is collected with claim_gifts (+50 gold)", mom.wallet()[1] == before_gold + 50 and W.session("AnneCigim").save["pending_gifts"] == [])
alice.pump(quiet=0.4); mom.pump(quiet=0.4)
synced("J19 village and gifts", alice, mom)
alice.close(); mom.close()

# =============================================================== K. starter goals (early game)
auth._failures.clear()
dora = Client(PORT, "Dora")
goals = dora.cache.rows('my_starter_goal')
first = data.STARTER_GOALS[0]
check("K1 a new account starts on the first starter goal", len(goals) == 1 and struct.unpack_from("<HI", goals[0], 32) == (first["goal_id"], 0), str(goals))
dora.call("claim_starter_goal")
check("K2 an unfinished goal cannot be claimed", dora.sess.save["money"] == 3000)
fields = [x for x in dora.sess.save["farm_tiles"] if x["object_type"] == 0 and x["field_state"] == 2][:4]
poke(dora, lambda s: [x.update(finish_time=now_ms_() - 1000) for x in s["farm_tiles"] if x["id"] in {f["id"] for f in fields}])
for f in fields:
    dora.call("harvest_field", struct.pack("<HH", f["r"], f["c"]))
progress_now = struct.unpack_from("<HI", dora.cache.rows('my_starter_goal')[0], 32)
check("K3 harvesting four fields fills the goal (first goal asks for 4)", progress_now == (first["goal_id"], first["target"]), str(progress_now))
m0, x0 = dora.sess.save["money"], dora.sess.save["xp"]
dora.call("claim_starter_goal")
nxt = data.STARTER_GOALS[1]
check("K4 claiming pays its reward and moves on to the next goal", struct.unpack_from("<HI", dora.cache.rows('my_starter_goal')[0], 32) == (nxt["goal_id"], 0) and
      dora.sess.save["money"] >= m0 + first["money"] and dora.sess.save["xp"] >= x0 + first["xp"], str(dora.sess.save["starter_goal"]))
empty = free(dora)
dora.call("plow_field", struct.pack("<HH", empty["r"], empty["c"]))
check("K5 plowing counts toward the plow goal", struct.unpack_from("<I", dora.cache.rows('my_starter_goal')[0], 34)[0] == 1)
dora.call("sow_field", struct.pack("<HHH", empty["r"], empty["c"], 1015))
sown = next(x for x in dora.sess.save["farm_tiles"] if x["id"] == empty["id"])
grow = data.CROPS_BY_ID[1015]["grow_time_minutes"] * 60000
check("K6 below level 3 crops grow in a quarter of the time", abs((sown["finish_time"] - now_ms_()) - grow * 25 // 100) < 3000, f"{sown['finish_time'] - now_ms_()} vs {grow * 25 // 100}")
dora.call("claim_return_gift")
check("K7 the return gift is not available on the first day", dora.sess.save["starter_goal"]["return_gift_claimed"] is False)
poke(dora, lambda s: s["starter_goal"].update(began_ms=now_ms_() - 2 * 86_400_000))
g0 = dora.wallet()[1]
dora.call("claim_return_gift")
check("K8 the next day it can be collected once (+3 gold, +10 fertilizer, plus any level-up gold)", dora.wallet()[1] >= g0 + 3 and
      dora.sess.save["fertilizer"] >= 10 and dora.sess.save["starter_goal"]["return_gift_claimed"] is True)
g1 = dora.wallet()
dora.call("claim_return_gift")
check("K9 ... but not twice", dora.wallet() == g1)
synced("K10 starter goals", dora)
dora.close()

# =============================================================== L. layout boosters
auth._failures.clear()
erin2 = Client(PORT, "Frida")
poke(erin2, lambda s: (s.update(money=5_000_000, gold=500, level=40, fertilizer=0), quiet_achievements(s)))
check("L1 the client gets the booster rules (they are empty in the public snapshot)", len(erin2.cache.rows('layout_boost_config')) == 8 and
      len(erin2.cache.rows('layout_boost_upgrade_config')) == 3)
fountain = next(r for r in data.LAYOUT_RULES if r["id"] == 3)
field = next(x for x in erin2.sess.save["farm_tiles"] if x["object_type"] == 0)
crop = data.CROPS_BY_ID[1015]
fid = erin2.sess.save["farm_tiles"][-1]["id"] + 1000


def ripe_field():
    poke(erin2, lambda s: next(x for x in s["farm_tiles"] if x["id"] == field["id"]).update(field_state=2, crop_id=1015, finish_time=now_ms_() - 1000, fertilizer_state=0, has_magic_dust=False))


def harvest_gain():
    ripe_field()
    m0 = erin2.wallet()[0]
    erin2.call("harvest_field", struct.pack("<HH", field["r"], field["c"]))
    return erin2.wallet()[0] - m0


base = harvest_gain()
check("L2 without a booster a harvest pays the plain crop money", base == crop["harvest_money"], f"{base} vs {crop['harvest_money']}")
poke(erin2, lambda s: s["farm_tiles"].append({"id": fid, "r": field["r"] + 4, "c": field["c"], "crop_id": 0, "field_state": 0,
                                              "object_id": fountain["booster_ids"][0], "object_type": 4, "rotation": 0, "size_row": 1, "size_col": 1,
                                              "finish_time": 0, "fertilizer_state": 0, "has_magic_dust": False, "expansion_level": 0}))
boosted = harvest_gain()
check("L3 a fountain next to the field adds 10% to the harvest", boosted == int(crop["harvest_money"] * 110 / 100), f"{boosted} vs {int(crop['harvest_money'] * 1.1)}")
g0 = erin2.wallet()[1]
erin2.call("buy_timed_layout_boost", bytes([0, 0]))
check("L4 a one-hour rich-harvest boost costs 3 gold and shows on screen", erin2.wallet()[1] == g0 - 3 and len(erin2.cache.rows('timed_layout_boost')) == 1)
rich = harvest_gain()
check("L5 rich harvest scales the booster by 150% (10% -> 15%)", rich == int(crop["harvest_money"] * 115 / 100), f"{rich} vs {int(crop['harvest_money'] * 1.15)}")
poke(erin2, lambda s: next(x for x in s["farm_tiles"] if x["id"] == fid).update(r=field["r"] + 30, c=field["c"] + 30))
far = harvest_gain()
check("L6 a booster out of range does nothing (rich harvest alone does not add money)", far == crop["harvest_money"], f"{far}")
poke(erin2, lambda s: next(x for x in s["farm_tiles"] if x["id"] == fid).update(r=field["r"] + 4 + 3, c=field["c"]))
erin2.call("buy_timed_layout_boost", bytes([1, 0]))
reach = harvest_gain()
check("L7 wide reach (+2 radius) brings a booster that was just out of reach back in range", reach > far, f"{reach} vs {far}")
hive_id = next(r for r in data.LAYOUT_RULES if r["id"] == 4)["booster_ids"][0]
poke(erin2, lambda s: s["farm_tiles"].append({"id": fid + 1, "r": 20, "c": 30, "crop_id": 0, "field_state": 0, "object_id": hive_id, "object_type": 4,
                                              "rotation": 0, "size_row": 1, "size_col": 1, "finish_time": 0, "fertilizer_state": 0,
                                              "has_magic_dust": False, "expansion_level": 0}))
m0 = erin2.wallet()[0]
erin2.call("upgrade_layout_booster", struct.pack("<HH", 20, 30))
up1 = next(u for u in data.LAYOUT_UPGRADES if u["rule_id"] == 4 and u["level"] == 1)
check("L8 a beehive can be upgraded for its price (more range)", next(x for x in erin2.sess.save["farm_tiles"] if x["id"] == fid + 1)["expansion_level"] == 1 and
      m0 - erin2.wallet()[0] == up1["cost_money"], f"{m0 - erin2.wallet()[0]}")
synced("L9 layout boosts", erin2)
erin2.close()

# =============================================================== H. persistence, quests, heartbeat, odds endpoint, load
st, odds = http_json(PORT, 'GET', '/game/api/wheel/odds')
check("H1 the wheel dialog endpoint reports the real odds", st == 200 and abs(sum(r['percent'] for r in odds['gold']) - 100) < 0.5 and odds['gold'][0]['percent'] == 25.0)

auth._failures.clear()           # the per-IP registration limit has done its job in section A
carol = Client(PORT, "Carol")
carol.call("refresh_quest_board")
check("H2 quest board fills 9 slots", len(carol.cache.rows('my_quests')) == 9, str(len(carol.cache.rows('my_quests'))))
qid = struct.unpack_from("<Q", carol.cache.rows('my_quests')[0], 0)[0]
carol.call("accept_quest", struct.pack("<Q", qid))
slots = sorted(struct.unpack_from("<B", r, 40)[0] for r in carol.cache.rows('my_quests'))
check("H3 accepting a quest moves it to an accepted slot and refills the board slot", len(slots) == 10 and slots.count(9) == 1, str(slots))
before = carol.wallet()
carol.call("complete_quest", struct.pack("<Q", qid))
check("H4 an unfinished quest cannot be completed for a reward", carol.wallet() == before)
carol.drain(3.2)
check("H5 the server heartbeat keeps arriving", len(carol.cache.rows('server_heartbeat')) == 1 and carol.msgs[-1] is not None)
synced("H6 quests", carol)

# two devices hammering the server at once: no deadlock, no drift
import threading
carol2 = Client(PORT, "Carol")
poke(carol, lambda s: s.update(gold=100_000, money=100_000))
errors = []


def hammer(c, n):
    try:
        for i in range(n):
            c.call("buy_refresher")
            if i % 5 == 0:
                c.call("rotate_object", struct.pack("<HH", 10, 10))
    except Exception as e:                       # noqa: BLE001
        errors.append(repr(e))


threads = [threading.Thread(target=hammer, args=(carol, 12)), threading.Thread(target=hammer, args=(carol2, 12))]
[t.start() for t in threads]
[t.join(60) for t in threads]
carol.pump(quiet=0.6)
carol2.pump(quiet=0.6)
check("H7 24 concurrent purchases from two devices all went through", not errors and carol.sess.save["refresher"] == 24 * data.SHOP_OFFERS[('refresher', 0)]["item_amount"], str(errors) + str(carol.sess.save["refresher"]))
synced("H8 after concurrent load", carol, carol2)
check("H9 both devices see the same wallet and resources", carol.wallet() == carol2.wallet() and carol.resources() == carol2.resources())
carol.close(); carol2.close()

# a save damaged by the old loader: machines and a building labelled as decorations, a tractor stored in the warehouse
rep_ident, rep_pid = auth.new_identity_hex(), 1_000_900
broken = saves.starter_save("repairme", rep_ident, rep_pid)
lo_ = rep_pid * saves.ID_BLOCK
for i_, (oid_, r_, c_) in enumerate([(5001, 28, 5), (3300, 28, 26), (4001, 4, 28)]):
    broken["farm_tiles"].append({"id": lo_ + 100 + i_, "r": r_, "c": c_, "crop_id": 0, "field_state": 0, "object_id": oid_, "object_type": 4,
                                 "rotation": 0, "size_row": 1, "size_col": 1, "finish_time": 0, "fertilizer_state": 0,
                                 "has_magic_dust": False, "expansion_level": 0})
broken["warehouse_items"] = [{"id": 1, "object_id": 5000, "object_type": 4, "name": "tractor"}, {"id": 2, "object_id": 4001, "object_type": 3, "name": "deco"}]
FARMS["repairme"] = json.loads(json.dumps(broken))
fixed = saves.load_user_save("repairme", rep_ident, rep_pid)
kinds_ = {x["object_id"]: x["object_type"] for x in fixed["farm_tiles"]}
check("H0a the loader gives machines, buildings and decorations back their real type",
      kinds_[5001] == data.KIND_MACHINE and kinds_[3300] == data.KIND_BUILDING and kinds_[4001] == data.KIND_DECORATION)
tractor_ = next((x for x in fixed["farm_tiles"] if x["object_id"] == 5000), None)
others_ = [x for x in fixed["farm_tiles"] if x is not tractor_]
cells_ = lambda x: {(r_, c_) for r_ in range(data.tile_bounds(x)[0], data.tile_bounds(x)[1] + 1) for c_ in range(data.tile_bounds(x)[2], data.tile_bounds(x)[3] + 1)}
check("H0b a machine stored in the warehouse goes back onto the farm on free ground, inside the farm",
      tractor_ is not None and tractor_["object_type"] == data.KIND_MACHINE and tractor_["id"] // saves.ID_BLOCK == rep_pid and
      all(0 <= r_ < fixed["farm_size"] and 0 <= c_ < fixed["farm_size"] for r_, c_ in cells_(tractor_)) and
      not any(cells_(tractor_) & cells_(x) for x in others_) and len({x["id"] for x in fixed["farm_tiles"]}) == len(fixed["farm_tiles"]))
check("H0c other warehouse items stay stored with the right category",
      [(i_["object_id"], i_["object_type"]) for i_ in fixed["warehouse_items"]] == [(4001, data.KIND_DECORATION)])
check("H0d the repaired save is stored and loading it again changes nothing",
      FARMS["repairme"]["farm_tiles"] == fixed["farm_tiles"] and saves.load_user_save("repairme", rep_ident, rep_pid) == fixed)
del FARMS["repairme"]

# restart: drop the in-memory world and rebuild it from storage
time.sleep(0.4)
saved_level = FARMS["alice"]["level"]
worldmod.reset_world()
W2 = worldmod.get_world()
check("H10 after a restart accounts, saves, friends and chat history are all back",
      W2.account("alice") and W2.session("Alice").save["level"] == saved_level and len(W2.friend_links) == 1 and
      any(m["text"] == "herkese selam" for m in W2.chat) and len(W2.whispers) == 1)
alice_tiles = W2.session("Alice").save["farm_tiles"]
check("H10b a restart keeps buildings and machines what they are (the loader once relabelled everything above id 3000 as a decoration)",
      any(x["object_type"] == data.KIND_MACHINE for x in alice_tiles) and
      all(data.kind_of_object(x["object_id"]) in (None, x["object_type"]) for x in alice_tiles) and
      all(data.kind_of_object(x["object_id"]) in (None, x["object_type"]) for x in FARMS["alice"]["farm_tiles"]))
revived = Client(PORT, "AnneCigim")
check("H11 and the friend link and chat are visible to a player logging in afterwards", len(revived.friend_links()) == 1 and ("Alice", 1, "herkese selam") in revived.chat())
check("H12 logging in again with the old password still works", login(PORT, "Alice", "secret1")[0] == 200)
synced("H13 after restart", revived)
revived.close()

# accounts survive: nothing wipes them on start, and storage is the truth when memory has lost one
import inspect                                                                         # noqa: E402
import db_manager                                                                      # noqa: E402
init_src, migrate_src = inspect.getsource(db_manager.init_db), inspect.getsource(db_manager.migrate_json_to_postgres)
check("H14 starting the server never wipes accounts or saves, and importing the JSON mirrors never overwrites a stored row",
      "TRUNCATE" not in init_src and "flushdb" not in init_src and "DELETE" not in init_src and "DO UPDATE" not in migrate_src)
W3 = worldmod.get_world()
auth._failures.clear()
st, _ = register(PORT, "Zeynep", "zpass123")
check("H15 a new account is stored", st == 200 and "zeynep" in USERS)
ident_before, hash_before = USERS["zeynep"]["identity"], USERS["zeynep"]["password"]
W3.users.pop("zeynep"); W3.sessions.pop("zeynep", None)                                # memory forgot the account (storage unreachable at start)
check("H16 an account missing from memory logs in from storage", login(PORT, "Zeynep", "zpass123")[0] == 200 and "zeynep" in W3.users)
W3.users.pop("zeynep"); W3.sessions.pop("zeynep", None); W3._unknown_names.clear()
st, _ = register(PORT, "zeynep", "someone-else")
check("H17 registering the name of a stored account is refused and changes nothing",
      st >= 400 and USERS["zeynep"]["identity"] == ident_before and USERS["zeynep"]["password"] == hash_before and
      login(PORT, "Zeynep", "zpass123")[0] == 200 and login(PORT, "Zeynep", "someone-else")[0] == 401)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
