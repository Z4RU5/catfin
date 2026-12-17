"""The Google Cast protocol, as far as Catfin needs it: finding Chromecasts on the home network and talking to one.

- discover(): one multicast DNS question (_googlecast._tcp) on every network card; each device answers with its name,
  model, address and port. No pairing, no key, no Google account.
- Channel: the control connection (TLS on port 8009, the device's own certificate, so it can't be checked). Messages are
  JSON inside a small protobuf envelope, each with its length in front. One thread does all the reading and writing;
  other threads hand it their messages through send().
"""
import json
import select
import socket
import ssl
import struct
import sys
import threading
import time

PORT = 8009
MDNS = ("224.0.0.251", 5353)
SERVICE = "_googlecast._tcp.local"
NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"
PLATFORM = "receiver-0"  # the device itself; an app running on it has an address of its own (its transportId)
MAX_MESSAGE = 1024 * 1024


# ---------- finding devices
def _name(data, at):
    """A DNS name at `at` (names may point back into the packet): (name, where the next field starts)."""
    parts, end, hops = [], None, 0
    while True:
        n = data[at]
        if n == 0:
            at += 1
            break
        if n & 0xC0 == 0xC0:
            hops += 1
            if hops > 20:
                raise ValueError("a name that points in circles")
            end = end or at + 2
            at = struct.unpack(">H", data[at:at + 2])[0] & 0x3FFF
            continue
        parts.append(data[at + 1:at + 1 + n].decode("utf-8", "replace"))
        at += 1 + n
    return ".".join(parts), end or at


def parse_answer(data, sender):
    """The Chromecasts an mDNS answer names: [{id, name, model, host, port}]."""
    try:
        counts = struct.unpack(">6H", data[:12])
        at = 12
        for _ in range(counts[2]):
            at = _name(data, at)[1] + 4
        found, ports, texts, hosts, addresses = [], {}, {}, {}, {}
        for _ in range(sum(counts[3:])):
            name, at = _name(data, at)
            kind, _cls, _ttl, size = struct.unpack(">HHIH", data[at:at + 10])
            at += 10
            body, key = data[at:at + size], name.lower()
            if kind == 12 and key == SERVICE:  # PTR: a device's service name
                found.append(_name(data, at)[0].lower())
            elif kind == 33:  # SRV: its port and host name
                ports[key] = struct.unpack(">H", body[4:6])[0]
                hosts[key] = _name(data, at + 6)[0].lower()
            elif kind == 16:  # TXT: id, fn (the name its owner gave it), md (the model)
                t, i = {}, 0
                while i < len(body):
                    k, _, v = body[i + 1:i + 1 + body[i]].partition(b"=")
                    t[k.decode("utf-8", "replace").lower()] = v.decode("utf-8", "replace")
                    i += 1 + body[i]
                texts[key] = t
            elif kind == 1 and size == 4:  # A: an address
                addresses[key] = socket.inet_ntoa(body)
            at += size
    except (IndexError, struct.error, ValueError, OSError):  # (OSError: an address cut short)
        return []  # not a packet we understand
    out = []
    for key in dict.fromkeys(found):
        t = texts.get(key, {})
        host = addresses.get(hosts.get(key), sender)
        out.append({"id": (t.get("id") or key.split(".")[0])[:64], "name": (t.get("fn") or t.get("md") or "Chromecast")[:80],
                    "model": t.get("md", "")[:80], "host": host, "port": ports.get(key, PORT)})
    return out


def _question_sockets():
    """One socket per network card: the default one alone would miss a Chromecast that only another card reaches."""
    def make():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.setblocking(False)
        return s
    if not sys.platform.startswith("linux"):
        return [make()]
    out = []
    for index, name in socket.if_nameindex():
        if name == "lo":
            continue
        s = make()
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, struct.pack("=4s4si", b"", b"", index))
            out.append(s)
        except OSError:
            s.close()
    return out


def discover(seconds=2.5):
    """The Chromecasts that answer within `seconds`, by name."""
    labels = b"".join(bytes([len(p)]) + p.encode() for p in SERVICE.split(".")) + b"\0"
    question = struct.pack(">6H", 0, 0, 1, 0, 0, 0) + labels + struct.pack(">HH", 12, 0x8001)  # PTR, answer to me alone
    socks, found = _question_sockets(), {}
    try:
        end, again = time.monotonic() + seconds, 0
        while time.monotonic() < end:
            if time.monotonic() >= again:  # asked again every second: a packet may get lost on Wi-Fi
                again = time.monotonic() + 1
                for s in socks:
                    try:
                        s.sendto(question, MDNS)
                    except OSError:
                        pass  # a card without a network
            ready = select.select(socks, [], [], 0.2)[0] if socks else time.sleep(0.2) or []
            for s in ready:
                try:
                    data, addr = s.recvfrom(9000)
                except OSError:
                    continue
                for d in parse_answer(data, addr[0]):
                    found[d["id"]] = d
    finally:
        for s in socks:
            s.close()
    return sorted(found.values(), key=lambda d: d["name"].lower())


def answers(host, port=PORT, timeout=1.0):
    try:
        socket.create_connection((host, port), timeout).close()
        return True
    except OSError:
        return False


# ---------- the envelope (a protobuf CastMessage: version 0, from, to, namespace, kind 0 = text, the text)
def _varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def encode(source, dest, namespace, payload):
    def text(tag, s):
        b = s.encode("utf-8")
        return bytes([tag]) + _varint(len(b)) + b
    msg = b"\x08\x00" + text(0x12, source) + text(0x1A, dest) + text(0x22, namespace) + b"\x28\x00" + text(0x32, json.dumps(payload))
    return struct.pack(">I", len(msg)) + msg


def decode(msg):
    """(from, to, namespace, the JSON as a dict). Binary messages (device authentication) come back as {}."""
    fields, at = {}, 0

    def number():
        nonlocal at
        n = shift = 0
        while True:
            b = msg[at]
            at += 1
            n |= (b & 127) << shift
            shift += 7
            if b < 128:
                return n
    try:
        while at < len(msg):
            key = number()
            if key & 7 == 0:
                fields[key >> 3] = number()
            elif key & 7 == 2:
                n = number()
                fields[key >> 3] = msg[at:at + n]
                at += n
            else:
                raise ValueError("unknown field")
        out = [fields.get(i, b"").decode("utf-8", "replace") for i in (2, 3, 4)]
        payload = json.loads(fields.get(6) or b"{}")
    except (IndexError, AttributeError, ValueError) as e:
        raise ValueError("not a Cast message") from e
    return (*out, payload if isinstance(payload, dict) else {})


# ---------- the control connection
class Channel:
    """poll() is called by the one thread that owns the connection; send() may be called from any."""

    def __init__(self, host, port=PORT, timeout=6):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection((host, port), timeout)
        try:
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = ctx.wrap_socket(raw)
        except OSError:
            raw.close()
            raise
        self.local_ip = self.sock.getsockname()[0]  # this computer's address as the device sees it
        self._in = b""
        self._out, self._lock = [], threading.Lock()
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_r.setblocking(False)

    def send(self, dest, namespace, payload, source="sender-0"):
        with self._lock:
            self._out.append(encode(source, dest, namespace, payload))
        try:
            self._wake_w.send(b"x")
        except OSError:
            pass  # closed meanwhile: the owner finds out by itself

    def poll(self, seconds):
        """Sends what is waiting, waits up to `seconds` for something to happen; the messages that arrived.
        Raises OSError when the connection is gone."""
        self._flush()
        if not self.sock.pending():
            ready = select.select([self.sock, self._wake_r], [], [], seconds)[0]
            if self._wake_r in ready:
                try:
                    self._wake_r.recv(4096)
                except OSError:
                    pass
                self._flush()
            if self.sock not in ready:
                return []
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionResetError("the Chromecast closed the connection")
        self._in += data
        out = []
        while len(self._in) >= 4:
            n = struct.unpack(">I", self._in[:4])[0]
            if n > MAX_MESSAGE:
                raise ConnectionResetError("that is not a Chromecast")
            if len(self._in) < 4 + n:
                break
            msg, self._in = self._in[4:4 + n], self._in[4 + n:]
            try:
                out.append(decode(msg))
            except ValueError:
                pass
        return out

    def _flush(self):
        with self._lock:
            waiting, self._out = self._out, []
        for m in waiting:
            self.sock.sendall(m)

    def close(self):
        for s in (self.sock, self._wake_r, self._wake_w):
            try:
                s.close()
            except OSError:
                pass
