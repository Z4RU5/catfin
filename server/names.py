"""Reading titles, seasons and episodes out of folder and file names (scene-release names included).

  clean_title("Harbour.Lights.S01-S03.720p.HDTV.x264")           -> "Harbour Lights"
  episode_numbers("Harbour.Lights.S01E02.720p.HDTV.mkv")           -> (1, 2, None)
  episode_numbers("Show - 1x03-04 - Name.mkv")                     -> (1, 3, 4)
  film_info("Glass.Garden.2007.1080p.3D.HSBS.mkv")                 -> ("Glass Garden", 2007, "sbs-half")
  classify("Shows/Harbour Lights/Season 1/Harbour.Lights.S01E01.mkv") -> {"kind": "episode", "show": "Harbour Lights", ...}
"""
import os
import re

VIDEO = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts", ".wmv", ".mpg", ".mpeg"}
SUBS = {".srt", ".vtt", ".ass", ".ssa"}

# where a release name stops being a title: a year, an episode or season mark, a resolution or a source tag
_STOP = re.compile(
    r"""(?ix)(?:^|[\s._\-\[\(])(
        (?:19|20)\d\d(?=$|[\s._\-\]\)])            # a year
      | s\d{1,2}(?:e\d{1,3}|\s*-\s*s?\d{1,2})?\b    # S01, S01E02, S01-S03
      | season[\s._]*\d+ | complete\b | \d{1,2}x\d{2}\b
      | \d{3,4}p\b | 4k\b | uhd\b | hdr\b
      | web[\s._\-]?(?:dl|rip)\b | blu[\s._\-]?ray\b | bdrip\b | brrip\b | hdtv\b | dvdrip\b | remux\b
      | x26[45]\b | h\.?26[45]\b | hevc\b | av1\b
      | 3d\b | [hf]?sbs\b | h?ou\b | (?:half|full)[\s._\-]?sbs\b | proper\b | repack\b
    )""")
_EP = [
    re.compile(r"(?i)\bs(\d{1,2})[\s._\-]*e(\d{1,3})(?:[\s._\-]*(?:e|-)(\d{1,3}))?"),  # S01E02, S01E02E03, S01E02-03
    re.compile(r"(?i)(?:^|[\s._\-\[])(\d{1,2})x(\d{2,3})(?:-(\d{2,3}))?\b"),           # 1x02, 1x02-03
]
_SEASON_DIR = re.compile(r"(?i)^(?:season|series|saison|staffel|stagione|temporada|seizoen|sezon|sezona)[\s._\-]*(\d{1,2})\b|^s(\d{1,2})$")
_YEAR = re.compile(r"(?:^|[\s._\-\[\(])((?:19|20)\d\d)(?=$|[\s._\-\]\)])")
_HALF = re.compile(r"(?i)(?:^|[\s._\-\[\(])(h[\s._\-]?sbs|half[\s._\-]?sbs)(?=$|[\s._\-\]\)])")
_FULL = re.compile(r"(?i)(?:^|[\s._\-\[\(])(f[\s._\-]?sbs|full[\s._\-]?sbs)(?=$|[\s._\-\]\)])")
_SBS = re.compile(r"(?i)(?:^|[\s._\-\[\(])(sbs|side[\s._\-]?by[\s._\-]?side|3d)(?=$|[\s._\-\]\)])")
_OU = re.compile(r"(?i)(?:^|[\s._\-\[\(])(h?ou|h?tab|over[\s._\-]?under|top[\s._\-]?bottom)(?=$|[\s._\-\]\)])")


def stem(name):
    """The name without a known video or subtitle extension."""
    m = re.match(r"(?s)(.*)\.([A-Za-z0-9]{2,4})$", name)
    if m and "." + m.group(2).lower() in VIDEO | SUBS:
        return m.group(1)
    return name


def tidy(text):
    # dots stand for spaces in release names; a name that already has spaces keeps its dots ("Vol. 3")
    text = re.sub(r"_+", " ", text)
    if " " not in text.strip():
        text = re.sub(r"\.+", " ", text)
    text = re.sub(r"\s*[\[\(][^\]\)]*$", "", text)          # an unclosed bracket at the end
    text = re.sub(r"[\[\(]\s*[\]\)]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -–—[](")
    return text


def clean_title(name):
    """A readable title from a folder or file name: dots to spaces, cut before the first release tag."""
    s = stem(name)
    for m in _STOP.finditer(s):
        if m.start(1) > 0:            # a title can itself look like a tag ("1917", "2012"): never cut at the start
            s = s[:m.start(1)]
            break
    t = tidy(s)
    return t or tidy(stem(name))


def episode_numbers(name):
    """(season, episode, last_episode or None) from a file name, or None."""
    for rx in _EP:
        m = rx.search(name)
        if m:
            last = int(m.group(3)) if m.group(3) else None
            ep = int(m.group(2))
            return int(m.group(1)), ep, (last if last and last > ep else None)
    return None


def season_of_folder(name):
    """The season number a folder name stands for ("Season 2", "S02", "Harbour.Lights.S02.720p..."), or None."""
    n = tidy(name)
    m = _SEASON_DIR.match(n)
    if m:
        return int(m.group(1) or m.group(2))
    if re.search(r"(?i)\bs\d{1,2}\s*-\s*s?\d{1,2}\b", n):
        return None  # a pack of seasons (S01-S03)
    m = re.search(r"(?i)\bs(\d{1,2})\b", n)
    if m and not episode_numbers(n):
        return int(m.group(1))
    return None


def episode_title(name, show=None):
    """What follows the episode mark, when it reads like a title ("Show - S01E02 - The Name.mkv" -> "The Name")."""
    s = stem(name)
    for rx in _EP:
        m = rx.search(s)
        if m:
            rest = s[m.end():].strip(" ._-")
            if not rest or _STOP.match(" " + rest):
                return None           # only release tags follow
            return clean_title(rest) or None
    return None


def stereo_mode(name):
    """'sbs-half', 'sbs-full', 'ou', or 'sbs' (3D, side by side, half or full unknown: the picture's shape tells
    later), or None for a flat film."""
    if _HALF.search(name):
        return "sbs-half"
    if _FULL.search(name):
        return "sbs-full"
    if _OU.search(name):
        return "ou"
    if _SBS.search(name):
        return "sbs"
    return None


def film_info(name):
    """(title, year or None, stereo or None) for a film's folder or file name."""
    # a title can itself be a year ("1917"): the year is the first one that isn't at the very start
    year = next((int(m.group(1)) for m in _YEAR.finditer(stem(name)) if m.start(1) > 0), None)
    return clean_title(name), year, stereo_mode(name)


# the suffixes browsers and download programs give a file that isn't finished yet
_SKIP_EXT = (".part", ".parts", ".partial", ".crdownload", ".download", ".tmp", ".!qb", ".!ut")


def skipped(rel_path):
    """Partial downloads, samples and hidden files are never part of the library or an import."""
    low = rel_path.lower().replace("\\", "/")
    parts = low.split("/")
    if low.endswith(_SKIP_EXT) or any(p.startswith(".") for p in parts):
        return True
    if any(p == "sample" or p == "samples" for p in parts[:-1]):
        return True
    return bool(re.search(r"(?:^|[\s._\-\[\(])sample(?=$|[\s._\-\]\)])", stem(parts[-1])))


def classify(rel_path):
    """What a video file under the library is, from its path (forward slashes), or None when it isn't a video:
    {"kind": "episode", "show", "season", "episode", "episode_title", "year": None, "stereo"} or
    {"kind": "film", "title", "year", "stereo"}. A top folder Shows/ or Films/ forces the kind."""
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    if not parts or os.path.splitext(parts[-1])[1].lower() not in VIDEO or skipped(rel_path):
        return None
    name, folders = parts[-1], parts[:-1]
    hint = folders[0].lower() if folders else ""
    ep = episode_numbers(name)
    in_season = any(_SEASON_DIR.match(tidy(f)) for f in folders)
    if hint == "films" or (ep is None and hint != "shows" and not in_season):
        # the film's name: its own folder when the file sits in one (release folders name the film better), else the file
        src = folders[-1] if folders and folders[-1].lower() != "films" else name
        title, year, stereo = film_info(src)
        if not title:
            title, year, stereo = film_info(name)
        return {"kind": "film", "title": title, "year": year, "stereo": stereo or stereo_mode(name)}
    ep_title = episode_title(name)
    if ep is None:  # no SxxEyy: the season from a folder, the episode from the first number ("03 - The Fire.mkv")
        season = next((season_of_folder(f) for f in reversed(folders) if season_of_folder(f)), 1)
        m = re.match(r"\D*?(\d{1,3})(.*)$", stem(name))
        ep = (season, int(m.group(1)) if m else 0, None)
        ep_title = (clean_title(m.group(2)) if m and m.group(2).strip(" ._-") else None) or None
    start = _ep_start(name)
    show = clean_title(stem(name)[:start]) if start else ""
    if hint == "shows" and len(folders) > 1:
        show = clean_title(folders[1])  # Shows/<Show>/... names the show
    if not show:
        # "S01E01.mkv": the nearest folder that isn't only a season folder ("Season 2") or the Shows/ hint
        show = next((clean_title(f) for f in reversed(folders)
                     if f.lower() != "shows" and not _SEASON_DIR.match(tidy(f)) and clean_title(f)), "")
    return {"kind": "episode", "show": show or "Unknown", "season": ep[0], "episode": ep[1],
            "episode_title": ep_title, "year": None, "stereo": None}


def _ep_start(name):
    for rx in _EP:
        m = rx.search(stem(name))
        if m:
            return m.start()
    return 0


def norm(text):
    """For keys: lower case, letters and digits only, single spaces."""
    return " ".join(re.sub(r"[^0-9a-z]+", " ", (text or "").lower()).split())
