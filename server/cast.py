"""The web service's line to the cast agent (catfin_cast.py), the part that may talk to the home network.

One question per connection over a Unix socket that only Catfin's own user can open: a line of JSON there, a line back.
"""
import json
import socket

SOCKET = "/run/catfin-cast/control.sock"
LOCAL = None  # --dev on a PC and the tests: the agent's handle() in this same process


def ask(question, path=None):
    """The agent's answer; {"available": False} when there is no agent."""
    if LOCAL:
        return LOCAL(question)
    if not hasattr(socket, "AF_UNIX"):
        return {"available": False}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(15)
            s.connect(path or SOCKET)
            s.sendall(json.dumps(question).encode() + b"\n")
            with s.makefile("rb") as f:
                return json.loads(f.readline())
    except (OSError, ValueError):
        return {"available": False, "error": "Casting isn’t running on the server."}
