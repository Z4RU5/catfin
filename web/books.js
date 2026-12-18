// Catfin's audiobooks: a room of its own in the app (#/books, #/book/<id>, #/listen/<id>) and the sound that goes on
// playing while you walk around the rest of it. Server side: server/books.py.
//
// One <audio> for the whole app, outside the pages. The place is saved every 15 s (every minute with the screen off) and at once on pause, jump and
// leaving; like the video player it sends the time of the place it last knew (`base`), so a phone that sat in a drawer
// never overwrites where you got to on another device. A big jump can always be taken back ("Back to ...").
// The sleep timer counts what is played, fades out over its last minutes, and goes on again if you press play soon after; the next day, play
// asks where to go on: some minutes after you set the timer (about when you dozed off), where you set it, or where it stopped. Everything works from a download as well, bookmarks included.
'use strict';

window.Books = (() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const I = (n, cls) => window.icon(n, cls);
  const esc = (s) => window.Catfin.esc(s);
  const clock = (s) => window.Catfin.clock(s);
  const view = document.getElementById('view');
  const SAVE_EVERY = 15e3, BOOK_END = 90, UNDO = 180e3, STEP = 300;
  const PAGE = Math.random().toString(36).slice(2, 8);
  const N = window.Native;   // in the Android app its own player does the playing, the timer and the saving (took(), below)
  const me = () => (N ? N.device : window.Catfin.device() + '#b' + PAGE);

  function load(key, or) { try { return JSON.parse(localStorage.getItem(key)) || or; } catch (_) { return or; } }
  function store(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (_) { /* this visit only */ } }
  // this device's way of listening (Settings, and the player's three dots): the speed, how far the two buttons jump, a step back after
  // a pause (at most softSec seconds), the last timer, the minutes it fades out over, whether play starts it over (within againMin
  // minutes), whether play asks the next day, how many minutes you usually stay awake, and how long after it stopped a shake still counts
  const set = Object.assign({ speed: 1, back: 15, fwd: 30, soft: true, softSec: 30, sleep: 30, fade: 3, again: true, againMin: 10, ask: true, awake: 10, shake: true, shakeMin: 3 }, load('catfin.books', {}));
  const OLD = N && N.version < 1030880;  // an app from before softSec, againMin and shakeMin: it only knows on and off
  const awakeMs = () => (OLD ? 10 : set.againMin) * 60e3;  // play pressed this soon after the timer stopped: still awake
  function keep(patch) { Object.assign(set, patch); store('catfin.books', set); if (N) took(N.settings(set)); drawSettings(); }

  // ---------- the book that is open
  const el = N ? { paused: true, ended: false, currentTime: 0, pause: () => took(N.pause()), addEventListener() {} } : new Audio();
  el.preload = 'auto';
  let b = null;              // the book as the server told it (or the download remembers it)
  let base = null;           // the server's time of the place we know; null: not known (offline)
  let ready = false, opening = null, pausedAt = 0, savedAt = 0, savedPos = -1;
  let heard = 0, beat = 0;   // seconds listened since the last save; when the clock last moved
  let undo = null;           // { pos, until }: where you were before a big jump
  let sleep = null;          // { left } seconds still to play, or { end } of a chapter; with { from, len }
  // the timer's last run: { id, from (where it was set), at, len, stop (where it stopped the book; none: the app was closed under it) }
  let dozed = load('catfin.dozed', null);
  let early = 0;             // until when "5 minutes earlier" is offered, after going back to the timer
  const nap = (d) => { if (N) return took(N.doze(d)); dozed = d; store('catfin.dozed', d); };

  const now = () => (ready ? el.currentTime : b ? b.position : 0);
  const length = () => (b ? b.duration : 0);
  function chapterAt(book, t) {
    let i = 0;
    while (i + 1 < book.chapters.length && book.chapters[i + 1].start <= t + 0.25) i++;
    return i;
  }
  const numbered = (c) => (c.n ? 'Chapter ' + c.n : '');
  const nameOf = (c) => c.title || numbered(c) || 'The whole book';
  const hm = (s) => (s < 60 ? 'less than a minute' : window.Catfin.minutes(s));
  const share = (book) => (book.watched && !book.started ? 100 : book.duration ? Math.min(100, Math.floor((100 * book.position) / book.duration)) : 0);
  const coverOf = (book) => { const d = window.Offline.ready(book.id); return d && book.cover ? '/offline/' + d.fid + '/cover.jpg' : book.cover; };
  // the place as this device knows it: the book that is playing is ahead of what the server last said
  const fresh = (book) => (b && b.id === book.id && ready ? Object.assign(book, { position: now(), started: now() > 30 && now() < length() - BOOK_END }) : book);

  async function fetchBook(id) {
    const d = window.Offline.ready(id), asked = window.Catfin.get('/api/item/' + id);
    try { return { book: await (d ? window.Catfin.soon(asked, late) : asked), online: true }; } catch (e) {
      if (!(e instanceof window.Catfin.NoNetwork) || !d) throw e;
      return { book: fromDownload(d), online: false };
    }
  }
  function fromDownload(d) {
    return Object.assign({ others: [] }, d.book, { id: d.id, kind: 'book', title: d.title, duration: d.duration, position: d.position || 0, watched: !!d.watched,
      started: d.position > 30 && d.position < d.duration - BOOK_END, file_id: d.fid, size: d.size, status: 'ok', playable: true, where: 'phone',
      bookmarks: marksOf(d.id, (d.book && d.book.bookmarks) || []) });
  }

  // Opens a book and (inside the tap that asked for it) plays it, from `at` or from where you were
  function open(id, { play = true, at = null } = {}) {
    if (b && b.id === id && ready) {
      if (at !== null) jump(at);
      if (play) (at === null ? resume : start)();
      return Promise.resolve(b);
    }
    if (play && !N) el.play().catch(() => {});  // (nothing in it yet: this only ties the sound to the tap)
    opening = (async () => {
      if (b && ready) { el.pause(); save(); }
      const { book, online } = await fetchBook(id);
      if (book.kind !== 'book') throw new Error('This isn’t an audiobook.');
      if (!book.playable) throw new Error(book.status === 'failed' ? 'This book can’t be played: its file seems broken.' : 'This book is still being put together. A few minutes.');
      const d = window.Offline.ready(id);
      ready = false;
      b = book;
      b.bookmarks = marksOf(id, b.bookmarks);
      base = online ? b.updated_at || 0 : null;
      pausedAt = (b.updated_at || 0) * 1000;
      heard = 0; undo = null; sleep = null; early = 0;
      const was = b.started ? b.position : 0, pos = at !== null ? at : was;
      if (N) {
        took(N.open({ id, title: b.title, author: b.author || '', duration: b.duration, file: b.file_id, offline: !!d, cover: b.cover || '', cover_file: d && b.cover ? 'cover.jpg' : '', position: pos, base,
          watched: !!b.watched, paused_at: Math.round(pausedAt), chapters: b.chapters.map((c) => ({ start: c.start, end: c.end, name: nameOf(c) })), page: b }));
      } else await openHere(d ? '/offline/' + d.fid : '/media/' + b.file_id, pos);
      b.position = savedPos = pos;
      ready = true;
      if (was && Math.abs(pos - was) > 45) undo = { pos: was, until: Date.now() + UNDO };
      paint();
      if (play) (at === null ? resume : start)();
      return b;
    })();
    opening.catch(() => {}).then(() => { opening = null; });
    return opening;
  }
  async function openHere(src, pos) {
    el.src = src;
    el.defaultPlaybackRate = el.playbackRate = set.speed;
    el.volume = 1;
    await new Promise((ok, no) => {
      el.addEventListener('loadedmetadata', ok, { once: true });
      el.addEventListener('error', () => no(new Error('Can’t open the sound of this book.')), { once: true });
      el.load();
    });
    el.currentTime = pos;
  }

  // ---------- in the app: its player says how it stands, four times a second while this page is seen; the page follows
  function took(s) {
    if (!s) return;
    if (!s.id) { if (b && ready) gone(); return; }
    if (!b || (b.id !== s.id && ready)) {  // (this page is new, or a headphone button opened the last book)
      const was = N.book();
      if (!was) return;
      b = Object.assign(was.page, { bookmarks: marksOf(s.id, was.page.bookmarks || []) });
      undo = null;
      ready = true;
    }
    if (b.id !== s.id) return;  // (another one is just being opened)
    const turned = el.paused !== s.paused || !sleep !== !s.sleep;
    Object.assign(el, { paused: s.paused, ended: s.ended, currentTime: s.pos });
    Object.assign(b, { position: s.pos, started: s.started, watched: s.watched });
    base = s.base; sleep = s.sleep; dozed = s.dozed; pausedAt = s.pausedAt;
    document.body.classList.toggle('bwait', s.waiting);
    if (s.paused ? turned : Date.now() - savedAt > SAVE_EVERY) { savedAt = Date.now(); window.Offline.savePosition(b.id, s.pos, b.duration, s.watched); }
    for (const n of s.notes || []) {
      if (n.kind === 'moved') undo = { pos: n.pos, until: Date.now() + UNDO };
      window.Catfin.toast({ again: 'Sleep timer on again', over: 'Sleep timer started over', moved: 'Picked up where you left off on another device',
        offline: 'No connection to ' + esc(window.Catfin.host()) + '.', broken: 'Can’t play this book.' }[n.kind], 3000);
    }
    if (turned) paint(); else paintMoving();
  }
  function go(t) { if (N) took(N.seek(t)); else el.currentTime = t; }

  function start() {
    if (!b || !ready) return;
    if (N) return took(N.play());
    const away = Date.now() - pausedAt;
    if (el.paused && set.soft && pausedAt && el.currentTime > 30) {  // (longer away, more to catch up on)
      const step = away > 864e5 ? set.softSec : away > 36e5 ? set.softSec / 2 : away > 6e4 ? set.softSec / 6 : 0;
      if (step) el.currentTime = Math.max(0, el.currentTime - step);
    }
    if (sleep && away > awakeMs()) sleep = null;  // (paused by hand long ago: that evening is over)
    if (set.again && dozed && dozed.id === b.id && Date.now() - dozed.at < awakeMs() && !sleep) {  // still awake: the same timer once more
      el.currentTime = Math.max(dozed.from, el.currentTime - fadeOf(dozed.len) * set.speed / 3);  // (the end of the fade was too quiet to follow)
      setSleep(dozed.len);
      window.Catfin.toast('Sleep timer on again', 2500);
    }
    stir();
    if (el.ended || el.currentTime > length() - 1) el.currentTime = 0;
    el.playbackRate = set.speed;
    el.play().catch((e) => { if (e.name !== 'AbortError') window.Catfin.toast('Tap play to start'); });
  }
  // play, pressed in the app: after a night on the timer it first asks where to go on (the lock screen just plays)
  function resume() {
    const asks = set.ask && dozed && dozed.id === b.id && Date.now() - dozed.at >= awakeMs() && now() - dozed.from > 60 && !(Math.abs(now() - dozed.stop) > 60);
    if (asks) napSheet(); else start();
  }
  const toggle = () => (el.paused ? resume() : el.pause());
  function pause() { if (b && !el.paused) el.pause(); }
  function close(keepPlace = true) {
    if (!b) return;
    if (N) return took(N.close(keepPlace));
    el.pause();
    save();
    gone();
    el.removeAttribute('src');
    el.load();
    if ('mediaSession' in navigator) { navigator.mediaSession.metadata = null; navigator.mediaSession.playbackState = 'none'; }
  }
  function gone() { ready = false; b = null; sleep = null; undo = null; paint(); }

  function jump(t, big = true) {
    if (!ready) return;
    const from = el.currentTime;
    t = Math.max(0, Math.min(t, length() - 0.5));
    if (big && Math.abs(t - from) > 45) undo = { pos: from, until: Date.now() + UNDO };
    go(t);
    paint();
  }
  const skip = (d) => { if (N) return took(N.skip(d)); stir(); jump(now() + d, false); };
  function chapter(step) {
    if (!ready) return;
    const i = chapterAt(b, now()), into = now() - b.chapters[i].start;
    if (step < 0) jump(b.chapters[into > 5 ? i : Math.max(0, i - 1)].start);  // (like a CD player: first to this one's start)
    else if (i + 1 < b.chapters.length) jump(b.chapters[i + 1].start);
  }
  function speed(v) {
    keep({ speed: Math.round(Math.min(3, Math.max(0.5, v)) * 20) / 20 });
    el.defaultPlaybackRate = el.playbackRate = set.speed;
    paint();
  }

  // ---------- the sleep timer
  function setSleep(len) {  // minutes, 'chapter', or null for off
    if (N) { if (typeof len === 'number') keep({ sleep: len }); took(N.sleep(len)); return paint(); }
    el.volume = 1;
    if (len === null) sleep = null;
    else sleep = Object.assign({ from: now(), len }, len === 'chapter' ? { end: b.chapters[chapterAt(b, now())].end } : { left: len * 60 });
    if (typeof len === 'number') keep({ sleep: len });
    nap(sleep && { id: b.id, from: sleep.from, at: Date.now(), len });
    paint();
  }
  // the last minutes get quieter and quieter; a chapter is heard to its end
  const fadeOf = (len) => (len === 'chapter' ? 2 : Math.min(set.fade * 60, len * 60 * 0.4));
  // still awake: a button pressed while it fades (the lock screen's and the headphones' too) starts the timer over
  function stir() { if (sleep && sleep.end === undefined && sleep.left < fadeOf(sleep.len)) { setSleep(sleep.len); window.Catfin.toast('Sleep timer started over', 2500); } }
  const sleepLeft = () => (!sleep ? 0 : sleep.end !== undefined ? Math.max(0, (sleep.end - now()) / set.speed) : sleep.left);
  function sleepTick(dt) {
    if (!sleep) return;
    if (sleep.end === undefined) sleep.left -= dt;
    else if (now() > sleep.end + 2 || now() < sleep.from - 2) Object.assign(sleep, { end: b.chapters[chapterAt(b, now())].end });  // (jumped: the chapter you are in now)
    const left = sleepLeft();
    if (left <= 0.15) {
      const s = sleep;
      sleep = null;
      el.pause();
      el.volume = 1;
      nap({ id: b.id, from: s.from, at: Date.now(), len: s.len, stop: now() });
    } else el.volume = Math.max(0.02, Math.min(1, left / fadeOf(sleep.len)) ** 1.5);
  }

  // ---------- saving the place, and the time listened
  const today = () => { const d = new Date(); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); };
  async function save(keepalive = false) {
    if (N || !b || !ready) return;
    const book = b, pos = el.currentTime, part = Math.round(heard);
    if (Math.abs(pos - savedPos) < 0.5 && !part) return;
    savedPos = pos;
    savedAt = Date.now();
    heard -= part;
    book.position = pos;
    book.started = pos > 30 && pos < book.duration - BOOK_END;
    const body = { item: book.id, position: pos, duration: book.duration, device: me(), base, heard: part, day: today() };
    window.Offline.savePosition(book.id, pos, book.duration, pos >= book.duration - BOOK_END);
    try {
      const r = await window.Catfin.post('/api/progress', body, keepalive);
      if (b !== book) return;
      if (r.stale) return adopt(r);
      book.watched = r.watched;
      if (r.updated_at && !(base > r.updated_at)) base = r.updated_at;
    } catch (e) {
      if (e instanceof window.Catfin.NoNetwork) window.Offline.queue(body);  // sent when the network is back
    }
  }
  function adopt(r) {  // another device went on from here: carry on from its place
    if (N) return took(N.adopt(r.position, r.updated_at));
    base = r.updated_at;
    if (r.position > 30 && Math.abs(r.position - now()) > 10) {
      undo = { pos: now(), until: Date.now() + UNDO };
      el.currentTime = savedPos = r.position;
      window.Catfin.toast('Picked up where you left off on another device', 4000);
    }
  }
  // the server's answer about a downloaded book that was opened without it
  async function late(r) {
    if (opening) await opening.catch(() => {});
    if (b && b.id === r.id && ready && base === null && r.updated_at && r.device !== me() && !window.Offline.pending(r.id)) adopt(r);
  }
  async function catchUp() {
    if (!b || !ready || !el.paused || base === null) return;
    const book = b;
    let r;
    try { r = await window.Catfin.get('/api/item/' + book.id); } catch (_) { return; }
    if (b === book && el.paused && r.updated_at > base && r.device !== me()) adopt(r);
  }

  // ---------- bookmarks: kept here first, sent when there is a network (the id is made here, so never twice)
  const OPS = 'catfin.marks';
  function marksOf(id, list) {  // the server's list with what is still waiting to be sent
    const out = new Map(list.map((m) => [m.id, m]));
    load(OPS, []).filter((o) => o.item === id).forEach((o) => (o.delete ? out.delete(o.id) : out.set(o.id, Object.assign({}, out.get(o.id), o))));
    return [...out.values()].sort((x, y) => x.position - y.position);
  }
  let sending = false;
  async function sendMarks() {
    if (sending || !navigator.onLine) return;
    sending = true;
    try {
      for (let ops = load(OPS, []); ops.length; ops = load(OPS, [])) {
        try { await window.Catfin.post('/api/bookmark', ops[0]); } catch (e) { if (e instanceof window.Catfin.NoNetwork) break; }
        store(OPS, load(OPS, []).slice(1));
      }
    } finally { sending = false; }
  }
  function mark(book, op) {
    op = Object.assign({ item: book.id }, op);
    store(OPS, load(OPS, []).concat(op));
    book.bookmarks = marksOf(book.id, book.bookmarks);
    const d = window.Offline.byItem(book.id);
    if (d && d.book) window.Offline.patch(d.fid, { book: Object.assign({}, d.book, { bookmarks: book.bookmarks }) });
    sendMarks();
    return op;
  }
  const newId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 10);

  // ---------- the clock
  el.addEventListener('timeupdate', tick);
  function tick() {
    if (!b || !ready) return;
    const t = performance.now(), dt = Math.min(10, (t - beat) / 1000);
    beat = t;
    if (!el.paused) { heard += dt; sleepTick(dt); }
    const dark = document.hidden;  // (the screen is off: nothing to draw, and the radio may sleep longer)
    if (Date.now() - savedAt > SAVE_EVERY * (dark ? 4 : 1) && !el.paused) save();
    if (!dark) paintMoving();
    else if (chapterAt(b, now()) !== chapterShown) { chapterShown = chapterAt(b, now()); session(); }
  }
  el.addEventListener('play', () => { beat = performance.now(); sessionAt = ''; if (!b || !ready) return; if (sleep && !dozed) nap({ id: b.id, from: sleep.from, at: Date.now(), len: sleep.len }); session(); paint(); });  // (a video may have had the lock screen since)
  el.addEventListener('pause', () => { if (!b || !ready) return; pausedAt = Date.now(); if (sleep) nap(null); save(); session(); paint(); });
  el.addEventListener('seeked', () => { if (ready) { save(); paint(); } });
  el.addEventListener('ended', () => { if (!ready) return; sleep = null; save(); paint(); });
  el.addEventListener('waiting', () => document.body.classList.add('bwait'));
  ['playing', 'canplay', 'pause'].forEach((t) => el.addEventListener(t, () => document.body.classList.remove('bwait')));
  window.addEventListener('pagehide', () => save(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) save(true); else { paint(); catchUp(); sendMarks(); } });
  window.addEventListener('online', sendMarks);

  // the lock screen and the headphones: the chapter as the track, and their skip buttons do the same small steps as
  // the app's (a double tap in the dark must not throw you into the next chapter)
  let sessionAt = '';
  function session() {
    if (!('mediaSession' in navigator) || !b) return;
    const ms = navigator.mediaSession, i = chapterAt(b, now()), c = b.chapters[i];
    ms.playbackState = el.paused ? 'paused' : 'playing';
    if (sessionAt !== b.id + i) {
      sessionAt = b.id + i;
      const art = coverOf(b);
      ms.metadata = new MediaMetadata({ title: nameOf(c), artist: b.title, album: b.author || '', artwork: art ? [{ src: art, sizes: '500x500', type: 'image/jpeg' }] : [] });
    }
    const h = { play: start, pause: () => el.pause(), seekbackward: () => skip(-set.back), seekforward: () => skip(set.fwd), previoustrack: () => skip(-set.back),
      nexttrack: () => skip(set.fwd), seekto: (d) => jump(b.chapters[chapterAt(b, now())].start + d.seekTime) };
    for (const [k, fn] of Object.entries(h)) { try { ms.setActionHandler(k, fn); } catch (_) { /* not on this browser */ } }
    try { ms.setPositionState({ duration: Math.max(1, c.end - c.start), playbackRate: set.speed, position: Math.min(Math.max(0, now() - c.start), c.end - c.start) }); } catch (_) { /* none */ }
  }

  // ---------- pictures of where you are
  const cover = (book, cls = '') => '<div class="bcover ' + cls + '">' + (book.cover ? '<img src="' + esc(coverOf(book)) + '" alt="" decoding="async">' : '<div class="noart">' + esc(book.title) + '</div>') + '</div>';
  // the whole book as a line, a piece for every chapter as long as the chapter is, filled up to where you are
  function spine(book) {
    return '<span class="spine' + (book.chapters.length > 60 ? ' dense' : '') + '">' + book.chapters.map((c) => '<i data-grow="' + Math.max(1, Math.round(c.end - c.start)) + '"><b></b></i>').join('') + '</span>';
  }
  function fillSpine(root, book, t) {
    const done = book.watched && !book.started && !(b && b.id === book.id && !el.paused);
    root.querySelectorAll('.spine > i').forEach((n, i) => {
      const c = book.chapters[i];
      if (!n.style.flexGrow) n.style.flexGrow = n.dataset.grow;
      n.firstChild.style.width = (done ? 100 : Math.max(0, Math.min(100, (100 * (t - c.start)) / (c.end - c.start || 1)))) + '%';
    });
  }
  // the same as a landscape: a column for every chapter, as high as it is long
  function land(book) {
    const most = Math.max(...book.chapters.map((c) => c.end - c.start));
    return '<div class="land" role="group" aria-label="Chapters">' + book.chapters.map((c, i) => '<button data-col="' + i + '" data-h="' + Math.max(6, Math.round((100 * (c.end - c.start)) / most)) + '" aria-label="' + esc(nameOf(c)) + '"><i><b></b></i></button>').join('') + '</div>';
  }
  function fillLand(root, book, t, chosen) {
    const here = chapterAt(book, t), done = book.watched && !book.started;
    root.querySelectorAll('.land > button').forEach((n, i) => {
      const c = book.chapters[i];
      n.firstChild.style.height = n.dataset.h + '%';
      n.firstChild.firstChild.style.height = (done ? 100 : Math.max(0, Math.min(100, (100 * (t - c.start)) / (c.end - c.start || 1)))) + '%';
      n.classList.toggle('on', i === (chosen === undefined ? (t > 30 ? here : -1) : chosen));
    });
  }
  let tint = '#141416';
  function paintTint(color) { tint = color || '#141416'; document.documentElement.style.setProperty('--tint', tint); bars(); }
  function bars() { if (N) N.tint(document.body.classList.contains('room') ? tint : '#0a0a0b'); }  // (the phone's own bars, above and below the page)

  // ---------- cards and shelves
  const bookNo = (book) => (book.series && book.series.n != null ? 'Book ' + book.series.n : '');
  function standing(book) {
    const d = window.Offline.byItem(book.id);
    return !book.playable ? (book.status === 'failed' ? 'Broken file' : 'Being put together' + (book.progress ? ' ' + Math.round(book.progress * 100) + '%' : ''))
      : book.started ? hm(book.duration - book.position) + ' left' : book.watched ? 'Finished' : d && d.state === 'done' ? 'On this ' + window.Catfin.THIS : hm(book.duration);
  }
  function card(book, numbered_ = false) {
    fresh(book);
    const p = share(book);
    return '<a class="bcard" href="#/book/' + book.id + '">' + cover(book) + (book.watched ? '<span class="done">' + I('check') + '</span>' : '') +
      '<div class="bar seen' + (p ? '' : ' none') + (book.watched && !book.started ? ' done' : '') + '"><i data-w="' + p + '"></i></div>' +
      '<div class="name">' + esc(numbered_ && bookNo(book) ? bookNo(book) + ' · ' + short(book) : book.title) + '</div><div class="meta">' + esc(standing(book)) + '</div></a>';
  }
  // "Lantern Street and the Glass Key" under "Lantern Street" is just "The Glass Key": the part that tells them apart
  function short(book) {
    const s = book.series ? book.series.name.toLowerCase() : '', t = book.title;
    const rest = s && t.toLowerCase().startsWith(s) ? t.slice(s.length).replace(/^\s*(?:[:,\-–]|and\b)\s*/i, '') : t;
    return rest ? rest.charAt(0).toUpperCase() + rest.slice(1) : t;
  }
  const shelf = (title, list, n) => '<section class="shelf bshelf"><h2>' + esc(title) + '</h2><div class="strip">' + list.map((x) => card(x, n)).join('') + '</div></section>';
  // the words under a book's line: which chapter, and how long still (at the speed you listen at)
  function whereLine(book) {
    const t = book.position, i = chapterAt(book, t), c = book.chapters[i];
    const left = (book.duration - t) / set.speed;
    return '<span>' + esc([numbered(c), c.title].filter(Boolean).join(' · ') || 'The whole book') + '</span><span>' + hm(left) + ' left' + (set.speed !== 1 ? ' at ' + set.speed + '×' : '') + '</span>';
  }
  const listenBtn = (book, word) => '<a class="btn main" href="#/listen/' + book.id + '" data-listen="' + book.id + '">' + I('play') + word + '</a>';

  // ---------- #/books
  function week(d) {
    const names = ['S', 'M', 'T', 'W', 'T', 'F', 'S'], out = [];
    for (let k = 6; k >= 0; k--) {
      const t = new Date();
      t.setDate(t.getDate() - k);
      const key = t.getFullYear() + '-' + String(t.getMonth() + 1).padStart(2, '0') + '-' + String(t.getDate()).padStart(2, '0');
      out.push({ s: d.days[key] || 0, n: names[t.getDay()], today: !k });
    }
    const sum = out.reduce((n, x) => n + x.s, 0), top = Math.max(1800, ...out.map((x) => x.s));
    if (!sum && !d.heard) return '';
    return '<section class="week"><div><h2>Last 7 days</h2><p><b>' + (sum ? hm(sum) : 'Nothing yet') + '</b>' + (d.heard > sum + 60 ? '<span>' + Math.round(d.heard / 3600) + ' hours in all</span>' : '') + '</p></div>' +
      '<div class="days" role="img" aria-label="' + esc(out.map((x) => hm(x.s)).join(', ')) + '">' + out.map((x) => '<span class="' + (x.today ? 'today' : '') + '"><i data-h="' + Math.round((100 * x.s) / top) + '"></i>' + x.n + '</span>').join('') + '</div></section>';
  }
  async function page() {
    let d, offline = false;
    try { d = await window.Catfin.load('/api/books'); } catch (e) {
      if (!(e instanceof window.Catfin.NoNetwork)) throw e;
      offline = true;
      const books = Object.values(window.Offline.all()).filter((x) => x.kind === 'book' && x.state === 'done').map(fromDownload);
      d = { listening: books.filter((x) => x.started), series: [], books, days: {}, heard: 0 };
    }
    const top = d.listening[0] && fresh(d.listening[0]);
    paintTint(top ? top.tint : null);
    let h = '<div class="page room-page fade-in">';
    if (top) {
      h += '<section class="now"><a href="#/book/' + top.id + '">' + cover(top) + '</a><div class="nowb"><h1><a href="#/book/' + top.id + '">' + esc(top.title) + '</a></h1>' +
        '<p class="by">' + esc(top.author || '') + (top.narrator ? ' <span>read by ' + esc(top.narrator) + '</span>' : '') + '</p>' +
        '<a class="whole" href="#/listen/' + top.id + '">' + spine(top) + '<span class="wline">' + whereLine(top) + '</span></a>' +
        '<div class="btns">' + listenBtn(top, 'Continue') + '<a class="btn" href="#/book/' + top.id + '">' + I('list') + 'Chapters</a></div></div></section>';
    } else h += '<h1 class="alone">Books</h1>';
    h += '</div>' + (offline ? '<div class="note">' + I('phone') + '<span class="grow"><b>Offline.</b> These are the books on this ' + window.Catfin.THIS + '.</span></div>' : '');
    if (d.listening.length > 1) h += shelf('Also in the middle of', d.listening.slice(1));
    h += d.series.map((g) => shelf(g.name, g.books, true)).join('');
    if (d.books.length) h += shelf(d.series.length ? 'Other books' : 'Your books', d.books);
    if (!d.series.length && !d.books.length) {
      h += '<div class="page under"><p class="empty">' + (offline ? 'No connection, and no book is downloaded to this ' + window.Catfin.THIS + '.' : 'No books yet. Put audiobooks (M4B, or a folder of MP3s) into Catfin’s books folder on ' + esc(window.Catfin.host()) + ', then tap “Look for new files” in Settings.') + '</p></div>';
    }
    const again = window.Catfin.draw(h + '<div class="page under">' + week(d) + '</div>');
    window.Catfin.paint(view);
    view.querySelectorAll('.days i').forEach((i) => { i.style.height = i.dataset.h + '%'; });
    if (top) fillSpine(view, top, top.position);
    if (!again) view.querySelectorAll('.bshelf .strip').forEach((s) => { const c = top && $('[href="#/book/' + top.id + '"]', s); if (c) s.scrollLeft = c.offsetLeft - 60; });  // (a long series: at the book you are in)
  }

  // ---------- #/book/<id>
  let shown = null, picked, allChapters = false;
  async function bookPage(id) {
    const at = location.hash, r = await fetchBook(id);
    if (location.hash !== at) return;
    if (r.book.kind !== 'book') { location.hash = '#/film/' + id; return; }
    if (!shown || shown.id !== id) { picked = undefined; allChapters = false; }
    shown = fresh(r.book);
    shown.bookmarks = marksOf(id, shown.bookmarks);
    drawBook();
    if (!shown.playable && shown.status !== 'failed') setTimeout(() => { if (location.hash === '#/book/' + id) bookPage(id).catch(() => {}); }, 5000);
  }
  function downloadBtn(x) {
    const d = window.Offline.byItem(x.id), run = d && window.Offline.progress(d.fid);
    if (d && d.state === 'done') return '<button class="btn" data-bm="more">' + I('phone') + 'On this ' + window.Catfin.THIS + '</button>';
    if (d && d.state === 'downloading') { const p = run && run.total ? Math.floor((100 * run.done) / run.total) : 0; return '<button class="btn" data-bm="more">' + window.Catfin.ring(p) + p + '%</button>'; }
    return x.playable && window.Offline.supported() ? '<button class="btn" data-phone="' + x.id + '">' + I('download') + 'Download</button>' : '';
  }
  function drawBook() {
    const x = shown, t = x.position, here = chapterAt(x, t);
    paintTint(x.tint);
    const series = x.series ? '<a class="from" href="#/books">' + esc(x.series.name) + (x.series.n != null ? ' · Book ' + x.series.n : '') + '</a>' : '';
    const word = x.started ? 'Continue' : x.watched ? 'Listen again' : 'Listen';
    const mayPlay = x.playable;
    const facts = [hm(x.duration), x.year].filter(Boolean).map((f) => '<span>' + esc(f) + '</span>').join('') +
      (x.stars ? '<span class="chip aud"><b>Audible</b>' + x.stars.toFixed(1) + '</span>' : '');
    let h = '<div class="page room-page fade-in"><section class="bhead">' + cover(x, 'big') + '<div class="binfo">' + series + '<h1>' + esc(x.title) + '</h1>' +
      '<p class="by">' + esc(x.author || '') + (x.narrator ? ' <span>read by ' + esc(x.narrator) + '</span>' : '') + '</p><div class="facts">' + facts + '</div>' +
      '<div class="btns">' + (mayPlay ? listenBtn(x, word) : '') + '<span data-dl>' + downloadBtn(x) + '</span></div>' + (mayPlay ? '' : '<p class="under-btn">' + esc(standing(x)) + '.</p>') +
      '<div class="row-actions">' + window.Catfin.stars(x.id, x.rating) + '<button class="iconbtn" data-bm="more" aria-label="More">' + I('more') + '</button></div></div></section>';
    if (x.summary) h += '<p class="blurb" data-more>' + esc(x.summary).replace(/\n\n+/g, '<br><br>') + '</p>';
    if (x.chapters.length > 1) {
      h += '<section class="map"><h2>' + (x.started ? 'Where you are' : 'The chapters') + '</h2>' + land(x) + '<div class="mapline" data-mapline></div></section>';
      const many = x.chapters.length > 10 && !allChapters;
      const from = many ? Math.max(0, Math.min(here - 1, x.chapters.length - 5)) : 0, to = many ? from + 5 : x.chapters.length;
      h += '<ul class="chaps">' + x.chapters.slice(from, to).map((c, k) => chapterRow(x, c, from + k, t)).join('') + '</ul>' +
        (many ? '<button class="act" data-bm="all">' + I('list') + '<span>All ' + x.chapters.length + ' chapters</span></button>' : '');
    }
    if (x.bookmarks.length) h += '<h2>Bookmarks</h2><ul class="chaps marks">' + x.bookmarks.map((m) => markRow(x, m)).join('') + '</ul>';
    h += '</div>';
    const others = (x.others || []).filter((o) => o.id !== x.id);
    if (others.length) h += shelf('More of ' + x.series.name, others, true);
    window.Catfin.draw(h);
    window.Catfin.paint(view);
    fillLand(view, x, t, picked);
    mapLine();
  }
  function chapterRow(x, c, i, t) {
    const here = x.started && i === chapterAt(x, t), done = (x.watched && !x.started) || c.end <= t + 1;
    const p = Math.round((100 * (t - c.start)) / (c.end - c.start || 1));
    return '<li class="' + (here ? 'here' : done ? 'past' : '') + '"><a href="#/listen/' + x.id + '" data-listen="' + x.id + '" data-at="' + (here ? '' : c.start) + '">' +
      '<span class="n">' + (here ? window.Catfin.ring(p) : done ? I('check') : c.n || '') + '</span><span class="t">' + esc(nameOf(c)) + '</span><span class="d">' + (here ? hm(c.end - t) + ' left' : clock(c.end - c.start)) + '</span></a></li>';
  }
  function markRow(x, m) {
    const c = x.chapters[chapterAt(x, m.position)];
    return '<li><a href="#/listen/' + x.id + '" data-listen="' + x.id + '" data-at="' + m.position + '"><span class="n">' + I('bookmark') + '</span><span class="t">' + esc(m.note || nameOf(c)) +
      '<small>' + esc((m.note ? nameOf(c) + ' · ' : '') + clock(m.position - c.start) + ' in') + '</small></span></a>' +
      '<button class="iconbtn" data-mark="' + m.id + '" aria-label="Change this bookmark">' + I('more') + '</button></li>';
  }
  function mapLine() {
    const box = $('[data-mapline]', view), x = shown;
    if (!box) return;
    const t = x.position, i = picked === undefined ? chapterAt(x, t) : picked, c = x.chapters[i];
    const own = picked === undefined || (x.started && i === chapterAt(x, t));
    box.innerHTML = own && x.started ? '<span><b>' + esc(nameOf(c)) + '</b>' + share(x) + '% of the book</span><span>' + hm((x.duration - t) / set.speed) + ' left' + (set.speed !== 1 ? ' at ' + set.speed + '×' : '') + '</span>'
      : picked === undefined ? '<span>' + window.Catfin.plural(x.chapters.length, 'chapter') + (x.watched ? ', all listened to' : '') + '. Tap one to see it.</span>'
        : '<span><b>' + esc(nameOf(c)) + '</b>' + esc([c.title ? numbered(c) : '', hm(c.end - c.start)].filter(Boolean).join(' · ')) + '</span><a class="act" href="#/listen/' + x.id + '" data-listen="' + x.id + '" data-at="' + c.start + '">' + I('play') + '<span>From here</span></a>';
  }
  function bookMenu(x) {
    const d = window.Offline.byItem(x.id), rows = [], T = window.Catfin.THIS;
    if (d && d.state === 'done') rows.push({ icon: 'trash', t: 'Delete the download', s: 'Frees ' + window.Catfin.bytes(d.size) + ' on this ' + T + '. You can still listen over the network.', go: () => window.Catfin.dropDownload(d.fid) });
    else if (d && d.state === 'downloading') rows.push({ icon: 'x', t: 'Stop the download', go: () => window.Catfin.dropDownload(d.fid) });
    else if (x.playable && window.Offline.supported()) rows.push({ icon: 'download', t: 'Download to this ' + T, s: 'To listen without internet. Takes ' + window.Catfin.bytes(x.size) + '.', go: () => window.Catfin.download([x.id]) });
    if (x.started) rows.push({ icon: 'replay', t: 'Start from the beginning', s: 'Your place can be taken back for a moment.', go: () => { location.hash = '#/listen/' + x.id; open(x.id).then(() => jump(0)); } });
    rows.push({ icon: 'check', t: x.watched ? 'Mark as not finished' : 'Mark as finished', s: x.started ? 'Forgets your place in it.' : '', go: () => finish(x) });
    return rows;
  }
  async function finish(x) {
    if (b && b.id === x.id) close(false);
    try { await window.Catfin.post('/api/watched', { item: x.id, watched: !x.watched }); window.Offline.savePosition(x.id, 0, x.duration, !x.watched); } catch (e) { window.Catfin.toast(esc(e instanceof window.Catfin.NoNetwork ? 'No connection.' : e.message)); }
    window.Catfin.route();
  }
  function markMenu(x, id) {
    const m = x.bookmarks.find((k) => k.id === id);
    const redraw = () => { if (shown && shown.id === x.id) shown.bookmarks = x.bookmarks; if (location.hash.startsWith('#/book/')) drawBook(); };
    window.Catfin.sheet('Bookmark', (box, done) => {
      box.innerHTML = '<input class="field" maxlength="200" placeholder="A note, if you like" value="' + esc(m.note || '') + '"><div class="sheet-btns"><button class="btn" data-x>Delete</button><button class="btn main" data-ok>Save</button></div>';
      const save_ = () => { mark(x, { id, position: m.position, note: box.querySelector('input').value.trim() }); done(); redraw(); };
      box.querySelector('[data-ok]').addEventListener('click', save_);
      box.querySelector('input').addEventListener('keydown', (e) => { if (e.key === 'Enter') save_(); });
      box.querySelector('[data-x]').addEventListener('click', () => { mark(x, { id, delete: true }); done(); redraw(); });
    }, nameOf(x.chapters[chapterAt(x, m.position)]) + ', ' + clock(m.position - x.chapters[chapterAt(x, m.position)].start) + ' in');
  }

  // ---------- #/listen/<id>: the player
  async function listen(id) {
    if (opening) await opening;
    if (!b || b.id !== id) await open(id, { play: false });
    if (location.hash !== '#/listen/' + id) return;
    paintTint(b.tint);
    const btn = (what, inside, label, cls = '') => '<button class="' + (cls || 'pbtn') + '" data-l="' + what + '" aria-label="' + label + '">' + inside + '</button>';
    window.Catfin.draw('<div class="listen"><header>' + btn('close', I('down'), 'Close the player') + '<a href="#/book/' + id + '" class="lbook">' + esc(b.title) + '</a>' + btn('more', I('more'), 'More') + '</header>' +
      '<div class="lart">' + cover(b, 'big') + '</div><div class="lmain">' +
      '<div class="lwhat"><span class="lnum"></span><h1></h1></div>' +
      '<div class="seek" data-seek><div class="track"><div class="done"></div><div class="knob"></div><div class="tip"></div></div></div><div class="times"><span class="t0"></span><span class="t1"></span></div>' +
      '<div class="lctl">' + btn('prev', I('prev'), 'Chapter back') + btn('back', '', 'Back') + btn('play', '', 'Play', 'pbtn lplay') + btn('fwd', '', 'Forward') + btn('next', I('next'), 'Next chapter') + '</div>' +
      '<div class="ltools">' + btn('speed', '<b></b><span>Speed</span>', 'Speed', 'ltool') + btn('sleep', I('moon') + '<span></span>', 'Sleep timer', 'ltool') + btn('mark', I('bookmark') + '<span>Bookmark</span>', 'Bookmark this moment', 'ltool') + btn('chapters', I('list') + '<span>Chapters</span>', 'Chapters', 'ltool') + '</div>' +
      '<button class="whole" data-l="chapters" aria-label="Where you are in the book">' + spine(b) + '<span class="wline"><span></span><span></span></span></button>' +
      '<button class="act backto" data-l="undo" hidden>' + I('replay') + '<span></span></button></div></div>');
    wireSeek();
    paint();
  }
  const onListen = () => b && location.hash === '#/listen/' + b.id && $('.listen', view);
  let dragging = null;
  function wireSeek() {
    const s = $('[data-seek]', view);
    const at = (e) => { const r = s.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); };
    s.addEventListener('pointerdown', (e) => { if (!ready) return; s.setPointerCapture(e.pointerId); s.classList.add('drag'); dragging = { i: chapterAt(b, now()), p: at(e) }; paintMoving(); });
    s.addEventListener('pointermove', (e) => { if (dragging) { dragging.p = at(e); paintMoving(); } });
    s.addEventListener('pointerup', () => { if (!dragging) return; const c = b.chapters[dragging.i], t = c.start + dragging.p * (c.end - c.start - 1); dragging = null; s.classList.remove('drag'); jump(t); });
    s.addEventListener('pointercancel', () => { dragging = null; s.classList.remove('drag'); });
  }

  // what moves while it plays
  let chapterShown = -1;
  function paintMoving() {
    if (!b) return;
    const t = now(), i = chapterAt(b, t), c = b.chapters[i];
    if (i !== chapterShown) { chapterShown = i; session(); paint(); return; }
    const line = $('#bookbar .bar i');
    if (line) line.style.width = (100 * t) / length() + '%';
    const root = onListen();
    if (!root) return;
    const p = dragging ? dragging.p : Math.min(1, (t - c.start) / (c.end - c.start || 1)), into = p * (c.end - c.start);
    $('.seek .done', root).style.width = $('.seek .knob', root).style.left = $('.seek .tip', root).style.left = p * 100 + '%';
    $('.seek .tip', root).textContent = clock(into);
    $('.t0', root).textContent = clock(into);
    $('.t1', root).textContent = '-' + clock((c.end - c.start - into) / set.speed);
    fillSpine(root, b, t);
    const w = root.querySelectorAll('.wline > span');
    w[0].textContent = Math.floor((100 * t) / length()) + '% of the book';
    w[1].textContent = hm((length() - t) / set.speed) + ' left' + (set.speed !== 1 ? ' at ' + set.speed + '×' : '');
    const z = $('[data-l=sleep]', root);
    z.classList.toggle('on', !!sleep);
    z.lastChild.textContent = sleep ? clock(sleepLeft()) : 'Sleep timer';
    const back = $('.backto', root), to = backTo();
    back.hidden = !to;
    if (to && back.lastChild.textContent !== to.word) back.innerHTML = I(to.open ? 'play' : 'replay') + '<span>' + esc(to.word) + '</span>';
  }
  // the line under the book: the way back after a jump or a nap, and at the end the next of the series
  const spot = (t) => { const c = b.chapters[chapterAt(b, t)]; return nameOf(c) + ', ' + clock(t - c.start); };
  function backTo() {
    const next = b.next && now() > length() - BOOK_END && (b.others || []).find((x) => x.id === b.next);
    if (next && next.playable) return { open: next.id, word: 'Next: ' + next.title };
    if (Date.now() < early && now() > 60) return { pos: Math.max(0, now() - STEP), early: true, word: 'Still new to you? 5 minutes earlier' };
    if (undo && Date.now() < undo.until) return { pos: undo.pos, word: 'Back to ' + spot(undo.pos) };
    if (dozed && !sleep && dozed.id === b.id && Date.now() - dozed.at < 16 * 36e5 && now() - dozed.from > 60) return { pos: dozedOff(), early: true, word: 'Fell asleep? Back to ' + spot(dozedOff()) };
    return null;
  }
  // everything else: only when something changed
  function paint() {
    paintBar();
    const root = onListen();
    if (root) {
      const i = chapterAt(b, now()), c = b.chapters[i];
      chapterShown = i;
      $('.lnum', root).textContent = c.title && c.n ? 'Chapter ' + c.n : '';
      $('h1', root).textContent = nameOf(c);
      $('[data-l=play]', root).innerHTML = I(el.paused ? 'play' : 'pause');
      $('[data-l=play]', root).setAttribute('aria-label', el.paused ? 'Play' : 'Pause');
      $('[data-l=back]', root).innerHTML = window.icon.step(-set.back);
      $('[data-l=fwd]', root).innerHTML = window.icon.step(set.fwd);
      $('[data-l=speed] b', root).textContent = set.speed + '×';
      root.classList.toggle('paused', el.paused);
    }
    paintMoving();
  }
  function paintBar() {
    const bar = $('#bookbar'), on = !!b && !location.hash.startsWith('#/listen/');
    bar.hidden = !on;
    document.body.classList.toggle('booking', on);
    if (!on) return;
    const c = b.chapters[chapterAt(b, now())];
    if (bar.dataset.id !== b.id) {
      bar.dataset.id = b.id;
      bar.innerHTML = '<div class="bar"><i></i></div><a href="#/listen/' + b.id + '">' + cover(b) + '<span class="grow"><b></b><span></span></span></a><button class="pbtn" data-l="back" aria-label="Back"></button><button class="pbtn" data-l="play"></button><button class="pbtn" data-l="quit" aria-label="Close">' + I('x') + '</button>';
    }
    $('b', bar).textContent = nameOf(c);
    $('.grow span', bar).textContent = b.title;
    $('[data-l=play]', bar).innerHTML = I(el.paused ? 'play' : 'pause');
    $('[data-l=play]', bar).setAttribute('aria-label', el.paused ? 'Play' : 'Pause');
    $('[data-l=back]', bar).innerHTML = window.icon.step(-set.back);
    $('[data-l=quit]', bar).hidden = !el.paused;
  }

  // ---------- the player's sheets
  const choose = (...a) => window.Catfin.choose(...a);
  function speedSheet() {
    window.Catfin.sheet('Speed', (box, done) => {
      const steps = [1, 1.1, 1.2, 1.35, 1.5, 1.75, 2];
      box.innerHTML = '<div class="spd"><button class="btn" data-d="-0.05" aria-label="Slower">−</button><b></b><button class="btn" data-d="0.05" aria-label="Faster">+</button></div>' +
        '<input type="range" min="0.5" max="3" step="0.05" aria-label="Speed"><div class="spds">' + steps.map((v) => '<button class="act" data-v="' + v + '">' + v + '×</button>').join('') + '</div><p></p>';
      const show = () => { box.querySelector('b').textContent = set.speed + '×'; box.querySelector('input').value = set.speed; box.querySelector('p').textContent = b ? hm((length() - now()) / set.speed) + ' left at this speed.' : 'For every book on this ' + window.Catfin.THIS + '.'; };
      box.addEventListener('input', (e) => { speed(Number(e.target.value)); show(); });
      box.addEventListener('click', (e) => { const x = e.target.closest('[data-d], [data-v]'); if (!x) return; speed(x.dataset.v ? Number(x.dataset.v) : set.speed + Number(x.dataset.d)); show(); if (x.dataset.v) done(); });
      show();
    });
  }
  function sleepSheet() {
    const c = b.chapters[chapterAt(b, now())], rows = [];
    if (sleep) {
      rows.push({ t: 'Turn it off', go: () => setSleep(null) });
      if (sleep.end === undefined) rows.push({ t: '10 minutes more', go: () => { if (N) return took(N.moreSleep(600)); sleep.left += 600; el.volume = 1; paint(); } });
    }
    rows.push({ t: 'At the end of this chapter', s: hm((c.end - now()) / set.speed), on: sleep && sleep.len === 'chapter', go: () => setSleep('chapter') });
    const mins = [5, 10, 15, 30, 45, 60, 90];
    if (!mins.includes(set.sleep)) mins.push(set.sleep);  // (your own, last time)
    rows.push({ t: 'Set your own time', go: () => window.Catfin.number('Sleep timer', set.sleep, { min: 1, max: 600, unit: (n) => (n === 1 ? 'minute' : 'minutes') }, setSleep) });
    mins.sort((x, y) => x - y).forEach((m) => rows.push({ t: window.Catfin.plural(m, 'minute'), s: m === set.sleep && !sleep ? 'As last time' : '', on: sleep && sleep.len === m, go: () => setSleep(m) }));
    choose('Sleep timer', rows, sleep ? 'Stops in ' + clock(sleepLeft()) + '.' : 'Gets quieter at the end, then stops. Still awake? ' + (N && set.shake ? 'Shake the phone to start it over.' : 'Play or skip starts it over.'));
  }
  // about where you dozed off: so many minutes of listening after you set the timer; on a shorter timer, where you set it
  function dozedOff() {
    const t = dozed.from + set.awake * 60 * set.speed;
    return t < now() - 60 ? t : dozed.from;
  }
  function goBackTo(t) {  // to before you fell asleep; from there on "5 minutes earlier" as often as it takes
    nap(null);
    jump(t);
    early = Date.now() + UNDO;
    paint();
    if (el.paused) start();
  }
  function napSheet() {
    const { from } = dozed, off = dozedOff(), rows = [], back = (t) => ({ s: hm((now() - t) / set.speed) + ' back · ' + spot(t), go: () => goBackTo(t) });
    if (off > from) rows.push({ t: window.Catfin.plural(set.awake, 'minute') + ' after you set the timer', ...back(off) });
    rows.push({ t: 'Where you set the timer', ...back(from) });
    rows.push({ t: 'Where it stopped', s: spot(now()), go: () => { nap(null); start(); } });
    choose('Where do you want to go on?', rows, 'Last time the sleep timer was on.');
  }
  function chaptersSheet() {
    window.Catfin.sheet(b.title, (box, done) => {
      const t = now(), here = chapterAt(b, t);
      const book = Object.assign({}, b, { position: t, started: true });
      box.innerHTML = '<div class="scroll">' + (b.bookmarks.length ? '<h4>Bookmarks</h4><ul class="chaps marks">' + b.bookmarks.map((m) => markRow(b, m)).join('') + '</ul><h4>Chapters</h4>' : '') +
        '<ul class="chaps">' + b.chapters.map((c, i) => chapterRow(book, c, i, t)).join('') + '</ul></div>';
      box.addEventListener('click', (e) => {
        const m = e.target.closest('[data-mark]'), a = e.target.closest('[data-listen]');
        if (m) done().then(() => markMenu(b, m.dataset.mark)); else if (a) { e.preventDefault(); done(); if (a.dataset.at) jump(Number(a.dataset.at)); if (el.paused) start(); }
      });
      const row = box.querySelectorAll('.chaps:not(.marks) li')[here];
      row.scrollIntoView({ block: 'center' });
    });
  }
  function moreSheet() {
    window.Catfin.menu(b.title, [
      { icon: 'book', t: 'The book’s page', s: 'Description, chapters, bookmarks, download.', go: () => { location.hash = '#/book/' + b.id; } },
      { icon: 'sliders', t: 'Audiobook settings', s: 'The skip buttons, speed, pauses and the sleep timer.', go: () => window.Catfin.sheet('Audiobook settings', (box, done) => {
        box.innerHTML = '<div class="scroll">' + settings() + '</div>';
        wireSettings(box, done);
      }) },
    ]);
  }

  // ---------- the settings: one list, in Settings and in the player
  // a switch with a number of its own: `on` is the key of the number
  const own = (r, on, min, max, unit, word) => (OLD ? Object.assign(r, { s: 'Update the app to set your own time.' })
    : Object.assign(r, { on, num: { min, max, unit: (n) => (n === 1 ? unit : unit + 's') }, word: (v) => word(window.Catfin.plural(v, unit)) }));
  const ROWS = [
    { key: 'back', t: 'Back button', num: { min: 1, max: 600, unit: (n) => (n === 1 ? 'second' : 'seconds') }, word: (v) => window.Catfin.plural(v, 'second') },
    { key: 'fwd', t: 'Forward button', num: { min: 1, max: 600, unit: (n) => (n === 1 ? 'second' : 'seconds') }, word: (v) => window.Catfin.plural(v, 'second') },
    { key: 'speed', t: 'Speed', word: (v) => v + '×', go: () => speedSheet() },
    own({ key: 'soft', t: 'Step back after a pause', s: 'All of it after a day, half after an hour, a little after a minute.' }, 'softSec', 1, 300, 'second', (w) => 'Up to ' + w),
    { key: 'fade', g: 1, t: 'Gets quieter', s: 'Less and less over the last minutes.', num: { min: 1, max: 60, unit: (n) => (n === 1 ? 'minute' : 'minutes') }, word: (v) => window.Catfin.plural(v, 'minute') },
    ...(N ? [own({ key: 'shake', g: 1, t: 'Shake to start it over', s: 'Also with the screen off, and this long after it stopped: ten minutes at most, then Android puts the app to sleep.' }, 'shakeMin', 1, 10, 'minute', (w) => w)] : []),
    own({ key: 'again', g: 1, t: 'Play starts it over', s: 'When you press it this soon after the timer stopped.' }, 'againMin', 1, 240, 'minute', (w) => 'Within ' + w),
    { key: 'ask', g: 1, t: 'Ask where to go on', s: 'The next time you play.' },
    { key: 'awake', g: 1, t: 'You fall asleep after', s: 'Counted from setting the timer: the first spot it offers.', num: { min: 1, max: 240, unit: (n) => (n === 1 ? 'minute' : 'minutes') }, word: (v) => window.Catfin.plural(v, 'minute') },
  ];
  const rowsHtml = (g) => ROWS.filter((r) => (r.g || 0) === g).map((r) => window.Catfin.setRow('data-bs="' + r.key + '"', r.t, r.s, !r.word ? set[r.key] : r.on && !set[r.key] ? 'Off' : r.word(set[r.on || r.key]))).join('');
  const settings = () => '<div class="sets bset" data-g="0">' + rowsHtml(0) + '</div><h2>Sleep timer</h2><div class="sets bset" data-g="1">' + rowsHtml(1) + '</div>';
  function drawSettings() { document.querySelectorAll('.bset').forEach((n) => { n.innerHTML = rowsHtml(Number(n.dataset.g)); }); }
  function wireSettings(root, close) {  // `close`: the sheet it sits in, put away before the next one opens
    root.querySelectorAll('.bset').forEach((n) => n.addEventListener('click', async (e) => {
      const x = e.target.closest('[data-bs]'), r = x && ROWS.find((k) => k.key === x.dataset.bs);
      if (!r) return;
      if (!r.word) return keep({ [r.key]: !set[r.key] });
      if (close) await close();
      if (r.go) return r.go();
      if (r.on) return window.Catfin.number(r.t, set[r.key] && set[r.on], Object.assign({ or: set[r.on] }, r.num), (v) => { keep(v ? { [r.key]: true, [r.on]: v } : { [r.key]: false }); paint(); }, r.s, [[false, 'Off']]);
      window.Catfin.number(r.t, set[r.key], r.num, (v) => { keep({ [r.key]: v }); paint(); }, r.s);
    }));
  }
  function addMark() {
    const t = now(), c = b.chapters[chapterAt(b, t)], op = mark(b, { id: newId(), position: t, note: '', made_at: Date.now() / 1000 });
    const box = window.Catfin.toast('Bookmarked at ' + clock(t - c.start) + ' <button>Add a note</button>', 5000);
    box.querySelector('button').addEventListener('click', () => { window.Catfin.hideToast(); markMenu(b, op.id); });
  }

  // ---------- taps
  const DO = { play: toggle, back: () => skip(-set.back), fwd: () => skip(set.fwd), prev: () => chapter(-1), next: () => chapter(1), speed: speedSheet, sleep: sleepSheet, mark: addMark,
    chapters: chaptersSheet, more: moreSheet, close: () => window.Catfin.goBack('#/books'), quit: close,
    undo: () => { const to = backTo(); if (!to) return; if (to.open) { open(to.open).catch(() => {}); location.hash = '#/listen/' + to.open; return; } if (to.early) goBackTo(to.pos); else { undo = null; nap(null); jump(to.pos, false); if (el.paused) start(); } } };
  document.addEventListener('click', (e) => {
    if (e.target.closest('.sheet-wrap')) return;
    const l = e.target.closest('[data-l]');
    if (l && b) { e.preventDefault(); DO[l.dataset.l](); return; }
    const a = e.target.closest('[data-listen]');
    if (a) {  // the link goes to the player by itself; the sound starts here, inside the tap
      open(a.dataset.listen, { at: a.dataset.at ? Number(a.dataset.at) : null }).catch((x) => { window.Catfin.toast(esc(x instanceof window.Catfin.NoNetwork ? 'No connection to ' + window.Catfin.host() + '.' : x.message)); });
      return;
    }
    if (!shown || !location.hash.startsWith('#/book/')) return;
    const col = e.target.closest('[data-col]'), bm = e.target.closest('[data-bm]'), mk = e.target.closest('[data-mark]');
    if (col) { picked = picked === Number(col.dataset.col) ? undefined : Number(col.dataset.col); fillLand(view, shown, shown.position, picked); mapLine(); }
    if (bm && bm.dataset.bm === 'all') { allChapters = true; drawBook(); }
    if (bm && bm.dataset.bm === 'more') window.Catfin.menu(shown.title, bookMenu(shown));
    if (mk) markMenu(shown, mk.dataset.mark);
  });
  document.addEventListener('keydown', (e) => {
    if (!onListen() || e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|TEXTAREA)$/.test(e.target.tagName) || $('.sheet-wrap')) return;
    const k = { ' ': 'play', k: 'play', ArrowLeft: 'back', ArrowRight: 'fwd', PageUp: 'prev', PageDown: 'next', b: 'mark' }[e.key];
    if (k) { e.preventDefault(); DO[k](); }
  });

  // a download on its way: only its button moves
  function repaintDownload() {
    const box = $('[data-dl]', view);
    if (box && shown) box.innerHTML = downloadBtn(shown);
  }
  // the page changed: the room's colour only in the room, the small bar only outside the player
  function moved(inRoom) {
    document.body.classList.toggle('room', inRoom);
    bars();
    paintBar();
  }

  // the app's player may have played on without a page: take up what is open, and where every book is by now
  function wake() {
    if (!N) return;
    for (const [id, [pos, dur]] of Object.entries(N.places())) window.Offline.savePosition(id, pos, dur, pos >= dur - BOOK_END);
    N.listen(took);
    took(N.settings(set));
  }

  return { wake, settings, wireSettings, page, bookPage, listen, pause, moved, repaintDownload, sendMarks, _el: el };
})();
