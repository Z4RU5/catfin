# Catfin

A small media server for your own series and films, made as an alternative to Jellyfin, Plex and Emby for one person
who wanted none of them: no accounts, no login screen, no third-party server software, no telemetry.

Catfin runs on a home server (any Linux box with systemd), is reached only over [Tailscale](https://tailscale.com),
and knows who you are from Tailscale itself: if you are not the owner, you get nothing. The app is a plain web page
that installs to a phone's home screen from Chrome; nothing comes from an app store.

## What it does

- **A library from your file names.** Shows, seasons, episodes and films, read from folder and file names
  (scene-release names like `Show.Name.S01E02.1080p.WEB-DL.x264-GRP.mkv` included), 3D side-by-side films recognised.
- **Streaming with seeking**, resume where you left off on any device, watched ticks, next episode with a countdown,
  a Continue watching row that shows the frame where you stopped, your own 1-to-5-star ratings.
- **Its own player:** double tap left or right for 10 seconds (more taps add up), 10 s and 30 s skips both ways, a
  seek bar, one Audio & subtitles panel, next episode, lock-screen controls. On a phone a video opens in landscape.
- **Skip recap, Skip intro, and the next episode at the credits.** A button while the recap or intro plays (a recap
  that runs straight into the intro is skipped with it in one tap); when the credits start, a card counts down to the
  next episode, with Watch credits to stay. Where they are comes from [TheIntroDB](https://theintrodb.org) and from
  the episodes themselves: the opening theme and the closing music sound the same in every episode of a season, so
  their audio fingerprints (Chromaprint, in ffmpeg) find them to the second in your own files (`server/segments.py`).
- **Soundtrack and subtitles per show.** Defaults in Settings (for example English, no subtitles); what you pick in
  the player is kept for the whole show, falling back to the defaults on an episode that lacks that language.
- **Converted once, never live.** What a browser can't play (MKV, E-AC-3 / AC-3 / DTS sound) becomes an MP4 with AAC
  sound in one ffmpeg pass, the video copied as it is; text subtitles become WebVTT.
- **The drive is the shelf.** A USB drive holds the whole collection. When it is plugged into the server, Catfin
  mounts it read-only, lists it and remembers the list, so you can browse it even when it is unplugged. "Get" copies a
  show, a season, an episode or a film onto the server (resumable if the plug is pulled); "Remove" takes the
  server's copy away again. The drive is never written to.
- **Downloads to the phone**, to watch offline; the place you reach offline is sent back when you are online again.
- **Posters, stills, descriptions and ratings** (IMDb, Rotten Tomatoes) from open sources that need no account or API
  key: TVmaze, IMDb's public rating files and title lookup, Wikidata and Wikipedia (and TheIntroDB for the skip
  buttons). Only the server fetches them; your
  phone only ever talks to your server.

## How it is built

- **Server:** one Python program using only the standard library (`server/catfin.py`), SQLite for the library and your
  state, ffmpeg and ffprobe for probing, converting and frames. It listens on `127.0.0.1` only.
- **Who may connect:** `tailscale serve` is the one way in. Every request must carry `Tailscale-User-Login` equal to
  the owner's login, **and** the connecting socket must belong to root (tailscaled), checked in `/proc/net/tcp`, so a
  program on the server cannot fake the header. Anything else gets 403. Writes also need a same-origin request with a
  custom header. See `server/security.py`.
- **Background jobs:** a converter thread in the server; a drive agent (`server/catfin_drive.py`) started by a udev
  rule when the drive is plugged in; a metadata job (`server/catfin_meta.py`), the only part that goes to the
  internet, started by a timer and whenever something new turns up.
- **App:** plain HTML, CSS and JavaScript in `web/`, no build step, no CDN, a service worker for the app shell and
  phone downloads.

## Requirements

- A Linux server with systemd (developed on Ubuntu), Python 3.10 or newer, `ffmpeg` (with `ffprobe`), Tailscale.
- A data disk mounted at `/srv/data` (the library, the database and the pictures live in `/srv/data/catfin`).
- Optional: a USB drive formatted NTFS for the shelf (mounted read-only with the kernel's `ntfs3`).

## Setting it up

1. On the server: `sudo apt install ffmpeg`, and have Tailscale running.
2. Copy this folder to the server and run, once:
   `sudo bash system/setup.sh you@example.com` (your Tailscale login; later runs keep the config).
   It makes a `catfin` system user, `/opt/catfin`, `/srv/data/catfin`, the systemd units and
   `tailscale serve --https=8446`. At the end it checks that the owner gets in and a forged request does not.
3. Open `https://<your-server>.<your-tailnet>.ts.net:8446` on a device in your tailnet. On Android, Chrome ▸ ⋮ ▸
   Install app puts it on the home screen.
4. Put files in `/srv/data/catfin/library/` (any folder layout), or use a drive (below). Settings ▸ "Look for new
   files" rescans.

From a Windows PC, `deploy.ps1` does steps 2 and later updates over SSH: put `user@host` in a file `deploy.target`
next to it (it is in `.gitignore`), then `powershell -File deploy.ps1` (add `-Owner you@example.com` the first time).

### The drive

1. Plug the drive into the server and read its UUID: `lsblk -f`.
2. Write it to `/etc/catfin/usb.env` as `CATFIN_USB_UUID=<uuid>` and run `setup.sh` again: it installs a udev rule.
3. From then on, plugging the drive in mounts it read-only and lists its `media` folder; the app shows what is on it.

### Configuration

`/etc/catfin/config.json` (written by `setup.sh`):

```json
{"owner_login": "you@example.com", "port": 8098, "data": "/srv/data/catfin", "trusted_uids": [0],
 "usb_mount": "/mnt/catfin-usb", "usb_source": "media", "server_name": "homebox"}
```

`server_name` is what the app calls the server ("Get onto homebox"). A wrong poster or match is fixed in
`/srv/data/catfin/meta/overrides.json`: `{"<item id>": {"tvmaze": 123}}` or `{"<item id>": {"imdb": "tt0000000"}}`.

## Trying it on a PC

```
python server/catfin.py --dev --data <a folder with a library/ folder inside>
```

`--dev` turns the owner check off and works only on Windows, so it can never be switched on on the server. Then open
`http://localhost:8098`. Tests: `python -m unittest discover -s tests` (no ffmpeg needed).

## Limits

- One person: the Tailscale login is the user; there are no profiles yet.
- A browser plays one soundtrack per file, so choosing another soundtrack prepares the episode again (a couple of
  minutes); subtitles switch at once.
- Video that browsers can't decode at all (MPEG-4 Part 2, VC-1 and the like) is not re-encoded.
- Only text subtitles are converted; picture subtitles (PGS, VobSub) are skipped.

## Data sources

Series data and pictures come from [TVmaze](https://www.tvmaze.com) (CC BY-SA). Ratings come from IMDb's public
[datasets](https://developer.imdb.com/non-commercial-datasets/) (for personal, non-commercial use), film data from
[Wikidata](https://www.wikidata.org) and [Wikipedia](https://www.wikipedia.org). Catfin is not affiliated with any of
them. It plays files you put on your own disk; what you put there is up to you.

## License

MIT, see `LICENSE`.
