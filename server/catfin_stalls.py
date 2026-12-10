#!/usr/bin/env python3
"""Prints the last stalls the player reported, each with the video responses the server sent in the minute before it
(logs.py writes both logs). Run it on the server as the service user:

  sudo -u catfin python3 /opt/catfin/server/catfin_stalls.py [-n 10] [--window 60] [--data <folder>]

Per stall: when, where in the video, how much the browser had buffered ahead, how long it waited, the phone's own idea
of its network, and how Tailscale reached the device. Per response: when it started (seconds before the stall), the
first byte, MB sent, how long it took, the average Mbit/s, the longest gap between two chunks going out and the longest
single write, and how it ended. A long write with little buffered ahead points at the network; plenty buffered ahead
points at the player. (A player with a full buffer stops reading too, so long writes alone prove nothing.)
"""
import argparse
import datetime
import json
import os


def read(path):
    """The lines of a log and of its older part (<name>.1), oldest first; broken lines are skipped."""
    out = []
    for p in (path + ".1", path):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict):
                        out.append(rec)
        except OSError:
            pass
    return out


def num(v, fmt="%.1f", none="?"):
    return fmt % v if isinstance(v, (int, float)) and not isinstance(v, bool) else none


def clock(t):
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if isinstance(t, (int, float)) else "?"


def when(s):
    """The stall's start: the player's clock, else the server's receipt minus how long it lasted."""
    if isinstance(s.get("t"), (int, float)):
        return s["t"]
    if isinstance(s.get("server_t"), (int, float)):
        return s["server_t"] - (s.get("seconds") or 0)
    return None


def around(stall, media, window):
    """The responses for the same video and device that were going out in the window before the stall (or during it)."""
    t = when(stall)
    if t is None:
        return []
    until = t + (stall.get("seconds") or 0)
    out = []
    for m in media:
        if not isinstance(m.get("t"), (int, float)):
            continue
        if stall.get("item") and m.get("item") and m["item"] != stall["item"]:
            continue
        if stall.get("peer") and m.get("peer") and m["peer"] != stall["peer"]:
            continue
        if m["t"] <= until and m["t"] + (m.get("secs") or 0) >= t - window:
            out.append(m)
    return out


def describe(stall, media, window):
    t = when(stall)
    flags = [k for k in ("startup", "after_seek") if stall.get(k)]
    if stall.get("visible") is False:
        flags.append("hidden")
    lasted = num(stall.get("seconds"), "%.1f s") + ("" if stall.get("end") in ("playing", None) else " (" + stall["end"] + ")")
    lines = ["%s  item %s  %s  at %s s  waited %s%s" % (clock(t), stall.get("item") or "?", stall.get("device") or "?",
                                                      num(stall.get("position")), lasted,
                                                      ("  [" + ", ".join(flags) + "]") if flags else "")]
    lines.append("  buffered ahead %s s (furthest %s s, %s range(s))  readyState %s  networkState %s  from %s" % (
        num(stall.get("ahead")), num(stall.get("buffered_end")), num(stall.get("ranges"), "%d"),
        num(stall.get("ready_state"), "%d"), num(stall.get("network_state"), "%d"), stall.get("source") or "?"))
    net = stall.get("net") or {}
    ts = stall.get("tailscale")
    if ts is None:
        path = "unknown"
    elif ts.get("found") is False:
        path = "peer not found"
    elif ts.get("direct"):
        path = "direct " + (ts.get("cur_addr") or "")
    else:
        path = "relay " + (ts.get("relay") or ts.get("peer_relay") or "?")
    lines.append("  phone's network: %s, %s Mbit/s, rtt %s ms   tailscale: %s" % (
        net.get("type") or "?", num(net.get("downlink")), num(net.get("rtt"), "%d"), path))
    near = around(stall, media, window)
    if not near:
        lines.append("  no video responses in the %d s before it" % window)
    for m in near:
        lines.append("  %+7.1f s  from %7.1f MB  sent %6.1f of %6.1f MB  in %6.1f s  %6s Mbit/s  longest gap %5s s"
                     " (one write %5s s)  %s" % (
                         m["t"] - t, (m.get("start") or 0) / 1e6, (m.get("sent") or 0) / 1e6, (m.get("want") or 0) / 1e6,
                         m.get("secs") or 0, num(m.get("mbps")), num(m.get("max_gap"), "%.2f"), num(m.get("max_write"), "%.2f"),
                         m.get("end") or "?"))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="The last stalls, with the video responses around each one")
    ap.add_argument("-n", type=int, default=10, help="how many stalls (default 10)")
    ap.add_argument("--window", type=int, default=60, help="seconds before a stall to show responses for (default 60)")
    ap.add_argument("--data", help="the data folder (default: from /etc/catfin/config.json, else /srv/data/catfin)")
    ap.add_argument("--config", default="/etc/catfin/config.json")
    a = ap.parse_args(argv)
    data = a.data
    if not data:
        try:
            with open(a.config, encoding="utf-8") as f:
                data = json.load(f).get("data")
        except (OSError, ValueError):
            pass
    data = data or "/srv/data/catfin"
    stalls = read(os.path.join(data, "logs", "stalls.jsonl"))
    media = read(os.path.join(data, "logs", "media.jsonl"))
    if not stalls:
        print("no stalls logged yet (%s)" % os.path.join(data, "logs"))
        return
    print("%d stall(s) logged, %d video responses; the last %d:" % (len(stalls), len(media), min(a.n, len(stalls))))
    print()
    for s in stalls[-a.n:]:
        print(describe(s, media, a.window))
        print()


if __name__ == "__main__":
    main()
