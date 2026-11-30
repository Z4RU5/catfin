"""Who is connecting: the owner through tailscaled, or nobody.

Catfin listens on 127.0.0.1 only; the one way in is `tailscale serve`, which adds Tailscale-User-Login. The header is
believed only when the socket on the other end belongs to a trusted user id (0: tailscaled runs as root), looked up in
/proc/net/tcp and tcp6. When that can't be read, or the socket isn't found, the answer is no (fail closed).
"""
import ipaddress
import os


def proc_forms(ip, port):
    """How /proc/net/tcp (IPv4) and /proc/net/tcp6 write an address and port: each 32-bit word in host order (little
    endian), the port in hex. An IPv4 address also appears in tcp6 as ::ffff:a.b.c.d."""
    a = ipaddress.ip_address(ip.split("%")[0])
    forms = []
    if a.version == 4:
        forms.append("%08X:%04X" % (int.from_bytes(a.packed, "little"), port))
        a = ipaddress.IPv6Address("::ffff:" + str(a))
    b = a.packed
    forms.append("".join("%08X" % int.from_bytes(b[i:i + 4], "little") for i in range(0, 16, 4)) + ":%04X" % port)
    return forms


def peer_uid(client, server, proc="/proc"):
    """The user id that owns the client's end of this connection, or None when it can't be told."""
    mine, theirs = proc_forms(*client[:2]), proc_forms(*server[:2])
    for name in ("tcp", "tcp6"):
        try:
            f = open(os.path.join(proc, "net", name), encoding="ascii", errors="replace")
        except OSError:
            continue
        with f:
            next(f, None)  # the header line
            for line in f:
                cols = line.split()
                if len(cols) > 7 and cols[1].upper() in mine and cols[2].upper() in theirs:
                    try:
                        return int(cols[7])
                    except ValueError:
                        return None
    return None


def is_owner(headers, client, server, owner, trusted=(0,), proc="/proc"):
    login = headers.get("Tailscale-User-Login")
    if not owner or login is None or login.strip().lower() != owner.strip().lower():
        return False
    return peer_uid(client, server, proc) in trusted


def own_fetch(headers):
    """A write sent by the app's own page: the header no form can set, a same-origin request, this site's origin, JSON."""
    origin, host = headers.get("Origin"), headers.get("Host")
    return (headers.get("X-Catfin") == "1" and headers.get("Sec-Fetch-Site") == "same-origin"
            and bool(origin) and bool(host) and origin.lower() == ("https://" + host).lower()
            and (headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json")
