"""An MP4 on the server, handed out in short pieces, so the player can keep its own large buffer (web/stream.js).

A browser that is given a plain MP4 decides by itself how much to load ahead, and shows a guess of it. Given pieces
(fragmented MP4, through Media Source Extensions), it holds what the player puts there. Nothing is written to disk and
nothing is converted: the sample tables of the file say where every frame is, and a piece is those frames with a new
header in front.

  /media/<file id>/index.json    the codecs, the length, and where each piece starts and how big it is
  /media/<file id>/init.mp4      the head of the stream
  /media/<file id>/<n>.m4s?v=..  piece n: from one keyframe to another (PIECE seconds or more), in parts of about a second
                                 so that it plays while it is still arriving

Only a normal MP4 with one H.264 / HEVC / AV1 / VP9 video and one sound track or none; anything else raises Unsupported
and the player takes the plain file.
"""
import bisect
import os
import struct
import sys
import threading
from array import array

PIECE = 4.0      # seconds, at least (a piece starts at a keyframe)
PART = 1.0       # seconds
MAX_MOOV = 64 * 1024 * 1024
MAX_PIECE = 48 * 1024 * 1024
KEEP = 4         # files whose tables stay in memory


class Unsupported(Exception):
    pass


# ---------- reading boxes
def _boxes(b, at=0, end=None):
    end = len(b) if end is None else end
    while at + 8 <= end:
        size, kind = struct.unpack_from(">I4s", b, at)
        head = 8
        if size == 1:
            size, head = struct.unpack_from(">Q", b, at + 8)[0], 16
        elif size == 0:
            size = end - at
        if size < head or at + size > end:
            raise Unsupported("damaged box")
        yield kind, at, at + head, at + size
        at += size


def _find(b, at, end, *path):
    for want in path:
        for kind, _, start, stop in _boxes(b, at, end):
            if kind == want:
                at, end = start, stop
                break
        else:
            return None
    return at, end


def _raw(b, at, end, kind):
    for k, start, _, stop in _boxes(b, at, end):
        if k == kind:
            return bytes(b[start:stop])
    return None


def _read_moov(f, size):
    at = 0
    while at + 8 <= size:
        f.seek(at)
        head = f.read(16)
        n, kind = struct.unpack_from(">I4s", head)
        h = 8
        if n == 1:
            n, h = struct.unpack_from(">Q", head, 8)[0], 16
        elif n == 0:
            n = size - at
        if n < h:
            break
        if kind == b"moof":
            raise Unsupported("already in pieces")
        if kind == b"moov":
            if n > MAX_MOOV:
                raise Unsupported("a very large index")
            f.seek(at + h)
            return f.read(n - h)
        at += n
    raise Unsupported("no index")


def _ints(b, at, n, code="I"):
    a = array(code)
    a.frombytes(b[at:at + n * a.itemsize])
    if len(a) != n:
        raise Unsupported("damaged table")
    if sys.byteorder == "little":
        a.byteswap()
    return a


class Track:
    """One track: for every sample its size, place in the file, decode time, composition offset and length."""

    def __init__(self, moov, at, end, movie_scale):
        tkhd, mdhd = _find(moov, at, end, b"tkhd"), _find(moov, at, end, b"mdia", b"mdhd")
        self.id = struct.unpack_from(">I", moov, tkhd[0] + (20 if moov[tkhd[0]] == 1 else 12))[0]
        self.scale = struct.unpack_from(">I", moov, mdhd[0] + (20 if moov[mdhd[0]] == 1 else 12))[0]
        if not self.scale:
            raise Unsupported("no time scale")
        mdia, minf, stbl = (_find(moov, at, end, *p) for p in
                            ((b"mdia",), (b"mdia", b"minf"), (b"mdia", b"minf", b"stbl")))
        self.kind = bytes(moov[_find(moov, at, end, b"mdia", b"hdlr")[0] + 8:][:4])
        self.heads = {"tkhd": _raw(moov, at, end, b"tkhd"), "mdhd": _raw(moov, *mdia, b"mdhd"), "hdlr": _raw(moov, *mdia, b"hdlr"),
                      "media": _raw(moov, *minf, b"vmhd") or _raw(moov, *minf, b"smhd") or b"", "dinf": _raw(moov, *minf, b"dinf"),
                      "stsd": _raw(moov, *stbl, b"stsd")}
        self.codec = _codec(self.heads["stsd"])
        self.shift = self._edit(moov, at, end, movie_scale)
        self._tables(moov, stbl)

    def _edit(self, b, at, end, movie_scale):
        """What the edit list adds to every time (in the track's own scale): encoders use it to hide their delay."""
        box = _find(b, at, end, b"edts", b"elst")
        if not box:
            return 0
        v, n = b[box[0]], struct.unpack_from(">I", b, box[0] + 4)[0]
        empty, media = 0, None
        for i in range(n):
            length, start = struct.unpack_from(">Qq" if v == 1 else ">Ii", b, box[0] + 8 + i * (20 if v == 1 else 12))
            if start == -1 and media is None:
                empty += length
            elif media is None:
                media = start
            else:
                raise Unsupported("an edited file")
        return round(empty * self.scale / movie_scale) - (media or 0)

    def _tables(self, b, stbl):
        def box(kind):
            r = _find(b, *stbl, kind)
            return r[0] if r else None

        at = box(b"stsz")
        if at is None:
            raise Unsupported("no sizes")
        same, n = struct.unpack_from(">II", b, at + 4)
        self.size = array("I", [same]) * n if same else _ints(b, at + 12, n)
        self.n = n
        # decode times and lengths
        at = box(b"stts")
        self.dts, self.length = array("q"), array("I")
        t = 0
        for i in range(struct.unpack_from(">I", b, at + 4)[0]):
            count, delta = struct.unpack_from(">II", b, at + 8 + i * 8)
            count = min(count, n - len(self.length))
            self.length.extend([delta] * count)
            self.dts.extend(range(t, t + count * delta, delta) if delta else [t] * count)
            t += count * delta
        # composition offsets
        at = box(b"ctts")
        self.cts = array("i")
        if at is not None:
            for i in range(struct.unpack_from(">I", b, at + 4)[0]):
                count, off = struct.unpack_from(">Ii", b, at + 8 + i * 8)
                self.cts.extend([off] * min(count, n - len(self.cts)))
        else:
            self.cts.frombytes(bytes(4 * n))
        # places in the file
        at = box(b"stco")
        if at is not None:
            chunks = _ints(b, at + 8, struct.unpack_from(">I", b, at + 4)[0])
        else:
            at = box(b"co64")
            if at is None:
                raise Unsupported("no places")
            chunks = _ints(b, at + 8, struct.unpack_from(">I", b, at + 4)[0], "Q")
        at = box(b"stsc")
        runs = [struct.unpack_from(">II", b, at + 8 + i * 12) for i in range(struct.unpack_from(">I", b, at + 4)[0])]
        self.place = array("Q")
        size, s = self.size, 0
        for i, (first, per) in enumerate(runs):
            last = runs[i + 1][0] if i + 1 < len(runs) else len(chunks) + 1
            for c in range(first - 1, min(last - 1, len(chunks))):
                p = chunks[c]
                for _ in range(per):
                    if s >= n:
                        break
                    self.place.append(p)
                    p += size[s]
                    s += 1
        at = box(b"stss")
        self.sync = None if at is None else _ints(b, at + 8, struct.unpack_from(">I", b, at + 4)[0])
        if not n or not len(self.dts) == len(self.cts) == len(self.place) == n:
            raise Unsupported("tables that do not agree")

    def time(self, i):
        return (self.dts[i] + self.cts[i] + self.shift) / self.scale


def _codec(stsd):
    """The codec's name for the browser, e.g. avc1.640028, from the sample description."""
    if struct.unpack_from(">I", stsd, 12)[0] != 1:
        raise Unsupported("more than one description")
    kind, _, start, end = next(_boxes(stsd, 16))
    name = kind.decode("latin-1")

    def config(want, skip):
        r = _find(stsd, start + skip, end, want)
        if not r:
            raise Unsupported("no " + want.decode())
        return stsd[r[0]:r[1]]

    if name in ("avc1", "avc3"):
        return "%s.%s" % (name, config(b"avcC", 78)[1:4].hex())
    if name in ("hvc1", "hev1"):
        c = config(b"hvcC", 78)
        compat = int("{:032b}".format(struct.unpack_from(">I", c, 2)[0])[::-1], 2)
        rest = c[6:12].rstrip(b"\0")
        return ".".join([name, " ABC"[c[1] >> 6].strip() + str(c[1] & 31), "%x" % compat, "LH"[c[1] >> 5 & 1] + str(c[12])] + ["%x" % x for x in rest])
    if name == "av01":
        c = config(b"av1C", 78)
        depth = 12 if c[2] & 0x20 else 10 if c[2] & 0x40 else 8
        return "av01.%d.%02d%s.%02d" % (c[1] >> 5, c[1] & 31, "MH"[c[2] >> 7], depth)
    if name == "vp09":
        c = config(b"vpcC", 78)
        return "vp09.%02d.%02d.%02d" % (c[4], c[5], c[6] >> 4)
    if name == "mp4a":
        c = config(b"esds", 28)
        at = 4

        def tag():
            nonlocal at
            t, at = c[at], at + 1
            while c[at] & 0x80:
                at += 1
            at += 1
            return t
        try:
            tag()
            flags, at = c[at + 2], at + 3
            at += (2 if flags & 0x80 else 0) + (2 if flags & 0x20 else 0)
            if flags & 0x40:
                at += 1 + c[at]
            tag()
            oti, at = c[at], at + 13
            if oti != 0x40:
                return "mp4a.%02X" % oti
            tag()
            return "mp4a.40.%d" % (c[at] >> 3)
        except IndexError:
            raise Unsupported("a damaged sound description") from None
    if name in ("Opus", "fLaC"):
        return name.lower()
    raise Unsupported(name)


# ---------- writing boxes
def _box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, kind) + body


def _full(kind, version, flags, *parts):
    return _box(kind, struct.pack(">I", version << 24 | flags), *parts)


KEY, NOT_KEY = 0x02000000, 0x01010000  # sample flags


class File:
    def __init__(self, path):
        st = os.stat(path)
        self.path, self.stamp = path, (st.st_mtime_ns, st.st_size)
        self.v = "%x-%x" % self.stamp
        with open(path, "rb") as f:
            moov = _read_moov(f, st.st_size)
        mvhd = _find(moov, 0, len(moov), b"mvhd")
        if not mvhd:
            raise Unsupported("no movie header")
        wide = moov[mvhd[0]] == 1
        scale, length = struct.unpack_from(">IQ" if wide else ">II", moov, mvhd[0] + (20 if wide else 12))
        if not scale:
            raise Unsupported("no time scale")
        self.duration = length / scale
        self.mvhd = _raw(moov, 0, len(moov), b"mvhd")
        self.video = self.audio = None
        for kind, _, at, end in _boxes(moov):
            if kind != b"trak":
                continue
            h = _find(moov, at, end, b"mdia", b"hdlr")
            what = bytes(moov[h[0] + 8:h[0] + 12]) if h else b""
            if what == b"vide" and not self.video:
                self.video = Track(moov, at, end, scale)
            elif what == b"soun" and not self.audio:
                self.audio = Track(moov, at, end, scale)
        if not self.video:
            raise Unsupported("no video")
        self.codecs = ",".join(t.codec for t in (self.video, self.audio) if t)
        self._cut()

    def _cut(self):
        """The pieces: first video frame and start time of each; and the first sound sample that belongs to it."""
        v, a = self.video, self.audio
        keys = range(v.n) if v.sync is None else [s - 1 for s in v.sync]
        if not len(keys) or keys[0] != 0:
            raise Unsupported("no keyframe at the start")
        self.first, self.start = [], []
        for k in keys:
            t = v.time(k)
            if not self.start or t - self.start[-1] >= PIECE:
                self.first.append(k)
                self.start.append(t)
        self.first.append(v.n)
        ends = self.start[1:] + [float("inf")]
        if a:
            # the sound starts at 0: what the encoder put before that is left out
            begin = bisect.bisect_left(a.dts, -a.shift) if a.shift < 0 else 0
            self.sound = [begin] + [self._sound_at(t) for t in ends]
        self.bytes = []
        for i in range(len(self.start)):
            n = sum(v.size[self.first[i]:self.first[i + 1]])
            if a:
                n += sum(a.size[self.sound[i]:self.sound[i + 1]])
            if n > MAX_PIECE:
                raise Unsupported("keyframes too far apart")
            self.bytes.append(n)

    def _sound_at(self, t):
        a = self.audio
        return a.n if t == float("inf") else max(bisect.bisect_left(a.dts, round(t * a.scale) - a.shift), 0)

    def index(self):
        return {"v": self.v, "codecs": self.codecs, "duration": self.duration,
                "pieces": [[round(t, 3), n] for t, n in zip(self.start, self.bytes)]}

    def init(self):
        traks, trex = [], []
        for t in (self.video, self.audio):
            if not t:
                continue
            h = t.heads
            none = struct.pack(">I", 0)
            stbl = _box(b"stbl", h["stsd"], _full(b"stts", 0, 0, none), _full(b"stsc", 0, 0, none),
                        _full(b"stsz", 0, 0, none, none), _full(b"stco", 0, 0, none))
            traks.append(_box(b"trak", h["tkhd"], _box(b"mdia", h["mdhd"], h["hdlr"], _box(b"minf", h["media"], h["dinf"], stbl))))
            trex.append(_full(b"trex", 0, 0, struct.pack(">IIIII", t.id, 1, 0, 0, KEY)))
        return _box(b"ftyp", b"iso6", struct.pack(">I", 1), b"iso6mp41") + _box(b"moov", self.mvhd, *traks, _box(b"mvex", *trex))

    def _traf(self, t, lo, hi, offset):
        video = t is self.video
        # the edit list's shift: on the video's composition offsets (these may be negative), on the sound's own time
        ahead = t.shift if not video or t.shift > 0 else 0
        rows = array("I")
        if video:
            keys = self.keys
            for i in range(lo, hi):
                rows.extend((t.length[i], t.size[i], KEY if keys is None or i in keys else NOT_KEY, (t.cts[i] + t.shift - ahead) & 0xFFFFFFFF))
        else:
            for i in range(lo, hi):
                rows.extend((t.length[i], t.size[i]))
        if sys.byteorder == "little":
            rows.byteswap()
        trun = _full(b"trun", 1, 0xF01 if video else 0x301, struct.pack(">Ii", hi - lo, offset), rows.tobytes())
        return _box(b"traf", _full(b"tfhd", 0, 0x020000, struct.pack(">I", t.id)), _full(b"tfdt", 1, 0, struct.pack(">Q", max(0, t.dts[lo] + ahead))), trun)

    @property
    def keys(self):
        if not hasattr(self, "_keys"):
            self._keys = None if self.video.sync is None else frozenset(s - 1 for s in self.video.sync)
        return self._keys

    def piece(self, n):
        """Piece n as a list of parts: bytes, or (place in the file, length)."""
        if not 0 <= n < len(self.start):
            raise IndexError(n)
        v, a, out = self.video, self.audio, []
        lo, hi = self.first[n], self.first[n + 1]
        s, s_end = (self.sound[n], self.sound[n + 1]) if a else (0, 0)
        step, seq = max(1, round(PART * v.scale)), n * 1000
        while lo < hi or s < s_end:
            cut = min(hi, max(lo + 1, bisect.bisect_left(v.dts, v.dts[lo] + step, lo, hi))) if lo < hi else hi
            if cut < hi:
                s_cut = max(s, min(s_end, self._sound_at((v.dts[cut] + v.shift) / v.scale))) if a else 0
            else:
                s_cut = s_end
            runs = [(t, x, y) for t, x, y in ((v, lo, cut), (a, s, s_cut)) if t and x < y]
            seq += 1
            sizes = [sum(t.size[x:y]) for t, x, y in runs]

            def moof(base):
                trafs, at = [], base
                for (t, x, y), size in zip(runs, sizes):
                    trafs.append(self._traf(t, x, y, at))
                    at += size
                return _box(b"moof", _full(b"mfhd", 0, 0, struct.pack(">I", seq)), *trafs)
            head = moof(len(moof(0)) + 8)  # (its own length does not depend on the offsets in it)
            out.append(head + struct.pack(">I4s", sum(sizes) + 8, b"mdat"))
            for t, x, y in runs:
                at, length = t.place[x], 0
                for i in range(x, y):  # neighbours in the file are read in one go
                    if t.place[i] != at + length:
                        out.append((at, length))
                        at, length = t.place[i], 0
                    length += t.size[i]
                out.append((at, length))
            lo, s = cut, s_cut
        return out


_files, _lock = {}, threading.Lock()


def open_file(path):
    """The File for a path, kept in memory while it is being watched. Raises Unsupported or OSError."""
    st = os.stat(path)
    with _lock:  # (one at a time: the player asks for the list first, then for the pieces)
        f = _files.pop(path, None)
        if not f or f.stamp != (st.st_mtime_ns, st.st_size):
            try:
                f = File(path)
            except (struct.error, TypeError, IndexError, ValueError, StopIteration, OverflowError) as e:
                raise Unsupported("a file it can't read (%s)" % type(e).__name__) from e
        _files[path] = f
        while len(_files) > KEEP:
            _files.pop(next(iter(_files)))
        return f
