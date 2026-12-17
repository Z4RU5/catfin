"""An MP4 in pieces (server/fmp4.py): put together again, the pieces must hold the same frames at the same times."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

import fmp4  # noqa: E402

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def packets(path, kind):
    """[(time in the track's ticks, bytes, a checksum of the bytes, keyframe)] in the order they are shown."""
    out = []
    for line in run(FFPROBE, "-v", "error", "-select_streams", kind, "-show_data_hash", "md5", "-show_entries",
                    "packet=pts,size,flags,data_hash", "-of", "compact=p=0:nk=0", path).split():
        d = dict(x.split("=", 1) for x in line.split("|") if "=" in x)
        out.append((int(d["pts"]), int(d["size"]), d["data_hash"], "K" in d["flags"]))
    return sorted(out)


def joined(f, path, only=None):
    with open(path, "wb") as w, open(f.path, "rb") as r:
        w.write(f.init())
        for n in range(len(f.start)) if only is None else only:
            for part in f.piece(n):
                if isinstance(part, bytes):
                    w.write(part)
                else:
                    r.seek(part[0])
                    w.write(r.read(part[1]))


@unittest.skipUnless(FFMPEG and FFPROBE, "needs ffmpeg")
class Pieces(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def make(self, *video, sound=("-c:a", "aac"), seconds=21):
        p = os.path.join(self.d, "a.mp4")
        run(FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:r=24000/1001:d=%d" % seconds, "-f", "lavfi", "-i",
            "sine=440:d=%d" % seconds, *video, *sound, "-movflags", "+faststart", p)
        return p

    def same(self, p, tail=()):
        f = fmp4.open_file(p)
        q = os.path.join(self.d, "b.mp4")
        joined(f, q)
        # (ffmpeg moves a whole stream whose frames may stand before their decode time by a fixed amount, browsers do
        # not: so the frames are compared from the first one, and the times asked for are checked on their own)
        ours, theirs = packets(q, "v"), packets(p, "v")
        self.assertEqual([(x[0] - ours[0][0],) + x[1:] for x in ours], [(x[0] - theirs[0][0],) + x[1:] for x in theirs])
        self.assertEqual(sorted(round(f.video.time(i) * f.video.scale) for i in range(f.video.n)), [x[0] for x in theirs])
        ours, theirs = packets(q, "a"), [x for x in packets(p, "a") if x[0] >= 0]  # (what comes before 0 is never heard)
        self.assertEqual([x[:3] for x in ours], [x[:3] for x in theirs])
        self.assertEqual(run(FFMPEG, "-v", "error", "-i", q, "-f", "null", "-"), "")
        return f

    def test_h264_with_frames_out_of_order(self):
        f = self.same(self.make("-c:v", "libx264", "-bf", "3", "-g", "48"))
        self.assertRegex(f.codecs, r"^avc1\.[0-9a-f]{6},mp4a\.40\.2$")
        i = f.index()
        self.assertGreater(len(i["pieces"]), 3)
        self.assertEqual(i["pieces"][0][0], 0)
        self.assertTrue(all(b[0] - a[0] >= fmp4.PIECE for a, b in zip(i["pieces"], i["pieces"][1:])))
        self.assertAlmostEqual(i["duration"], 21, delta=0.2)
        # a piece says how big it is, and starts with a keyframe: one from the middle plays by itself
        size = sum(x[1] for x in f.piece(2) if not isinstance(x, bytes))
        self.assertEqual(size, i["pieces"][2][1])
        q = os.path.join(self.d, "c.mp4")
        joined(f, q, [2])
        self.assertTrue(packets(q, "v")[0][3])

    def test_hevc_with_opus(self):
        f = self.same(self.make("-c:v", "libx265", "-x265-params", "log-level=none:keyint=48", "-tag:v", "hvc1", sound=("-c:a", "libopus")))
        self.assertRegex(f.codecs, r"^hvc1\.\d\.[0-9a-f]+\.L\d+(\.[0-9a-f]+)*,opus$")

    def test_no_sound(self):
        self.assertNotIn(",", self.same(self.make("-c:v", "libx264", sound=("-an",))).codecs)

    def test_a_file_it_cannot_cut(self):
        p = self.make("-c:v", "libx264", seconds=3)
        q = os.path.join(self.d, "f.mp4")
        run(FFMPEG, "-v", "error", "-i", p, "-c", "copy", "-movflags", "frag_keyframe+empty_moov", q)
        with self.assertRaises(fmp4.Unsupported):
            fmp4.open_file(q)
        with open(q, "wb") as w, open(p, "rb") as r:
            w.write(r.read(3000))
        with self.assertRaises(fmp4.Unsupported):
            fmp4.open_file(q)


if __name__ == "__main__":
    unittest.main()
