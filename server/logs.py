"""Two small logs for finding out why playback stalls, as JSON lines in <data>/logs/ (each kept under MAX bytes; the
older part is moved to <name>.1):

- stalls.jsonl: one line per stall the player reports (POST /api/stall): what the browser had buffered and how long it
  waited, plus how Tailscale reached that device at that moment, when tailscaled can be asked.
- media.jsonl: one line per video response, written when it ends: bytes asked for and sent, time taken, the longest
  gap between two chunks going out and the longest single write (the server blocked on a slow network, or on a player
  whose buffer is full), and whether the player dropped it.

catfin_stalls.py prints the stalls with the media responses around each one.
"""
import http.client
import json
import math
import os
import socket
import threading
import time

MAX = 4 * 1024 * 1024
TAILSCALED = "/run/tailscale/tailscaled.sock"
_lock = threading.Lock()


def append(data, name, rec):
    """Adds one JSON line to <data>/logs/<name>. Never raises: a log must not break what it watches."""
    try:
        folder = os.path.join(data, "logs")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        line = json.dumps(rec, separators=(",", ":")) + "\n"
        with _lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
                size = f.tell()
            if size > MAX:
                os.replace(path, path + ".1")
    except (OSError, TypeError, ValueError):
        pass


# --- the player's report of one stall
NUMBERS = ("t", "position", "ahead", "buffered_end", "ranges", "ready_state", "network_state", "seconds")
FLAGS = ("after_seek", "startup", "visible")
TEXTS = ("device", "source", "end")


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _text(v, n=64):
    return isinstance(v, str) and len(v) <= n


def clean_stall(body):
    """The known fields of a stall report, checked loosely: numbers are numbers, flags are true or false, strings are
    short. Raises ValueError on a field of the wrong kind; unknown fields are dropped."""
    out = {}
    item = body.get("item")
    if item is not None:
        if not (_text(item, 16) and all(c in "0123456789abcdef" for c in item) and len(item) == 16):
            raise ValueError("bad item")
        out["item"] = item
    for k in NUMBERS:
        if body.get(k) is not None:
            if not _number(body[k]):
                raise ValueError("bad " + k)
            out[k] = body[k]
    for k in FLAGS:
        if body.get(k) is not None:
            if not isinstance(body[k], bool):
                raise ValueError("bad " + k)
            out[k] = body[k]
    for k in TEXTS:
        if body.get(k) is not None:
            if not _text(body[k]):
                raise ValueError("bad " + k)
            out[k] = body[k]
    net = body.get("net")
    if net is not None:
        if not isinstance(net, dict):
            raise ValueError("bad net")
        n = {}
        if net.get("type") is not None:
            if not _text(net["type"], 16):
                raise ValueError("bad net")
            n["type"] = net["type"]
        for k in ("downlink", "rtt"):
            if net.get(k) is not None:
                if not _number(net[k]):
                    raise ValueError("bad net")
                n[k] = net[k]
        out["net"] = n
    return out


# --- how Tailscale reaches a device right now (read from tailscaled's local API, read-only)
class _Local(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("local-tailscaled.sock", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def tailscale_status(path=TAILSCALED, timeout=2):
    """tailscaled's status (its peers and how each is reached), or None when it can't be asked."""
    if not hasattr(socket, "AF_UNIX") or not os.path.exists(path):
        return None
    c = _Local(path, timeout)
    try:
        c.request("GET", "/localapi/v0/status")
        r = c.getresponse()
        if r.status != 200:
            return None
        return json.loads(r.read(4 * 1024 * 1024))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        c.close()


def peer_path(status, ip):
    """The path to the peer with this Tailscale address: direct (and the address it is reached at) or through a relay."""
    if not isinstance(status, dict):
        return None
    for p in (status.get("Peer") or {}).values():
        if ip and ip in (p.get("TailscaleIPs") or []):
            out = {"direct": bool(p.get("CurAddr")), "cur_addr": p.get("CurAddr") or "", "relay": p.get("Relay") or "",
                   "active": p.get("Active"), "rx_bytes": p.get("RxBytes"), "tx_bytes": p.get("TxBytes"),
                   "last_handshake": p.get("LastHandshake")}
            if p.get("PeerRelay"):
                out["peer_relay"] = p["PeerRelay"]
            return out
    return {"found": False}


def stall_record(body, peer, status_fn=tailscale_status):
    """The line to keep for one stall report: the player's view, checked, and the server's at the moment it came."""
    rec = clean_stall(body)
    rec["server_t"] = round(time.time(), 3)
    rec["peer"] = peer or None
    rec["tailscale"] = peer_path(status_fn(), peer) if peer else None
    return rec
