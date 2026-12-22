#!/usr/bin/env python3
"""The drive agent: runs while the USB drive is plugged into the server (catfin-drive.service, started by udev).

  catfin_drive.py --config /etc/catfin/config.json [--source <folder>] [--device /dev/disk/by-uuid/...] [--once]

1. Lists the drive's media folder into the database (the remembered list the app shows when the drive is out).
2. Copies what the owner picked ("Get ready", the `wanted` queue) into the library, one file at a time:
   through <name>.part, carrying on from what an earlier run left (less 1 MiB), fsync, size check, the drive's mtime,
   rename. A cancel from the app is noticed between pieces. A video that needs converting is converted in the same pass:
   ffmpeg is fed the bytes as they are copied (Tee), so it is ready when the copy ends. After each file the server's
   library is rescanned; the server's converter takes anything left from there.
3. In between, probes the drive's files (length and codecs), a few at a time, then takes the pictures for the titles'
   pages from them (gallery.py).
It writes a heartbeat into the database every few seconds (the app's "drive connected") and ends when the drive is
gone (the device node disappears or the folder stops answering), or with --once when there is nothing left to do.
The drive is only ever opened for reading; systemd mounts it read-only before and unmounts it after.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import convert  # noqa: E402
import db  # noqa: E402
import drive  # noqa: E402
import gallery  # noqa: E402
import library  # noqa: E402
import names  # noqa: E402
import probe  # noqa: E402

CHUNK = 4 * 1024 * 1024
BACK = 1024 * 1024
IDLE = 3


class Cancelled(Exception):
    pass


def alive(src, device=None):
    if device and not os.path.exists(device):
        return False
    try:
        os.listdir(src)
        return True
    except OSError:
        return False


def beat(message=None):
    db.set_meta("drive_heartbeat", db.now())
    db.set_meta("drive_seen", db.now())
    if message is not None:
        db.set_meta("drive_message", message)


class Tee:
    """ffmpeg making the server's ready copy (convert.plan) from the bytes as they are copied, instead of from the
    copied file afterwards. Anything that goes wrong only drops it: the converter then does it the old way."""

    def __init__(self, data, src_file, rel, item_id, waiting=lambda: None):
        self.p, self.ready, self.waiting = None, None, waiting
        exe = shutil.which("ffmpeg")
        if not exe or not shutil.which("ffprobe"):
            return
        probe.set_prefer(db.get_meta("pref_audio") or "eng")  # as library.probe_new does
        try:
            s = probe.summarize(probe.ffprobe(src_file), os.path.splitext(src_file)[1].lower())
        except (OSError, ValueError):
            return
        if s["status"] != "needs_convert":
            return  # plays as it is: nothing to wait for (its subtitles come from the converter, quickly)
        f = {"id": db.hid(rel), "item_id": item_id, "rel_path": rel, "status": "needs_convert", "vcodec": s["vcodec"],
             "acodec": s["acodec"], "duration": s["duration"], "probe_json": s["probe_json"]}
        self.plan = convert.plan(data, f)
        self.err = tempfile.TemporaryFile()
        cmd = ([shutil.which("nice"), "-n", "15"] if shutil.which("nice") else []) + [exe, "-hide_banner", "-v", "error", "-y", "-i", "pipe:0"]
        try:
            self.p = subprocess.Popen(cmd + self.plan["args"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.err)
        except OSError:
            self.err.close()

    def feed(self, buf):
        if not self.p:
            return
        try:
            self.p.stdin.write(buf)
        except OSError:  # ffmpeg stopped early (a file it can't read): the copy goes on without it
            self.drop()

    def finish(self):
        """After the copy, before its rename (so the server never sees the file without its ready copy): waits for
        ffmpeg (it still moves the MP4's index to the front) and puts the outputs in place. self.ready is then the plan
        for convert.record."""
        if not self.p:
            return
        try:
            self.p.stdin.close()
        except OSError:
            pass
        while True:
            try:
                rc = self.p.wait(timeout=3)
                break
            except subprocess.TimeoutExpired:
                self.waiting()  # the drive agent's heartbeat
        if rc != 0:
            self.err.seek(0)
            print("converting while copying failed:", self.err.read().decode("utf-8", "replace").strip()[-300:], file=sys.stderr, flush=True)
            self.drop()
            return
        convert.keep(self.plan)
        self.p, self.ready = None, self.plan
        self.err.close()

    def drop(self):
        if self.p:
            p, self.p = self.p, None
            p.kill()
            p.wait()
            convert.discard(self.plan)
            self.err.close()


def copy_one(src_file, dst_file, size, mtime, on_bytes, tee=None):
    """Copies through dst_file + '.part', carrying on from what an earlier run left. on_bytes(done) as it goes
    (it may raise Cancelled); tee.feed(bytes) gets every byte when the copy starts from the beginning. The source is
    opened read-only."""
    os.makedirs(os.path.dirname(dst_file), exist_ok=True)
    part = dst_file + ".part"
    done = os.path.getsize(part) if os.path.exists(part) else 0
    done = 0 if done > size else max(0, done - BACK)
    fd = os.open(src_file, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        with os.fdopen(fd, "rb", closefd=False) as r, open(part, "r+b" if os.path.exists(part) else "wb") as w:
            if done and tee:
                tee.drop()  # it would miss the beginning
            w.truncate(done)
            w.seek(done)
            r.seek(done)
            while done < size:
                buf = r.read(min(CHUNK, size - done))
                if not buf:
                    raise OSError("the file on the drive ended early (%d of %d bytes)" % (done, size))
                w.write(buf)
                if tee:
                    tee.feed(buf)
                done += len(buf)
                on_bytes(done)
            w.flush()
            os.fsync(w.fileno())
    finally:
        os.close(fd)
    if os.path.getsize(part) != size:
        raise OSError("size check failed for " + dst_file)
    os.utime(part, (mtime, mtime))
    if tee:
        tee.finish()  # (the app still says "Getting ready 100%" meanwhile)
    os.replace(part, dst_file)


def next_job():
    """The next pick the drive has: one cut off earlier first, then in the order they were asked for."""
    return db.row("""SELECT w.rel_path, w.item_id, d.size, d.mtime FROM wanted w JOIN drive_files d USING (rel_path)
                     WHERE w.status IN ('copying','queued') AND d.present=1
                     ORDER BY w.status='copying' DESC, w.requested_at, d.role='video', w.rel_path LIMIT 1""")
    # (a pick's subtitle files before its video: they are in place when the video's ready copy is recorded)


def copy_job(data, src, job):
    rel = job["rel_path"]
    dst = os.path.join(data, "library", *rel.split("/"))
    db.run("UPDATE wanted SET status='copying', message=NULL, updated_at=? WHERE rel_path=?", (db.now(), rel))
    marks, last, began = [], [0.0], []

    def on_bytes(done):
        now = time.monotonic()
        began[:] = began or [now, done]
        if now - last[0] < 1:
            return
        last[0] = now
        marks.append((now, done))
        while len(marks) > 2 and now - marks[0][0] > 10:
            marks.pop(0)
        speed = (marks[-1][1] - marks[0][1]) / (marks[-1][0] - marks[0][0]) if len(marks) > 1 else 0
        db.run("UPDATE wanted SET bytes_done=?, updated_at=? WHERE rel_path=?", (done, db.now(), rel))
        db.set_meta("drive_speed", speed)
        beat()
        w = db.row("SELECT status FROM wanted WHERE rel_path=?", (rel,))
        if not w or w["status"] == "cancelled":
            raise Cancelled()

    src_file = os.path.join(src, *rel.split("/"))
    tee = Tee(data, src_file, rel, job["item_id"], beat) if names.classify(rel) and not os.path.exists(dst + ".part") else None
    try:
        copy_one(src_file, dst, job["size"], job["mtime"], on_bytes, tee)
    except Cancelled:
        if tee:
            tee.drop()
        if os.path.exists(dst + ".part"):
            os.remove(dst + ".part")
        db.run("DELETE FROM wanted WHERE rel_path=?", (rel,))
        return True
    except BaseException:
        if tee:
            tee.drop()
        raise
    db.set_meta("drive_speed", 0)
    took = time.monotonic() - began[0] if began else 0
    if took > 10:  # (a small file says nothing about the drive)
        db.set_meta("drive_rate", (job["size"] - began[1]) / took)
    db.run("DELETE FROM wanted WHERE rel_path=?", (rel,))  # done: the server's library has it now
    library.scan(data)  # finds the ready copy beside it and plays that
    if tee and tee.ready:
        convert.record(data, tee.ready)  # its subtitles, and the soundtrack it was made with
    return True


def work(data, src, device=None, once=False):
    db.open_db(os.path.join(data, "catfin.db"))
    if not alive(src, device):
        print("no drive at %s" % src, file=sys.stderr)
        return 1
    try:
        beat("Reading the drive")
        n = drive.catalogue(src)
        library.request_meta(data)
        beat("The drive has %d files" % n)
        print("listed %d files on the drive" % n, flush=True)
        while alive(src, device):
            beat()
            job = next_job()
            if job:
                try:
                    copy_job(data, src, job)
                except OSError as e:
                    if not alive(src, device):
                        db.run("UPDATE wanted SET status='queued', message=? WHERE rel_path=?",
                               ("The drive was pulled mid-copy; it carries on at the next plug-in.", job["rel_path"]))
                        break
                    db.run("UPDATE wanted SET status='failed', message=? WHERE rel_path=?", (str(e)[:300], job["rel_path"]))
                continue
            try:
                if drive.probe_one(src) or gallery.frames_one(data, src, True, beat, next_job):
                    continue
            except OSError:
                break
            if once:
                break
            time.sleep(IDLE)
    finally:
        db.set_meta("drive_heartbeat", 0)
        db.set_meta("drive_speed", 0)
        db.set_meta("drive_message", "")
    print("drive gone or done", flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Catfin's drive agent")
    ap.add_argument("--config", default="/etc/catfin/config.json")
    ap.add_argument("--data")
    ap.add_argument("--source", help="default: <usb_mount>/<usb_source> from the config")
    ap.add_argument("--device", help="the drive's device node; when it disappears the drive is gone")
    ap.add_argument("--once", action="store_true", help="stop when there is nothing left to do (tests)")
    a = ap.parse_args(argv)
    conf = {"data": "/srv/data/catfin", "usb_mount": "/mnt/catfin-usb", "usb_source": "media"}
    if os.path.isfile(a.config):
        with open(a.config, encoding="utf-8") as f:
            conf.update(json.load(f))
    device = a.device if a.device and not a.device.endswith("/") else None
    return work(a.data or conf["data"], a.source or os.path.join(conf["usb_mount"], conf["usb_source"]), device, a.once)


if __name__ == "__main__":
    sys.exit(main())
