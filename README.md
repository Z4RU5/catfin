# Catfin

A small media server for your own series, films and audiobooks, made as an alternative to Jellyfin, Plex and Emby for one person
who wanted none of them: no accounts, no login screen, no third-party server software, no telemetry.

Catfin runs on a home server (any Linux box with systemd), is reached only over [Tailscale](https://tailscale.com),
and knows who you are from Tailscale itself: if you are not the owner, you get nothing. The app is a plain web page; for
Android there is also a small app around it, which your own server hands out. Nothing comes from an app store.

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
- **Plays on a Chromecast, with your phone as the remote.** The cast button at the top of the app lists the
  Chromecasts at home; connect one, and whatever you open plays there (or use the same button in the player, in the
  middle of something). From then on the player is a remote: pause, seek, skip intro, subtitles, soundtrack, another episode and
  the TV's volume (in the Android app also with the phone's own volume buttons). The server does the casting, so the phone may be locked or away; the place is saved, the next
  episode follows by itself, and "Carry on here" brings it back to the phone. It works from any browser.
- **Catfin on the TV itself.** Connected with nothing playing, the TV shows Catfin's own menu: what you are watching, series,
  movies, seasons and episodes. The phone is its remote: arrows (hold one to keep going), OK, Back, Play, Home and the volume. When a video ends
  or is stopped, the menu comes back where you left it. You can still pick things on the phone instead.
- **A thin line under each episode's picture** shows how far you are; grey means watched.
- **Soundtrack and subtitles per show.** Defaults in Settings (for example English, no subtitles); what you pick in
  the player is kept for the whole show, falling back to the defaults on an episode that lacks that language.
- **A big buffer, so weak Wi-Fi doesn't stop the video.** The server cuts the video into short pieces on the fly
  (`server/fmp4.py`: the same picture and sound, nothing converted, no second copy) and the player keeps up to four
  minutes of them ready in memory (`web/stream.js`, Media Source Extensions). Nothing is stored on the device; a
  browser that can't do it gets the plain file.
- **Converted once, never live.** What a browser can't play (MKV, E-AC-3 / AC-3 / DTS sound) becomes an MP4 with AAC
  sound in one ffmpeg pass, the video copied as it is; text subtitles become WebVTT.
- **The drive is the shelf.** A USB drive holds the whole collection. When it is plugged into the server, Catfin
  mounts it read-only, lists it and remembers the list, so you can browse it even when it is unplugged. What you pick is
  either ready to watch or not yet: "Get ready" copies a film, an episode or a season onto the server (resumable if the
  plug is pulled) and says how long it takes; "Free up space" takes that copy away again. "Always have the next 3
  episodes ready" does it by itself for a series. The drive is never written to.
- **What you watched is kept, also after you delete the files.** Finished series and films move to a Watched row, with your
  rating. Delete the files and the title keeps its page, ticks and place ("Not on the drive"); put them back, in any
  release, and it goes on where you were. Only what you never started disappears with its files.
- **Rows that change.** What you have started comes first, then what is ready to watch, then what is new; the rest is
  shuffled once a day and stays the same within the day.
- **All series, all movies.** Home leads to a page for each: every title as a poster, with a search box, sorted by when it was
  added, title, year or IMDb rating, and all of them or only what is ready, not watched or watched.
- **Downloads to the phone**, to watch offline; the place you reach offline is sent back when you are online again.
- **Audiobooks, in a room of their own.** The Books page takes its colour from the cover of the book you are in, and shows
  where you are: the whole book as a line with a piece for every chapter, each as long as the chapter. The player has skips
  of 10 to 60 seconds both ways, chapters, speed from 0.5 to 3, bookmarks with notes, a small step back after a pause, and a sleep timer (minutes or
  the end of the chapter) that fades out and goes on again if you press play soon after. The next day, play asks where to go on:
  some minutes after you set the timer (about when you dozed off), where you set it, or where it stopped. All of it can be set, per device, in Settings. A big jump can be taken back. Books go on playing while you look around the rest of the app, with
  lock-screen controls, and download to the phone like a film does. The place follows you between devices; the week's listening time
  is kept too.
- **An Android app** (`android/`, 2 MB, optional): the same pages, with a book player of its own (Media3), because a web page can't do
  everything at night. With the screen off a shake starts the sleep timer over, also in the first minutes after it stopped the book, and
  the headphones' play button goes on with the last book even when the app is closed. Downloads are the app's own files and
  continue where they were after a lost network. It updates itself from your server (Settings ▸ Update the app).
- **Posters, stills, descriptions and ratings** (IMDb, Rotten Tomatoes) from open sources that need no account or API
  key: TVmaze, IMDb's public rating files and title lookup, Metahub, Wikidata and Wikipedia (TheIntroDB for the skip
  buttons, Audible's public catalogue for books: description, series, and chapter names where the file has only numbers). Only the server fetches them; your
  phone only ever talks to your server. A title's page also has a row of pictures: a series' other backgrounds, and frames from the video
  itself, taken from the drive while it is plugged in, so a film that isn't ready yet has them too.

## How it is built

- **Server:** one Python program using only the standard library (`server/catfin.py`), SQLite for the library and your
  state, ffmpeg and ffprobe for probing, converting and frames. It listens on `127.0.0.1` only.
- **Casting:** a Chromecast isn't on Tailscale, so a separate service (`server/catfin_cast.py`, `catfin-cast.service`)
  is the one part that touches the home network. It finds the Chromecasts (mDNS), steers them in their own protocol
  (`server/castv2.py`) and, only while something is cast, serves that one video on port 8197: to that Chromecast's
  address alone, under a long random path that is new for every video. The web service talks to it through a Unix
  socket. `setup.sh` limits it to the server's own home network. The menu on the TV (`server/tvmenu.py`, `web/tv.*`) is a
  page on that same port, under a random path of its own. It is opened with [DashCast](https://github.com/madmod/dashcast),
  a public receiver app that only goes to the address it is given, so nothing has to be registered with Google; the
  videos play in Google's own player. The page can list the collection, get something ready and start it, no more.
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

### Audiobooks

Put them in `/srv/data/catfin/books/`, then Settings ▸ "Look for new files". An `.m4b` is a book of its own (a folder may hold
a whole series); a folder of MP3s or other sound files is one book, joined once into one file with a chapter for each (folders
called `CD1`, `Disc 2` inside it belong together). Title, author, narrator, cover and chapters come from the file; a picture
next to the files is used as the cover if the book has none of its own.

### Configuration

`/etc/catfin/config.json` (written by `setup.sh`):

```json
{"owner_login": "you@example.com", "port": 8098, "data": "/srv/data/catfin", "trusted_uids": [0],
 "usb_mount": "/mnt/catfin-usb", "usb_source": "media", "server_name": "homebox"}
```

`server_name` is what the app calls the server ("Plug the drive into homebox"). A wrong poster or match is fixed in
`/srv/data/catfin/meta/overrides.json`: `{"<item id>": {"tvmaze": 123}}` or `{"<item id>": {"imdb": "tt0000000"}}`;
a book: `{"<item id>": {"audible": "B000000000", "shop": "com"}}` (`com` or `co.uk`).

### The Android app

Needs a JDK (17 or newer) and the Android SDK on the PC you deploy from. Write `android/local.properties` (not in git):

```
sdk.dir=C:/path/to/Android/Sdk
catfin.server=https://<your-server>.<your-tailnet>.ts.net:8446
```

(without `catfin.server` the app asks for the address). `powershell -File android/release.ps1` builds it into `web/app/`, the next
`deploy.ps1` takes it to the server, and Settings shows "Get the Android app" on a phone. It is signed with that PC's debug key
(`~/.android/debug.keystore`): keep that file, only the same key can update the app.

## Trying it on a PC

```
python server/catfin.py --dev --data <a folder with a library/ folder inside>
```

`--dev` turns the owner check off and works only on Windows, so it can never be switched on on the server. Then open
`http://localhost:8098`. Tests: `python -m unittest discover -s tests` (no ffmpeg, no Chromecast needed:
`tests/fake_chromecast.py` stands in for one); the app's own: `android/gradlew -p android test`.

## Limits

- One person: the Tailscale login is the user; there are no profiles yet.
- A browser plays one soundtrack per file, so choosing another soundtrack prepares the episode again (a couple of
  minutes); subtitles switch at once.
- Video that browsers can't decode at all (MPEG-4 Part 2, VC-1 and the like) is not re-encoded.
- Casting: the Chromecast must be on the server's home network. Older ones (before Ultra and Google TV) play H.264
  only, so HEVC, AV1 and 10-bit video is refused there with a message.
- Audiobooks play on the phone or computer, not on a Chromecast; copy-protected ones (`.aax`) are not read.
- Only text subtitles are converted; picture subtitles (PGS, VobSub) are skipped.

## Data sources

Series data and pictures come from [TVmaze](https://www.tvmaze.com) (CC BY-SA). Ratings come from IMDb's public
[datasets](https://developer.imdb.com/non-commercial-datasets/) (for personal, non-commercial use), film data from
[Wikidata](https://www.wikidata.org) and [Wikipedia](https://www.wikipedia.org), film backgrounds from Metahub, book data from Audible's catalogue. Catfin is not affiliated with any of
them. It plays files you put on your own disk; what you put there is up to you.

## License

MIT, see `LICENSE`.
