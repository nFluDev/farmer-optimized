#!/usr/bin/env python3
"""
Farmer Reborn - High-Performance Multi-Threaded Local Server
- ThreadingHTTPServer for concurrent non-blocking requests
- Dynamic remote asset auto-caching (Addressables & StreamingAssets)
- HTTP 206 Range request & ETag / 304 Not Modified caching support
- Reverse proxy for SpacetimeDB & game APIs
- Zero-telemetry performance optimizations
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

PORT = int(os.environ.get('PORT', 5555))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GAME_DIR = os.path.join(BASE_DIR, "game")
OFFLINE_DIR = os.path.join(BASE_DIR, "offline_data")
os.makedirs(OFFLINE_DIR, exist_ok=True)
ACCOUNTS_FILE = os.path.join(OFFLINE_DIR, "accounts.json")
IS_OFFLINE_MODE = os.environ.get('OFFLINE_MODE', '0') == '1'
REMOTE_HOST = "https://farmerreborn.de"
LAST_AUTH_HEADER = None

def load_accounts():
    if os.path.exists(ACCOUNTS_FILE):
        try:
            with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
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

def run_spacetimedb_sql(sql_str):
    """Execute raw SQL query against live SpacetimeDB."""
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
    """Fetch all player rows and tiles from SpacetimeDB and save to disk."""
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
            if not target_ident and not target_nick:
                target_nick = "Noxaren"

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

        if target_nick:
            nick_path = os.path.join(OFFLINE_DIR, f"savegame_{target_nick}.json")
            with open(nick_path, "w", encoding="utf-8") as f:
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
        # Offline API Endpoints
        if self.path.startswith('/api/offline/backup'):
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

        if self.path.startswith('/api/offline/toggle'):
            global IS_OFFLINE_MODE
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
        if self.path.startswith('/telemetry'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return

        # VDS Accounts Storage API
        if self.path.startswith('/api/accounts'):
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

        # Reverse proxy ALL other POST requests to REMOTE_HOST (fixes login 404)
        self.proxy_request('POST')

    def do_DELETE(self):
        if self.path.startswith('/api/accounts'):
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
        # Normalize /root/Addressables/ or /game/root/Addressables/ to /Addressables/
        if '/root/Addressables/' in self.path:
            self.path = self.path.replace('/root/Addressables/', '/Addressables/')

        # VDS Accounts Storage API
        if self.path.startswith('/api/accounts'):
            accs = load_accounts()
            resp_bytes = json.dumps(accs, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        # Offline Status Check
        if self.path.startswith('/api/offline/status'):
            save_path = os.path.join(OFFLINE_DIR, "savegame.json")
            has_save = os.path.exists(save_path)
            save_info = None
            if has_save:
                try:
                    with open(save_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    p_row = data.get("player", [{}])[0].get("rows", [[]])[0]
                    save_info = {
                        "nickname": data.get("nickname"),
                        "saved_at": data.get("saved_at"),
                        "tiles_count": len(data.get("farm_tile", [{}])[0].get("rows", [])),
                        "money": p_row[3] if len(p_row) > 3 else 0,
                        "gold": p_row[4] if len(p_row) > 4 else 0,
                        "level": p_row[6] if len(p_row) > 6 else 1,
                    }
                except Exception:
                    pass
            res = {
                "offline_mode": IS_OFFLINE_MODE,
                "has_savegame": has_save,
                "save_info": save_info,
                "wheel_boost": {
                    "gold_slot_7": "25 ağırlık (5 Kat Artırıldı! Normal: %4.76 ➔ %23.8)",
                    "gold_ticket_slot_7": "25 ağırlık (5 Kat Artırıldı! Normal: %3.8 ➔ %19.2)",
                    "money_ticket_slot_3": "25 ağırlık (2.5 Kat Artırıldı! Normal: %7.7 ➔ %19.2)"
                }
            }
            resp_bytes = json.dumps(res, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)
            return

        # WebSocket Upgrade Handling (SpacetimeDB proxy with same-origin)
        if self.headers.get('Upgrade', '').lower() == 'websocket':
            self.close_connection = True
            self.proxy_websocket()
            return

        if self.path.startswith('/telemetry/whoami'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.end_headers()
            self.wfile.write(b'127.0.0.1')
            return

        # Reverse proxy for SpacetimeDB and API GET requests
        if any(self.path.startswith(p) for p in [
            '/game/spacetimedb', '/spacetimedb',
            '/game/api', '/api',
            '/v1', '/identity', '/auth', '/oauth'
        ]):
            self.proxy_request('GET')
            return

        super().do_GET()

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

            # Build upgrade request to remote server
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

            # Read response header from remote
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
                self.log_message(f"⚠️ Remote WebSocket Handshake Failed:\n{header_str}\nBody: {remaining[:200].decode('utf-8', errors='ignore')}")
                try:
                    self.connection.sendall(resp_header)
                except Exception:
                    pass
                return

            # Handshake successful (101 Switching Protocols), forward to client
            self.connection.sendall(header_part + b"\r\n\r\n")

            # Setup packet recorder session
            session_dir = os.path.join(BASE_DIR, "recorded_packets", f"session_{int(time.time())}")
            os.makedirs(session_dir, exist_ok=True)
            pkt_idx = 0

            if remaining:
                pkt_idx += 1
                pkt_file = os.path.join(session_dir, f"{pkt_idx:04d}_S2C_{len(remaining)}b.bin")
                try:
                    with open(pkt_file, "wb") as f:
                        f.write(remaining)
                except Exception:
                    pass
                self.log_message(f"📦 [S2C #{pkt_idx}] {len(remaining)} bytes (Handshake payload)")
                self.connection.sendall(remaining)

            # Bidirectional pipe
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
                    direction = "S2C" if is_s2c else "C2S"
                    try:
                        while True:
                            data = s.recv(65536)
                            if not data:
                                return
                            pkt_idx += 1
                            pkt_file = os.path.join(session_dir, f"{pkt_idx:04d}_{direction}_{len(data)}b.bin")
                            try:
                                with open(pkt_file, "wb") as f:
                                    f.write(data)
                            except Exception:
                                pass

                            # Capture official world template
                            if is_s2c and len(data) > 10000:
                                template_file = os.path.join(OFFLINE_DIR, "official_subscribe_template.bin")
                                try:
                                    with open(template_file, "wb") as f:
                                        f.write(data)
                                    self.log_message(f"🌟 [TEMPLATE CAPTURED] Saved official SubscribeApplied template ({len(data)} bytes) to {template_file}!")
                                except Exception:
                                    pass

                            self.log_message(f"📦 [{direction} #{pkt_idx}] {len(data)} bytes")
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
        # Normalize backend endpoints to /game/ prefix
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

        # 🎡 5X BOOST INTERCEPTOR for Wheel of Fortune Drop Rates
        if body and '/sql' in path:
            body_str = body.decode('utf-8', errors='ignore')
            if 'gold_wheel_reward' in body_str:
                sql_file = os.path.join(OFFLINE_DIR, "gold_wheel_reward_sql.json")
                if os.path.exists(sql_file):
                    self.log_message("🎡 [5X BOOST] Intercepted gold_wheel_reward SQL -> Serving 5x Gold Drop Rates!")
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
                    self.log_message("🎡 [5X BOOST] Intercepted money_wheel_reward SQL -> Serving 5x Ticket Drop Rates!")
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

        is_auth = any(term in path for term in ['auth', 'login', 'token', 'identity'])
        if is_auth:
            has_auth = 'yes' if any(k.lower() == 'authorization' for k in self.headers) else 'no'
            self.log_message(f"🔑 [AUTH PROXY] {method} {path} -> {target_url} (AuthHeader: {has_auth})")

        req = urllib.request.Request(target_url, data=body, headers=headers, method=method)
        skip_resp_headers = {'transfer-encoding', 'content-length', 'access-control-allow-origin', 'connection', 'server', 'date'}
        is_secure = (self.headers.get('X-Forwarded-Proto', '').lower() == 'https' or
                     os.environ.get('DOCKER_CONTAINER') == '1' or
                     self.headers.get('Host', '').endswith('.dev') or
                     self.headers.get('Host', '').endswith('.com'))
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_body = resp.read()
                if is_auth:
                    self.log_message(f"🔑 [AUTH PROXY] HTTP {resp.status} ({len(resp_body)} bytes): {resp_body[:160].decode('utf-8', errors='ignore')}")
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
            if is_auth:
                self.log_message(f"❌ [AUTH PROXY] HTTP {e.code}: {err_body[:160].decode('utf-8', errors='ignore')}")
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
        """Auto-download missing asset bundles or files from farmerreborn.de."""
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
                        self.log_message(f"⚠️ Uzak sunucu HTML döndürdü, kaydedilmedi: {rel}")
                        return False
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    with open(local_path, 'wb') as f:
                        f.write(data)
                    self.log_message(f"✓ İndirildi ve kaydedildi ({len(data)} bayt): {rel}")
                    return True
        except Exception as e:
            # Fallback attempt without /game/ prefix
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

        # Redirect root / or /game to /game/ so Unity runs with correct relative paths identical to official site and localhost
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

        # Normalize directory
        if os.path.isdir(local_path):
            local_path = os.path.join(local_path, 'index.html')

        # Auto-download if missing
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

            # HTTP 304 conditional get
            if_none_match = self.headers.get('If-None-Match')
            if if_none_match and if_none_match == etag:
                self.send_response(304)
                self.end_headers()
                f.close()
                return None

            # Handle HTTP Range requests (206 Partial Content)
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

            # Caching strategy
            if any(local_path.endswith(ext) for ext in ['.bundle', '.wasm', '.unityweb', '.bin', '.hash', '.png']):
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            else:
                self.send_header("Cache-Control", "no-cache")

            # Brotli compression header for pre-compressed UnityWeb files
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
        """Safe file copying respecting Range length and ignoring client broken pipes."""
        length = self.range_length
        try:
            if length is not None:
                remaining = length
                bufsize = 64 * 1024
                while remaining > 0:
                    read_len = min(bufsize, remaining)
                    buf = source.read(read_len)
                    if not buf:
                        break
                    outputfile.write(buf)
                    remaining -= len(buf)
            else:
                bufsize = 64 * 1024
                while True:
                    buf = source.read(bufsize)
                    if not buf:
                        break
                    outputfile.write(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass

def clean_corrupted_cache():
    """Inspect Addressables directory and delete any corrupted/HTML-saved files."""
    addr_dir = os.path.join(GAME_DIR, 'Addressables')
    if not os.path.exists(addr_dir):
        return

    for root, _, files in os.walk(addr_dir):
        for fname in files:
            fpath = os.path.join(root, fname)
            try:
                sz = os.path.getsize(fpath)
                # Any HTML error page saved as asset
                if sz < 10000:
                    with open(fpath, 'rb') as f:
                        header = f.read(100).lower()
                        if b'<!doctype' in header or b'<html' in header or b'404 not found' in header:
                            print(f"🗑️ Bozuk/HTML önbellek dosyası temizlendi: {fname}")
                            os.remove(fpath)
            except Exception as e:
                print(f"Uyarı (önbellek kontrolü): {e}")

    # Ensure catalog_20261020102358.bin exists and is valid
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
    print("=" * 60)
    print(" 🌾 Farmer Reborn - Yerel Sunucu (Lag-Free Local Client)")
    print("=" * 60)
    print(f" Sunucu adresi: {url}")
    print(" Çoklu iş parçacığı (Multi-Threaded) & HTTP Range desteği aktif")
    print(" Otomatik Varlık İndirme & Önbellek (Auto-Cache) aktif")
    print(" Performans modu ve düşük DPR ayarı aktif (kasma önleme açık)")
    print(" Çıkmak için: Ctrl+C")
    print("=" * 60)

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
