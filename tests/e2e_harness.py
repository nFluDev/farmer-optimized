"""Protocol-level harness: runs the real server in-process and talks to it over real HTTP and WebSocket.

The fake client keeps a table cache modelled on the SpacetimeDB SDK bundled in offline_data/server_module.js
(rows keyed by primary key with a reference count; an insert and a delete of one key inside a message merge
into an update). `assert_synced` then proves the invariant that matters for this project: whatever the client
caches is exactly what the server believes it sent.

Storage is replaced by in-memory dicts, so running this never touches offline_data/ or a database.
Set FARMER_SERVER_DIR to point it at another checkout.
"""
import base64
import contextlib
import copy
import http.client
import http.server
import io
import json
import os
import socket
import struct
import sys
import threading
import time

import brotli

os.environ.setdefault("SERVER_SECRET", "test-secret-" + "x" * 40)      # never touch the real key store
SERVER_DIR = os.environ.get("FARMER_SERVER_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, SERVER_DIR)

with contextlib.redirect_stdout(io.StringIO()):
    import db_manager
    import server
    from farmer import auth, data, rows, wire, world as worldmod

USERS, FARMS, DOCS = {}, {}, {}
db_manager.db_load_users = lambda: copy.deepcopy(USERS)
db_manager.db_save_user = lambda rec: USERS.__setitem__(rec['username'].lower(), copy.deepcopy(rec)) or True
db_manager.db_load_user = lambda u: copy.deepcopy(USERS.get(u.strip().lower()))
db_manager.db_create_user = lambda rec: False if rec['username'].lower() in USERS else (USERS.__setitem__(rec['username'].lower(), copy.deepcopy(rec)) or True)
db_manager.db_load_farm = lambda u: copy.deepcopy(FARMS.get(u.strip().lower()))
db_manager.db_save_farm = lambda u, d: FARMS.__setitem__(u.strip().lower(), json.loads(json.dumps(d))) or True
db_manager.db_load_world = lambda k, default=None: copy.deepcopy(DOCS.get(k, default))
db_manager.db_save_world = lambda k, v: DOCS.__setitem__(k, json.loads(json.dumps(v))) or True
LOG = []
server.log = lambda msg: LOG.append(msg)

PK_LEN = {  # table -> primary key prefix length (everything else is keyed by the whole row)
    'farm_tile': 8, 'player': 32, 'player_presence': 32, 'player_character': 32, 'my_resources': 32, 'player_wallet': 32,
    'my_settings': 32, 'warehouse_capacity': 32, 'battle_pass_claim': 8, 'achievement': 8, 'my_quests': 8,
    'my_backgrounds': 8, 'my_special_crops': 8, 'my_warehouse': 8, 'my_spin_results': 8, 'friend_link': 8,
    'public_chat_message': 8, 'my_whispers': 8, 'global_config': 1, 'server_heartbeat': 1,
}


def start_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.LocalGameHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def http_json(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {'Content-Type': 'application/json', **(headers or {})}
    c.request(method, path, json.dumps(body) if body is not None else None, h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw) if raw else {}
    except ValueError:
        return r.status, {}


def register(port, name, password="secret1", lang=0):
    return http_json(port, 'POST', '/game/api/auth/register', {'username': name, 'password': password, 'language': lang})


def login(port, name, password="secret1"):
    return http_json(port, 'POST', '/game/api/auth/login', {'username': name, 'password': password})


def ws_status(port, token_query):
    """Open a websocket without the full client and report the HTTP status line."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /game/spacetimedb/v1/database/x/subscribe{token_query} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    first = s.recv(200).split(b"\r\n")[0].decode()
    s.close()
    return first


# ---------------------------------------------------------------- client-side table cache


class Cache:
    def __init__(self):
        self.t = {}

    def key(self, table, row):
        n = PK_LEN.get(table)
        return row[:n] if n else row

    def apply(self, updates):
        by_table = {}
        for name, ins, dele in updates:
            d = by_table.setdefault(name, ([], []))
            d[0].extend(ins)
            d[1].extend(dele)
        for name, (ins, dele) in by_table.items():
            store = self.t.setdefault(name, {})
            im, dm = {}, {}
            for row in ins:
                k = self.key(name, row)
                im.setdefault(k, [row, 0])[1] += 1
            for row in dele:
                k = self.key(name, row)
                dm.setdefault(k, [row, 0])[1] += 1
            for k, (row, cnt) in im.items():
                if k in dm:
                    delta = cnt - dm.pop(k)[1]
                    store[k] = [row, max(1, store[k][1] + delta)] if k in store else [row, max(1, cnt)]
                else:
                    store[k] = [row, store.get(k, [row, 0])[1] + cnt]
            for k, (row, cnt) in dm.items():
                if k in store:
                    if store[k][1] <= cnt:
                        del store[k]
                    else:
                        store[k][1] -= cnt

    def rows(self, table):
        return [v[0] for v in self.t.get(table, {}).values()]


class Client:
    """One device: logs in over HTTP, opens the websocket and keeps a cache of what the server sends."""

    def __init__(self, port, name, password="secret1", auto_login=True):
        self.port, self.name = port, name
        status, body = login(port, name, password)
        if status != 200:
            status, body = register(port, name, password)
        assert status == 200, body
        self.id_token, self.refresh = body['idToken'], body['refreshToken']
        status, tok = http_json(port, 'POST', '/game/v1/identity/websocket-token', {}, {'Authorization': 'Bearer ' + self.id_token})
        assert status == 200, tok
        self.world = worldmod.get_world()
        self.rec = self.world.account(name)
        self.ident = auth.identity_bytes(self.rec['identity'])
        self.cache, self.buf, self.next_req, self.msgs = Cache(), b"", 100, []
        self.sock = socket.create_connection(("127.0.0.1", port))
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /game/spacetimedb/v1/database/x/subscribe?token={tok['token']} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           f"Sec-WebSocket-Protocol: v2.bsatn.spacetimedb\r\n\r\n").encode())
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(4096)
        self.buf = self.buf.split(b"\r\n\r\n", 1)[1]
        self.sock.settimeout(8)
        self.pump(quiet=0.4)
        self.fixtures = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'queries.json')))
        if auto_login:
            self.start()

    # --- transport
    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError
            self.buf += chunk
        v, self.buf = self.buf[:n], self.buf[n:]
        return v

    def message(self):
        data_ = b""
        while True:
            head = self._read(2)
            fin, op, ln = head[0] & 0x80, head[0] & 0xF, head[1] & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(ln)
            if op in (8, 9, 10):
                continue
            data_ += payload
            if fin:
                return data_

    def send(self, payload):
        mask, n = os.urandom(4), len(payload)
        hdr = bytes([0x82]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536
                               else bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def handle(self, msg):
        body = brotli.decompress(msg[1:]) if msg[0] == 1 else msg[1:]
        r = wire.Reader(body)
        tag = r.u8()
        info = {"tag": tag}
        if tag == 0:
            info["identity"] = r.raw(32)
        elif tag == 1:
            req, qs = r.u32(), r.u32()
            ups = []
            for _ in range(r.u32()):
                name = r.string()
                ups.append((name, wire.decode_row_list(r), []))
            self.cache.apply(ups)
            info.update(req=req, qs=qs, tables=[u[0] for u in ups])
        elif tag == 2:
            req, qs = r.u32(), r.u32()
            ups = []
            if r.u8() == 0:
                for _ in range(r.u32()):
                    name = r.string()
                    ups.append((name, [], wire.decode_row_list(r)))
            self.cache.apply(ups)
            info.update(req=req, qs=qs)
        elif tag == 4:
            self.cache.apply(self._updates(r))
            info["tables"] = []
        elif tag == 6:
            req = r.u32()
            r.u64()
            out = r.u8()
            info.update(req=req, ok=(out == 0))
            if out == 0:
                r.raw(r.u32())
                self.cache.apply(self._updates(r))
        return info

    @staticmethod
    def _updates(r):
        out = []
        for _ in range(r.u32()):
            r.u32()
            for _ in range(r.u32()):
                name = r.string()
                for _ in range(r.u32()):
                    tag = r.u8()
                    ins = wire.decode_row_list(r)
                    dele = wire.decode_row_list(r) if tag == 0 else []
                    out.append((name, ins, dele))
        return out

    def pump(self, until=None, quiet=0.5):
        seen = []
        self.sock.settimeout(quiet if until is None else 8)
        while True:
            try:
                info = self.handle(self.message())
            except socket.timeout:
                return seen
            seen.append(info)
            self.msgs.append(info)
            if until and until(info):
                return seen

    def drain(self, seconds):
        """Keep reading for a fixed time (pump(quiet=..) would never return while heartbeats keep arriving)."""
        end = time.time() + seconds
        while time.time() < end:
            self.sock.settimeout(max(0.05, end - time.time()))
            try:
                info = self.handle(self.message())
            except socket.timeout:
                break
            self.msgs.append(info)

    # --- protocol operations
    def subscribe(self, qs, queries, quiet=0.7):
        self.next_req += 1
        body = b"\x00" + struct.pack("<II", self.next_req, qs) + struct.pack("<I", len(queries))
        for q in queries:
            body += wire.pstr(q)
        self.send(body)
        return self.pump(quiet=quiet)

    def unsubscribe(self, qs, flags=1):
        self.next_req += 1
        self.send(b"\x01" + struct.pack("<II", self.next_req, qs) + bytes([flags]))
        return self.pump(quiet=0.5)

    def fmt(self, key, **extra):
        ident = "0x" + self.ident[::-1].hex().upper()
        return [q.format(identity=ident, player_id=self.rec['player_id'], **extra) for q in self.fixtures[key]]

    def start(self):
        """What the real client does on login: the big first subscription, social queries, then the own farm."""
        self.subscribe(1, self.fmt('q1'), quiet=1.5)
        self.subscribe(2, self.fmt('q2'), quiet=0.5)
        self.subscribe(3, self.fmt('q3'), quiet=0.6)

    def call(self, name, args=b""):
        self.next_req += 1
        req = self.next_req
        nb = name.encode()
        self.send(b"\x03" + struct.pack("<I", req) + b"\x00" + struct.pack("<I", len(nb)) + nb + struct.pack("<I", len(args)) + args)
        res = self.pump(until=lambda i: i["tag"] == 6 and i.get("req") == req)
        self.pump(quiet=0.25)                   # let any pushes triggered by this call settle
        return [i for i in res if i["tag"] == 6 and i.get("req") == req][0]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    # --- state readers
    @property
    def sess(self):
        return self.world.session(self.name)

    def wallet(self):
        r = next(x for x in self.cache.rows('player_wallet') if x[:32] == self.ident)
        return struct.unpack_from("<qqq", r, 32)          # money, gold, xp

    def resources(self):
        r = next(x for x in self.cache.rows('my_resources') if x[:32] == self.ident)
        i32 = lambda o: struct.unpack_from("<i", r, o)[0]
        return {"fuel": i32(32), "refresher": i32(36), "fertilizer": i32(40), "premium_fertilizer": i32(44), "feed": i32(48),
                "premium_feed": i32(52), "magic_dust": i32(56), "job_energy": i32(60), "spin_tickets": i32(72), "pass_xp": i32(76),
                "premium_pass": r[80], "login_streak": struct.unpack_from("<I", r, 81)[0], "last_login": r[104:114].decode(),
                "pass_discount": r[130], "money_tickets": i32(131)}

    def tiles(self):
        out = {}
        for row in self.cache.rows('farm_tile'):
            if row[8:40] == self.ident:
                out[struct.unpack_from("<Q", row, 0)[0]] = (struct.unpack_from("<H", row, 40)[0], struct.unpack_from("<H", row, 42)[0])
        return out

    def players(self):
        """nickname -> dict(online, level, farm_size, player_id) from the cached player table."""
        out = {}
        for r in self.cache.rows('player'):
            rd = wire.Reader(r, 32)
            pid = rd.u64()
            name = rd.string()
            money, gold, xp_ = struct.unpack("<qqq", rd.raw(24))
            level = rd.u32()
            online = rd.u8()
            rd.u8()
            farm = rd.u8()
            rd.u8()
            rd.u8()
            rd.u8()
            friends = rd.u32()
            out[name] = {"player_id": pid, "online": bool(online), "level": level, "farm_size": farm, "friends": friends, "ident": r[:32]}
        return out

    def presences(self):
        """nickname -> dict(location, farm_owner, row, col, target) for presence rows currently cached."""
        out = {}
        for r in self.cache.rows('player_presence'):
            rd = wire.Reader(r, 32)
            loc = rd.u8()
            owner = rd.raw(32)
            name = rd.string()
            row, col, trow, tcol = struct.unpack("<HHHH", rd.raw(8))
            out[name] = {"location": loc, "farm_owner": owner, "row": row, "col": col, "target": (trow, tcol)}
        return out

    def chat(self):
        """[(sender, type, text)] from the cached public chat table, oldest first."""
        out = []
        for r in sorted(self.cache.rows('public_chat_message'), key=lambda x: struct.unpack_from("<Q", x, 0)[0]):
            rd = wire.Reader(r, 8 + 32)
            sender = rd.string()
            rd.u8()
            rd.string()
            rd.string()
            ctype = rd.u8()
            rd.raw(32)
            out.append((sender, ctype, rd.string()))
        return out

    def whispers(self):
        out = []
        for r in self.cache.rows('my_whispers'):
            rd = wire.Reader(r, 8 + 32)
            sender = rd.string()
            rd.u8()
            rd.string()
            rd.string()
            rd.raw(32)
            rd.string()
            out.append((sender, rd.string()))
        return out

    def friend_links(self):
        return {struct.unpack_from("<Q", r, 0)[0]: struct.unpack_from("<QQB", r, 8) for r in self.cache.rows('friend_link')}


def assert_synced(client):
    """The client's cache must equal what the server thinks it sent (rows and reference counts)."""
    world = client.world
    conn = world.sessions[client.name.lower()].conns[-1]
    with world.lock:
        expected, counts = {}, {}
        for (qs, table), rowmap in conn.mir.items():
            bucket = expected.setdefault(table, {})
            cnt = counts.setdefault(table, {})
            for pk, row in rowmap.items():
                bucket[pk] = row
                cnt[pk] = cnt.get(pk, 0) + 1
    problems = []
    for table, rowmap in expected.items():
        have = client.cache.t.get(table, {})
        for pk, row in rowmap.items():
            got = have.get(client.cache.key(table, row))
            if got is None:
                problems.append(f"{table}: missing a row the server sent")
            elif got[0] != row:
                problems.append(f"{table}: stale row")
            elif got[1] != counts[table][pk]:
                problems.append(f"{table}: reference count {got[1]} != {counts[table][pk]}")
        if len(have) != len(rowmap):
            # the template tables that are not modelled never appear in conn.mir; only compare modelled ones
            if table in PK_LEN:
                problems.append(f"{table}: client holds {len(have)} rows, server sent {len(rowmap)}")
    return problems
