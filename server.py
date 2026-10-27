#!/usr/bin/env python3
"""
Farmer Reborn - private server.

* serves the game client from game/ (missing files are fetched from the public site once and cached),
* offers the account API (register / login / refresh / websocket-token),
* speaks the SpacetimeDB v2 websocket protocol the Unity client expects, backed by the game rules in farmer/.

The game state lives in farmer.world (shared by every connected device and player); db_manager persists it to
PostgreSQL / Redis when reachable and to JSON files otherwise.
"""

import http.server
import json
import os
import secrets
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import hashlib
import base64

import brotli  # noqa: F401  (required by farmer.wire)
import db_manager

db_manager.init_db()

from farmer import auth, data, reducers, wire, world as worldmod   # noqa: E402

PORT = int(os.environ.get('PORT', 5555))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GAME_DIR = os.path.join(BASE_DIR, "game")
OFFLINE_DIR = os.path.join(BASE_DIR, "offline_data")
REMOTE_HOST = "https://farmerreborn.de"        # only used to download missing static game files
MIN_PASSWORD_LEN = 4


def log(msg):
    sys.stdout.write(f"[{time.strftime('%d/%b/%Y %H:%M:%S')}] {msg}\n")
    sys.stdout.flush()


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
        log(msg)

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS, HEAD')
        self.send_header('Access-Control-Allow-Headers', '*')
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Content-Length', '0')
        self.end_headers()

    # ------------------------------------------------------------------ helpers

    def _body(self):
        try:
            n = int(self.headers.get('Content-Length', 0))
        except ValueError:
            n = 0
        raw = self.rfile.read(min(n, 1_000_000)) if n > 0 else b''
        try:
            parsed = json.loads(raw.decode('utf-8')) if raw else {}
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}

    def _json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _client_ip(self):
        fwd = self.headers.get('X-Forwarded-For', '')
        return fwd.split(',')[0].strip() if fwd else self.client_address[0]

    def _bearer(self):
        hdr = self.headers.get('Authorization', '')
        return hdr.split('Bearer ', 1)[1].strip() if 'Bearer ' in hdr else ''

    def _session_response(self, rec):
        id_token = auth.make_id_token(rec['username'], rec['identity'])
        return {"status": "ok", "idToken": id_token, "refreshToken": auth.create_refresh_token(rec['username']),
                "expiresIn": auth.ID_TOKEN_TTL, "username": rec['username'], "identity": rec['identity']}

    @staticmethod
    def _norm(path):
        path = path.split('?')[0]
        return path[5:] if path.startswith('/game/') else path

    # ------------------------------------------------------------------ POST

    def do_POST(self):
        path = self._norm(self.path)
        world = worldmod.get_world()

        if 'websocket-token' in path:
            self._body()
            payload = auth.verify_id_token(self._bearer())
            if not payload or world.account(payload['name']) is None:
                self._json(401, {"status": "error", "message": "Oturum geçersiz veya süresi dolmuş."})
                return
            self._json(200, {"token": auth.create_ws_token(world.account(payload['name'])['username'])})
            return

        if 'auth/refresh' in path:
            body = self._body()
            username = auth.redeem_refresh_token(body.get('refreshToken') or body.get('refresh_token') or '')
            rec = world.account(username) if username else None
            if not rec:
                self._json(401, {"status": "error", "message": "Oturum süresi doldu, lütfen tekrar giriş yapın."})
                return
            resp = self._session_response(rec)
            resp["refreshToken"] = body.get('refreshToken') or body.get('refresh_token')   # not rotated: the page keeps the old one
            self._json(200, resp)
            return

        if path.startswith('/api/auth/register') or path.startswith('/auth/register'):
            body = self._body()
            username = (body.get('username') or body.get('email') or body.get('name') or '').strip()
            if '@' in username:
                username = username.split('@')[0]
            password = body.get('password') or ''
            key = f"register:{self._client_ip()}"
            if not auth.check_login_allowed(key):
                self._json(429, {"status": "error", "message": "Çok fazla deneme. Birkaç dakika sonra tekrar deneyin."})
                return
            auth.record_login(key, False)          # every registration attempt counts towards the limit
            if len(password) < MIN_PASSWORD_LEN or len(password) > 128:
                self._json(400, {"status": "error", "message": f"Şifre en az {MIN_PASSWORD_LEN} karakter olmalı."})
                return
            try:
                rec, sess = world.create_account(username, password)
            except worldmod.Reject as e:
                self._json(400, {"status": "error", "message": str(e)})
                return
            with world.lock:
                sess.save['language'] = int(body.get('language', 0)) if str(body.get('language', 0)).isdigit() else 0
                world.persist(sess)
            log(f"🌾 [KAYIT] Yeni çiftlik: {rec['username']}")
            self._json(200, self._session_response(rec))
            return

        if path.startswith('/api/auth/login') or path.startswith('/auth/login'):
            body = self._body()
            username = (body.get('username') or body.get('name') or '').strip()
            if '@' in username:
                username = username.split('@')[0]
            password = body.get('password') or ''
            if not username or not password:
                self._json(400, {"status": "error", "message": "Kullanıcı adı ve şifre zorunludur."})
                return
            key = f"login:{self._client_ip()}:{username.lower()}"
            if not auth.check_login_allowed(key):
                self._json(429, {"status": "error", "message": "Çok fazla hatalı deneme. 5 dakika sonra tekrar deneyin."})
                return
            rec = world.account(username)
            ok, rehash = auth.verify_password(rec.get('password', ''), password) if rec else (False, False)
            auth.record_login(key, ok)
            if not ok:
                self._json(401, {"status": "error", "message": "Hatalı kullanıcı adı veya şifre."})
                return
            if rehash:
                rec['password'] = auth.hash_password(password)
                db_manager.db_save_user(rec)
            log(f"🔑 [GİRİŞ] {rec['username']}")
            self._json(200, self._session_response(rec))
            return

        if path.startswith('/api/offline/backup'):
            self._body()
            # Every action is saved the moment it happens; this endpoint only answers the page's auto-save button.
            self._json(200, {"status": "ok", "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"), "tiles_count": 0})
            return

        if path.startswith('/telemetry'):
            self._body()
            self.send_response(200)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        self._json(404, {"status": "error", "message": "Bulunamadı"})

    def do_DELETE(self):
        self._json(404, {"status": "error", "message": "Bulunamadı"})

    # ------------------------------------------------------------------ GET

    def do_GET(self):
        if '/root/Addressables/' in self.path:
            self.path = self.path.replace('/root/Addressables/', '/Addressables/')
        path = self._norm(self.path)

        if self.headers.get('Upgrade', '').lower() == 'websocket':
            self.close_connection = True
            self.handle_websocket()
            return

        if path.startswith('/api/offline/status'):
            self._json(200, {"offline_mode": True, "has_savegame": False, "save_info": None})
            return

        if path.startswith('/api/wheel/odds'):
            self._json(200, wheel_odds_summary())
            return

        if path.startswith('/api/accounts'):
            self._json(200, [])
            return

        if self.path.startswith('/telemetry/whoami'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Content-Length', '9')
            self.end_headers()
            self.wfile.write(b'127.0.0.1')
            return

        super().do_GET()

    # ------------------------------------------------------------------ websocket

    def handle_websocket(self):
        """Authenticate with a websocket token, then run the SpacetimeDB protocol for this device."""
        world = worldmod.get_world()
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        token = (qs.get('token') or [''])[0] or self._bearer()
        username = auth.resolve_ws_token(token)
        if username is None:
            payload = auth.verify_id_token(token)       # a valid idToken may open the socket directly
            username = payload['name'] if payload else None
        rec = world.account(username) if username else None
        if rec is None:
            body = b'{"status":"error","message":"Oturum gecersiz"}'
            self.send_response(401)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        key = self.headers.get('Sec-WebSocket-Key', '')
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.connection.sendall((
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\nSec-WebSocket-Protocol: v2.bsatn.spacetimedb\r\n\r\n").encode())

        sock = self.connection
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        sess = world.session(rec['username'])
        conn = world.attach(sess, sock)
        conn.send(wire.msg_initial_connection(sess.ident, secrets.token_bytes(16), auth.make_id_token(rec['username'], rec['identity'])))
        log(f"🌾 [WS] {sess.username} bağlandı ({len(sess.conns)} cihaz)")
        world.flush(None, None)                            # others learn that this player is online

        stop = threading.Event()
        threading.Thread(target=self._heartbeat, args=(conn, stop), daemon=True).start()
        try:
            while conn.alive:
                opcode, payload = wire.read_ws_frame(sock)
                if opcode is None or opcode == 8:
                    break
                if opcode == 9:
                    conn.send_raw(wire.pack_ws_frame(payload, 10))
                    continue
                if opcode != 2 or not payload:
                    continue
                msg = wire.parse_client_message(payload)
                if msg is None:
                    continue
                try:
                    if msg['kind'] == 'subscribe':
                        world.handle_subscribe(conn, msg)
                        if conn.initial_qs is None and any(q.table == 'achievement' for q in conn.subs.get(msg['qs'], [])):
                            conn.initial_qs = msg['qs']
                        world.flush(None, None)            # other devices / players may care about the new subscription state
                    elif msg['kind'] == 'unsubscribe':
                        world.handle_unsubscribe(conn, msg)
                    elif msg['kind'] == 'reducer':
                        reducers.dispatch(world, conn, msg['req'], msg['name'], msg['args'], log)
                except (BrokenPipeError, ConnectionResetError):
                    break
                except Exception as e:
                    import traceback
                    log(f"❌ [WS] işlem hatası: {e}\n{traceback.format_exc()}")
        finally:
            stop.set()
            world.detach(conn)
            log(f"🌾 [WS] {sess.username} ayrıldı")

    @staticmethod
    def _heartbeat(conn, stop):
        while not stop.wait(1.5):
            qs = conn.initial_qs
            if qs is None or not conn.alive:
                continue
            now = int(time.time() * 1_000_000)
            row = b'\x00' + struct.pack('<Q', now)
            old = [b'\x00' + struct.pack('<Q', conn.last_heartbeat)] if conn.last_heartbeat else []
            conn.last_heartbeat = now
            conn.send(wire.msg_transaction_update({qs: {'server_heartbeat': ([row], old)}}))

    # ------------------------------------------------------------------ static files (cached from the public site)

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

def wheel_odds_summary():
    """Percentages shown in the page's wheel dialog, from the same weights the server rolls with."""
    label = {"xp": "⭐ XP (seviye × 1000)", "money": "💵 Para (seviye × 1000)", "gold": "💰 50 Altın", "spinTickets": "🎟️ Altın Bilet",
             "moneySpinTickets": "🎫 Para Bileti", "magicDust": "🔮 250 Sihirli Toz", "jobEnergy": "⚡ İş Enerjisi",
             "premiumFertilizer": "🧪 500 Altın Gübre", "premiumFeed": "🌽 500 Altın Yem", "specialSeed": "🌱 Özel Tohum"}

    def table(slots):
        total = sum(s['weight'] for s in slots) or 1
        merged = {}
        for s in slots:
            merged[s['reward_type']] = merged.get(s['reward_type'], 0) + s['weight']
        return [{"reward": label.get(k, k), "type": k, "percent": round(100 * w / total, 1)}
                for k, w in sorted(merged.items(), key=lambda kv: -kv[1])]

    return {"gold": table(data.GOLD_WHEEL_SLOTS), "money": table(data.MONEY_WHEEL_SLOTS)}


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
    worldmod.get_world()
    url = f"http://localhost:{port}/game/"
    print("=" * 65)
    print(" 🌾 Farmer Reborn - Özel Sunucu")
    print("=" * 65)
    print(f" Sunucu adresi: {url}")
    print(" Çoklu cihaz, pazar, sohbet ve arkadaşlık desteklenir")
    print(" Çıkmak için: Ctrl+C")
    print("=" * 65)
    if not os.environ.get('DOCKER_CONTAINER'):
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
