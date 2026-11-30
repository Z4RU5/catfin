"""Sending a file with HTTP Range requests (206), so the player can seek anywhere without downloading the start."""
import os
import re

CHUNK = 256 * 1024
TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
         ".mov": "video/quicktime", ".vtt": "text/vtt; charset=utf-8", ".ts": "video/mp2t"}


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
    """Answers a GET/HEAD for path on a BaseHTTPRequestHandler, honouring Range and If-Range (by ETag)."""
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
        return
    try:
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                buf = f.read(min(CHUNK, left))
                if not buf:
                    break
                handler.wfile.write(buf)
                left -= len(buf)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        handler.close_connection = True  # the player jumped elsewhere and dropped this one: normal
