"""What is inside a video file (ffprobe), and whether a browser can play it as it is.

  ok             MP4/WebM with video and audio a browser decodes: streamed as it is
  needs_convert  the video is fine but the box (MKV) or the audio (E-AC-3, AC-3, DTS, TrueHD) isn't: convert.py
                 remuxes to MP4 and turns the audio into AAC, once, in the background (minutes, not hours)
  unsupported    the video itself would need re-encoding (MPEG-4 Part 2, VC-1 ...): hours on a small server, not done
"""
import json
import shutil
import subprocess

VIDEO_OK = {"h264", "hevc", "av1", "vp9", "vp8"}
AUDIO_OK = {"aac", "mp3", "opus", "flac", "vorbis"}
BOX_OK = {"mov,mp4,m4a,3gp,3g2,mj2": "mp4", "webm": "webm"}
TEXT_SUBS = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text"}


# The sound and subtitles to prefer, in order (English, until Settings says otherwise). A browser plays only one
# soundtrack of a file, so the converter keeps this one; every text subtitle is kept, these listed first.
PREFER = ["eng", "en"]
LANGS = {"eng": "English", "en": "English", "ara": "Arabic", "ar": "Arabic", "chi": "Chinese", "zho": "Chinese",
         "zh": "Chinese", "dut": "Dutch", "nld": "Dutch", "nl": "Dutch", "fre": "French", "fra": "French", "fr": "French",
         "ger": "German", "deu": "German", "de": "German", "gre": "Greek", "ell": "Greek", "el": "Greek",
         "heb": "Hebrew", "he": "Hebrew", "hin": "Hindi", "hi": "Hindi", "ita": "Italian", "it": "Italian",
         "jpn": "Japanese", "ja": "Japanese", "kor": "Korean", "ko": "Korean", "pol": "Polish", "pl": "Polish",
         "por": "Portuguese", "pt": "Portuguese", "rum": "Romanian", "ron": "Romanian", "ro": "Romanian",
         "rus": "Russian", "ru": "Russian", "spa": "Spanish", "es": "Spanish", "swe": "Swedish", "sv": "Swedish",
         "tur": "Turkish", "tr": "Turkish", "ukr": "Ukrainian", "uk": "Ukrainian", "und": "Unknown language"}


ALIASES = {"eng": ["eng", "en"], "dut": ["dut", "nld", "nl"], "fre": ["fre", "fra", "fr"], "ger": ["ger", "deu", "de"],
           "ita": ["ita", "it"], "jpn": ["jpn", "ja"], "kor": ["kor", "ko"], "por": ["por", "pt"], "rus": ["rus", "ru"],
           "spa": ["spa", "es"], "tur": ["tur", "tr"]}


_CANON = {alias: key for key, names in ALIASES.items() for alias in names}


def canon(lang):
    """One code per language: 'en' and 'eng' are both 'eng' (files and settings write them either way)."""
    lang = (lang or "und").lower()
    return _CANON.get(lang, lang)


def own_labels(subs):
    """The same subtitles [{lang, label, ...}], no two with the same label: the second "French" becomes "French 2"."""
    seen = {}
    for s in subs:
        n = seen[s["label"]] = seen.get(s["label"], 0) + 1
        if n > 1:
            s["label"] += " %d" % n
    return subs


def pick_sub(subs, choice):
    """The subtitles a choice means: a language ("eng"), or one of several in it by its label ("eng:English (SDH)").
    Without that label here, the first in the language; None when there is none."""
    lang, _, label = (choice or "").partition(":")
    same = [s for s in subs if canon(s["lang"]) == canon(lang)] if lang and lang != "off" else []
    return next((s for s in same if s["label"] == label), same[0] if same else None)


def pick_by(audio, wanted):
    """From a file's soundtracks [{index, lang}, ...] (in file order), the first of the wanted languages it has, tried
    in order ('orig' = the file's first soundtrack); else its first."""
    if not audio:
        return None
    for w in wanted:
        if w == "orig":
            return audio[0]
        hit = next((a for a in audio if canon(a.get("lang")) == canon(w)), None)
        if hit:
            return hit
    return audio[0]


def set_prefer(lang):
    """The sound language chosen in Settings ('eng', 'fre', ... or 'orig' for the file's own default soundtrack)."""
    global PREFER
    PREFER = [] if lang == "orig" else ALIASES.get(lang, [lang]) + ([] if lang == "eng" else ALIASES["eng"])


def rank(lang):
    """Where a language stands in PREFER (lower is better); the rest after, in their own order."""
    lang = (lang or "und").lower()
    return PREFER.index(lang) if lang in PREFER else len(PREFER)


def pick_audio(audio):
    """The soundtrack to play: the most preferred language, else the one the file marks as default, else the first."""
    if not audio:
        return None
    best = min(audio, key=lambda s: rank((s.get("tags") or {}).get("language")))
    if rank((best.get("tags") or {}).get("language")) < len(PREFER):
        return best
    return next((s for s in audio if (s.get("disposition") or {}).get("default")), audio[0])


def language_name(lang, title=None):
    """'English', or 'English (SDH)' when the file's own title adds something."""
    name = LANGS.get((lang or "und").lower(), (lang or "und").upper())
    if title and title.strip() and title.strip().lower() not in (name.lower(), (lang or "").lower()):
        return "%s (%s)" % (name, title.strip())
    return name


def ffprobe(path, chapters=False):
    exe = shutil.which("ffprobe")
    if not exe:
        raise OSError("ffprobe is not installed")
    out = subprocess.run([exe, "-v", "error", "-show_format", "-show_streams"] + (["-show_chapters"] if chapters else [])
                         + ["-of", "json", path],
                         capture_output=True, timeout=120)
    if out.returncode != 0:
        raise OSError(out.stderr.decode("utf-8", "replace").strip()[-300:] or "ffprobe failed")
    return json.loads(out.stdout or b"{}")


def summarize(info, ext=""):
    """The columns of the files table from ffprobe's json."""
    streams = info.get("streams", [])
    fmt = info.get("format", {})
    v = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    a = pick_audio(audio)
    subs = [{"index": s.get("index"), "codec": s.get("codec_name"), "lang": (s.get("tags") or {}).get("language", "und"),
             "title": (s.get("tags") or {}).get("title"), "text": s.get("codec_name") in TEXT_SUBS}
            for s in streams if s.get("codec_type") == "subtitle"]
    try:
        duration = float(fmt.get("duration") or (v or {}).get("duration") or 0) or None
    except ValueError:
        duration = None
    box = BOX_OK.get(fmt.get("format_name", ""), None)
    if box is None and ext in (".mp4", ".m4v") and "mp4" in fmt.get("format_name", ""):
        box = "mp4"
    vcodec, acodec = (v or {}).get("codec_name"), (a or {}).get("codec_name")
    if not v:
        status = "unsupported"
    elif vcodec not in VIDEO_OK:
        status = "unsupported"
    elif box and (acodec is None or acodec in AUDIO_OK) and (not audio or a is audio[0]):
        status = "ok"  # (a browser plays the first soundtrack: one that isn't the chosen one goes through convert)
    else:
        status = "needs_convert"
    return {
        "container": box or fmt.get("format_name"), "vcodec": vcodec, "acodec": acodec,
        "width": (v or {}).get("width"), "height": (v or {}).get("height"), "duration": duration,
        "status": status, "mime": "video/webm" if box == "webm" else "video/mp4",
        "probe_json": json.dumps({"audio": [{"index": s.get("index"), "codec": s.get("codec_name"), "lang": (s.get("tags") or {}).get("language", "und"),
                                             "channels": s.get("channels")} for s in audio],
                                  "audio_pick": (a or {}).get("index"),
                                  "subs": subs, "format": fmt.get("format_name"),
                                  "vprofile": (v or {}).get("profile"), "pix_fmt": (v or {}).get("pix_fmt")}),
    }
