"""Sending a file with HTTP Range requests (206), so the player can seek anywhere without downloading the start."""
import os
import re
import time

CHUNK = 256 * 1024
TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
         ".mov": "video/quicktime", ".vtt": "text/vtt; charset=utf-8", ".ts": "video/mp2t",
         ".m4b": "audio/mp4", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac"}


def parse_range(header, size):
    """(start, end) inclusive for a single 'bytes=a-b' / 'bytes=a-' / 'bytes=-n' range, None for no range,
    or 'bad' when it can't be satisfied."""
    if not header:
        return None
    m = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", header)
    if not m or (not m.group(1) and not m.group(2)):
        return None  # several ranges or nonsense: send it whole (allowed by RFC 9110)
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    else:
        n = int(m.group(2))
        if n == 0:
            return "bad"
        start, end = max(0, size - n), size - 1
    end = min(end, size - 1)
    if start >= size or start > end:
        return "bad"
    return start, end


def send_file(handler, path, ctype=None, head=False, extra=None):
    """Answers a GET/HEAD for path on a BaseHTTPRequestHandler, honouring Range and If-Range (by ETag).
    Returns how a body went, for the media log (None when no body was sent): the first byte, bytes asked for and
    sent, seconds, the longest wait between two chunk writes, and how it ended (complete, dropped, short)."""
    st = os.stat(path)
    size = st.st_size
    etag = '"%x-%x"' % (st.st_mtime_ns, size)
    ctype = ctype or TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
    rng = parse_range(handler.headers.get("Range"), size)
    if_range = handler.headers.get("If-Range")
    if rng and if_range and if_range != etag:
        rng = None  # the file changed since the player cached its first part: send it whole
    headers = {"Accept-Ranges": "bytes", "ETag": etag, "Content-Type": ctype, "Cache-Control": "private, max-age=3600",
               **(extra or {})}
    if rng == "bad":
        handler.send_response(416)
        headers.update({"Content-Range": "bytes */%d" % size, "Content-Length": "0"})
        for k, v in headers.items():
            handler.send_header(k, v)
        handler.end_headers()
        return
    if rng:
        start, end = rng
        handler.send_response(206)
        headers["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
    else:
        start, end = 0, size - 1
        handler.send_response(200)
    length = end - start + 1
    headers["Content-Length"] = str(length)
    for k, v in headers.items():
        handler.send_header(k, v)
    handler.end_headers()
    if head or length <= 0:
        return None
    return _send(handler, path, [(start, length)], start, length, 206 if rng else 200)


def send_parts(handler, path, parts, ctype, head=False, extra=None):
    """Answers with parts put together: bytes as they are, or (place, length) read from the file at path. Returns the
    same as send_file."""
    length = sum(len(p) if isinstance(p, bytes) else p[1] for p in parts)
    handler.send_response(200)
    for k, v in {"Content-Type": ctype, "Content-Length": str(length), "Cache-Control": "no-store", **(extra or {})}.items():
        handler.send_header(k, v)
    handler.end_headers()
    if head or not length:
        return None
    return _send(handler, path, parts, next((p[0] for p in parts if not isinstance(p, bytes)), 0), length, 200)


def _chunks(path, parts):
    """The parts' bytes, gathered into buffers of about CHUNK (a part can be a single frame)."""
    buf = bytearray()
    with open(path, "rb") as f:
        for p in parts:
            if isinstance(p, bytes):
                buf += p
                continue
            f.seek(p[0])
            left = p[1]
            while left:
                b = f.read(min(CHUNK, left))
                if not b:  # the file is shorter than it said
                    yield bytes(buf)
                    return
                left -= len(b)
                buf += b
                if len(buf) >= CHUNK:
                    yield bytes(buf)
                    buf.clear()
    if buf:
        yield bytes(buf)


def _send(handler, path, parts, start, length, status):
    t0 = last = time.monotonic()
    t_wall = time.time()
    sent, gap, wmax, how = 0, 0.0, 0.0, "complete"
    try:
        for buf in _chunks(path, parts):
            w = time.monotonic()
            handler.wfile.write(buf)  # blocks while the network (or the player) isn't taking more
            sent += len(buf)
            now = time.monotonic()
            gap, wmax, last = max(gap, now - last), max(wmax, now - w), now
        if sent < length:
            how = "short"
            handler.close_connection = True
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        handler.close_connection = True  # the player jumped elsewhere and dropped this one: normal
        how = "dropped"
    end = time.monotonic()
    secs, gap = end - t0, max(gap, end - last)  # (a dropped one: the write it was stuck in counts too)
    if how == "dropped":
        wmax = max(wmax, end - last)
    # max_gap: the longest time between two chunks going out (disk read + write); max_write: the longest one write
    return {"t": round(t_wall, 3), "status": status, "start": start, "want": length, "sent": sent,
            "secs": round(secs, 3), "mbps": round(sent * 8 / secs / 1e6, 2) if secs > 0 else None,
            "max_gap": round(gap, 3), "max_write": round(wmax, 3), "end": how}
