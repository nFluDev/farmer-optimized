"""The shared world: sessions, connections, subscriptions and the sync engine.

Every client keeps a cache of the rows it was sent, and that cache is only right if the server never lets it
drift. So reducers do not hand-build row deltas. They change the authoritative state (`Session.save`, presence,
chat, friend links) and the world then *re-evaluates every connection's subscriptions* and sends exactly the
difference to what that connection already holds (`World.flush`). That one mechanism gives:

* correct updates for the player who acted (inside the ReducerResult), for their other devices, and for other
  players who can see the change (marketplace, visited farms, chat, friends);
* answers to whatever Subscribe / Unsubscribe the client sends, parsed from its SQL, not guessed.
"""
import json
import queue
import re
import struct
import sys
import threading
import time

import db_manager
from . import auth, data, rows, saves, village as villagemod, wire

CHAT_MAX_LEN = 150
CHAT_MIN_GLOBAL_LEVEL = 3
CHAT_COOLDOWN_MS = 1000
CHAT_HISTORY = 200
WHISPER_HISTORY = 500
MAX_FRIENDS = 200
MOVE_SPEED = 3.0
LINK_RE = re.compile(r"(?:[a-z][a-z0-9+.-]*:\/\/|www\.|[a-z0-9-]+\.(?:com|net|org|io|gg|de|co|me|tv|xyz|info|biz|app|dev|link|to|ly)\b)", re.I)
MARKET_SPAWNS = [(0, 0), (0, 2), (2, 0), (0, -2), (-2, 0), (2, 2), (-2, -2), (2, -2), (-2, 2)]
FRIEND_PENDING, FRIEND_ACCEPTED = 0, 1


class Reject(Exception):
    """A reducer that upstream would fail with a SenderError: nothing changes, the caller gets an empty result."""


def now_ms():
    return int(time.time() * 1000)


# ---------------------------------------------------------------- SQL subset used by client subscriptions

_QUERY_RE = re.compile(r'^\s*SELECT\s+\*\s+FROM\s+("?)([A-Za-z_0-9]+)\1\s*(?:WHERE\s+(.+?))?\s*;?\s*$', re.I | re.S)
_TOKEN_RE = re.compile(
    r'\s*(?:(?P<lp>\()|(?P<rp>\))|(?P<op><=|>=|<>|!=|=|<|>)|(?P<hex>0[xX][0-9a-fA-F]+)|(?P<num>-?\d+)'
    r"|(?P<str>'(?:[^']|'')*')"
    r'|(?P<id>(?:"[^"]+"|[A-Za-z_][A-Za-z_0-9]*)(?:\s*\.\s*(?:"[^"]+"|[A-Za-z_][A-Za-z_0-9]*))*))')


def _tokenize(text):
    pos, out = 0, []
    text = text.strip()
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError(f'cannot parse near: {text[pos:pos + 20]!r}')
        pos = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        if kind == 'id':
            last = re.split(r'\s*\.\s*', val)[-1].strip('"')
            low = last.lower()
            if '.' not in val and low in ('and', 'or', 'not'):
                out.append((low, low))
            elif '.' not in val and low in ('true', 'false'):
                out.append(('lit', low == 'true'))
            else:
                out.append(('col', last))
        elif kind == 'hex':
            digits = val[2:]
            out.append(('lit', bytes.fromhex(digits.rjust(64, '0'))[::-1] if len(digits) > 16 else int(digits, 16)))
        elif kind == 'num':
            out.append(('lit', int(val)))
        elif kind == 'str':
            out.append(('lit', val[1:-1].replace("''", "'")))
        else:
            out.append((kind, val))
    return out


class _Parser:
    def __init__(self, tokens):
        self.t, self.i = tokens, 0

    def peek(self):
        return self.t[self.i][0] if self.i < len(self.t) else None

    def take(self):
        tok = self.t[self.i]
        self.i += 1
        return tok

    def expr(self):
        left = self.term()
        while self.peek() == 'or':
            self.take()
            right = self.term()
            left = (lambda a, b: lambda c: a(c) or b(c))(left, right)
        return left

    def term(self):
        left = self.factor()
        while self.peek() == 'and':
            self.take()
            right = self.factor()
            left = (lambda a, b: lambda c: a(c) and b(c))(left, right)
        return left

    def factor(self):
        kind = self.peek()
        if kind == 'lp':
            self.take()
            inner = self.expr()
            if self.peek() != 'rp':
                raise ValueError('missing )')
            self.take()
            return inner
        if kind == 'not':
            self.take()
            inner = self.factor()
            return lambda c: not inner(c)
        if kind == 'col':
            col = self.take()[1]
            if self.peek() != 'op':
                raise ValueError('missing operator')
            op = self.take()[1]
            if self.peek() != 'lit':
                raise ValueError('missing literal')
            lit = self.take()[1]
            return _comparison(col, op, lit)
        raise ValueError('unexpected token')


def _comparison(col, op, lit):
    def pred(cols):
        if col not in cols:
            return False
        v = cols[col]
        try:
            if op == '=':
                return v == lit
            if op in ('!=', '<>'):
                return v != lit
            if op == '<':
                return v < lit
            if op == '>':
                return v > lit
            if op == '<=':
                return v <= lit
            return v >= lit
        except TypeError:
            return False
    return pred


class Query:
    __slots__ = ('sql', 'table', 'pred')

    def __init__(self, sql, table, pred):
        self.sql, self.table, self.pred = sql, table, pred


def parse_query(sql):
    m = _QUERY_RE.match(sql)
    if not m:
        raise ValueError(f'unsupported query: {sql[:80]!r}')
    table, where = m.group(2).lower(), m.group(3)
    if not where:
        return Query(sql, table, lambda cols: True)
    p = _Parser(_tokenize(where))
    pred = p.expr()
    if p.i != len(p.t):
        raise ValueError('trailing tokens')
    return Query(sql, table, pred)


# ---------------------------------------------------------------- sessions and connections


class Connection:
    """One websocket. Writes go through a queue + writer thread so a stalled browser can never block the world."""

    def __init__(self, world, sess, sock):
        self.world, self.sess, self.sock = world, sess, sock
        self.subs = {}                 # query set id -> [Query]
        self.mir = {}                  # (query set id, table) -> {pk: row bytes} the client currently holds
        self.alive = True
        self.last_heartbeat = None
        self.initial_qs = None         # query set id of the big first subscription
        self._q = queue.Queue()
        self._thread = threading.Thread(target=self._writer, daemon=True)
        self._thread.start()

    def _writer(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            try:
                self.sock.sendall(item)
            except OSError:
                self.alive = False
                return

    def send(self, message):
        """Queue one server message (bytes without websocket framing)."""
        if not self.alive:
            return
        if self._q.qsize() > 5000:                      # client stopped reading: drop it rather than grow forever
            self.close()
            return
        frame = wire.fragment_ws(message) if len(message) > 16384 else wire.pack_ws_frame(message)
        self._q.put(frame)

    def send_raw(self, frame):
        if self.alive:
            self._q.put(frame)

    def close(self):
        self.alive = False
        self._q.put(None)
        try:
            self.sock.shutdown(2)
        except OSError:
            pass


class Session:
    """A player's authoritative state, shared by all devices logged in to the account."""

    def __init__(self, world, username, record):
        self.world, self.username = world, username
        self.ident_hex = record['identity']
        self.ident = auth.identity_bytes(self.ident_hex)
        self.save = saves.load_user_save(username, self.ident_hex, record['player_id'])
        for q in self.save.get('quests', []):           # legacy slot numbering
            if 4 <= q.get('slot', 0) <= 6:
                q['slot'] += 5
        self.conns = []
        self.spin_rows = []
        self.spin_seq = 0
        self.last_chat_ms = 0
        self.help_credit = False          # has this worker already earned the owner a "neighbour help" credit?
        self.pres = self.new_presence()

    @property
    def online(self):
        return bool(self.conns)

    def new_presence(self):
        t = now_ms()
        return {'location': rows.LOC_OWN_FARM, 'farm_owner': self.ident, 'row': 16, 'col': 16, 'target_row': 16,
                'target_col': 16, 'last_move_at': t, 'last_action_at': t, 'arrival_at': t, 'job': rows.JOB_OWNER,
                'tab_focused': True, 'last_activity_at': t, 'work_tools': 0, 'machine_type': 0, 'machine_row': 0, 'machine_col': 0}

    def estimate_pos(self, at_ms=None):
        p = self.pres
        at_ms = now_ms() if at_ms is None else at_ms
        total = abs(p['row'] - p['target_row']) + abs(p['col'] - p['target_col'])
        if total == 0 or at_ms >= p['arrival_at']:
            return p['target_row'], p['target_col']
        traveled = max(0.0, (at_ms - p['last_move_at']) / 1000.0 * MOVE_SPEED)
        if traveled >= total:
            return p['target_row'], p['target_col']
        ratio = traveled / total
        return (int(round(p['row'] + (p['target_row'] - p['row']) * ratio)),
                int(round(p['col'] + (p['target_col'] - p['col']) * ratio)))

    def walk_to(self, row, col, extra_steps=0):
        """Start walking to (row, col) at the upstream speed; the client animates between the two rows."""
        t = now_ms()
        cur_r, cur_c = self.estimate_pos(t)
        dist = max(abs(row - cur_r), abs(col - cur_c), extra_steps, 1)
        travel = max(400, int(dist / MOVE_SPEED * 1000))
        p = self.pres
        p.update(row=cur_r, col=cur_c, target_row=row, target_col=col, last_move_at=t, last_activity_at=t, arrival_at=t + travel)
        return travel

    def teleport(self, row, col):
        t = now_ms()
        self.pres.update(row=row, col=col, target_row=row, target_col=col, last_move_at=t, last_activity_at=t, arrival_at=t)

    def regen(self):
        """Credit passive job energy / fuel earned since the last time resources were touched."""
        data.apply_regen(self.save, now_ms(), self.pres['last_activity_at'] if self.online else self.save.get('last_active_ms', 0))

    def friend_count(self):
        pid = self.save['player_id']
        return sum(1 for l in self.world.friend_links if l['status'] == FRIEND_ACCEPTED and pid in (l['a'], l['b']))


# ---------------------------------------------------------------- the world


class World:
    def __init__(self):
        self.lock = threading.RLock()
        self.sessions = {}                    # lower-case username -> Session
        self.users = None                     # lower-case username -> account record
        self._unknown_names = {}              # lower-case username -> monotonic time of the last storage lookup that found nothing
        stored = db_manager.db_load_world('friends', {})
        self.friend_links = stored.get('links', []) if isinstance(stored, dict) else []
        self.next_link_id = max([l['id'] for l in self.friend_links] + [0]) + 1
        self.chat = self._load_messages('chat')
        self.whispers = self._load_messages('whispers')
        self.next_msg_id = max([m['id'] for m in self.chat + self.whispers] + [0]) + 1
        self.job_invitations, self.job_responses, self.next_job_id = [], [], 1
        self._stop, self._ticker = threading.Event(), None
        self.providers = {
            'player_wallet': self._p_wallet, 'my_resources': self._p_resources, 'my_settings': self._p_settings,
            'achievement': self._p_achievement, 'my_backgrounds': self._p_backgrounds, 'my_quests': self._p_quests,
            'battle_pass_claim': self._p_pass_claims, 'my_special_crops': self._p_special_crops,
            'my_warehouse': self._p_warehouse, 'warehouse_capacity': self._p_capacity,
            'global_config': self._p_global_config, 'player': self._p_player, 'player_character': self._p_character,
            'player_presence': self._p_presence, 'farm_tile': self._p_farm_tile, 'stall_animal': self._p_stalls,
            'friend_link': self._p_friend_link, 'public_chat_message': self._p_chat, 'my_whispers': self._p_whispers,
            'my_spin_results': self._p_spins, 'my_starter_goal': self._p_starter_goal, 'timed_layout_boost': self._p_timed_boosts, 'job_invitation': self._p_job_invitations,
            'job_invitation_response': self._p_job_responses, 'village_settings': lambda s: [(b'\x00', self.village.settings_row(), {})],
            'village_state': lambda s: [(b'\x00', self.village.state_row(), {})], 'village_tile': lambda s: self.village.tile_rows(),
            'village_player_work': self._p_village_work, 'village_project_config': self._p_village_project_config,
            'village_project': self._p_village_project, 'village_contribution': lambda s: self.village.contribution_rows(self),
            'village_npc_config': self._p_village_npc_config, 'village_npc': lambda s: self.village.npc_rows(),
        }
        self.load_accounts()
        self.village = villagemod.Village(self)
        self.start_ticker()

    # ------------------------------------------------------------ accounts and sessions

    def load_accounts(self):
        with self.lock:
            self.users = {k.lower(): v for k, v in db_manager.db_load_users().items()}
            changed = False
            for rec in self.users.values():
                if not rec.get('player_id'):
                    rec['player_id'] = self._allocate_player_id()
                    changed = True
                    db_manager.db_save_user(rec)
            for rec in list(self.users.values()):
                self.session(rec['username'])
            return changed

    def _allocate_player_id(self):
        used = [int(r.get('player_id') or 0) for r in self.users.values()]
        return max(used + [saves.FIRST_PLAYER_ID - 1]) + 1

    def account(self, username):
        """The account record. One that is missing from memory (storage was unreachable at startup, or the account was created
        elsewhere) is looked up in storage, at most every 30 s per name, so a login or registration never acts on a stale list."""
        if self.users is None:
            return None
        key = username.lower()
        rec = self.users.get(key)
        if rec is None and time.monotonic() - self._unknown_names.get(key, -60) > 30:
            stored = db_manager.db_load_user(username)
            with self.lock:
                if stored is None:
                    self._unknown_names[key] = time.monotonic()
                else:
                    self._unknown_names.pop(key, None)
                    rec = self.users.setdefault(key, stored)
                    if not rec.get('player_id'):
                        rec['player_id'] = self._allocate_player_id()
                        db_manager.db_save_user(rec)
        return rec

    def create_account(self, username, password):
        """Create account + starter farm. Raises Reject with a user-facing message."""
        err = auth.validate_nickname(username)
        if err:
            raise Reject(err)
        with self.lock:
            self._unknown_names.pop(username.lower(), None)
            if username.lower() in self.users or db_manager.db_load_user(username) is not None:
                raise Reject("Bu kullanıcı adı zaten alınmış!")
            rec = {"username": username, "password": auth.hash_password(password), "identity": auth.new_identity_hex(),
                   "player_id": self._allocate_player_id(), "createdAt": time.strftime("%Y-%m-%d %H:%M:%S")}
            if not db_manager.db_create_user(rec):          # never overwrites an account that storage already holds
                raise Reject("Bu kullanıcı adı zaten alınmış!")
            self.users[username.lower()] = rec
            sess = self.session(username)
            self.flush(None)
            return rec, sess

    def session(self, username):
        key = username.lower()
        with self.lock:
            sess = self.sessions.get(key)
            if sess is None:
                rec = self.account(username)
                if rec is None:
                    raise KeyError(username)
                sess = Session(self, rec['username'], rec)
                self.sessions[key] = sess
            return sess

    def persist(self, sess):
        saves.save_user_save(sess.save)

    def attach(self, sess, sock):
        with self.lock:
            conn = Connection(self, sess, sock)
            if not sess.conns:
                sess.regen()                       # credit what accrued while away (bounded by the AFK timeout)
                sess.pres = sess.new_presence()
            sess.conns.append(conn)
            sess.save['last_seen_us'] = saves.now_us()
            return conn

    def detach(self, conn):
        with self.lock:
            sess = conn.sess
            if conn in sess.conns:
                sess.conns.remove(conn)
            conn.close()
            if not sess.conns:
                sess.save['last_seen_us'] = saves.now_us()
                sess.save['last_active_ms'] = sess.pres['last_activity_at']
                self.persist(sess)
            self.flush(None)

    # ------------------------------------------------------------ providers: rows a connection may see
    # each returns [(primary key, row bytes, columns for WHERE)] for the connection's own session

    def _p_wallet(self, s):
        return [(s.ident, rows.make_wallet_row(s.ident, s.save['money'], s.save['gold'], s.save['xp']), {'identity': s.ident})]

    def _p_resources(self, s):
        return [(s.ident, rows.make_resources_row(s.ident, user_save=s.save), {'identity': s.ident})]

    def _p_settings(self, s):
        return [(s.ident, rows.make_player_settings_row(s.ident, s.save), {'identity': s.ident})]

    def _p_achievement(self, s):
        out = []
        user_achs = s.save.setdefault('achievements', {})
        for k in range(39):
            e = user_achs.get(str(k), {})
            r = rows.make_achievement_row(k + 1, s.ident, k, e.get('count', 0), e.get('level', 0), e.get('distinct_ids', []))
            out.append((r[:8], r, {'identity': s.ident, 'achievement_id': k}))
        return out

    def _p_backgrounds(self, s):
        out = []
        for bg in sorted(set(s.save.get('owned_backgrounds', [0, 1])) | {0, 1}):
            r = rows.make_background_row(bg, s.ident)
            out.append((r[:8], r, {'identity': s.ident}))
        return out

    def _p_quests(self, s):
        out = []
        for q in s.save.get('quests', []):
            r = rows.make_quest_slot_row(q['id'], s.ident, q['slot'], q['quest_template_id'], q['progress'], q['goal'], q['rarity'],
                                         q['reward_type'], q['reward_amount'], q.get('cooldown_until', 0), q.get('expires_at', 0))
            out.append((r[:8], r, {'identity': s.ident}))
        return out

    def _p_pass_claims(self, s):
        out = []
        for lvl in sorted(set(s.save.get('battle_pass_claims', []))):
            r = rows.battle_pass_claim_row(s.ident, lvl)
            out.append((r[:8], r, {'identity': s.ident}))
        return out

    def _p_special_crops(self, s):
        out = []
        for crop_id, amount in sorted(s.save.get('special_crops', {}).items(), key=lambda kv: int(kv[0])):
            if amount > 0:
                r = rows.special_crop_row(s.ident, int(crop_id), amount)
                out.append((r[:8], r, {'identity': s.ident}))
        return out

    def _p_warehouse(self, s):
        out = []
        for item in s.save.get('warehouse_items', []):
            r = rows.warehouse_item_row(s.ident, item)
            out.append((r[:8], r, {'owner_id': s.ident}))
        return out

    def _p_capacity(self, s):
        return [(s.ident, rows.warehouse_capacity_row(s.ident, s.save.get('warehouse_slots', saves.WAREHOUSE_BASE_SLOTS)), {'identity': s.ident})]

    def _p_global_config(self, s):
        bg = s.save.get('background_id', 0)
        season = 1 if bg == 1 else (2 if bg == 2 else 0)
        event = 1 if bg == 1 else (7 if bg == 2 else 0)
        return [(b'\x00', rows.global_config_row(season, event), {'id': 0})]

    def _each_session(self, build):
        """Rows from every player's session; one player's broken data is skipped (and logged), never fatal for the rest."""
        out = []
        for other in list(self.sessions.values()):
            try:
                out.extend(build(other))
            except Exception as e:          # noqa: BLE001
                sys.stdout.write(f"⚠️ [WORLD] {other.username} için satır üretilemedi: {e}\n")
        return out

    def _p_player(self, s):
        def build(o):
            r = rows.player_row(o.ident, o.save, o.online, o.friend_count())
            return [(o.ident, r, {'identity': o.ident, 'player_id': o.save['player_id'], 'nickname': o.username, 'online': o.online})]
        return self._each_session(build)

    def _p_character(self, s):
        return self._each_session(lambda o: [(o.ident, rows.character_row(o.ident, o.save), {'identity': o.ident})])

    def _p_presence(self, s):
        def build(o):
            if not o.online:
                return []
            p = o.pres
            return [(o.ident, rows.presence_row(o.ident, o.save, p),
                     {'identity': o.ident, 'farm_owner_id': p['farm_owner'], 'at_marketplace': p['location'] == rows.LOC_MARKETPLACE,
                      'at_village': p['location'] == rows.LOC_VILLAGE, 'location_type': p['location']})]
        return self._each_session(build)

    def _p_farm_tile(self, s):
        def build(o):
            out = []
            for t in o.save.get('farm_tiles', []):
                r = rows.tile_row(t, o.ident)
                out.append((r[:8], r, {'owner_id': o.ident, 'id': t['id']}))
            return out
        return self._each_session(build)

    def _p_friend_link(self, s):
        return [(struct.pack('<Q', l['id']), rows.friend_link_row(l), {'id': l['id'], 'player_a': l['a'], 'player_b': l['b'], 'status': l['status']})
                for l in self.friend_links]

    def _p_chat(self, s):
        return [(struct.pack('<Q', m['id']), rows.public_chat_row(m), {'id': m['id']}) for m in self.chat]

    def _p_whispers(self, s):
        return [(struct.pack('<Q', m['id']), rows.whisper_row(m), {'id': m['id']})
                for m in self.whispers if s.ident in (m['sender'], m['recipient'])]

    def _p_stalls(self, s):
        def build(o):
            return [(struct.pack('<Q', a['id']), rows.stall_animal_row(o.ident, a), {'owner_id': o.ident, 'stall_tile_id': a['stall_tile_id']})
                    for a in o.save.get('stall_animals', [])]
        return self._each_session(build)

    def _p_job_invitations(self, s):
        return [(struct.pack('<Q', i['id']), rows.job_invitation_row(i),
                 {'id': i['id'], 'inviter_player_id': i['inviter'], 'worker_player_id': i['worker']}) for i in self.job_invitations]

    def _p_job_responses(self, s):
        return [(struct.pack('<Q', r['id']), rows.job_response_row(r),
                 {'id': r['id'], 'inviter_player_id': r['inviter'], 'worker_player_id': r['worker']}) for r in self.job_responses]

    def _p_village_work(self, s):
        return [(s.ident, self.village.work_row(s.ident_hex, s.ident), {'identity': s.ident})]

    def _p_village_project_config(self, s):
        return [(row[:4], row, {}) for row in self.village.project_config_rows()]

    def _p_village_project(self, s):
        row = self.village.project_row()
        return [(row[:4], row, {})] if row else []

    def _p_village_npc_config(self, s):
        return [(row[:1], row, {}) for row in self.village.npc_config_rows()]

    def _p_timed_boosts(self, s):
        def build(o):
            out = []
            for i, kind in enumerate(data.TIMED_KINDS):
                ends = (o.save.get('timed_boosts') or {}).get(kind, 0)
                if ends > now_ms():
                    row = struct.pack('<Q', o.save['player_id'] * 10 + i) + bytes(o.ident) + struct.pack('<Bq', i, ends * 1000)
                    out.append((row[:8], row, {'owner_id': o.ident}))
            return out
        return self._each_session(build)

    def _p_starter_goal(self, s):
        g = s.save.get('starter_goal')
        return [(s.ident, rows.starter_goal_row(s.ident, g), {'identity': s.ident})] if g else []

    def _p_spins(self, s):
        return [(r[:8], r, {'identity': s.ident}) for r in s.spin_rows]

    # ------------------------------------------------------------ subscriptions

    def _evaluate(self, conn, queries):
        """-> {table: {pk: row}} for the tables the world models, as the connection may see them right now."""
        out = {}
        for q in queries:
            prov = self.providers.get(q.table)
            if prov is None:
                continue
            bucket = out.setdefault(q.table, {})
            for pk, row, cols in prov(conn.sess):
                if q.pred(cols):
                    bucket[pk] = row
        return out

    def handle_subscribe(self, conn, msg):
        """Answer a Subscribe. The big first one (which asks for `achievement`) is served from the world template."""
        queries = []
        for sql in msg['queries']:
            try:
                queries.append(parse_query(sql))
            except ValueError as e:
                sys.stdout.write(f"⚠️ [SUBSCRIBE] sorgu ayrıştırılamadı ({e})\n")
        with self.lock:
            conn.subs[msg['qs']] = queries
            wanted = self._evaluate(conn, queries)
            for table, rowmap in wanted.items():
                conn.mir[(msg['qs'], table)] = dict(rowmap)
            names = [q.table for q in queries]
            if 'achievement' in names and 'gold_wheel_reward' in names:
                tables = self._initial_tables(wanted, names)
            else:
                tables, seen = [], set()
                for name in names:
                    if name not in seen:
                        seen.add(name)
                        tables.append((name, list(wanted.get(name, {}).values())))
            conn.send(wire.msg_subscribe_applied(msg['req'], msg['qs'], tables))

    def _initial_tables(self, wanted, names):
        """World template with the player-specific and live tables replaced by what this connection may see."""
        gold_rows, money_rows = data.wheel_rows()
        out, have = [], set()
        for name, rowlist in data.template_tables():
            if name in wanted:
                rowlist = list(wanted[name].values())
            elif name == 'gold_wheel_reward':
                rowlist = gold_rows
            elif name == 'money_wheel_reward':
                rowlist = money_rows
            elif name == 'feature_flag':
                rowlist = data.feature_rows()
            elif name == 'shop_offer' and data.feature_active('layoutBoosts'):
                rowlist = list(rowlist) + data.timed_offer_rows()
            elif name in ('leaderboard_entry', 'player_badge', 'battle_pass_claim'):
                rowlist = []                 # other people's data from the public server snapshot
            out.append((name, rowlist))
            have.add(name)
        for name, rowmap in wanted.items():
            if name not in have:
                out.append((name, list(rowmap.values())))
        if data.feature_active('layoutBoosts'):
            rules, upgrades = data.layout_config_rows()
            for name, rowlist in (('layout_boost_config', rules), ('layout_boost_upgrade_config', upgrades)):
                if name in names and name not in have:
                    out.append((name, rowlist))
        return out

    def handle_unsubscribe(self, conn, msg):
        with self.lock:
            qs = msg['qs']
            dropped = None
            if msg['flags'] == 1:
                dropped = []
                for (q, table), rowmap in list(conn.mir.items()):
                    if q == qs:
                        dropped.append((table, list(rowmap.values())))
            conn.subs.pop(qs, None)
            for key in [k for k in conn.mir if k[0] == qs]:
                del conn.mir[key]
            conn.send(wire.msg_unsubscribe_applied(msg['req'], qs, dropped))

    # ------------------------------------------------------------ sync

    def _sync(self, conn):
        """Diff what the connection should see against what it holds. Returns {qs: {table: (inserts, deletes)}}."""
        out = {}
        for qs, queries in conn.subs.items():
            wanted = self._evaluate(conn, queries)
            for table, desired in wanted.items():
                old = conn.mir.get((qs, table), {})
                ins, dele = [], []
                for pk, row in desired.items():
                    prev = old.get(pk)
                    if prev != row:
                        if prev is not None:
                            dele.append(prev)
                        ins.append(row)
                for pk, prev in old.items():
                    if pk not in desired:
                        dele.append(prev)
                conn.mir[(qs, table)] = dict(desired)
                if ins or dele:
                    out.setdefault(qs, {})[table] = (ins, dele)
        return out

    def flush(self, caller=None, req_id=0):
        """Bring every connection up to date. The caller's changes ride in its ReducerResult, the others get a
        TransactionUpdate. Call once after a reducer (or a connect / disconnect) has changed state."""
        with self.lock:
            ts = int(time.time() * 1_000_000)
            for sess in list(self.sessions.values()):
                for conn in list(sess.conns):
                    if not conn.alive:
                        continue
                    updates = self._sync(conn) if conn.subs else {}
                    if conn is caller:
                        conn.send(wire.msg_reducer_ok(req_id, ts, updates))
                    elif updates:
                        conn.send(wire.msg_transaction_update(updates))
            if caller is not None and not caller.alive:
                return

    def reply_empty(self, conn, req_id):
        """ReducerResult with no changes (rejections, unknown reducers). Other state changes still propagate."""
        self.flush(conn, req_id)

    # ------------------------------------------------------------ presence

    def _spawn_offset(self, sess, location):
        """A free cell near the spawn anchor so two players never stand on top of each other."""
        if location == rows.LOC_OWN_FARM:
            return 16, 16
        used = {(o.pres['row'], o.pres['col']) for o in self.sessions.values()
                if o is not sess and o.online and o.pres['location'] == location}
        for dr, dc in MARKET_SPAWNS:
            if (16 + dr, 16 + dc) not in used:
                return 16 + dr, 16 + dc
        return 16, 16

    def go_own_farm(self, sess):
        r, c = self._spawn_offset(sess, rows.LOC_OWN_FARM)
        sess.pres.update(location=rows.LOC_OWN_FARM, farm_owner=sess.ident, job=rows.JOB_OWNER, work_tools=0,
                         machine_type=0, machine_row=0, machine_col=0)
        sess.teleport(r, c)

    def go_village(self, sess):
        cells = villagemod.ARRIVAL_CELLS
        r, c = cells[(now_ms() * 13) % len(cells)]
        sess.pres.update(location=rows.LOC_VILLAGE, farm_owner=sess.ident, job=rows.JOB_VISITOR, work_tools=0,
                         machine_type=0, machine_row=0, machine_col=0)
        sess.teleport(r, c)

    def leave_village(self, sess):
        cells = villagemod.MARKETPLACE_ARCH_CELLS
        r, c = cells[(now_ms() * 13) % len(cells)]
        sess.pres.update(location=rows.LOC_MARKETPLACE, farm_owner=sess.ident, job=rows.JOB_VISITOR, work_tools=0,
                         machine_type=0, machine_row=0, machine_col=0)
        sess.teleport(r, c)

    def go_marketplace(self, sess):
        r, c = self._spawn_offset(sess, rows.LOC_MARKETPLACE)
        sess.pres.update(location=rows.LOC_MARKETPLACE, farm_owner=sess.ident, job=rows.JOB_VISITOR, work_tools=0,
                         machine_type=0, machine_row=0, machine_col=0)
        sess.teleport(r, c)

    def go_visit(self, sess, target, job=rows.JOB_VISITOR, work_tools=0, check_blocked=True):
        if target is sess:
            raise Reject("You cannot visit yourself")
        settings = target.save.get('user_settings', {})
        if check_blocked and settings.get('block_ranking_visit') and not self.are_friends(sess, target):
            raise Reject("Player does not accept visits")
        r, c = self._spawn_offset(sess, rows.LOC_VISIT_FARM)
        sess.pres.update(location=rows.LOC_VISIT_FARM, farm_owner=target.ident, job=job, work_tools=work_tools,
                         machine_type=0, machine_row=0, machine_col=0)
        sess.teleport(r, c)

    def session_by_player_id(self, player_id):
        return next((o for o in self.sessions.values() if o.save.get('player_id') == player_id), None)

    def session_by_ident(self, ident):
        return next((o for o in self.sessions.values() if o.ident == ident), None)

    def find_by_nickname(self, nickname):
        return self.sessions.get(nickname.strip().lower())

    # ------------------------------------------------------------ time-driven changes

    JOB_INVITE_TTL_MS = 120_000
    JOB_RESPONSE_TTL_MS = 3_600_000

    def start_ticker(self):
        def loop():
            while not self._stop.wait(1.0):
                try:
                    self.tick()
                except Exception as e:          # noqa: BLE001
                    sys.stdout.write(f"⚠️ [TICK] {e}\n")
        self._ticker = threading.Thread(target=loop, daemon=True)
        self._ticker.start()

    def stop(self):
        self._stop.set()

    def tick(self):
        """Once a second: expire job invitations; push the result to everyone who can see it."""
        with self.lock:
            now_us = int(time.time() * 1_000_000)
            before = (len(self.job_invitations), len(self.job_responses))
            self.job_invitations = [i for i in self.job_invitations if now_us - i['created_us'] < self.JOB_INVITE_TTL_MS * 1000]
            self.job_responses = [r for r in self.job_responses if now_us - r['created_us'] < self.JOB_RESPONSE_TTL_MS * 1000]
            changed = before != (len(self.job_invitations), len(self.job_responses))
            if data.feature_active("villageFarm") and self.village.tick():
                changed = True
            if changed:
                self.flush(None, None)

    # ------------------------------------------------------------ chat

    def _ignored(self, sess, nickname):
        try:
            return nickname in json.loads(sess.save.get('user_settings', {}).get('ignore_list') or '[]')
        except ValueError:
            return False

    def send_chat(self, sess, chat_type, text, recipient_nick):
        text = text.strip() if isinstance(text, str) else ''
        if not text or len(text) > CHAT_MAX_LEN:
            raise Reject("Message must be 1-150 characters")
        if LINK_RE.search(text):
            raise Reject("Links are not allowed in chat")
        if chat_type == rows.CHAT_GLOBAL and sess.save.get('level', 1) < CHAT_MIN_GLOBAL_LEVEL:
            raise Reject("Global chat available at level 3")
        t = now_ms()
        if sess.last_chat_ms and t - sess.last_chat_ms < CHAT_COOLDOWN_MS:
            raise Reject("Please wait before sending another message")
        pres = sess.pres
        farm_owner = sess.ident
        farm_name = ''
        if chat_type == rows.CHAT_WHISPER:
            target = self.find_by_nickname(recipient_nick)
            if target is None:
                raise Reject("Recipient not found")
            if self._ignored(sess, target.username):
                raise Reject("You are ignoring this player")
            if self._ignored(target, sess.username):
                raise Reject("You are blocked by this player")
        elif chat_type == rows.CHAT_MARKETPLACE:
            if pres['location'] != rows.LOC_MARKETPLACE:
                raise Reject("Must be in the marketplace")
        elif chat_type == rows.CHAT_VILLAGE:
            raise Reject("Village farm is not available")
        elif chat_type == rows.CHAT_FARM:
            farm_owner = pres['farm_owner']
        if pres['location'] not in (rows.LOC_MARKETPLACE, rows.LOC_VILLAGE):
            owner = next((o for o in self.sessions.values() if o.ident == pres['farm_owner']), None)
            farm_name = owner.username if owner else ''
        sess.last_chat_ms = t
        msg = {'id': self.next_msg_id, 'sender': sess.ident, 'sender_name': sess.username, 'rank': sess.save.get('rank', 0),
               'badge': '', 'chat_type': chat_type, 'farm_owner': farm_owner, 'text': text,
               'sent_us': int(time.time() * 1_000_000), 'farm_name': farm_name}
        self.next_msg_id += 1
        if chat_type == rows.CHAT_WHISPER:
            msg['recipient'] = target.ident
            msg['recipient_name'] = target.username
            self.whispers.append(msg)
            del self.whispers[:-WHISPER_HISTORY]
            self._save_messages('whispers', self.whispers)
        else:
            self.chat.append(msg)
            del self.chat[:-CHAT_HISTORY]
            self._save_messages('chat', self.chat)

    def _load_messages(self, key):
        out = []
        for m in db_manager.db_load_world(key, []) or []:
            try:
                m = dict(m)
                for f in ('sender', 'farm_owner', 'recipient'):
                    if f in m:
                        m[f] = bytes.fromhex(m[f])
                out.append(m)
            except (ValueError, TypeError):
                continue
        return out

    def _save_messages(self, key, msgs):
        flat = []
        for m in msgs:
            d = dict(m)
            for f in ('sender', 'farm_owner', 'recipient'):
                if f in d:
                    d[f] = d[f].hex()
            flat.append(d)
        db_manager.db_save_world(key, flat)

    # ------------------------------------------------------------ friends and ignoring

    def are_friends(self, a, b):
        pa, pb = a.save['player_id'], b.save['player_id']
        return any(l['status'] == FRIEND_ACCEPTED and {l['a'], l['b']} == {pa, pb} for l in self.friend_links)

    def _link_between(self, pa, pb):
        return next((l for l in self.friend_links if {l['a'], l['b']} == {pa, pb}), None)

    def _save_links(self):
        db_manager.db_save_world('friends', {'links': self.friend_links})

    def send_friend_request(self, sess, nickname):
        target = self.find_by_nickname(nickname)
        if target is None:
            raise Reject("Player not found")
        if target is sess:
            raise Reject("You can't add yourself")
        if self._ignored(sess, target.username):
            raise Reject("Cannot send request — blocked")
        link = self._link_between(sess.save['player_id'], target.save['player_id'])
        if link:
            if link['status'] == FRIEND_ACCEPTED:
                raise Reject("Already friends")
            if link['a'] == target.save['player_id']:          # they asked first: accept
                link['status'] = FRIEND_ACCEPTED
                self._save_links()
                return
            raise Reject("Already sent request")
        if sess.friend_count() >= MAX_FRIENDS or target.friend_count() >= MAX_FRIENDS:
            raise Reject("Friend limit reached")
        if target.save.get('user_settings', {}).get('block_friend_requests'):
            raise Reject("Player does not accept friend requests")
        self.friend_links.append({'id': self.next_link_id, 'a': sess.save['player_id'], 'b': target.save['player_id'], 'status': FRIEND_PENDING})
        self.next_link_id += 1
        self._save_links()

    def _find_link(self, link_id):
        link = next((l for l in self.friend_links if l['id'] == link_id), None)
        if link is None:
            raise Reject("Request not found")
        return link

    def accept_friend(self, sess, link_id):
        link = self._find_link(link_id)
        if link['b'] != sess.save['player_id']:
            raise Reject("Not your request")
        if link['status'] != FRIEND_PENDING:
            raise Reject("Already accepted")
        link['status'] = FRIEND_ACCEPTED
        self._save_links()

    def reject_friend(self, sess, link_id):
        link = self._find_link(link_id)
        if link['b'] != sess.save['player_id']:
            raise Reject("Not your request")
        self.friend_links.remove(link)
        self._save_links()

    def remove_friend(self, sess, link_id):
        link = self._find_link(link_id)
        if link['status'] != FRIEND_ACCEPTED or sess.save['player_id'] not in (link['a'], link['b']):
            raise Reject("Not your friend link")
        self.friend_links.remove(link)
        self._save_links()

    def ignore(self, sess, nickname, on=True):
        target = self.find_by_nickname(nickname)
        settings = sess.save.setdefault('user_settings', {})
        try:
            lst = json.loads(settings.get('ignore_list') or '[]')
        except ValueError:
            lst = []
        if on:
            if target is None:
                raise Reject("Player not found")
            if target is sess:
                raise Reject("You cannot ignore yourself")
            if self.are_friends(sess, target):
                raise Reject("You cannot ignore a friend")
            if target.username in lst:
                raise Reject("Already ignored")
            lst.append(target.username)
        else:
            if nickname not in lst:
                raise Reject("Player is not ignored")
            lst.remove(nickname)
        settings['ignore_list'] = json.dumps(lst)


_WORLD = None
_WORLD_LOCK = threading.Lock()


def get_world():
    global _WORLD
    with _WORLD_LOCK:
        if _WORLD is None:
            _WORLD = World()
        return _WORLD


def reset_world():
    """Tests only: drop the singleton so the next get_world() rebuilds from storage."""
    global _WORLD
    with _WORLD_LOCK:
        if _WORLD is not None:
            _WORLD.stop()
        _WORLD = None
