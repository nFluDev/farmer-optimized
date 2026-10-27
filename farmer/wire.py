"""Wire format: websocket frames, BSATN row lists and the SpacetimeDB v2 server/client messages the game uses.

Everything here is pure (no game state), so it can be tested on its own.
"""
import struct
import brotli

# ---------------------------------------------------------------- websocket framing (server side)


def pack_ws_frame(payload, opcode=2):
    n = len(payload)
    b0 = 0x80 | opcode
    if n < 126:
        head = bytes([b0, n])
    elif n <= 65535:
        head = bytes([b0, 126]) + struct.pack('>H', n)
    else:
        head = bytes([b0, 127]) + struct.pack('>Q', n)
    return head + payload


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def read_ws_frame(sock):
    """Read one frame -> (opcode, payload); (None, None) when the peer is gone."""
    try:
        head = _recv_exact(sock, 2)
        if head is None:
            return None, None
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        n = head[1] & 0x7F
        if n == 126:
            ext = _recv_exact(sock, 2)
            if ext is None:
                return None, None
            n = struct.unpack('>H', ext)[0]
        elif n == 127:
            ext = _recv_exact(sock, 8)
            if ext is None:
                return None, None
            n = struct.unpack('>Q', ext)[0]
        mask = _recv_exact(sock, 4) if masked else None
        if masked and mask is None:
            return None, None
        data = _recv_exact(sock, n) if n else b''
        if data is None:
            return None, None
        if masked:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return opcode, data
    except OSError:
        return None, None


def fragment_ws(payload, chunk_size=4096):
    """Split one big binary message into continuation frames (the browser buffers them)."""
    out = []
    total = len(payload)
    offset = 0
    first = True
    while offset < total:
        chunk = payload[offset:offset + chunk_size]
        offset += len(chunk)
        fin = offset >= total
        out.append(_frame_header(chunk, fin, 2 if first else 0) + chunk)
        first = False
    return b''.join(out)


def _frame_header(chunk, fin, opcode):
    n = len(chunk)
    b0 = (0x80 if fin else 0x00) | opcode
    if n < 126:
        return bytes([b0, n])
    if n <= 65535:
        return bytes([b0, 126]) + struct.pack('>H', n)
    return bytes([b0, 127]) + struct.pack('>Q', n)


# ---------------------------------------------------------------- BSATN primitives


def pstr(s):
    b = s.encode('utf-8') if isinstance(s, str) else bytes(s)
    return struct.pack('<I', len(b)) + b


class Reader:
    def __init__(self, buf, pos=0):
        self.b = buf
        self.i = pos

    def u8(self):
        v = self.b[self.i]
        self.i += 1
        return v

    def u16(self):
        v = struct.unpack_from('<H', self.b, self.i)[0]
        self.i += 2
        return v

    def u32(self):
        v = struct.unpack_from('<I', self.b, self.i)[0]
        self.i += 4
        return v

    def u64(self):
        v = struct.unpack_from('<Q', self.b, self.i)[0]
        self.i += 8
        return v

    def raw(self, n):
        v = self.b[self.i:self.i + n]
        if len(v) != n:
            raise ValueError('short buffer')
        self.i += n
        return v

    def string(self):
        return self.raw(self.u32()).decode('utf-8', 'replace')

    def left(self):
        return len(self.b) - self.i


def encode_row_list(rows):
    """BsatnRowList: FixedSize when every row has the same length, RowOffsets otherwise."""
    rows = list(rows)
    if not rows:
        return b'\x00' + struct.pack('<H', 0) + struct.pack('<I', 0)
    lens = {len(r) for r in rows}
    data = b''.join(rows)
    if len(lens) == 1:
        return b'\x00' + struct.pack('<H', lens.pop()) + struct.pack('<I', len(data)) + data
    offs = []
    pos = 0
    for r in rows:
        offs.append(pos)
        pos += len(r)
    return b'\x01' + struct.pack('<I', len(offs)) + b''.join(struct.pack('<Q', o) for o in offs) + struct.pack('<I', len(data)) + data


def decode_row_list(r):
    hint = r.u8()
    if hint == 0:
        size = r.u16()
        data = r.raw(r.u32())
        return [data[k:k + size] for k in range(0, len(data), size)] if size else []
    offs = [r.u64() for _ in range(r.u32())]
    data = r.raw(r.u32())
    return [data[o:(offs[k + 1] if k + 1 < len(offs) else len(data))] for k, o in enumerate(offs)]


# ---------------------------------------------------------------- server messages
# Every server message starts with a compression byte (0 = none, 1 = brotli) followed by the tag.

TAG_INITIAL_CONNECTION = 0
TAG_SUBSCRIBE_APPLIED = 1
TAG_UNSUBSCRIBE_APPLIED = 2
TAG_TRANSACTION_UPDATE = 4
TAG_REDUCER_RESULT = 6


def _wrap(body, compress_over=2048):
    if len(body) > compress_over:
        return b'\x01' + brotli.compress(body, quality=4)
    return b'\x00' + body


def _tables_block(tables):
    out = struct.pack('<I', len(tables))
    for name, rows in tables:
        out += pstr(name) + encode_row_list(rows)
    return out


def msg_initial_connection(identity, connection_id, token):
    return b'\x00' + bytes([TAG_INITIAL_CONNECTION]) + identity + connection_id + pstr(token)


def msg_subscribe_applied(req_id, qs_id, tables):
    return _wrap(bytes([TAG_SUBSCRIBE_APPLIED]) + struct.pack('<II', req_id, qs_id) + _tables_block(tables))


def msg_unsubscribe_applied(req_id, qs_id, tables=None):
    body = bytes([TAG_UNSUBSCRIBE_APPLIED]) + struct.pack('<II', req_id, qs_id)
    body += b'\x01' if tables is None else b'\x00' + _tables_block(tables)
    return _wrap(body)


def _query_sets_block(qs_updates):
    """qs_updates: {qs_id: {table: (inserts, deletes)}}"""
    out = struct.pack('<I', len(qs_updates))
    for qs_id in sorted(qs_updates):
        tables = qs_updates[qs_id]
        out += struct.pack('<II', qs_id, len(tables))
        for name in sorted(tables):
            ins, dele = tables[name]
            out += pstr(name) + struct.pack('<I', 1) + b'\x00' + encode_row_list(ins) + encode_row_list(dele)
    return out


def msg_transaction_update(qs_updates):
    return _wrap(bytes([TAG_TRANSACTION_UPDATE]) + _query_sets_block(qs_updates))


def msg_reducer_ok(req_id, ts_micros, qs_updates):
    """ReducerResult. Without table changes this is the compact OkEmpty outcome."""
    head = bytes([TAG_REDUCER_RESULT]) + struct.pack('<IQ', req_id, ts_micros)
    if not qs_updates:
        return _wrap(head + b'\x01')
    return _wrap(head + b'\x00' + struct.pack('<I', 0) + _query_sets_block(qs_updates))


# ---------------------------------------------------------------- client messages


def parse_client_message(payload):
    """-> dict(kind=...) for Subscribe (0), Unsubscribe (1), CallReducer (3); None for anything else."""
    if not payload:
        return None
    tag = payload[0]
    r = Reader(payload, 1)
    try:
        if tag == 0:
            req = r.u32()
            qs = r.u32()
            queries = [r.string() for _ in range(r.u32())]
            return {'kind': 'subscribe', 'req': req, 'qs': qs, 'queries': queries}
        if tag == 1:
            req = r.u32()
            qs = r.u32()
            flags = r.u8() if r.left() else 0
            return {'kind': 'unsubscribe', 'req': req, 'qs': qs, 'flags': flags}
        if tag == 3:
            req = r.u32()
            r.u8()                       # flags
            name = r.string()
            args = r.raw(r.u32())
            return {'kind': 'reducer', 'req': req, 'name': name, 'args': args}
    except (ValueError, struct.error, IndexError):
        return None
    return None


# ---------------------------------------------------------------- world template (SubscribeApplied snapshot)


def parse_applied(body):
    """Parse a decompressed SubscribeApplied message -> (req, qs, [(table, [rows])])."""
    r = Reader(body, 1)
    req, qs = r.u32(), r.u32()
    tables = []
    for _ in range(r.u32()):
        name = r.string()
        tables.append((name, decode_row_list(r)))
    if r.left():
        raise ValueError('trailing bytes in SubscribeApplied')
    return req, qs, tables
