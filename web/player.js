// Catfin's player: its own controls over one <video> that is reused from episode to episode.
// Tap: show or hide the controls (a mouse click plays and pauses). Double tap on the left or right: 10 s back or
// forward, and more taps add up, as on YouTube. Buttons: 10 s back and forward, 30 s ahead (intros), subtitles,
// next episode, full screen; "Skip recap" / "Skip intro" while one plays. Keys: space/K, ←/→ or J/L (10 s), S (30 s), up/down (sound), F, N, M, C.
// Resumes by itself 5 s before where you were, saves the place every 5 s and at once on pause, seek and leaving,
// marks watched at 90 % (the server decides) and at the end, and counts down 10 s to the next episode when the credits start (or at the end). When another
// device has moved on meanwhile (this page was left open in the background), it carries on from there.
// The video comes in pieces into a large buffer of the player's own where the browser can do that (stream.js).
// On a TV (cast.js): `video` is then a stand-in that steers the Chromecast, the server saves the place, and the same
// controls are laid out as a remote (app.css, "on a TV"), with the show's episodes and Stop added.
'use strict';

window.Player = (() => {
  const SAVE_EVERY = 5000;
  const VCODEC = { h264: 'avc1.640028', hevc: 'hvc1.1.6.L120.90', av1: 'av01.0.08M.08', vp9: 'vp09.00.40.08', vp8: 'vp8' };
  const ACODEC = { aac: 'mp4a.40.2', mp3: 'mp4a.6B', opus: 'opus', flac: 'flac', vorbis: 'vorbis' };
  const I = (n) => window.icon(n);

  let root = null, video = null, item = null, local = null;
  let el = null, casting = false;  // the page's own <video>; is `video` the Chromecast instead
  let saveTimer = null, hideTimer = null, countdown = null;
  let ready = false, lastSaved = -1, dragging = false;
  let unattended = 0;  // episodes started by themselves with nothing touched
  let askAfter = 3;    // after so many the next one asks first (Settings; 0: never)
  let fullByUs = false;  // full screen asked for only to turn the screen (see turn()); leaving it leaves the player
  // Several devices, one place: `base` is the server's time of the place this player last knew. A save made after
  // another device moved on is refused by the server, which sends the newer place back (adopt()). This page is
  // `me` (its kind of device plus a per-page id), so it never loses to its own saves.
  let base = null;
  const PAGE = Math.random().toString(36).slice(2, 8);
  const me = () => Catfin.device() + '#' + PAGE;

  function canPlay(file) {
    if (!file || !file.vcodec) return false;
    const box = file.mime === 'video/webm' ? 'video/webm' : 'video/mp4';
    const codecs = [VCODEC[file.vcodec], file.acodec ? ACODEC[file.acodec] : null].filter(Boolean);
    if (codecs.length < (file.acodec ? 2 : 1)) return false;
    const type = box + '; codecs="' + codecs.join(', ') + '"';
    if (document.createElement('video').canPlayType(type) === 'probably') return true;
    return !!(window.MediaSource && MediaSource.isTypeSupported && MediaSource.isTypeSupported(type));
  }

  // An Android WebView draws a grey play symbol in every <video> that has no poster: so it gets one, of nothing
  const CLEAR = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

  function build(view) {
    view.innerHTML = '<div class="player opening"><video playsinline preload="auto" poster="' + CLEAR + '"></video><div class="cover"><img alt=""></div><div class="castview" hidden><img alt=""></div>' +
      '<div class="ripple left"><div>' + I('replay') + '<span></span></div></div><div class="ripple right"><div>' + I('forward') + '<span></span></div></div>' +
      '<div class="spinner"></div>' +
      '<div class="ui"><div class="shade"></div>' +
      '<div class="head"><button class="pbtn" data-act="back" aria-label="Back">' + I('back') + '</button><div class="title"><b></b><span></span></div><p class="where" aria-live="polite"></p>' +
      '<button class="pbtn" data-act="cast" aria-label="Play on a TV" hidden>' + I('cast') + '</button></div>' +
      '<div class="tvart"><div class="pic"><img alt=""></div><div class="name"><b></b><span></span></div></div>' +
      '<div class="mid"><button class="pbtn far" data-act="b30" aria-label="30 seconds back">' + window.icon.step(-30) + '</button><button class="pbtn" data-act="b10" aria-label="10 seconds back">' + I('replay10') + '</button>' +
      '<button class="pbtn play" data-act="play" aria-label="Play">' + I('play') + '</button>' +
      '<button class="pbtn" data-act="f10" aria-label="10 seconds forward">' + I('forward10') + '</button><button class="pbtn far" data-act="f30" aria-label="30 seconds forward">' + window.icon.step(30) + '</button></div>' +
      '<div class="foot"><div class="seek" role="slider" aria-label="Position" tabindex="0"><div class="track"><div class="buf"></div><div class="done"></div><div class="knob"></div></div><div class="tip"><img alt="" hidden><span></span></div></div>' +
      '<div class="times"><span class="cur">0:00</span><span class="rem"></span></div>' +
      '<div class="tools"><button class="pbtn skip30" data-act="b30" aria-label="30 seconds back">' + I('rewind') + '30 s</button>' +
      '<button class="pbtn skip30" data-act="f30" aria-label="30 seconds forward">30 s' + I('skip') + '</button><span class="gap"></span>' +
      '<button class="pbtn" data-act="mute" aria-label="Sound" hidden>' + I('volume') + '</button>' +
      '<input class="loud" type="range" min="0" max="100" aria-label="Volume" hidden>' +
      '<button class="pbtn" data-act="cc" aria-label="Audio and subtitles" hidden>' + I('cc') + '<small></small></button>' +
      '<button class="pbtn tvonly" data-act="eps">' + I('list') + '<small>Episodes</small></button>' +
      '<button class="pbtn" data-act="next" aria-label="Next episode" hidden>' + I('next') + '<small>Next episode</small></button>' +
      '<button class="pbtn tvonly" data-act="tvstop">' + I('x') + '<small>Stop</small></button>' +
      '<button class="pbtn" data-act="fs" aria-label="' + (matchMedia('(pointer: coarse)').matches ? 'Turn the screen' : 'Full screen') + '">' +
      I('full') + '</button></div>' +
      '<div class="vol"><button class="pbtn" data-act="mute" aria-label="Sound on the TV">' + I('volume') + '</button><input type="range" min="0" max="100" aria-label="Volume on the TV"></div></div></div>' +
      '<button class="skipseg" data-act="skipseg" hidden></button>' +
      '<div class="notice" hidden></div></div>';
    root = view.querySelector('.player');
    video = el = root.querySelector('video');
    casting = false;
    window.Cast.refresh().then(() => { if (root) root.querySelector('[data-act=cast]').hidden = !window.Cast.available(); });
    const vol = root.querySelector('.vol input');
    vol.addEventListener('input', () => window.Cast.setVolume(vol.value / 100));
    loudness();
    root.addEventListener('pointerdown', () => { unattended = 0; }, true);
    root.addEventListener('click', onButton);
    root.addEventListener('pointerup', onSurface);
    root.addEventListener('pointermove', (e) => { if (e.pointerType === 'mouse') wake(); });
    root.addEventListener('dblclick', (e) => { if (!touch && !e.target.closest('button, .seek, .loud')) fullscreen(); });  // (a double tap on a phone skips 10 s)
    seekBar(root.querySelector('.seek'));
    video.addEventListener('loadedmetadata', onMeta);
    video.addEventListener('timeupdate', paintTime);
    video.addEventListener('progress', paintTime);
    video.addEventListener('play', () => { paintPlay(); if (!root.querySelector('.card-next.credits')) hideCard(); wake(); });
    video.addEventListener('pause', () => { paintPlay(); save(); wake(); });
    video.addEventListener('seeked', () => save());
    if (window.Native) ['play', 'pause', 'emptied'].forEach((t) => video.addEventListener(t, (e) => window.Native.awake(!e.target.paused)));  // (the screen stays on while it plays)
    video.addEventListener('waiting', () => { root.querySelector('.spinner').hidden = false; stallStart(); });
    video.addEventListener('playing', () => { root.querySelector('.spinner').hidden = true; played = true; stallEnd('playing'); if (!video.seeking) opened(); });
    video.addEventListener('seeked', () => { if (!video.paused) opened(); });
    video.addEventListener('pause', () => stallEnd('paused'));
    video.addEventListener('seeking', () => { seekAt = performance.now(); });
    video.addEventListener('canplay', () => { root.querySelector('.spinner').hidden = true; if (video.paused) opened(); });
    video.addEventListener('ended', onEnded);
    video.addEventListener('error', onError);
    document.addEventListener('fullscreenchange', () => {
      if (!root) return;
      if (!touch) root.querySelector('[data-act=fs]').innerHTML = I(document.fullscreenElement ? 'unfull' : 'full');
      // a phone whose screen could only be turned in full screen: Android's back button first leaves full screen;
      // that press means "out of the video", so it leaves the player too (one press, not two)
      if (touch && fullByUs && !document.fullscreenElement) { fullByUs = false; back(); }
    });
  }

  // From the tap until the video moves: black, then (only if it takes a moment) the title's picture, dimmed, and the
  // spinner; no buttons yet. The video fades in from there, already at the place where it goes on.
  function opening() {
    const art = (item.show && item.show.art) || item.art || {};
    const pic = (item.art && item.art.still) || art.backdrop;
    const img = root.querySelector('.cover img');
    img.classList.remove('in');  // (set again when it has loaded, see app.js)
    if (pic) img.src = pic; else img.removeAttribute('src');
    root.classList.add('opening');
    root.querySelector('.spinner').hidden = false;
  }
  function opened() {
    if (!root || !root.classList.contains('opening')) return;
    root.classList.remove('opening');
    root.querySelector('.spinner').hidden = true;
  }

  // The sound on a computer: a slider beside the button, and the arrows up and down; kept for the next video
  // (a phone has its own buttons for it)
  function loudness() {
    if (matchMedia('(pointer: coarse)').matches) return;
    const b = root.querySelector('.tools [data-act=mute]'), slider = root.querySelector('.loud');
    b.hidden = slider.hidden = false;
    const paint = () => {
      const v = el.muted ? 0 : Math.round(el.volume * 100);
      b.innerHTML = I(v ? 'volume' : 'mute');
      slider.value = v;
    };
    try { const v = parseFloat(localStorage.getItem('catfin.volume')); if (v > 0 && v <= 1) el.volume = v; } catch (_) { /* no storage */ }
    el.addEventListener('volumechange', paint);
    slider.addEventListener('input', () => { setLoud(slider.value / 100); wake(); });
    slider.addEventListener('change', () => slider.blur());  // (the keys are the player's again)
    paint();
  }
  function setLoud(v) {
    v = Math.max(0, Math.min(1, v));
    el.muted = v < 0.01;
    if (el.muted) return;  // (unmuting goes back to where it was)
    el.volume = v;
    try { localStorage.setItem('catfin.volume', v); } catch (_) { /* this video only */ }
  }
  function louder(by) {
    if (casting) window.Cast.louder(by); else setLoud((el.muted ? 0 : el.volume) + by);
  }

  async function open(id, view) {
    unattended = 0;
    Catfin.prefs(true).then((p) => { askAfter = p.still_watching; }).catch(() => {});  // (as another device may have set it)
    document.body.classList.add('playing');
    const fresh = !root || !view.contains(root);
    if (fresh) build(view);
    if (fresh && touch && !landscapeNow() && !window.Cast.ready()) turn('landscape');  // at once, while the tap that opened it still counts
    await load(id);
  }

  async function load(id, here = false) {  // `here`: on this device, whatever a TV is doing
    stallEnd('closed');
    clearCountdown();
    if (item && ready) await Promise.race([save(true), new Promise((r) => setTimeout(r, 2500))]);  // (a bad network doesn't hold up the next one)
    ready = false;
    lastSaved = -1;
    local = window.Offline.ready(id);  // downloaded to this device: played from here, online or not
    try {
      const asked = Promise.all([Catfin.get('/api/item/' + id),  // fresh from the server: another device may have moved on
        window.Cast.refresh()]);  // and is a TV on? then it plays there
      [item] = await (local ? Catfin.soon(asked, ([r]) => late(r)) : asked);
      base = item.updated_at || 0;
    } catch (e) {
      if (!(e instanceof Catfin.NoNetwork) || !local) throw e;
      item = fromDownload(local);
      base = null;  // the server's place is unknown: this device's saves count when they reach it
    }
    if (local && local.position > (item.position || 0) && !navigator.onLine) item.position = local.position;
    if (local && item.next && !window.Offline.ready(item.next) && !navigator.onLine) item.next = null;
    const isEp = item.kind === 'episode';
    root.querySelector('.title b').textContent = isEp ? item.show.title : item.title;
    root.querySelector('.title span').textContent = isEp ? Catfin.epLabel(item) + (item.episode_title ? ' · ' + item.episode_title : '') : (item.year || '');
    document.title = (isEp ? item.show.title + ' ' + Catfin.epLabel(item) : item.title) + ' · Catfin';
    root.querySelector('[data-act=next]').hidden = !item.next;
    hideCard();
    skipShown = null;
    creditsOff = false;
    root.querySelector('.skipseg').hidden = true;
    mediaSession();
    const notice = root.querySelector('.notice');
    notice.hidden = true;
    stopWaiting();
    if (!here && window.Cast.ready() && item.where === 'server' && item.file && item.file.playable) return toTv();
    leaveTv();
    const f0 = local ? { id: local.fid, status: 'ok', mime: local.mime, vcodec: local.vcodec, acodec: local.acodec } : item.file;
    // (an episode being prepared again for another soundtrack still plays its old copy: "playable")
    const f = f0 && f0.playable && f0.status !== 'ok' && f0.status !== 'converted' ? Object.assign({}, f0, { status: 'converted' }) : f0;
    let why = null, offer = null;
    if (!local && item.where !== 'server') {
      const busy = item.where === 'queued' || item.where === 'copying';
      const wait = Catfin.waitFor(item);
      why = busy ? 'Getting ready. It plays here in a moment.' : item.where === 'gone' ? 'This isn’t in the collection any more.'
        : 'This isn’t ready to watch yet. ' + (item.drive_connected ? 'It takes ' + (wait || 'a few minutes') + '.' : 'It starts once the drive is plugged in.');
      if (item.where === 'drive' || item.where === 'failed') offer = '<button class="btn main" data-act="get">' + I('ready') + 'Get it ready</button>';
    } else if (!f) {
      why = 'There is no file for this.';
    } else if (f.status === 'failed') {
      why = 'This file is broken. ' + (f.error || '');
    } else if (f.status !== 'ok' && f.status !== 'converted') {
      why = f.status === 'unsupported' ? 'This video (' + f.vcodec + ') would need re-encoding, which Catfin can’t do yet.'
        : 'Almost ready' + (f.progress ? ': ' + Math.round(f.progress * 100) + '%' : '') + '. It takes a minute or two.';
      offer = '<button class="btn" data-act="try">Try anyway</button>';
    } else if (!canPlay(f)) {
      why = 'This device may not play ' + f.vcodec + (f.acodec ? ' with ' + f.acodec + ' sound' : '') + '.';
      offer = '<button class="btn" data-act="try">Try anyway</button>';
    }
    if (why) {
      opened();
      notice.innerHTML = '<p>' + Catfin.esc(why) + '</p>' + (offer || '');
      notice.hidden = false;
      root.querySelector('.mid').hidden = true;
      window.Stream.detach();
      video.removeAttribute('src');
      video.load();
      show(true);
      return;
    }
    start();
  }

  function start() {
    root.querySelector('.notice').hidden = true;
    root.querySelector('.mid').hidden = false;
    video.querySelectorAll('track').forEach((t) => t.remove());
    const subs = local ? local.subs.map((s) => ({ url: s.local, lang: s.lang, label: s.label })) : (item.file && item.file.subtitles) || [];
    for (const s of subs) {
      const t = document.createElement('track');
      t.kind = 'subtitles';
      t.src = s.url;
      t.srclang = (s.lang || 'und').slice(0, 3);
      t.label = s.label || s.lang;
      video.appendChild(t);
    }
    const soundtracks = !local && item.file && item.file.tracks ? item.file.tracks.audio.length : 0;
    root.querySelector('[data-act=cc]').hidden = !subs.length && soundtracks < 2;
    played = false;
    plain = false;
    opening();
    source();
    // the server is preparing this episode with the show's other soundtrack: play the old copy, switch when it's ready
    const tr = !local && item.file && item.file.tracks;
    if (tr && tr.wanted && tr.playing && !sameLang(tr.wanted, tr.playing)) waitForAudio(tr.wanted);
    clearInterval(saveTimer);
    saveTimer = setInterval(() => { if (!video.paused && ready) save(); }, SAVE_EVERY);
  }

  // Gives the video its file: a download as it is, else in pieces, else (an older browser, a file that can't be cut)
  // the plain file from the server.
  let plain = false;
  async function source(play = true) {
    const it = item;
    if (local) {
      window.Stream.detach();
      video.src = '/offline/' + local.fid;
    } else {
      video.pause();
      root.querySelector('.spinner').hidden = false;
      const url = '/media/' + it.file.id;
      const got = !plain && await window.Stream.attach(video, url + '/', () => { if (item === it) again(); });
      if (got === null || item !== it || casting || !root) return;  // moved on meanwhile
      if (!got) { plain = true; video.src = url + '?v=' + Date.now(); }
    }
    if (play) video.play().catch((e) => {  // autoplay refused: the big play button is there
      if (!root) return;
      if (e.name !== 'AbortError') opened();  // (that one: another source took over, or it was paused)
      show(true);
    });
  }
  function again() {  // the same video from the same place: its file has changed, or it goes on as a plain file
    if (ready) swapAt = video.currentTime;
    stallEnd('closed');
    played = false;
    source(ready ? !video.paused : true);
  }

  function onMeta() {
    const dur = video.duration || item.duration;
    const pos = item.position || 0;
    if (swapAt !== null) {  // the same episode with another soundtrack: carry on where it was
      video.currentTime = swapAt;
      swapAt = null;
    } else if (pos > 30 && dur && pos < 0.9 * dur && !item.watched) {
      video.currentTime = Math.max(0, pos - 5);  // quietly, 5 s before where you were (no message)
    }
    // subtitles: the show's own choice, else Settings (this device's last choice when offline)
    Catfin.prefs().then((p) => p.subs).catch(() => { try { return localStorage.getItem('catfin.cc') || 'off'; } catch (_) { return 'off'; } })
      .then(showSubs);
    ready = true;
    paintTime();
  }

  // ---------- the surface: taps and double taps
  let taps = 0, tapSide = 0, tapTimer = null, lastTap = 0;
  function onSurface(e) {
    if (e.target.closest('button, .seek, .vol, .loud, .notice, .card-next, .menu')) return;
    if (e.pointerType === 'mouse') {  // a mouse: click plays or pauses (or closes an open panel), the controls follow the mouse
      if (e.button === 0 && !closeMenu() && video.getAttribute('src')) toggle();
      return;
    }
    if (root.querySelector('.menu')) { closeMenu(); wake(); return; }  // a tap on the picture: close the panel first
    const rect = root.getBoundingClientRect();
    const x = (e.clientX - rect.left) / rect.width;
    const side = x < 0.35 ? -1 : x > 0.65 ? 1 : 0;
    const now = Date.now();
    if (side && side === tapSide && now - lastTap < 650 && taps > 0) {
      clearTimeout(tapTimer);
      taps += 1;
      jump(side * 10, side, (taps - 1) * 10);
    } else {
      taps = 1;
      tapSide = side;
      clearTimeout(tapTimer);
      tapTimer = setTimeout(() => { if (taps === 1) toggleUi(); taps = 0; }, 280);
    }
    lastTap = now;
  }
  function jump(sec, side, total) {
    if (!video.getAttribute('src')) return;
    video.currentTime = Math.max(0, Math.min((video.duration || 0) - 0.5, video.currentTime + sec));
    if (side) {
      const r = root.querySelector(side < 0 ? '.ripple.left' : '.ripple.right');
      r.querySelector('span').textContent = (total || Math.abs(sec)) + ' seconds';
      r.classList.remove('show');
      void r.offsetWidth;
      r.classList.add('show');
    }
    wake();
  }

  function toggle() {
    if (video.paused) return void video.play().catch(() => {});
    video.pause();
    opened();  // (paused before it began: the buttons are needed)
  }
  function paintPlay() {
    const b = root.querySelector('[data-act=play]');
    b.innerHTML = I(video.paused ? 'play' : 'pause');
    b.setAttribute('aria-label', video.paused ? 'Play' : 'Pause');
    if ('mediaSession' in navigator) navigator.mediaSession.playbackState = video.paused ? 'paused' : 'playing';
  }

  // ---------- showing and hiding the controls
  // The controls (and an open panel) fade after a few seconds without a tap, playing or paused; they stay
  // only while something waits for an answer: a notice, the next-episode card, a drag on the seek bar.
  function show(stay) {
    root.classList.remove('hide');
    clearTimeout(hideTimer);
    if (!stay) hideTimer = setTimeout(hideUi, root.querySelector('.menu:not(.out)') ? 6000 : 3500);
  }
  function hideUi() {
    if (!root || casting || dragging || !root.querySelector('.notice').hidden || root.querySelector('.card-next:not(.credits)')) return;
    closeMenu();
    root.classList.add('hide');
  }
  let leaveMenu = null;  // (the panel is a layer: the phone's back button closes it, see layer() in app.js)
  function closeMenu() {
    if (!root || !root.querySelector('.menu')) return false;
    dropMenu();
    leaveMenu();
    return true;
  }
  function dropMenu() {
    const m = root && root.querySelector('.menu');
    if (!m) return;
    m.classList.add('out');
    setTimeout(() => m.remove(), 200);
  }
  function wake() { if (root) show(false); }
  function toggleUi() {
    if (closeMenu()) return wake();  // a tap on the picture closes an open panel
    if (root.classList.contains('hide')) wake(); else hideUi();
  }

  // ---------- the stall log: each time the video stops to wait for data while playing, what the browser had buffered
  // and how long it waited go to the server (server/logs.py), to be read beside its log of the video's requests.
  // Silent: it never shows anything, and a report that can't be sent is dropped.
  let stall = null, seekAt = -1e9, played = false;
  function stallStart() {
    if (stall || !item || !video.getAttribute('src') || video.paused) return;
    const t = video.currentTime, b = video.buffered, c = navigator.connection;
    let ahead = 0, end = 0;
    for (let i = 0; i < b.length; i++) {
      end = Math.max(end, b.end(i));
      if (b.start(i) <= t && t <= b.end(i)) ahead = b.end(i) - t;  // the stretch it is playing in
    }
    stall = { from: performance.now(), body: { t: Date.now() / 1000, item: item.id, device: me(), source: local ? 'download' : window.Stream.active() ? 'pieces' : 'server',
      position: t, ahead, buffered_end: end, ranges: b.length, ready_state: video.readyState, network_state: video.networkState,
      after_seek: video.seeking || performance.now() - seekAt < 2000, startup: !played, visible: document.visibilityState === 'visible',
      net: c ? { type: c.effectiveType || null, downlink: c.downlink, rtt: c.rtt } : null } };
  }
  // how it ended: 'playing', 'paused', or 'closed' (the player closed or moved on first: unfinished)
  function stallEnd(how) {
    if (!stall) return;
    const s = stall.body;
    s.seconds = (performance.now() - stall.from) / 1000;
    s.end = how;
    stall = null;
    Catfin.post('/api/stall', s, how === 'closed').catch(() => {});
  }

  // ---------- the seek bar
  function seekBar(el) {
    const tip = el.querySelector('.tip'), pic = tip.querySelector('img');
    // The frame at that moment (one for every 10 s, the server makes it): one asked for at a time, the latest wanted next
    let want = null, asked = null, of = null;
    const ask = (sec) => {
      const f = item && item.file;
      if (of !== (f && f.id)) { of = f && f.id; pic.hidden = true; }  // (not the last episode's)
      want = f ? '/thumb/' + f.id + '/' + Math.floor(sec / 10) * 10 + '.jpg' : null;
      if (want && !asked) fetchPic();
    };
    const fetchPic = () => { if (pic.getAttribute('src') !== want) pic.src = asked = want; };
    const came = (ok) => { pic.hidden = !ok; asked = null; if (want) fetchPic(); };
    pic.addEventListener('load', () => came(true));
    pic.addEventListener('error', () => { if (want === asked) want = null; came(false); });
    const at = (e) => {
      const r = el.getBoundingClientRect();
      return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
    };
    const preview = (e) => {
      if (!video.duration) return;
      const f = at(e);
      ask(f * video.duration);
      tip.querySelector('span').textContent = Catfin.clock(f * video.duration);
      const w = el.clientWidth, half = tip.offsetWidth / 2;
      tip.style.left = Math.max(half, Math.min(w - half, f * w)) + 'px';
      if (dragging) paintAt(f);
    };
    el.addEventListener('pointermove', preview);
    el.addEventListener('pointerdown', (e) => {
      if (!video.duration) return;
      dragging = true;
      el.classList.add('drag');
      el.setPointerCapture(e.pointerId);
      preview(e);
      show(true);
    });
    const end = (e) => {
      if (!dragging) return;
      dragging = false;
      el.classList.remove('drag');
      video.currentTime = at(e) * video.duration;
      wake();
    };
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', () => { dragging = false; el.classList.remove('drag'); });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { e.preventDefault(); e.stopPropagation(); jump(e.key === 'ArrowLeft' ? -10 : 10, 0); }
    });
  }
  function paintAt(f) {
    root.querySelector('.seek .done').style.width = (f * 100) + '%';
    root.querySelector('.seek .knob').style.left = (f * 100) + '%';
    root.querySelector('.times .cur').textContent = Catfin.clock(f * (video.duration || 0));
  }
  function paintTime() {
    if (!root || dragging) return;
    const d = video.duration || 0;
    const t = video.currentTime || 0;
    paintAt(d ? t / d : 0);
    root.querySelector('.times .rem').textContent = d ? '−' + Catfin.clock(d - t) : '';
    let buf = 0;
    for (let i = 0; i < video.buffered.length; i++) if (video.buffered.start(i) <= t + 1) buf = Math.max(buf, video.buffered.end(i));
    root.querySelector('.seek .buf').style.width = (d ? (buf / d) * 100 : 0) + '%';
    root.querySelector('.seek').setAttribute('aria-valuetext', Catfin.clock(t) + ' of ' + Catfin.clock(d));
    paintSkip(t);
    atCredits(t);
  }

  // ---------- Skip recap / Skip intro (the server knows where they are: server/segments.py)
  // A recap that runs straight into the intro is skipped together with it: one tap and the episode starts.
  function skipTarget(t) {
    const s = (item && item.segments) || {};
    const r = s.recap, i = s.intro;
    if (r && t >= r[0] && t < r[1] - 1) {
      return i && i[0] - r[1] < 3 && i[1] > r[1] ? { to: i[1], label: 'Skip recap and intro' } : { to: r[1], label: 'Skip recap' };
    }
    if (i && t >= i[0] && t < i[1] - 1) return { to: i[1], label: 'Skip intro' };
    return null;
  }
  let skipShown = '';
  function paintSkip(t) {
    const b = root.querySelector('.skipseg');
    const s = video.getAttribute('src') && skipTarget(t);
    const label = s ? s.label : '';
    if (label === skipShown) return;
    skipShown = label;
    b.hidden = !s;
    if (s) b.innerHTML = Catfin.esc(s.label) + I('skip');
  }
  function skipSegment() {
    const s = skipTarget(video.currentTime || 0);
    if (!s) return;
    video.currentTime = Math.min(s.to, (video.duration || s.to) - 0.5);
    paintSkip(video.currentTime);
  }

  // ---------- subtitles
  function paintCc() {
    const on = [...video.textTracks].some((t) => t.mode === 'showing');
    root.querySelector('[data-act=cc]').classList.toggle('on', on);
  }
  // 'eng' and 'en' are the same language; Settings uses the three-letter codes
  const LANG_ALIASES = { en: 'eng', nl: 'dut', nld: 'dut', fr: 'fre', fra: 'fre', de: 'ger', deu: 'ger', it: 'ita', ja: 'jpn',
    ko: 'kor', pt: 'por', ru: 'rus', es: 'spa', tr: 'tur' };
  const norm = (code) => { const c = String(code || '').toLowerCase(); return LANG_ALIASES[c] || c; };
  function sameLang(a, b) { return norm(a) === norm(b); }
  // Subtitles: the show's (or film's) own choice when this episode has that language, else the Settings default when it
  // has that, else off. Choosing in the panel becomes the show's choice (kept on the server, for every episode and device).
  function showSubs(prefsSubs) {
    const tracks = [...video.textTracks];
    const own = item && item.file && item.file.tracks && item.file.tracks.pref ? item.file.tracks.pref.subs : null;
    const tryCode = (code) => {  // a language, or one of several in it: 'eng:English (SDH)' (as probe.pick_sub)
      if (!code || code === 'off') return null;
      const [lang] = code.split(':', 1), same = tracks.filter((t) => sameLang(t.language, lang));
      return same.find((t) => t.label === code.slice(lang.length + 1)) || same[0];
    };
    let t = null;
    if (own === 'off') t = null;
    else t = tryCode(own) || tryCode(prefsSubs);
    tracks.forEach((x) => { x.mode = x === t ? 'showing' : 'disabled'; });
    paintCc();
  }
  function setCc(track) {
    const all = [...video.textTracks];
    all.forEach((t) => { t.mode = t === track ? 'showing' : 'disabled'; });
    const several = track && all.filter((t) => sameLang(t.language, track.language)).length > 1;
    const code = track ? norm(track.language) + (several ? ':' + track.label : '') : 'off';
    if (casting) window.Cast.send('subs', { lang: track ? code : null }).catch((e) => Catfin.toast(Catfin.esc(e.message)));
    try { localStorage.setItem('catfin.cc', code); } catch (_) { /* no storage */ }
    if (item && item.file && item.file.tracks) item.file.tracks.pref = Object.assign({}, item.file.tracks.pref, { subs: code });
    if (item && !local) Catfin.post('/api/tracks', { item: item.id, subs: code }).catch(() => {});
    paintCc();
  }

  // Sound: a browser plays one soundtrack per file, so another language means the server prepares this episode again with
  // it (about 2 minutes) and the show's other episodes after it; the player switches over by itself, at the same place.
  let waitFor = null, waitTimer = null, swapAt = null;
  async function setAudio(lang) {
    const tr = item.file.tracks;
    try {
      await Catfin.post('/api/tracks', { item: item.id, audio: lang });
      tr.pref = Object.assign({}, tr.pref, { audio: lang });
      tr.wanted = lang;
    } catch (e) { Catfin.toast(Catfin.esc(e.message || e)); return; }
    if (lang === tr.playing) { stopWaiting(); return; }
    Catfin.toast('Getting ' + langName(lang) + ' ready: about 2 minutes. It switches by itself, right here.', 5000);
    waitForAudio(lang);
  }
  function waitForAudio(lang) {
    stopWaiting();
    waitFor = lang;
    const id = item.id;
    waitTimer = setInterval(async () => {
      if (!item || item.id !== id) return stopWaiting();
      let fresh;
      try { fresh = await Catfin.get('/api/item/' + id); } catch (_) { return; }
      const f = fresh.file;
      if (f && f.tracks && f.tracks.playing === waitFor && ['ok', 'converted'].includes(f.status)) {
        stopWaiting();
        item.file = f;
        if (casting) return Catfin.toast(langName(f.tracks.playing) + ' sound in a moment', 3000);  // the server switches the TV over
        again();  // the new copy, from where you are
        Catfin.toast(langName(f.tracks.playing) + ' sound', 2000);
      }
    }, 5000);
  }
  function stopWaiting() { clearInterval(waitTimer); waitTimer = null; waitFor = null; }
  function langName(code) {
    const a = item && item.file && item.file.tracks ? item.file.tracks.audio.find((x) => sameLang(x.lang, code)) : null;
    return a ? a.label : String(code || '').toUpperCase();
  }

  // the Audio & subtitles panel (one button, like a streaming app)
  function ccMenu() {
    if (closeMenu()) return wake();
    const subs = [...video.textTracks];
    const tr = item && item.file && item.file.tracks;
    const audio = !local && tr ? tr.audio : [];
    const m = document.createElement('div');
    m.className = 'menu tracks';
    const showing = subs.find((t) => t.mode === 'showing');
    let h = '';
    if (audio.length) {
      h += '<div class="col"><h4>Audio</h4>' + audio.map((a) => {
        const on = sameLang(a.lang, waitFor || tr.wanted || tr.playing);
        const note = on && !sameLang(a.lang, tr.playing) ? '<small>getting ready…</small>' : '';
        return '<button data-audio="' + a.lang + '" class="' + (on ? 'on' : '') + '">' + I('check') + '<span>' + Catfin.esc(a.label) + note + '</span></button>';
      }).join('') + '</div>';
    }
    h += '<div class="col"><h4>Subtitles</h4><button data-cc="" class="' + (showing ? '' : 'on') + '">' + I('check') + '<span>Off</span></button>' +
      subs.map((t, i) => '<button data-cc="' + i + '" class="' + (t === showing ? 'on' : '') + '">' + I('check') + '<span>' + Catfin.esc(t.label || t.language) + '</span></button>').join('') + '</div>';
    m.innerHTML = h + '<p class="hint">Kept for ' + (item.kind === 'episode' ? 'every episode of ' + Catfin.esc(item.show.title) : 'this movie') +
      ' where it exists; otherwise your Settings.</p>';
    m.addEventListener('click', (e) => {
      e.stopPropagation();
      const b = e.target.closest('[data-cc], [data-audio]');
      if (!b) return;
      if (b.dataset.audio) setAudio(b.dataset.audio);
      else setCc(b.dataset.cc === '' ? null : subs[Number(b.dataset.cc)]);
      closeMenu();
      wake();
    });
    ['pointerdown', 'scroll', 'wheel'].forEach((t) => m.addEventListener(t, wake, { passive: true }));  // reading it: not yet
    root.appendChild(m);
    leaveMenu = Catfin.layer(dropMenu);
    wake();  // like the rest, it fades after a few seconds without a tap
  }

  // ---------- saving the place
  async function save(keepalive = false) {
    if (!item || !ready || !video || !isFinite(video.duration)) return;
    const pos = video.currentTime;
    if (Math.abs(pos - lastSaved) < 1 && !keepalive) return;
    lastSaved = pos;
    const it = item;
    const body = { item: it.id, position: pos, duration: video.duration, device: me(), base };
    window.Offline.savePosition(it.id, pos, video.duration, pos >= 0.9 * video.duration);
    try {
      const r = await Catfin.post('/api/progress', body, keepalive);
      if (item !== it) return;  // moved on to another episode meanwhile
      if (r.stale) return adopt(r);
      item.watched = r.watched;
      if (r.updated_at && !(base > r.updated_at)) base = r.updated_at;
    } catch (e) {
      if (e instanceof Catfin.NoNetwork) window.Offline.queue(body);  // sent when the network is back
    }
  }

  // Another device saved a newer place (r: the server's place): carry on from there, unless it's the same spot.
  function adopt(r) {
    base = r.updated_at;
    item.watched = r.watched;
    if (r.watched || !(r.position > 30) || Math.abs(r.position - video.currentTime) < 10) return;
    video.currentTime = Math.max(0, r.position - 5);
    lastSaved = video.currentTime;
    const kind = String(r.device || '').split('#')[0];
    const where = { Phone: 'your phone', Desktop: 'your computer', Linux: 'the computer', 'VR headset': 'the headset' }[kind];
    Catfin.toast('Picked up where you left off' + (where ? ' on ' + where : ''), 4000);
  }

  // The server's answer about a downloaded video that has begun without it
  async function late(r) {
    for (let i = 0; i < 40 && item && item.id === r.id && !ready; i++) await new Promise((ok) => setTimeout(ok, 250));
    if (!item || item.id !== r.id || !ready || base !== null) return;
    Object.assign(item, { next: r.next, next_brief: r.next_brief });
    root.querySelector('[data-act=next]').hidden = !item.next;
    if (r.updated_at && r.device !== me() && !window.Offline.pending(r.id)) adopt(r);
  }

  // Back to this page (the phone taken out again): has another device moved on in the meantime?
  async function catchUp() {
    if (!item || !ready || base === null) return;
    const it = item;
    let r;
    try { r = await Catfin.get('/api/item/' + it.id); } catch (_) { return; }
    if (item === it && r.updated_at > base && r.device !== me()) adopt(r);
  }

  // an item built from a download alone (no network): enough to play it and to count down to a downloaded next one
  function fromDownload(d) {
    const nx = d.next && window.Offline.ready(d.next);
    return { id: d.id, kind: d.kind, title: d.title, show: d.show, season: d.season, episode: d.episode,
      episode_title: d.episode_title, year: d.year, duration: d.duration, position: d.position || 0, watched: !!d.watched,
      segments: d.segments || {}, where: 'phone', next: nx ? nx.id : null,
      next_brief: nx ? { season: nx.season, episode: nx.episode, episode_title: nx.episode_title, art: {} } : null };
  }

  // ---------- on a TV
  // The video moves over to the Chromecast, or it is there already and this page takes up the remote control. `ready`
  // stays false: the server saves the place.
  let castPainted = '', moving = false;
  async function toTv() {
    opened();
    el.pause();
    el.querySelectorAll('track').forEach((t) => t.remove());  // (its last line would stay on the screen)
    window.Stream.detach();
    el.removeAttribute('src');
    el.load();
    clearInterval(saveTimer);
    ready = false;
    local = null;
    casting = true;
    castPainted = '';
    video = window.Cast.video(item);
    fullByUs = false;
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    unturn();
    root.classList.add('casting');
    const art = (item.show && item.show.art) || item.art || {};
    const pic = Catfin.stillOf(item) || art.backdrop || art.poster;
    for (const img of root.querySelectorAll('.castview img, .tvart img')) {
      img.hidden = !pic;
      if (pic) img.src = pic;
    }
    const box = root.querySelector('.tvart');
    box.classList.toggle('tall', !!pic && pic === art.poster);
    box.querySelector('.name b').textContent = root.querySelector('.title b').textContent;
    box.querySelector('.name span').textContent = root.querySelector('.title span').textContent;
    box.querySelector('.pic').appendChild(root.querySelector('.skipseg'));  // (on the picture, clear of the buttons)
    root.querySelector('[data-act=eps]').hidden = item.kind !== 'episode';
    root.querySelector('.castview').hidden = false;
    root.querySelector('.notice').hidden = true;
    root.querySelector('.mid').hidden = false;
    root.querySelector('[data-act=cast]').hidden = false;
    const sounds = item.file.tracks ? item.file.tracks.audio.length : 0;
    root.querySelector('[data-act=cc]').hidden = !video.textTracks.length && sounds < 2;
    root.querySelector('[data-act=cc] small').textContent = sounds < 2 ? 'Subtitles' : video.textTracks.length ? 'Audio & subtitles' : 'Audio';
    show(true);
    if ((window.Cast.session() || {}).item !== item.id) {
      root.querySelector('.spinner').hidden = false;
      moving = true;
      try { await window.Cast.load(item.id); } catch (e) { tvStopped(e.message); } finally { moving = false; }
    }
    paintTv();
  }
  function leaveTv() {
    if (!casting) return;
    casting = false;
    video = el;
    root.classList.remove('casting');
    root.appendChild(root.querySelector('.skipseg'));
    root.querySelector('.castview').hidden = true;
    root.querySelector('.spinner').hidden = true;
  }
  function tvStopped(why) {
    hideCard();
    leaveTv();
    root.querySelector('.skipseg').hidden = true;
    root.querySelector('.mid').hidden = true;
    const n = root.querySelector('.notice');
    n.innerHTML = '<p>' + Catfin.esc(why || 'It has stopped on the TV.') + '</p><button class="btn main" data-act="here">' + I('play') + 'Play here</button>' +
      (window.Cast.ready() ? '<button class="btn" data-act="again">' + I('cast') + 'Play on the TV</button>' : '');
    n.hidden = false;
    show(true);
  }
  function paintTv() {
    const t = window.Cast.session();
    if (!root || !casting || !t) return;
    const busy = t.state === 'loading' || t.state === 'buffering';
    const want = [busy, t.state, video.paused, t.muted, t.subs, t.subs_label, t.sound && t.sound.name, t.sound && t.sound.state].join();
    if (want !== castPainted) {  // (only what changed: a button redrawn under a finger loses the tap)
      castPainted = want;
      paintPlay();
      root.querySelector('.spinner').hidden = !busy;
      root.querySelector('.where').innerHTML = '<small>' + (t.state === 'loading' ? 'Starting on' : t.state === 'paused' ? 'Paused on' : 'Playing on') + '</small>' + Catfin.esc(t.device.name) + (t.sound ? ' <small>· sound on ' + Catfin.esc(t.sound.name) + (t.sound.state === 'making' || t.sound.state === 'loading' ? ' (preparing…)' : '') + '</small>' : '');
      root.querySelector('.vol [data-act=mute]').innerHTML = I(t.muted ? 'mute' : 'volume');
      video.textTracks.forEach((x) => { x.mode = t.subs && sameLang(x.language, t.subs) && x.label === t.subs_label ? 'showing' : 'disabled'; });
      paintCc();
    }
    const v = root.querySelector('.vol input');
    root.querySelector('.vol').classList.toggle('none', t.volume === null);  // (a TV whose sound only its own remote changes)
    if (t.volume !== null && !v.matches(':active')) v.value = t.muted ? 0 : Math.round(t.volume * 100);
    paintTime();
  }
  window.Cast.onChange((t, ended) => {
    if (!root || !casting || moving) return;
    if (ended) return window.Cast.menu() ? toMenu() : tvStopped(ended.why);
    if (t.item === 'measure') return;  // (the speaker's delay being measured: the episode comes back after it)
    if (t.item !== item.id) {  // the TV went on to the next episode
      moving = true;
      return Catfin.closeLayers().then(() => {
        if (!root) return null;
        history.replaceState(null, '', '#/play/' + t.item);
        return load(t.item);
      }).catch(() => {}).finally(() => { moving = false; });
    }
    paintTv();
  });
  // Another episode of the show, from the remote: the ones that are ready play at a tap
  async function episodes() {
    const it = item;
    let d;
    try { d = await Catfin.get('/api/show/' + it.show.id); } catch (e) { return Catfin.toast(e instanceof Catfin.NoNetwork ? 'No connection to ' + Catfin.esc(Catfin.host()) + '.' : Catfin.esc(e.message)); }
    if (!root || item !== it) return;
    const id = await Catfin.sheet(d.title, (box, close) => {
      const paint = (season) => {
        const eps = d.seasons.find((s) => s.season === season).episodes;
        box.innerHTML = (d.seasons.length > 1 ? '<div class="seasons">' + d.seasons.map((s) => '<button data-season="' + s.season + '" class="' + (s.season === season ? 'on' : '') + '">Season ' + s.season + '</button>').join('') + '</div>' : '') +
          '<ul class="choices plain">' + eps.map((e) => {
          const on = e.id === it.id, ok = e.where === 'server' && e.playable;
          const note = on ? 'On the TV now' : !ok ? 'Not ready to watch yet' : e.watched ? 'Watched' : e.position > 30 && e.duration ? Catfin.minutes(e.duration - e.position) + ' left' : Catfin.minutes(e.duration);
          return '<li><button data-ep="' + e.id + '" class="' + (on ? 'on' : '') + '"' + (ok && !on ? '' : ' disabled') + '><span>' + e.episode + '. ' + Catfin.esc(e.episode_title || 'Episode ' + e.episode) + (note ? '<small>' + Catfin.esc(note) + '</small>' : '') + '</span>' + I('check') + '</button></li>';
        }).join('') + '</ul>';
        const now = box.querySelector('.choices .on'), tab = box.querySelector('.seasons .on');
        if (now) now.scrollIntoView({ block: 'center' });
        if (tab) tab.scrollIntoView({ inline: 'center', block: 'nearest' });
        box.querySelectorAll('[data-season]').forEach((b) => b.addEventListener('click', () => paint(Number(b.dataset.season))));
        box.querySelectorAll('[data-ep]').forEach((b) => b.addEventListener('click', () => close(b.dataset.ep)));
      };
      paint(it.season);
    });
    if (id && root) goTo(id);
  }
  async function stopTv(how = 'stop') {  // 'close': without going back to the menu there
    moving = true;  // (its "stopped" is no news here)
    try { await window.Cast.send(how); } catch (_) { /* it had stopped already */ } finally { moving = false; }
  }
  // It is over there and the TV shows Catfin's menu again: this page goes too, and the remote for the menu comes
  async function toMenu() {
    if (!window.Cast.menu()) return back();
    const here = location.hash;
    await back();
    for (let i = 0; i < 40 && location.hash === here; i++) await new Promise((ok) => setTimeout(ok, 50));  // (a step back takes a moment)
    if (!window.Cast.browsing()) window.Cast.remote();  // (picked on the app's own pages: those stay)
  }
  async function castButton() {
    if (!casting) {
      const at = ready ? video.currentTime : undefined;
      if (ready) { video.pause(); await save(true); }
      if (await window.Cast.choose(item.id, at) && root) await load(item.id);
      return;
    }
    const what = await window.Cast.leave();
    if (!what) return;
    await stopTv(what === 'here' ? 'close' : 'stop');
    if (what === 'here') { window.Cast.disconnect(); await load(item.id, true); } else toMenu();
  }

  // ---------- the end, and the next episode
  function onEnded() {
    if (!item) return;
    save(true);
    show(true);
    if (!item.next) return;
    if (!root.querySelector('.card-next.credits')) nextCard(false);  // (a card from the credits just counts on)
  }

  // The card with the next episode, counting down 10 s: at the end, or as the credits start (server/segments.py
  // knows where); at the credits it counts only while the video plays, and "Watch credits" puts it away for this
  // episode (the end brings it back).
  function nextCard(credits) {
    hideCard();
    const ask = askAfter > 0 && unattended >= askAfter;  // fallen asleep? Then nothing more starts (or counts as watched) by itself
    const nb = item.next_brief || {};
    let left = 10;
    const card = document.createElement('div');
    card.className = 'card-next' + (credits ? ' credits' : '');
    const pic = Catfin.stillOf(nb);
    card.innerHTML = (pic ? '<img src="' + Catfin.esc(pic) + '" alt="">' : '') + '<div class="c"><div class="k">' + (ask ? 'Are you still watching?' : 'Next in ' + left + ' s') + '</div>' +
      '<div class="n">' + Catfin.esc(Catfin.epLabel(nb)) + (nb.episode_title ? ' · ' + Catfin.esc(nb.episode_title) : '') + '</div>' +
      '<div class="btns"><button class="btn main" data-act="next">' + I('play') + (ask ? 'Keep watching' : 'Play now') + '</button>' +
      (ask ? '<button class="btn" data-act="back">Stop</button>' : credits ? '<button class="btn" data-act="credits">Watch credits</button>' : '<button class="btn" data-act="cancel">Cancel</button>') + '</div></div>';
    root.appendChild(card);
    if (ask) return;
    countdown = setInterval(() => {
      if (credits && video.paused && !video.ended) return;
      left -= 1;
      if (left <= 0) { clearCountdown(); unattended += 1; next(); } else card.querySelector('.k').textContent = 'Next in ' + left + ' s';
    }, 1000);
  }
  let creditsOff = false;  // "Watch credits" was chosen for this episode
  function atCredits(t) {
    const c = item && item.segments && item.segments.credits;
    if (!c || !item.next) return;
    const card = root.querySelector('.card-next');
    if (t < c[0] - 1) {  // before the credits (or back from them): no card, and it may come again
      creditsOff = false;
      if (card && card.classList.contains('credits')) hideCard();
      return;
    }
    if (!creditsOff && !card && !video.paused && !video.ended) nextCard(true);
  }
  function clearCountdown() { clearInterval(countdown); countdown = null; }
  function hideCard() { clearCountdown(); closeMenu(); if (root) root.querySelectorAll('.card-next').forEach((c) => c.remove()); }
  function next() { return item && item.next ? goTo(item.next) : undefined; }
  async function goTo(id) {
    await Catfin.closeLayers();  // (the address to change is the player's own, not the panel's)
    if (!root) return;
    history.replaceState(null, '', '#/play/' + id);
    await load(id);
  }

  function onError() {
    stallEnd('error');
    if (!item || !video.getAttribute('src')) return;
    if (window.Stream.active()) {  // not this way on this device: the plain file, from the same place
      plain = true;
      window.Stream.detach();
      return again();
    }
    opened();
    const f = item.file || local || {};
    const n = root.querySelector('.notice');
    n.innerHTML = '<p>This device can’t play this file (' + Catfin.esc(f.vcodec) + ', ' + Catfin.esc(f.acodec || 'no sound') + ').</p>';
    n.hidden = false;
    root.querySelector('.mid').hidden = true;
    show(true);
  }

  async function getOntoServer() {
    try {
      const r = await Catfin.post('/api/get', { item: item.id });
      Catfin.toast(r.queued ? (item.drive_connected ? 'Getting ready' : 'Gets ready once the drive is plugged in') : 'Already on its way', 3000);
      await load(item.id);
    } catch (e) { Catfin.toast(Catfin.esc(e.message || e)); }
  }

  // Back: to wherever the video was opened from (the show, Home, Downloads ...), as a real step back in the history,
  // so the phone's back button after it goes on through the app and never drops out of it.
  function back() {
    const parent = item && item.kind === 'episode' ? '#/show/' + item.show.id : item ? '#/film/' + item.id : '#/';
    return Catfin.goBack(parent);
  }

  // A phone: the video opens in landscape, and the button turns it the other way. The screen is turned without asking
  // for full screen where the browser allows it (the installed app), because full screen makes Chrome show its own
  // "drag from top to exit full screen" note; only when turning is refused is full screen asked for, then turned.
  const touch = !!window.Native || matchMedia('(pointer: coarse)').matches;
  async function turn(to) {
    if (window.Native) { window.Native.turn(to); return true; }
    const o = screen.orientation;
    if (!o || !o.lock) return false;
    try { await o.lock(to); return true; } catch (_) { /* this browser wants full screen first */ }
    if (!document.fullscreenElement && root && root.requestFullscreen) {
      try { await root.requestFullscreen({ navigationUI: 'hide' }); fullByUs = true; await o.lock(to); return true; } catch (_) { return false; }
    }
    return false;
  }
  function unturn() {
    if (window.Native) return window.Native.turn('');
    try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch (_) { /* never locked */ }
  }
  function landscapeNow() { return screen.orientation ? screen.orientation.type.startsWith('landscape') : innerWidth > innerHeight; }
  function rotate() { turn(landscapeNow() ? 'portrait' : 'landscape'); }

  function fullscreen() {
    if (touch) return rotate();
    if (document.fullscreenElement) return document.exitFullscreen().catch(() => {});
    if (root.requestFullscreen) {
      root.requestFullscreen({ navigationUI: 'hide' }).then(() => {
        if (screen.orientation && screen.orientation.lock && video.videoWidth > video.videoHeight) screen.orientation.lock('landscape').catch(() => {});
      }).catch(() => {});
    } else if (video.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();
    }
  }

  function onButton(e) {
    const b = e.target.closest('[data-act]');
    if (!b) return;
    e.stopPropagation();
    const a = b.dataset.act;
    if (a === 'back') back();
    else if (a === 'play') toggle();
    else if (a === 'b10') jump(-10, 0);
    else if (a === 'f10') jump(10, 0);
    else if (a === 'f30') jump(30, 0);
    else if (a === 'b30') jump(-30, 0);
    else if (a === 'next') next();
    else if (a === 'cancel') hideCard();
    else if (a === 'credits') { creditsOff = true; hideCard(); }
    else if (a === 'fs') fullscreen();
    else if (a === 'cc') ccMenu();
    else if (a === 'eps') episodes();
    else if (a === 'tvstop') stopTv().then(toMenu);
    else if (a === 'mute') video.muted = !video.muted;
    else if (a === 'try') start();
    else if (a === 'cast') castButton();
    else if (a === 'here') { window.Cast.disconnect(); load(item.id, true); }
    else if (a === 'again') load(item.id);
    else if (a === 'get') getOntoServer();
    else if (a === 'skipseg') return skipSegment();  // straight on with the episode: the controls stay as they were
    if (a !== 'cc' && a !== 'back') wake();
  }

  // the phone's lock screen and headset buttons
  function mediaSession() {
    if (!('mediaSession' in navigator) || !item) return;
    const isEp = item.kind === 'episode';
    const art = (isEp ? item.show && item.show.art : item.art) || {};
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: isEp ? Catfin.epLabel(item) + (item.episode_title ? ' · ' + item.episode_title : '') : item.title,
        artist: isEp ? item.show.title : 'Catfin', album: 'Catfin',
        artwork: art.poster ? [{ src: location.origin + art.poster, sizes: '600x900', type: 'image/jpeg' }] : [],
      });
      const h = { play: () => video.play(), pause: () => video.pause(), seekbackward: () => jump(-10, 0), seekforward: () => jump(10, 0),
        nexttrack: item.next ? () => next() : null };
      for (const [k, fn] of Object.entries(h)) navigator.mediaSession.setActionHandler(k, fn && (() => { unattended = 0; fn(); }));
    } catch (_) { /* not every browser has every action */ }
  }

  document.addEventListener('keydown', (e) => {
    if (!root || !document.body.classList.contains('playing') || e.target.closest('input, textarea') || e.ctrlKey || e.metaKey || e.altKey) return;
    unattended = 0;
    const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    const map = { ' ': toggle, k: toggle, ArrowLeft: () => jump(-10, -1, 10), j: () => jump(-10, -1, 10), ArrowRight: () => jump(10, 1, 10),
      l: () => jump(10, 1, 10), s: () => jump(30, 0), a: () => jump(-30, 0), f: fullscreen, n: next, m: () => { video.muted = !video.muted; }, c: ccMenu,
      ArrowUp: () => louder(0.05), ArrowDown: () => louder(-0.05) };
    if (k === 'Escape' && !document.fullscreenElement) { back(); return; }
    if (!map[k] || (k === ' ' && e.target.closest('button'))) return;
    e.preventDefault();
    map[k]();
    wake();
  });
  window.addEventListener('pagehide', () => { stallEnd('closed'); save(true); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) save(true); else catchUp(); });
  window.addEventListener('online', catchUp);

  function stop() {
    if (!video) return;
    stallEnd('closed');
    if (ready) save(true);
    clearInterval(saveTimer);
    clearTimeout(hideTimer);
    clearCountdown();
    stopWaiting();
    el.pause();
    window.Stream.detach();
    el.removeAttribute('src');
    el.load();
    casting = false;  // (a TV plays on)
    fullByUs = false;  // (leaving full screen here is not a back press)
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    unturn();
    ready = false;
    item = null;
    root = null;
    video = el = null;
    document.title = 'Catfin';
  }

  return { open, stop, canPlay };
})();
