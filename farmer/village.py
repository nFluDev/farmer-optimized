"""The village: a shared farm everybody tends together (upstream village.ts / village-rules.ts).

Thirty tiles cycle plow -> sow -> water -> harvest. Every player who works a tile in a stage adds a "hand"; enough hands move the
tile on, otherwise a farmhand NPC takes over once the stage has dragged on. A finished cycle yields crates (more for well-tended
tiles) which go to the active village project. State lives in the world (shared by all players) and is saved as one JSON document.
"""
import math
import struct
import time

import db_manager
from . import wire
from .wire import pstr

STAGES = ["plow", "sow", "water", "harvest"]
NO_TILE, NO_NPC = 65535, 0
PATCH_COUNT, PATCH_FIELD_ROWS, PATCH_FIELD_COLS, FIELD_SPAN = 3, 5, 2, 4
FIRST_FIELD_ANCHOR = (18, 8)
PATCH_COL_STEP = PATCH_FIELD_COLS * FIELD_SPAN + 2
PATCH_CROPS = [1017, 1016, 1020]                     # wheat, eggplant, cauliflower
ARRIVAL_CELLS = [(3, 19), (3, 20), (3, 21), (4, 19), (4, 20), (4, 21)]
MARKETPLACE_ARCH_CELLS = [(25, 20), (25, 21), (25, 22)]
PROJECTS = [{"project_id": 1, "name_key": "village_project_apiary", "crate_cost": 9000, "site_row": 9, "site_col": 9,
             "unlocks_feature": 7, "resident_npc": 4, "sort_order": 1}]       # unlocks layoutBoosts
NPCS = [{"npc_id": 1, "name": "Hinnerk", "role": 0, "home": (8, 15)}, {"npc_id": 2, "name": "Fiete", "role": 1, "home": (13, 17)},
        {"npc_id": 4, "name": "Imke", "role": 2, "home": (8, 2)}]
WAYPOINTS = {1: [(8, 15), (6, 14), (11, 14), (10, 18)], 2: [(13, 17), (14, 14), (12, 20), (14, 10)], 4: [(8, 2), (12, 2), (4, 5), (14, 5)]}
STARTING_NPCS = [1, 2]            # the beekeeper moves in when the project is finished
TICK_MS = 2000
FARMHAND_WORK_MS, NPC_IDLE_MIN_MS, NPC_IDLE_SPREAD_MS, NPC_LINE_COOLDOWN_MS = 4000, 25_000, 35_000, 300_000
ACTIVE_WINDOW_MS, ACTIVE_REFRESH_MS = 7 * 86_400_000, 3_600_000
ORTHO_STEP, NPC_SPEED = 0.8385, 2
DEFAULT_SETTINGS = {"min_stage_ms": 3_600_000, "max_stage_ms": 14_400_000, "hands_share_permille": 30, "min_hands_per_tile": 3,
                    "bumper_hands_percent": 200, "bumper_yield_bonus_percent": 25, "crates_per_tile": 10}


def _now():
    return int(time.time() * 1000)


def hands_target_for(active_players, rules):
    return max(rules["min_hands_per_tile"], math.ceil(active_players * rules["hands_share_permille"] / 1000))


def stage_verdict(tile, now_ms, rules):
    elapsed = now_ms - tile["stage_started_ms"]
    if tile["hands"] >= tile["hands_target"] and elapsed >= rules["min_stage_ms"]:
        return "advanceByHands"
    if elapsed >= rules["max_stage_ms"]:
        return "needsFarmhand"
    return "open"


def stage_care_permille(hands, target, rules):
    target = max(1, target)
    base = min(hands, target) * 1000 // target
    bumper_span = target * (rules["bumper_hands_percent"] - 100) // 100
    if bumper_span <= 0 or hands <= target:
        return base
    extra = min(hands - target, bumper_span)
    return base + extra * (rules["bumper_yield_bonus_percent"] * 1000 // 100) // bumper_span


def harvest_crates(cycle_care, rules):
    return int(math.floor(rules["crates_per_tile"] * cycle_care / (len(STAGES) * 1000) + 0.5))


def pseudo_random(now_ms, npc_id, rng):
    return ((now_ms // 1000) * 31 + npc_id * 17) % rng


def walk_ms(a, b):
    return int(math.ceil((abs(a[0] - b[0]) + abs(a[1] - b[1])) * ORTHO_STEP / NPC_SPEED * 1000))


class Village:
    def __init__(self, world):
        self.world = world
        self.dirty = False
        self.last_tick = 0
        doc = db_manager.db_load_world('village', None)
        if isinstance(doc, dict) and doc.get('tiles'):
            self.__dict__.update(doc)
            self.worked = doc.get('worked', {})
        else:
            self.seed()

    # ------------------------------------------------------------ seeding and saving
    def seed(self):
        now = _now()
        self.settings = dict(DEFAULT_SETTINGS)
        self.state = {"active_players": 0, "counted_at_ms": 0, "stored_crates": 0, "crates_total": 0}
        self.tiles = []
        for patch in range(PATCH_COUNT):
            for fr in range(PATCH_FIELD_ROWS):
                for fc in range(PATCH_FIELD_COLS):
                    self.tiles.append({"id": len(self.tiles), "patch": patch, "row": FIRST_FIELD_ANCHOR[0] + fr * FIELD_SPAN,
                                       "col": FIRST_FIELD_ANCHOR[1] + patch * PATCH_COL_STEP + fc * FIELD_SPAN, "crop_id": PATCH_CROPS[patch],
                                       "stage": patch % len(STAGES), "stage_serial": 1, "stage_started_ms": now, "hands": 0,
                                       "hands_target": 3, "cycle_care": 0, "farmhand": NO_NPC, "last_crates": 0, "last_harvest_ms": 0})
        self.npcs = {}
        for npc_id in STARTING_NPCS:
            self.move_in(npc_id, now)
        # nobody can press "start project" on a private server, so the first project starts by itself
        self.project = {"project_id": 1, "state": 1, "crates_delivered": 0, "started_ms": now, "completed_ms": 0, "contributors": 0}
        self.contributions = []
        self.worked = {}
        self.dirty = True

    def move_in(self, npc_id, now):
        cfg = next(n for n in NPCS if n["npc_id"] == npc_id)
        home = cfg["home"]
        self.npcs[str(npc_id)] = {"npc_id": npc_id, "pos": list(home), "target": list(home), "move_started_ms": now, "arrival_ms": now,
                                  "activity": 0, "tile_id": NO_TILE, "next_action_ms": now, "line": 0, "line_ms": 0}

    def save(self):
        if self.dirty:
            db_manager.db_save_world('village', {k: getattr(self, k) for k in
                                                 ('settings', 'state', 'tiles', 'npcs', 'project', 'contributions', 'worked')})
            self.dirty = False

    # ------------------------------------------------------------ rules
    def active_players(self, now):
        st = self.state
        if st["counted_at_ms"] and now - st["counted_at_ms"] < ACTIVE_REFRESH_MS:
            return st["active_players"]
        cutoff_us = (now - ACTIVE_WINDOW_MS) * 1000
        st["active_players"] = sum(1 for s in self.world.sessions.values() if s.online or s.save.get('last_seen_us', 0) >= cutoff_us)
        st["counted_at_ms"] = now
        return st["active_players"]

    def current_target(self, now):
        return hands_target_for(self.active_players(now), self.settings)

    def has_visitors(self):
        return any(s.online and s.pres['location'] == 3 for s in self.world.sessions.values())

    def deliver(self, crates, now):
        if crates <= 0:
            return
        p = self.project
        surplus = crates
        if p and p["state"] == 1:
            cost = PROJECTS[0]["crate_cost"]
            used = min(max(0, cost - p["crates_delivered"]), crates)
            surplus = crates - used
            p["crates_delivered"] += used
            if p["crates_delivered"] >= cost:
                p.update(state=2, completed_ms=now, contributors=sum(1 for c in self.contributions if c["hands"] >= 1))
                self.move_in(PROJECTS[0]["resident_npc"], now)
                for n in NPCS:
                    if n["role"] == 0 and str(n["npc_id"]) in self.npcs:
                        self.npcs[str(n["npc_id"])].update(line=4, line_ms=now)
        if surplus > 0:
            self.state["stored_crates"] += surplus

    def advance(self, tile, now):
        rules = self.settings
        care = tile["cycle_care"] + stage_care_permille(tile["hands"], tile["hands_target"], rules)
        is_last = tile["stage"] == len(STAGES) - 1
        if is_last:
            crates = harvest_crates(care, rules)
            tile["last_crates"], tile["last_harvest_ms"] = crates, now
            self.state["crates_total"] += crates
            self.deliver(crates, now)
        tile.update(stage=0 if is_last else tile["stage"] + 1, stage_serial=tile["stage_serial"] + 1, stage_started_ms=now, hands=0,
                    hands_target=self.current_target(now), cycle_care=0 if is_last else care, farmhand=NO_NPC)
        self.dirty = True

    def work_tile(self, sess, tile_id):
        tile = next((t for t in self.tiles if t["id"] == tile_id), None)
        if tile is None:
            raise ValueError("No such village tile")
        key = sess.ident_hex
        worked = self.worked.setdefault(key, [0] * len(self.tiles))
        if worked[tile_id] == tile["stage_serial"]:
            raise ValueError("You already worked this tile in this stage")
        worked[tile_id] = tile["stage_serial"]
        if self.project and self.project["state"] == 1:
            contrib = next((c for c in self.contributions if c["identity"] == key and c["project_id"] == self.project["project_id"]), None)
            if contrib:
                contrib.update(hands=contrib["hands"] + 1, nickname=sess.username)
            else:
                self.contributions.append({"id": len(self.contributions) + 1, "project_id": self.project["project_id"], "identity": key,
                                           "nickname": sess.username, "hands": 1})
        tile["hands"] += 1
        now = _now()
        if stage_verdict(tile, now, self.settings) == "advanceByHands":
            self.advance(tile, now)
        self.dirty = True

    # ------------------------------------------------------------ the 2 second tick
    def tick(self):
        now = _now()
        if now - self.last_tick < TICK_MS:
            return False
        self.last_tick = now
        before = repr((self.tiles, self.npcs, self.state, self.project))
        visitors = self.has_visitors()
        waiting = []
        for tile in self.tiles:
            verdict = stage_verdict(tile, now, self.settings)
            if verdict == "advanceByHands":
                self.advance(tile, now)
            elif verdict == "needsFarmhand":
                if not visitors:
                    self.advance(tile, now)
                elif tile["farmhand"] == NO_NPC:
                    waiting.append(tile)
        for tile in sorted(waiting, key=lambda t: (t["stage_started_ms"], t["id"])):
            hand = next((n for cfg in NPCS if cfg["role"] == 1 for n in [self.npcs.get(str(cfg["npc_id"]))]
                         if n and n["tile_id"] == NO_TILE and n["activity"] == 0), None)
            if hand is None:
                break
            tile["farmhand"] = hand["npc_id"]
            self.walk_npc(hand, (tile["row"], tile["col"]), now, tile_id=tile["id"], **self.remark(hand, 1, now))
        for npc in list(self.npcs.values()):
            self.step_npc(npc, now, visitors)
        changed = before != repr((self.tiles, self.npcs, self.state, self.project))
        if changed:
            self.dirty = True
        self.save()
        return changed

    def remark(self, npc, line, now):
        return {} if npc["line_ms"] + NPC_LINE_COOLDOWN_MS > now else {"line": line, "line_ms": now}

    def walk_npc(self, npc, target, now, **extra):
        old = tuple(npc["target"])
        npc.update(pos=list(old), target=list(target), move_started_ms=now, arrival_ms=now + walk_ms(old, target), activity=1, **extra)

    def idle_npc(self, npc, now, **extra):
        npc.update(pos=list(npc["target"]), activity=0, tile_id=NO_TILE, next_action_ms=now + NPC_IDLE_MIN_MS + pseudo_random(now, npc["npc_id"], NPC_IDLE_SPREAD_MS), **extra)

    def step_npc(self, npc, now, visitors):
        tile = None if npc["tile_id"] == NO_TILE else next((t for t in self.tiles if t["id"] == npc["tile_id"]), None)
        assigned = tile is not None and tile["farmhand"] == npc["npc_id"]
        if npc["activity"] == 1:
            if npc["arrival_ms"] > now:
                return
            if npc["tile_id"] == NO_TILE:
                self.idle_npc(npc, now)
            elif assigned:
                npc.update(pos=list(npc["target"]), activity=2, next_action_ms=now + FARMHAND_WORK_MS)
            else:
                self.idle_npc(npc, now, **self.remark(npc, 3, now))
            return
        if npc["activity"] == 2:
            if npc["next_action_ms"] > now:
                return
            if assigned:
                self.advance(tile, now)
            self.idle_npc(npc, now, **self.remark(npc, 2, now))
            return
        if not visitors or npc["next_action_ms"] > now:
            return
        options = [c for c in WAYPOINTS.get(npc["npc_id"], []) if list(c) != npc["target"]]
        if options:
            self.walk_npc(npc, options[pseudo_random(now, npc["npc_id"], len(options))], now)

    # ------------------------------------------------------------ rows
    def settings_row(self):
        s = self.settings
        return struct.pack('<BQQIIIII', 0, s["min_stage_ms"], s["max_stage_ms"], s["hands_share_permille"], s["min_hands_per_tile"],
                           s["bumper_hands_percent"], s["bumper_yield_bonus_percent"], s["crates_per_tile"])

    def state_row(self):
        s = self.state
        return struct.pack('<BIQIQ', 0, s["active_players"], s["counted_at_ms"], s["stored_crates"], s["crates_total"])

    def tile_rows(self):
        return [(struct.pack('<H', t["id"]), struct.pack('<HBHHHBIQIIIBIQ', t["id"], t["patch"], t["row"], t["col"], t["crop_id"], t["stage"],
                                                      t["stage_serial"], t["stage_started_ms"], t["hands"], t["hands_target"], t["cycle_care"],
                                                      t["farmhand"], t["last_crates"], t["last_harvest_ms"]), {}) for t in self.tiles]

    def work_row(self, ident_hex, ident):
        worked = self.worked.get(ident_hex, [0] * len(self.tiles))
        return bytes(ident) + struct.pack('<I', len(worked)) + b''.join(struct.pack('<I', w) for w in worked)

    def project_config_rows(self):
        out = []
        for p in PROJECTS:
            unlock = b'\x00' + bytes([p["unlocks_feature"]]) if p["unlocks_feature"] is not None else b'\x01'
            out.append(struct.pack('<I', p["project_id"]) + pstr(p["name_key"]) + struct.pack('<IHH', p["crate_cost"], p["site_row"], p["site_col"])
                       + unlock + struct.pack('<BI', p["resident_npc"], p["sort_order"]))
        return out

    def project_row(self):
        p = self.project
        return struct.pack('<IBIQQI', p["project_id"], p["state"], p["crates_delivered"], p["started_ms"], p["completed_ms"], p["contributors"]) if p else None

    def contribution_rows(self, world):
        out = []
        for c in self.contributions:
            ident = bytes.fromhex(c["identity"][2:].rjust(64, '0'))[::-1]
            out.append((struct.pack('<Q', c["id"]), struct.pack('<QI', c["id"], c["project_id"]) + ident + pstr(c["nickname"]) + struct.pack('<I', c["hands"]),
                        {"project_id": c["project_id"], "identity": ident}))
        return out

    def npc_config_rows(self):
        return [struct.pack('<B', n["npc_id"]) + pstr(n["name"]) + struct.pack('<BHH', n["role"], n["home"][0], n["home"][1]) for n in NPCS]

    def npc_rows(self):
        return [(struct.pack('<B', n["npc_id"]), struct.pack('<BHHHHQQBHQBQ', n["npc_id"], n["pos"][0], n["pos"][1], n["target"][0], n["target"][1],
                                                           n["move_started_ms"], n["arrival_ms"], n["activity"], n["tile_id"], n["next_action_ms"],
                                                           n["line"], n["line_ms"]), {}) for n in self.npcs.values()]
