// Catfin's app: one page, hash routes (#/, #/series, #/movies, #/show/<id>, #/film/<id>, #/play/<id>, #/drive, #/downloads, #/about;
// and the audiobooks' #/books, #/book/<id>, #/listen/<id>: books.js).
// Three places a video can be: on the drive (the shelf, remembered while it is unplugged), on the server ("ready",
// after "Get ready": it streams anywhere) and on this phone (downloaded, plays without the network). The person only
// sees ready or not, and downloaded or not. Pictures and ratings come from
// the server (catfin_meta.py fetched them); a frame from where you stopped comes from /thumb.
'use strict';

const view = document.getElementById('view');
const $ = (sel, root = document) => root.querySelector(sel);
let driveOn = false;  // is the drive plugged into the server (from the last answer that said)
// what the app calls the server: server_name in its config, remembered for the next start
let HOST = 'the server';
try { HOST = localStorage.getItem('catfin.host') || HOST; } catch (_) { /* no storage */ }

// ---------- helpers
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function clock(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0');
}
function minutes(sec) {
  if (!sec) return '';
  const m = Math.round(sec / 60);
  return m >= 60 ? Math.floor(m / 60) + ' h' + (m % 60 ? ' ' + (m % 60) + ' min' : '') : m + ' min';
}
function left(item) {
  const s = (item.duration || 0) - (item.position || 0);
  return s > 60 ? minutes(s) + ' left' : 'almost done';
}
function bytes(n) {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(i > 2 ? 1 : 0) + ' ' + u[i];
}
function pct(item) { return item.duration ? Math.min(100, Math.round((100 * (item.position || 0)) / item.duration)) : 0; }
function epLabel(it) { return 'S' + it.season + ' E' + it.episode; }
function device() {
  const ua = navigator.userAgent;
  if (/OculusBrowser|Quest/i.test(ua)) return 'VR headset';
  if (/Android|iPhone/i.test(ua)) return 'Phone';
  if (/Linux/i.test(ua) && !/Windows/i.test(ua)) return 'Linux';
  return 'Desktop';
}
const I = (name, cls) => window.icon(name, cls);

class NoNetwork extends Error {}
// (a network that takes the question and never answers, as bad Wi-Fi does, counts as none after `ms`)
async function get(url, ms = 12000) {
  let r;
  try {
    r = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(ms) });
    if (r.ok) return await r.json();
  } catch (e) { throw new NoNetwork('offline'); }
  throw new Error(r.status === 403 ? 'Not allowed: Catfin is for its owner, over Tailscale.' : 'Error ' + r.status);
}
// For what plays from this device anyway: the server gets a moment to answer, then it goes on as without a network.
// `late` is given an answer that comes after that.
function soon(answer, late, ms = 2500) {
  return new Promise((ok, no) => {
    let over = false;
    const t = setTimeout(() => { over = true; no(new NoNetwork('slow')); }, ms);
    answer.then((r) => { clearTimeout(t); if (over) late(r); else ok(r); }, (e) => { clearTimeout(t); no(e); });
  });
}
// The same for a page: an answer that comes after you have gone on to another page is not drawn over it
async function load(url) {
  const at = location.hash, r = await get(url);
  if (location.hash !== at) throw new Error('left');
  return r;
}
async function post(url, body, keepalive = false) {
  let r;
  try {
    r = await fetch(url, { method: 'POST', keepalive, cache: 'no-store', signal: AbortSignal.timeout(30000), headers: { 'Content-Type': 'application/json', 'X-Catfin': '1' }, body: JSON.stringify(body) });
  } catch (e) { throw new NoNetwork('offline'); }
  if (!r.ok) throw new Error('Error ' + r.status);
  return r.json();
}

let toastTimer;
function toast(html, ms = 3500) {
  const t = document.getElementById('toast');
  t.innerHTML = html;
  t.hidden = false;
  clearTimeout(toastTimer);
  if (ms) toastTimer = setTimeout(() => { t.hidden = true; }, ms);
  return t;
}
function hideToast() { document.getElementById('toast').hidden = true; }

// ---------- the back button closes what lies over the page (a sheet, the player's panel, Select mode) before it leaves it
// Each such layer is a step of its own in the history, at the same address. layer(close) opens one: going back calls
// close(). What it returns is for closing it any other way: it takes the step out again, and is done once that has
// happened (only then may the next thing change the address or open another layer).
const layers = [];
let landing = null, landed = null;  // a step back of our own, on its way
function stepOut() {
  landing = new Promise((r) => { landed = r; });
  history.back();
  return landing;
}
function layer(close) {
  const me = { close, pushed: false };
  layers.push(me);
  const push = () => { if (layers.includes(me)) { history.pushState({ layer: true }, ''); me.pushed = true; } };
  if (landing) landing.then(push); else push();
  me.leave = () => {
    const i = layers.indexOf(me);
    if (i < 0) return landing || Promise.resolve();
    layers.splice(i, 1);
    if (!me.pushed) return landing || Promise.resolve();
    return landing ? landing.then(stepOut) : stepOut();
  };
  return me.leave;
}
async function closeLayers() {
  while (layers.length) { const me = layers[layers.length - 1]; me.close(); await me.leave(); }
  if (landing) await landing;
}
window.addEventListener('popstate', (e) => {
  if (landed) { const done = landed; landed = landing = null; done(); }
  else if (layers.length) layers.pop().close();
  else if (e.state && e.state.layer) history.back();  // (the step of a layer that is long closed: nothing to see there)
});

// Catfin's own question box (the browser's confirm() looked foreign): a sheet from the bottom on a phone, a card on a
// computer. ask({title, text, ok, danger}) resolves true or false; Escape or a tap outside is "no".
function ask({ title, text, ok = 'OK', cancel = 'Cancel', danger = false }) {
  return new Promise((resolve) => {
    const wrap = document.createElement('div');
    wrap.className = 'sheet-wrap';
    wrap.innerHTML = '<div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-t"><h3 id="sheet-t">' + esc(title) + '</h3>' +
      (text ? '<p>' + esc(text) + '</p>' : '') + '<div class="sheet-btns"><button class="btn" data-a="no">' + esc(cancel) + '</button>' +
      '<button class="btn ' + (danger ? 'danger' : 'main') + '" data-a="yes">' + esc(ok) + '</button></div></div>';
    const hide = () => {
      document.removeEventListener('keydown', key, true);
      wrap.classList.add('out');
      setTimeout(() => wrap.remove(), 180);
    };
    const leave = layer(() => { hide(); resolve(false); });
    const done = (v) => { hide(); leave().then(() => resolve(v)); };
    const key = (e) => { if (e.key === 'Escape') { e.stopPropagation(); done(false); } if (e.key === 'Enter') { e.stopPropagation(); done(true); } };
    wrap.addEventListener('click', (e) => {
      e.stopPropagation();
      const b = e.target.closest('[data-a]');
      if (b) done(b.dataset.a === 'yes');
      else if (!e.target.closest('.sheet')) done(false);
    });
    document.addEventListener('keydown', key, true);
    document.body.appendChild(wrap);
    wrap.querySelector('[data-a="yes"]').focus();
  });
}

// The same box with something else in it: build(box, close) fills it. Resolves what close() was given, null when left;
// close() itself is done once the next box may open.
function sheet(title, build, sub = '') {
  return new Promise((resolve) => {
    const wrap = document.createElement('div');
    wrap.className = 'sheet-wrap';
    wrap.innerHTML = '<div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-t"><h3 id="sheet-t">' + esc(title) + '</h3>' +
      (sub ? '<p>' + esc(sub) + '</p>' : '') + '<div class="sheet-box"></div></div>';
    const hide = () => {
      document.removeEventListener('keydown', key, true);
      wrap.classList.add('out');
      setTimeout(() => wrap.remove(), 180);
    };
    const leave = layer(() => { hide(); resolve(null); });
    const close = (v) => { hide(); return leave().then(() => resolve(v)); };
    const key = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(null); } };
    document.addEventListener('keydown', key, true);
    wrap.addEventListener('click', (e) => { e.stopPropagation(); if (e.target === wrap) close(null); });
    document.body.appendChild(wrap);
    build(wrap.querySelector('.sheet-box'), close);
  });
}
// A list of things to do, each with a line that explains it: rows of { icon, t, s, go }
async function menu(title, rows, sub) {
  const go = await sheet(title, (box, close) => {
    box.innerHTML = '<ul class="choices">' + rows.map((r, i) => '<li><button data-i="' + i + '"><span>' + I(r.icon) + '</span><span>' + esc(r.t) +
      (r.s ? '<small>' + esc(r.s) + '</small>' : '') + '</span></button></li>').join('') + '</ul>';
    box.querySelectorAll('[data-i]').forEach((b) => b.addEventListener('click', () => close(rows[b.dataset.i].go)));
  }, sub);
  if (go) go();
}
// One out of a list, the chosen one ticked: rows of { t, s, on, go }
async function choose(title, rows, sub) {
  const go = await sheet(title, (box, close) => {
    box.innerHTML = '<ul class="choices plain">' + rows.map((r, i) => '<li><button data-i="' + i + '" class="' + (r.on ? 'on' : '') + '"><span>' + esc(r.t) + (r.s ? '<small>' + esc(r.s) + '</small>' : '') + '</span>' + I('check') + '</button></li>').join('') + '</ul>';
    box.querySelectorAll('[data-i]').forEach((x) => x.addEventListener('click', () => close(rows[x.dataset.i].go)));
  }, sub);
  if (go) go();
}
// A number of your own: − and +, or typed. `n`: { min, max, unit(value), or: where it starts when the value is one of
// `extras` }; extras: what can be chosen instead of a number, [value, word] each. go(value) when one is chosen.
async function number(title, value, n, go, sub, extras = []) {
  const v = await sheet(title, (box, close) => {
    box.innerHTML = '<div class="spd"><button class="btn" data-d="-1" aria-label="Less">−</button><label class="num"><input type="text" inputmode="numeric" maxlength="4" autocomplete="off" aria-label="' + esc(title) + '"><small></small></label><button class="btn" data-d="1" aria-label="More">+</button></div>' +
      '<div class="sheet-btns"><button class="btn main" data-ok>Save</button></div>' +
      (extras.length ? '<ul class="choices plain">' + extras.map(([x, word], i) => '<li><button data-i="' + i + '" class="' + (x === value ? 'on' : '') + '"><span>' + esc(word) + '</span>' + I('check') + '</button></li>').join('') + '</ul>' : '');
    const field = box.querySelector('input');
    const is = () => Math.max(n.min, Math.min(n.max, parseInt(field.value, 10) || n.min));
    const unit = () => { box.querySelector('.num small').textContent = n.unit(is()); };
    field.value = extras.some(([x]) => x === value) ? n.or : value;
    unit();
    field.addEventListener('focus', () => field.select());
    field.addEventListener('input', () => { field.value = field.value.replace(/[^0-9]/g, ''); unit(); });
    field.addEventListener('change', () => { field.value = is(); unit(); });  // (out of range: the nearest that goes)
    field.addEventListener('keydown', (e) => { if (e.key === 'Enter') close(is()); });
    box.addEventListener('click', (e) => {
      const b = e.target.closest('button');
      if (!b) return;
      if (b.dataset.d) { field.value = is() + Number(b.dataset.d); field.value = is(); unit(); } else close(b.dataset.i ? extras[b.dataset.i][0] : is());
    });
  }, sub);
  if (v !== null) go(v);
}
// A line in Settings: what it is, and its value (a tap opens the choices) or a switch. `attr` says which one it is.
const setRow = (attr, t, s, val) => '<button class="switchrow" ' + attr + (typeof val === 'boolean' ? ' role="switch" aria-checked="' + val + '"' : '') + '><span class="grow"><b>' + esc(t) + '</b>' + (s ? '<small>' + esc(s) + '</small>' : '') + '</span>' +
  (typeof val === 'boolean' ? '<i class="switch"></i>' : '<span class="val">' + esc(val) + '</span>') + '</button>';

// ---------- pictures
const img = (src, alt = '') => src ? '<img src="' + esc(src) + '" alt="' + esc(alt) + '" loading="lazy" decoding="async">' : '';
function stillOf(e) {
  if (e.art && e.art.still) return e.art.still;
  if (e.file_id && e.duration) return '/thumb/' + e.file_id + '/' + Math.round(e.duration * 0.12 / 10) * 10 + '.jpg';
  return null;
}
function whereYouStopped(c) {
  if (c.file_id && c.position > 30) return '/thumb/' + c.file_id + '/' + Math.floor(c.position / 10) * 10 + '.jpg';
  return stillOf(c) || (c.show && c.show.art.backdrop) || (c.art && c.art.backdrop) || null;
}
// a picture fades in when it has arrived (the CSP allows no inline handlers, so one listener catches them all)
document.addEventListener('load', (e) => { if (e.target.tagName === 'IMG') e.target.classList.add('in'); }, true);

// The pictures on a title's own page: a row to swipe through; a tap opens them over the whole screen (`shots()` wires it)
const shotRow = (d) => (d.pictures || []).length ? '<section class="shelf"><h2>Pictures</h2><div class="strip">' + d.pictures.map((p, i) =>
  '<button class="shot" data-shot="' + i + '" aria-label="Picture ' + (i + 1) + ' of ' + d.pictures.length + '">' + img(p) + '</button>').join('') + '</div></section>' : '';
function shots(d) {
  view.querySelectorAll('[data-shot]').forEach((b) => b.addEventListener('click', () => gallery(d.pictures, Number(b.dataset.shot))));
}
function gallery(list, at) {
  const wrap = document.createElement('div');
  wrap.className = 'sheet-wrap gallery';
  wrap.innerHTML = '<div class="reel" role="dialog" aria-modal="true" aria-label="Pictures">' + list.map((p) => '<div>' + img(p) + '</div>').join('') + '</div>' +
    '<span class="count"></span><button class="iconbtn close" data-a="close" aria-label="Close">' + I('x') + '</button>' +
    (list.length > 1 ? '<button class="iconbtn prev" data-a="-1" aria-label="Previous picture">' + I('back') + '</button><button class="iconbtn next" data-a="1" aria-label="Next picture">' + I('go') + '</button>' : '');
  const reel = wrap.firstChild, now = () => Math.round(reel.scrollLeft / (reel.clientWidth || 1));
  const count = () => { wrap.querySelector('.count').textContent = Math.min(now() + 1, list.length) + ' / ' + list.length; };
  const step = (n) => reel.scrollTo({ left: Math.max(0, Math.min(list.length - 1, now() + n)) * reel.clientWidth, behavior: 'smooth' });
  const key = (e) => {
    if (e.key === 'Escape') done(); else if (e.key === 'ArrowLeft') step(-1); else if (e.key === 'ArrowRight') step(1); else return;
    e.preventDefault(); e.stopPropagation();
  };
  const hide = () => { document.removeEventListener('keydown', key, true); wrap.classList.add('out'); setTimeout(() => wrap.remove(), 180); };
  const leave = layer(hide);
  const done = () => { hide(); leave(); };
  wrap.addEventListener('click', (e) => {
    e.stopPropagation();
    const b = e.target.closest('[data-a]');
    if (b && b.dataset.a !== 'close') step(Number(b.dataset.a)); else if (b || e.target.tagName !== 'IMG') done();
  });
  reel.addEventListener('scroll', count, { passive: true });
  document.addEventListener('keydown', key, true);
  document.body.appendChild(wrap);
  reel.scrollLeft = at * reel.clientWidth;
  count();
  wrap.querySelector('.close').focus({ preventScroll: true });
}

// ---------- small pieces
function bar(p) { return p > 0 ? '<div class="bar"><i data-w="' + p + '"></i></div>' : ''; }
// under a preview: how far it was watched. Watched to the end is a quiet full line, unless it is being watched again.
function seen(e) {
  const p = pct(e), again = e.watched && e.position > 30 && p < 90;
  if (e.watched && !again) return '<div class="bar seen done"><i data-w="100"></i></div>';
  return '<div class="bar seen' + (p > 0 ? '' : ' none') + '"><i data-w="' + p + '"></i></div>';
}
function paint(root) {
  root.querySelectorAll('.bar > i[data-w]').forEach((i) => { i.style.width = i.dataset.w + '%'; });
  root.querySelectorAll('.hero .pic img').forEach((i) => { if (i.complete) i.classList.add('in'); });
}
function facts(x, extra = []) {
  const years = x.kind === 'show' && x.first_year ? x.first_year + (x.ended && x.ended !== x.first_year ? '–' + x.ended : x.ended ? '' : '–') : x.year || x.first_year;
  const parts = [years, ...extra, (x.genres || []).slice(0, 3).join(', ')].filter(Boolean).map((p) => '<span>' + esc(p) + '</span>');
  if (x.imdb) parts.push('<span class="chip imdb"><b>IMDb</b>' + x.imdb.toFixed(1) + '</span>');
  if (x.rt) parts.push('<span class="chip rt"><b>RT</b>' + esc(x.rt) + '</span>');
  return parts.length ? '<div class="facts">' + parts.join('') + '</div>' : '';
}
function stars(id, rating) {
  let h = '<span class="stars" data-rate="' + id + '" role="group" aria-label="Your rating"><span class="stars-label">Yours</span>';
  for (let i = 1; i <= 5; i++) h += '<button type="button" data-v="' + i * 2 + '" class="' + (rating >= i * 2 ? 'on' : '') + '" aria-label="' + i + ' of 5">' + I('star') + '</button>';
  return h + '</span>';
}
function canDownload(e) { return e.where === 'server' && (e.status === 'ok' || e.status === 'converted') && window.Offline.supported(); }
// not ready on the server yet, but it will be: "Download" then brings it over first and downloads it once it's ready
function phoneLater(e) {
  if (!window.Offline.supported() || window.Offline.byItem(e.id) || window.Offline.wanted(e.id)) return false;
  return ['drive', 'failed', 'queued', 'copying'].includes(e.where) || (e.where === 'server' && ['new', 'needs_convert', 'converting'].includes(e.status));
}
// one tap, whatever the state: download now if the server has it ready, else get it onto the server and download it after
async function toPhone(id) {
  const it = await get('/api/item/' + id);
  if (it.where === 'server' && it.file && ['ok', 'converted'].includes(it.file.status)) { await window.Offline.start(id); return 'now'; }
  if (it.where === 'gone') throw new Error('This isn’t on the drive any more.');
  if (it.where === 'drive' || it.where === 'failed') await post('/api/get', { item: id });
  window.Offline.want(id);
  return 'later';
}
function onPhone(id) { return window.Offline.ready(id); }
function playable(x) { return (x.where === 'server' && x.playable) || !!onPhone(x.id); }

// ---------- ready or not: the one idea the buttons use
// What is in the collection is either ready to watch or not yet. "Get ready" makes it so (a copy from the drive, then
// the last steps), "Download" puts it on this device too, "Free up space" takes the ready copy away again.
const PREPARING = ['new', 'needs_convert', 'converting'];
const THIS = { Phone: 'phone', 'VR headset': 'headset' }[device()] || 'computer';
let driveRate = 0;                 // bytes a second the last copies from the drive managed (from the last answer)
const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
// which seasons are here: "3 seasons", but a later one on its own by its number ("1 season" reads as the first)
const seasonsHere = (list) => (list.length === 1 && list[0] !== 1 ? 'Season ' + list[0] : plural(list.length, 'season'));
function waitFor(size) {           // how long getting this ready takes, "about 5 min"
  if (!size || !driveRate) return '';
  const m = Math.ceil(size / driveRate / 60) + 1;
  return 'about ' + (m < 60 ? m + ' min' : m < 90 ? 'an hour' : Math.round(m / 60) + ' hours');
}
function preparing(e) {            // on its way to being ready: { word, p }, else null
  if (e.where === 'queued') return { word: driveOn ? 'Next in line' : 'Waiting for the drive', p: 0 };
  if (e.where === 'copying') { const p = e.copy && e.copy.size ? Math.floor((100 * e.copy.done) / e.copy.size) : 0; return { word: 'Getting ready ' + p + '%', p }; }
  if (e.where === 'server' && !e.playable && PREPARING.includes(e.status)) return { word: 'Almost ready', p: 100 };
  return null;
}
const notReady = (e) => e.where === 'drive' || e.where === 'failed';
// a small circle that fills (red, as everywhere progress is shown)
function ring(p) {
  return '<svg class="i ring" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><circle class="p" cx="12" cy="12" r="8.5" pathLength="100" stroke-dasharray="' + p + ' 100" transform="rotate(-90 12 12)"/></svg>';
}
// the one next step of an episode, as words: get it ready, see how far it is, download it
function step(e) {
  const b = (attr, ic, word, cls = '') => '<button class="act' + cls + '" ' + attr + '>' + ic + '<span>' + word + '</span></button>';
  const coming = preparing(e);
  if (coming) return b('data-menu="' + e.id + '" data-busy="' + e.id + '"', ring(coming.p), coming.word);
  const d = window.Offline.byItem(e.id);
  const run = d && window.Offline.progress(d.fid);
  if (d && d.state === 'done') return b('data-menu="' + e.id + '"', I('phone'), 'On this ' + THIS, ' have');
  if (d && d.state === 'downloading') { const p = run && run.total ? Math.floor((100 * run.done) / run.total) : 0; return b('data-menu="' + e.id + '"', ring(p), 'Downloading ' + p + '%'); }
  if (e.where === 'gone') return '<span class="state gone">Not on the drive</span>';
  if (e.where === 'failed') return b('data-get="' + e.id + '"', I('ready'), 'Try again');
  if (e.where === 'drive') return b('data-get="' + e.id + '"', I('ready'), 'Get ready');
  return canDownload(e) ? b('data-phone="' + e.id + '"', I('download'), 'Download') : '';
}
function tick(e) {
  return '<button class="iconbtn' + (e.watched ? ' on' : '') + '" data-watch="' + e.id + '" aria-pressed="' + !!e.watched + '" title="Watched" aria-label="Watched">' + I('check') + '</button>';
}
function dots(id) { return '<button class="iconbtn" data-menu="' + id + '" aria-label="More">' + I('more') + '</button>'; }
// everything that can be done with one, each with a line that says what it does
function menuRows(e) {
  const size = bytes(e.size), rows = [];
  const d = window.Offline.byItem(e.id), wanted = window.Offline.wanted(e.id), coming = preparing(e);
  if (notReady(e)) {
    rows.push({ icon: 'ready', t: 'Get ready to watch', go: () => getReady(e.id),
      s: (driveOn ? (waitFor(e.size) ? 'Takes ' + waitFor(e.size) + '.' : 'Takes a few minutes.') : 'Starts once the drive is plugged in.') + ' Then it plays on all your devices.' });
  }
  if (e.where === 'queued' || e.where === 'copying') rows.push({ icon: 'x', t: 'Stop getting it ready', s: 'You can start it again any time.', go: () => stopReady(e.id) });
  if (d && d.state === 'done') rows.push({ icon: 'trash', t: 'Delete the download', s: 'Frees ' + bytes(d.size) + ' on this ' + THIS + '. You can still stream it.', go: () => dropDownload(d.fid) });
  else if (d && d.state === 'downloading') rows.push({ icon: 'x', t: 'Stop the download', go: () => dropDownload(d.fid) });
  else if (wanted) rows.push({ icon: 'x', t: 'Don’t download it', s: 'It downloads to this ' + THIS + ' as soon as it’s ready.', go: () => { window.Offline.unwant(e.id); route(); } });
  else if (canDownload(e)) rows.push({ icon: 'download', t: 'Download to this ' + THIS, s: 'To watch without internet. Takes ' + size + '.', go: () => download([e.id]) });
  else if (phoneLater(e)) rows.push({ icon: 'download', t: 'Download to this ' + THIS, s: 'To watch without internet. ' + (coming ? 'Starts by itself once it’s ready.' : 'It gets ready first, then downloads by itself.') + (size ? ' Takes ' + size + '.' : ''), go: () => download([e.id]) });
  rows.push({ icon: 'check', t: e.watched ? 'Mark as not watched' : 'Mark as watched', go: () => act(() => post('/api/watched', { item: e.id, watched: !e.watched })) });
  if (e.where === 'server') rows.push({ icon: 'trash', t: 'Free up space', s: 'Takes the ready copy away (' + size + '). It stays in your collection, and so does your place. You can get it ready again.', go: () => freeUp(e.id) });
  return rows;
}
function trouble(e) { return e.where === 'server' ? { unsupported: 'Can’t play yet', failed: 'Broken file' }[e.status] || '' : e.where === 'failed' ? 'Couldn’t copy it' : ''; }
// Puts a page on the screen. Its look (the books' room has its own fonts and colours) changes together with its
// content, never before; the same page drawn again keeps its rows where they were slid to. True: it was the same page.
let drawn = null, dress = null;
function draw(html) {
  const hash = location.hash || '#/', same = drawn === hash, rows = same && rowsNow();
  if (dress) { dress(); dress = null; }
  view.innerHTML = html;
  drawn = hash;
  if (same) putRows(rows);
  return same;
}
// how far each row is slid, by its heading
const rowsNow = () => Object.fromEntries([...view.querySelectorAll('.shelf')].map((s) => [$('h2', s).textContent, $('.strip', s).scrollLeft]));
function putRows(rows) {
  view.querySelectorAll('.shelf').forEach((s) => { const x = rows[$('h2', s).textContent]; if (x !== undefined) $('.strip', s).scrollLeft = x; });
}
function errorView(e) {
  if (e instanceof NoNetwork && Object.keys(window.Offline.all()).length) return downloads(true);
  draw('<div class="page"><p class="empty">' + esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + ', and nothing downloaded on this device.' : e.message || e) + '</p></div>');
  document.body.classList.remove('listening');  // (the player that couldn't open hides the tabs: back they come)
}
// No connection: the page that was asked for comes by itself once the server answers again
function retry(hash) {
  poll(hash, async () => {
    try { await get('/api/prefs', 6000); } catch (e) { if (e instanceof NoNetwork) return retry(hash); }
    if (!document.querySelector('.sheet-wrap')) route(); else retry(hash);
  }, 5000);
}

// ---------- the big picture
function hero(x, opts) {
  const pic = (x.art && x.art.backdrop) || opts.fallback || null;
  return '<section class="hero' + (opts.small ? ' small' : '') + '"><div class="pic">' + (pic ? '<img src="' + esc(pic) + '" alt="" decoding="async">' : '') + '</div>' +
    '<div class="body fade-in">' + (opts.kicker ? '<div class="kicker">' + esc(opts.kicker) + '</div>' : '') +
    '<h1>' + esc(opts.title || x.title) + '</h1>' + (opts.sub ? '<div class="sub">' + opts.sub + '</div>' : '') + (opts.facts || '') +
    (opts.progress ? '<div class="bar"><i data-w="' + opts.progress + '"></i></div>' : '') +
    (x.summary ? '<p class="sum" data-more>' + esc(x.summary) + '</p>' : '') +
    '<div class="btns">' + (opts.buttons || '') + '</div>' + (opts.after || '') + '</div></section>';
}

// ---------- views
// Catfin opens with Home as it was the last time, at once, and puts the new one in its place when the server has answered
const LAST_HOME = 'catfin.home';
async function home() {
  let old = null;
  if (drawn === null && navigator.onLine) {
    try { old = localStorage.getItem(LAST_HOME); if (old) { drawHome(JSON.parse(old)); topBar(); } } catch (_) { old = null; }
  }
  const d = await load('/api/home'), now = JSON.stringify(d);
  try { localStorage.setItem(LAST_HOME, now); } catch (_) { /* full or blocked */ }
  if (now !== old || $('#slow')) drawHome(d);
}
function drawHome(d) {
  driveOn = d.drive.connected;
  let h = '';
  const hx = d.hero && d.hero.item;
  if (hx && d.hero.from === 'continue') {
    const isEp = hx.kind === 'episode';
    h += hero({ art: isEp ? hx.show.art : hx.art, summary: isEp ? (hx.summary || hx.show.summary) : hx.summary }, {
      kicker: hx.position > 30 ? 'Continue watching' : 'Up next',
      title: isEp ? hx.show.title : hx.title,
      sub: isEp ? esc(epLabel(hx) + (hx.episode_title ? ' · ' + hx.episode_title : '')) + (hx.position > 30 ? ' <span class="dim">· ' + left(hx) + '</span>' : '') : (hx.position > 30 ? '<span class="dim">' + left(hx) + '</span>' : ''),
      progress: hx.position > 30 ? pct(hx) : 0,
      buttons: '<a class="btn main" href="#/play/' + hx.id + '">' + I('play') + (hx.position > 30 ? 'Resume' : 'Play') + '</a>' +
        '<a class="btn" href="#/' + (isEp ? 'show/' + hx.show.id : 'film/' + hx.id) + '">' + I('info') + 'Details</a>',
    });
  } else if (hx) {
    const target = hx.kind === 'show' ? '#/show/' + hx.id : '#/film/' + hx.id;
    h += hero(hx, { facts: facts(hx), buttons: '<a class="btn main" href="' + target + '">' + I('info') + 'Have a look</a>' });
  } else {
    h += '<div class="page"></div>';
  }
  h += driveNote(d.drive);
  if (d.continue.length) {
    h += '<section class="shelf"><h2>Continue watching</h2><div class="strip">';
    for (const c of d.continue) {
      const title = c.kind === 'episode' ? c.show.title : c.title;
      const sub = c.kind === 'episode' ? epLabel(c) + (c.position > 30 ? ' · ' + left(c) : ' · Up next') : (c.position > 30 ? left(c) : '');
      const coming = preparing(c), away = !playable(c);
      h += '<a class="card wide' + (away ? ' away' : '') + '" href="#/' + (away ? c.kind : 'play') + '/' + c.id + '"><div class="img">' + img(whereYouStopped(c), title) +
        (away ? '<span class="badge tag">' + (coming ? coming.word : 'Not ready yet') + '</span>' : '') + '</div>' + seen(c) +
        '<div class="name">' + esc(title) + '</div><div class="meta">' + esc(sub) + '</div></a>';
    }
    h += '</div></section>';
  }
  h += doors(d);
  const shelf = (name, list, past, cls = '', to = '') => list.length ? '<section class="shelf' + cls + '"><h2>' + (to ? '<a href="' + to + '">' + name + I('go') + '</a>' : name) + '</h2><div class="strip">' + list.map((x) => poster(x, past)).join('') + '</div></section>' : '';
  h += shelf('Series', d.shows, false, '', '#/series') + shelf('Movies', d.films, false, '', '#/movies') + shelf('Watched', d.watched, true) +
    shelf('Not finished', d.stopped, true, d.watched.length ? ' sub' : '');
  if (!['shows', 'films', 'watched', 'stopped'].some((k) => d[k].length)) h += '<div class="page"><p class="empty">Nothing here yet. Plug the drive into ' + esc(HOST) + ', and what’s on it shows up here.</p></div>';
  draw(h);
  paint(view);
}

// A title as a card. `past`: it was watched (or stopped partway and deleted), so not being ready is nothing to point out,
// and your rating shows
function poster(x, past) {
  const isShow = x.kind === 'show', gone = x.gone && !onPhone(x.id);
  const away = past ? gone : isShow ? x.on_server === 0 : !playable(x);
  const coming = isShow ? x.busy : preparing(x);
  const meta = gone ? 'Not on the drive' : coming ? (coming.word || 'Getting ready') : away ? 'Not ready yet'
    : isShow ? seasonsHere(x.seasons) : [x.year || x.first_year, x.stereo ? '3D' : ''].filter(Boolean).join(' · ');
  return '<a class="card' + (away ? ' away' : '') + '" href="#/' + x.kind + '/' + x.id + '"><div class="img">' +
    (x.art.poster ? img(x.art.poster, x.title) : '<div class="noart">' + esc(x.title) + '</div>') + '</div>' +
    '<div class="name">' + esc(x.title) + '</div><div class="meta">' +
    (past && x.rating ? '<span class="yours">' + I('star') + x.rating / 2 + '</span>' : '') + esc(meta) + '</div></a>';
}

// ---------- the whole library: all series or all movies on one page, opened from Home (its two big tiles, the rows' headings)
const SHELVES = { series: { kind: 'show', name: 'Series' }, movies: { kind: 'film', name: 'Movies' } };
// everything of one kind that Home knows, also what its Watched and Not finished rows hold
function allOf(d, kind) {
  const past = [...d.watched, ...d.stopped].filter((x) => x.kind === kind).map((x) => ({ ...x, past: true }));
  return [...(kind === 'show' ? d.shows : d.films), ...past];
}
function doors(d) {
  const tiles = Object.entries(SHELVES).map(([page, s]) => {
    const all = allOf(d, s.kind), pic = all.find((x) => x.art.backdrop);
    return all.length ? '<a class="door" href="#/' + page + '">' + (pic ? img(pic.art.backdrop) : '') + '<b>' + s.name + '</b><small>' + all.length + '</small></a>' : '';
  }).join('');
  return tiles && '<div class="doors">' + tiles + '</div>';
}
const byTitle = (a, b) => a.title.replace(/^(the|an?) /i, '').localeCompare(b.title.replace(/^(the|an?) /i, ''), undefined, { numeric: true });
const yearOf = (x) => x.year || x.first_year || 0;
const SORTS = {
  added: ['Recently added', (a, b) => (b.added || 0) - (a.added || 0)],
  title: ['Title', () => 0],       // (equal in any order: by title)
  year: ['Release year', (a, b) => yearOf(b) - yearOf(a)],
  imdb: ['IMDb rating', (a, b) => (b.imdb || 0) - (a.imdb || 0)],
};
const SHOWN = {
  all: ['All', () => true],
  ready: ['Ready to watch', (x) => (x.kind === 'show' ? x.on_server > 0 : playable(x))],
  new: ['Not watched', (x) => (x.kind === 'show' ? x.watched < x.total : !x.watched)],
  watched: ['Watched', (x) => (x.kind === 'show' ? x.watched === x.total : x.watched)],
};
const looking = {};                // by page: what was typed and which ones are shown, while Catfin stays open
const sortKey = (page) => 'catfin.sort.' + page;
function sortOf(page) {
  let s = null;
  try { s = localStorage.getItem(sortKey(page)); } catch (_) { /* no storage */ }
  return SORTS[s] ? s : 'added';
}
async function library(page) {
  const d = await load('/api/home');
  const { kind, name } = SHELVES[page], all = allOf(d, kind), now = looking[page] = looking[page] || { text: '', shown: 'all' };
  driveOn = d.drive.connected;
  draw('<div class="page lib"><h1>' + name + '</h1>' + (all.length ? '<div class="libtools"><label class="find">' + I('search') +
    '<input type="search" placeholder="Search" aria-label="Search ' + name.toLowerCase() + '" autocomplete="off" spellcheck="false" enterkeyhint="search" value="' + esc(now.text) + '"></label>' +
    '<button class="act" data-sort aria-label="Sort"></button></div>' +
    '<div class="seasons">' + Object.entries(SHOWN).map(([k, [word]]) => '<button data-shown="' + k + '">' + word + '</button>').join('') + '</div>' : '') +
    '<div class="grid"></div></div>');
  const fill = () => {
    const want = plain(now.text), test = SHOWN[now.shown][1], order = SORTS[sortOf(page)];
    const list = all.filter((x) => test(x) && plain(x.title).includes(want)).sort((a, b) => order[1](a, b) || byTitle(a, b));
    $('.grid', view).innerHTML = list.map((x) => poster(x, x.past)).join('') ||
      '<p class="empty">' + (all.length ? 'Nothing matches.' : 'Nothing here yet.') + '</p>';
    if (!all.length) return;
    $('[data-sort]', view).innerHTML = I('sort') + '<span>' + order[0] + '</span>';
    view.querySelectorAll('[data-shown]').forEach((b) => { b.classList.toggle('on', b.dataset.shown === now.shown); b.setAttribute('aria-pressed', b.dataset.shown === now.shown); });
  };
  fill();
  if (!all.length) return;
  const field = $('.find input', view);
  field.addEventListener('input', () => { now.text = field.value; fill(); });
  field.addEventListener('keydown', (e) => { if (e.key === 'Enter') field.blur(); });  // (puts the phone's keyboard away)
  view.querySelectorAll('[data-shown]').forEach((b) => b.addEventListener('click', () => { now.shown = b.dataset.shown; fill(); }));
  $('[data-sort]', view).addEventListener('click', () => choose('Sort by', Object.entries(SORTS).map(([k, [word]]) => ({
    t: word, on: k === sortOf(page), go: () => { try { localStorage.setItem(sortKey(page), k); } catch (_) { /* no storage */ } fill(); } }))));
}
// for searching: small letters without their accents, and the few that don't come apart as the letter one types for them
const LETTERS = { æ: 'ae', đ: 'd', ı: 'i', ł: 'l', ø: 'o', œ: 'oe', ß: 'ss' };
const plain = (s) => s.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().replace(/[æđıłøœß]/g, (c) => LETTERS[c]).trim();

function driveNote(d) {
  if (!d) return '';
  const copying = d.queue.find((q) => q.status === 'copying');
  const waiting = d.queue.filter((q) => q.status === 'queued').length;
  if (d.connected && copying) {
    const p = copying.size ? Math.floor((100 * copying.bytes_done) / copying.size) : 0;
    return '<a class="note" href="#/drive">' + ring(p) + '<span class="grow">Getting <b>' + esc(copying.title || copying.rel_path) + '</b> ready · ' + p + '%' +
      (waiting ? ', ' + waiting + ' more after it' : '') + '</span></a>';
  }
  if (!d.connected && waiting) {
    return '<a class="note" href="#/drive">' + I('drive') + '<span class="grow">' + plural(waiting, 'video') + ' waiting for the drive. Plug it into ' + esc(HOST) + ' and they get ready by themselves.</span></a>';
  }
  return '';
}

let showSeason = {};
let lastShow = null;               // the show page's data, so ticking episodes in Select mode needs no new fetch
let picking = null;                // Select mode: { show: id, ids: Set of episode ids }
let leavePick = null;
function pick(show, ids) {
  picking = { show, ids: new Set(ids) };
  leavePick = layer(() => { picking = null; if (location.hash === '#/show/' + show) renderShow(lastShow); });
  renderShow(lastShow);
}
async function show(id) {
  lastShow = await load('/api/show/' + id);
  if (picking && picking.show !== id) picking = null;
  renderShow(lastShow);
}
const sizes = (list) => bytes(list.reduce((n, e) => n + (e.size || 0), 0));
const toDownload = (list) => list.filter((e) => (canDownload(e) && !window.Offline.byItem(e.id)) || phoneLater(e));
function renderShow(d) {
  const id = d.id;
  driveOn = d.drive_connected;
  driveRate = d.drive_rate || 0;
  const seasons = d.seasons.map((s) => s.season);
  let sel = showSeason[id];
  if (!seasons.includes(sel)) {
    const up = d.seasons.find((s) => s.episodes.some((e) => e.id === d.up_next));
    sel = up ? up.season : seasons[0];
  }
  const upEp = d.seasons.flatMap((s) => s.episodes).find((e) => e.id === d.up_next);
  const eps = d.seasons.find((s) => s.season === sel).episodes;
  const label = seasons.length > 1 ? 'season ' + sel : 'all episodes';
  const away = eps.filter(notReady);
  let h = hero(d, {
    facts: facts(d, [seasonsHere(seasons), d.network]),
    buttons: upEp ? mainButton(upEp, epLabel(upEp)) : '',
    after: '<div class="row-actions">' + stars(id, d.rating) + '</div>' + (d.gone ? '<p class="under-btn">' + GONE + '</p>' : upEp ? lineFor(upEp) : ''),
    fallback: upEp ? stillOf(upEp) : null,
  });
  h += shotRow(d) + '<div class="page under">';
  // The next episodes ready without asking: they come by themselves, watched ones go again later (Settings)
  const after = { now: 'Watched ones are cleared once you’ve finished them.', 1: 'Watched ones are cleared a day later.', never: 'Watched ones stay.' }[d.keep.after] || 'Watched ones are cleared ' + d.keep.after + ' days later.';
  if (!d.gone) h += '<button class="switchrow" role="switch" data-keep="' + id + '" aria-checked="' + !!d.keep_ready + '"><span class="grow"><b>Always have the next ' + (d.keep.ahead > 1 ? d.keep.ahead + ' episodes' : 'episode') + ' ready</b>' +
    '<small>' + after + '</small></span><span class="switch"></span></button>';
  const on = picking && picking.show === id;
  // the seasons, and on the same line the way into Select mode (several episodes at once) and what a whole season can be
  h += '<div class="seasonbar"><div class="seasons" role="tablist">' + (seasons.length > 1
    ? seasons.map((s) => '<button role="tab" data-season="' + s + '" class="' + (s === sel ? 'on' : '') + '">Season ' + s + '</button>').join('') : '<span class="on">' + (sel === 1 ? 'Episodes' : 'Season ' + sel) + '</span>') + '</div>' +
    (on ? '<button class="act" data-pick-done>Done</button>'
      : '<button class="act" data-pick-start="' + id + '">Select</button><button class="iconbtn" data-season-menu aria-label="More for ' + label + '">' + I('more') + '</button>') + '</div>';
  h += '<div class="seasonline">' + (on
    ? '<button class="act" data-pick-all="' + eps.map((e) => e.id).join(',') + '">Select ' + label + '</button>'
    : '<span>' + (eps.every((e) => e.where === 'gone' && !onPhone(e.id)) ? 'Not on the drive' : eps.every(playable) ? 'All ready to watch' : eps.filter(playable).length + ' of ' + eps.length + ' ready to watch') + '</span>' +
      (away.length ? '<button class="act" data-get="' + id + '" data-s="' + sel + '">' + I('ready') + '<span>Get ' + (away.length === eps.length ? 'all' : 'the other ' + away.length) + ' ready</span><small>' + sizes(away) + '</small></button>' : '')) + '</div>';
  h += '<ul class="eps' + (on ? ' picking' : '') + '">';
  for (const e of eps) {
    const line = [minutes(e.duration), e.airdate ? new Date(e.airdate).getFullYear() : ''].filter(Boolean).map((x) => '<span>' + esc(x) + '</span>').join('') +
      (e.imdb ? '<span class="chip imdb"><b>IMDb</b>' + e.imdb.toFixed(1) + '</span>' : '') + (e.position > 30 && !e.watched ? '<span>' + left(e) + '</span>' : '') +
      (trouble(e) ? '<span class="state red">' + trouble(e) + '</span>' : '');
    const card = '#/episode/' + e.id;
    const tag = on ? 'span' : 'a';
    const picked = on && picking.ids.has(e.id);
    h += '<li class="ep' + (playable(e) ? '' : ' away') + (picked ? ' picked' : '') + '" data-ep="' + e.id + '"' + (on ? ' data-pick="' + e.id + '"' : '') + '>' +
      '<' + tag + ' class="thumb"' + (on ? '' : ' href="' + (playable(e) ? '#/play/' + e.id : card) + '" aria-label="' + (playable(e) ? 'Play' : 'Open') + ' episode ' + e.episode + '"') + '>' + img(stillOf(e)) +
      (on ? '<span class="tick">' + I('check') + '</span>' : playable(e) ? '<span class="play">' + I('play') + '</span>' : '') + seen(e) + '</' + tag + '>' +
      '<' + tag + (on ? '' : ' href="' + card + '"') + '><div class="t"><span class="n">' + e.episode + '</span>' + esc(e.episode_title || 'Episode ' + e.episode) + '</div>' +
      '<div class="facts">' + line + '</div></' + tag + '>' +
      '<div class="acts">' + (on ? '' : step(e) + '<span class="gap"></span>' + tick(e) + dots(e.id)) + '</div>' + (e.summary ? '<p class="sum">' + esc(e.summary) + '</p>' : '<span></span>') + '</li>';
  }
  h += '</ul></div>' + (on ? pickBar(d) : '');
  draw(h);
  paint(view);
  shots(d);
  view.querySelectorAll('[data-season]').forEach((b) => b.addEventListener('click', () => { showSeason[id] = Number(b.dataset.season); renderShow(d); }));
  const strip = $('.seasons'), tab = $('.seasons .on');
  strip.scrollLeft = tab.offsetLeft - strip.offsetLeft - (strip.clientWidth - tab.offsetWidth) / 2;  // (many seasons: the open one in sight)
  const m = $('[data-season-menu]');
  if (m) m.addEventListener('click', () => seasonMenu(d, sel, label, eps));
  watch('#/show/' + id);
}
// The white button: play it, or get it ready. One thing at a time, with what it takes written under it (lineFor).
function mainButton(e, which = '') {
  const resume = e.position > 30 && !e.watched;
  const w = which ? ' ' + which : '';
  if (playable(e)) return '<a class="btn main" href="#/play/' + e.id + '">' + I('play') + (resume ? 'Resume' : 'Play') + w + '</a>';
  const coming = preparing(e);
  if (coming) return '<button class="btn" data-menu="' + e.id + '" data-busy="' + e.id + '">' + ring(coming.p) + '<span>' + coming.word + '</span></button>';
  return notReady(e) ? '<button class="btn main" data-get="' + e.id + '">' + I('ready') + 'Get' + (w || ' it') + ' ready</button>' : '';
}
const GONE = 'Not on the drive any more. What you watched is kept, and it goes on from there if the files come back.';
function lineFor(e) {
  const s = e.where === 'gone' ? (onPhone(e.id) ? '' : GONE)
    : e.where === 'failed' ? 'Couldn’t copy it from the drive' + (e.copy && e.copy.message ? ': ' + e.copy.message : '.')
      : e.where === 'drive' ? (driveOn ? (waitFor(e.size) ? 'Takes ' + waitFor(e.size) + '.' : 'Takes a few minutes.') : 'Starts once the drive is plugged into ' + HOST + '.') + ' Then it plays on all your devices.'
        : e.where === 'queued' && !driveOn ? 'It gets ready once the drive is plugged into ' + HOST + '.'
          : preparing(e) ? 'You can leave this page, it carries on by itself.' : trouble(e) ? trouble(e) + '.' : '';
  return s ? '<p class="under-btn">' + esc(s) + '</p>' : '';
}
function seasonMenu(d, sel, label, eps) {
  const rows = [], busy = eps.filter((e) => e.where === 'queued' || e.where === 'copying'), ready = eps.filter((e) => e.where === 'server');
  const away = eps.filter(notReady), dl = toDownload(eps), s = d.seasons.length > 1 ? sel : undefined;
  if (away.length) rows.push({ icon: 'ready', t: 'Get ' + plural(away.length, 'episode') + ' ready to watch', s: sizes(away) + (waitFor(1) ? ', ' + waitFor(away.reduce((n, e) => n + e.size, 0)) : '') + '. ' + (driveOn ? 'One after the other: the first is ready soonest.' : 'Starts once the drive is plugged in.'), go: () => getReady(d.id, s) });
  if (busy.length) rows.push({ icon: 'x', t: 'Stop getting ' + plural(busy.length, 'episode') + ' ready', go: () => stopReady(d.id, s) });
  if (dl.length) rows.push({ icon: 'download', t: 'Download ' + plural(dl.length, 'episode') + ' to this ' + THIS, s: 'To watch without internet. ' + sizes(dl) + '.', go: () => download(dl.map((e) => e.id)) });
  if (ready.length) rows.push({ icon: 'trash', t: 'Free up space', s: 'Takes ' + plural(ready.length, 'ready episode') + ' away (' + sizes(ready) + '). They stay in your collection.', go: () => freeUp(d.id, s, ready.length) });
  const all = d.watched === d.total;
  rows.push({ icon: 'check', t: all ? 'Mark the whole series as not watched' : 'Mark the whole series as watched', go: () => act(() => post('/api/watched', { item: d.id, watched: !all })) });
  menu(label.charAt(0).toUpperCase() + label.slice(1), rows);
}

// the bar at the bottom in Select mode: what the ticked episodes can be, with their sizes
function pickBar(d) {
  const chosen = d.seasons.flatMap((s) => s.episodes).filter((e) => picking.ids.has(e.id));
  const btn = (act, ic, word, list) => list.length ? '<button class="btn" data-bulk="' + act + '">' + I(ic) + word + (list.length < chosen.length ? ' ' + list.length : '') + (act === 'watched' ? '' : ' <small>' + sizes(list) + '</small>') + '</button>' : '';
  return '<div class="pickbar"><div class="count">' + (chosen.length ? chosen.length + ' selected' : 'Tap episodes to select them') + '</div><div class="btns">' +
    btn('get', 'ready', 'Get ready', chosen.filter(notReady)) + btn('phone', 'download', 'Download', toDownload(chosen)) +
    btn('remove', 'trash', 'Free up', chosen.filter((e) => e.where === 'server')) + btn('watched', 'check', 'Watched', chosen) + '</div></div>';
}

// the buttons of a film or an episode on its own page: play or get ready, download, and the rest behind the dots
function itemButtons(e) {
  const d = window.Offline.byItem(e.id);
  const dl = d && d.state === 'done' ? '<button class="btn" data-menu="' + e.id + '">' + I('phone') + 'On this ' + THIS + '</button>'
    : d && d.state === 'downloading' ? '<button class="btn" data-menu="' + e.id + '">' + ring((window.Offline.progress(d.fid) || {}).total ? Math.floor((100 * window.Offline.progress(d.fid).done) / window.Offline.progress(d.fid).total) : 0) + 'Downloading</button>'
      : window.Offline.wanted(e.id) ? '<button class="btn" data-menu="' + e.id + '">' + I('download') + 'Downloads when ready</button>'
        : canDownload(e) || phoneLater(e) ? '<button class="btn" data-phone="' + e.id + '">' + I('download') + 'Download</button>' : '';
  return mainButton(e) + dl;
}
let lastItem = null;               // the film or episode page's data, for its menu

// one episode on its own: a big still, the whole summary, everything that can be done with it
async function episode(id) {
  const e = lastItem = await load('/api/item/' + id);
  if (e.kind !== 'episode') { location.hash = '#/film/' + id; return; }
  driveOn = e.drive_connected;
  driveRate = e.drive_rate || 0;
  const resume = e.position > 30 && !e.watched;
  let h = '<div class="page epcard fade-in"><a class="link" href="#/show/' + e.show.id + '">' + I('back') + esc(e.show.title) + '</a>' +
    '<div class="still">' + img(stillOf(e) || e.show.art.backdrop) + seen(e) +
    (playable(e) ? '<a class="bigplay" href="#/play/' + id + '" aria-label="Play">' + I('play') + '</a>' : '') + '</div>' +
    '<div class="from">' + esc(e.show.title) + ' · ' + epLabel(e) + '</div>' +
    '<h1>' + esc(e.episode_title || 'Episode ' + e.episode) + '</h1>' +
    '<div class="facts">' + [minutes(e.duration), e.airdate ? new Date(e.airdate).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' }) : '', resume ? left(e) : '']
      .filter(Boolean).map((x) => '<span>' + esc(x) + '</span>').join('') + (e.imdb ? '<span class="chip imdb"><b>IMDb</b>' + e.imdb.toFixed(1) + '</span>' : '') + '</div>' +
    (e.summary ? '<p class="sumfull">' + esc(e.summary) + '</p>' : '') +
    '<div class="btns">' + itemButtons(e) + '</div>' + lineFor(e) +
    '<div class="row-actions">' + stars(id, e.rating) + '<span class="pair">' + tick(e) + dots(id) + '</span></div>';
  if (e.prev || e.next) {
    const nb = e.next_brief;
    h += '<div class="neighbours">' + (e.prev ? '<a href="#/episode/' + e.prev + '"><span class="dim">Previous episode</span></a>' : '<span></span>') +
      (e.next ? '<a href="#/episode/' + e.next + '" class="nx"><span class="dim">Next</span>' + esc(nb ? epLabel(nb) + (nb.episode_title ? ' · ' + nb.episode_title : '') : '') + '</a>' : '') + '</div>';
  }
  draw(h + '</div>');
  paint(view);
  watch('#/episode/' + id);
}

async function film(id) {
  const d = lastItem = await load('/api/item/' + id);
  driveOn = d.drive_connected;
  driveRate = d.drive_rate || 0;
  const resume = d.position > 30 && !d.watched;
  const fallback = d.file_id && d.duration ? '/thumb/' + d.file_id + '/' + Math.round(d.duration * 0.3 / 10) * 10 + '.jpg' : null;
  draw(hero(d, {
    facts: facts(d, [minutes(d.duration || (d.runtime && d.runtime * 60)), d.stereo ? '3D' : '', resume ? left(d) : '']),
    buttons: itemButtons(d),
    after: lineFor(d) + (resume ? bar(pct(d)) : '') + '<div class="row-actions">' + stars(id, d.rating) + '<span class="pair">' + tick(d) + dots(id) + '</span></div>' +
      (d.stereo ? '<p class="under-btn">3D side by side: both eyes for now; a VR mode for headsets comes later.</p>' : ''),
    fallback,
  }) + shotRow(d));
  paint(view);
  shots(d);
  watch('#/film/' + id);
}

let pollTimer;
function poll(hash, fn, ms) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(() => { if (location.hash === hash) fn().catch(() => {}); }, ms);
}
// Something on this page is getting ready: its circle and number move by themselves, and once something changed (it is
// ready, the next one started) the page is drawn again.
function watch(hash) {
  clearTimeout(pollTimer);
  if (!view.querySelector('[data-busy]')) return;
  poll(hash, async () => {
    const [, page, id] = hash.split('/');
    const list = page === 'show' ? (await get('/api/show/' + id)).seasons.flatMap((s) => s.episodes) : [await get('/api/item/' + id)];
    if (location.hash !== hash) return;
    let same = true;
    view.querySelectorAll('[data-busy]').forEach((b) => {
      const e = list.find((x) => x.id === b.dataset.busy), c = e && preparing(e);
      if (!c || (c.word === 'Almost ready') !== (b.textContent === 'Almost ready') || /\d%/.test(c.word) !== /\d%/.test(b.textContent)) { same = false; return; }
      b.querySelector('span').textContent = c.word;
      b.querySelector('.p').setAttribute('stroke-dasharray', c.p + ' 100');
    });
    if (same) watch(hash); else if (!document.querySelector('.sheet-wrap') && !picking) route(); else watch(hash);
  }, 3000);
}

async function driveView() {
  const [d, s] = await Promise.all([load('/api/drive'), load('/api/status')]);
  let h = '<div class="page"><h1>Drive</h1>' +
    '<p class="lead">Your whole collection is on the drive. To watch something, get it ready: ' + esc(HOST) + ' makes a copy that plays on all your devices, also when the drive is unplugged.</p>' +
    '<dl class="kv"><dt>The drive</dt><dd>' + (d.connected ? 'Plugged in. You can pull it whenever you like.' : 'Not plugged in' + (d.last_seen ? ' · last seen ' + new Date(d.last_seen * 1000).toLocaleString() : '')) + '</dd>' +
    '<dt>Collection</dt><dd>' + plural(d.files, 'video') + ' · ' + bytes(d.bytes) + '</dd><dt>Ready to watch</dt><dd>' + bytes(s.server_bytes) + ' · room for ' + bytes(s.free_bytes) + ' more</dd></dl>';
  if (d.queue.length) {
    h += '<h2>Getting ready</h2><ul class="list">' + d.queue.map((q) => {
      const p = q.size ? Math.floor((100 * q.bytes_done) / q.size) : 0;
      const what = q.status === 'copying' ? p + '%' + (d.speed_bps ? ' · ' + clock((q.size - q.bytes_done) / d.speed_bps) + ' left' : '')
        : q.status === 'failed' ? 'couldn’t copy it: ' + esc(q.message || '') : d.connected ? 'next in line' : 'waiting for the drive';
      return '<li><span class="grow"><div class="t">' + esc(q.title || q.rel_path) + '</div><div class="d">' + bytes(q.size) + ' · ' + what + '</div>' + (q.status === 'copying' ? bar(p) : '') + '</span></li>';
    }).join('') + '</ul>';
  } else {
    h += '<p class="empty">Nothing is getting ready right now.</p>';
  }
  draw(h + '</div>');
  paint(view);
  poll('#/drive', driveView, 2000);
}

// `offline`: true, or 'slow' while the server has not answered yet
async function downloads(offline = false) {
  const list = Object.values(window.Offline.all()).sort((a, b) => (a.show ? a.show.title : a.title).localeCompare(b.show ? b.show.title : b.title) || (a.season - b.season) || (a.episode - b.episode));
  const at = location.hash, sp = await window.Offline.space().catch(() => ({}));
  if (location.hash !== at) return;
  let h = '<div class="page"><h1>Downloads</h1>' + (offline === 'slow' ? '<div class="note">' + I('phone') + '<span class="grow"><b>Slow connection.</b> Still waiting for ' + esc(HOST) + '. Here is what this device has.</span></div>'
    : offline ? '<div class="note">' + I('phone') + '<span class="grow"><b>Offline.</b> No connection to ' + esc(HOST) + ': here is what this device has.</span></div>' : '') +
    '<dl class="kv"><dt>On this device</dt><dd>' + bytes(sp.used || 0) + (sp.quota ? ' · room for about ' + bytes(Math.max(0, sp.quota - (sp.usage || 0))) + ' more' : '') + '</dd></dl>';
  if (!window.Offline.supported() && !offline) h += '<p class="setting-note">Downloads need the address to start with https:// (the installed app always does).</p>';
  const waiting = Object.keys(window.Offline.wants()).length;
  if (waiting) {
    h += '<div class="note">' + I('download') + '<span class="grow"><b>' + waiting + ' waiting</b> to get ready first. They download by themselves after that, while Catfin is open.</span></div>';
  }
  if (!list.length && !waiting) {
    h += '<p class="empty">Nothing downloaded yet. Tap <b>Download</b> on any episode, movie or book to have it without internet. Best at home, on Wi-Fi.</p>';
  }
  h += '<ul class="list">';
  for (const d of list) {
    const run = window.Offline.progress(d.fid);
    const p = run && run.total ? Math.floor((100 * run.done) / run.total) : 0;
    const title = d.show ? d.show.title : d.title, isBook = d.kind === 'book';
    const sub = (isBook && d.book.author ? d.book.author + ' · ' : d.show ? epLabel(d) + (d.episode_title ? ' · ' + d.episode_title : '') + ' · ' : '') + bytes(d.size) + ' · ' +
      (d.state === 'done' ? (d.position > 30 ? clock(d.position) + ' in' : 'ready') : d.state === 'failed' ? 'failed (' + (d.why || '') + ')' : 'downloading ' + p + '%');
    h += '<li><a class="grow" href="' + (d.state === 'done' ? (isBook ? '#/book/' : '#/play/') + d.id : '#/downloads') + '"><div class="t">' + esc(title) + '</div><div class="d">' + esc(sub) + '</div>' +
      (d.state === 'downloading' ? bar(p) : '') + '</a><button class="iconbtn" data-unphone="' + d.fid + '" aria-label="' + (d.state === 'downloading' ? 'Stop' : 'Delete') + '">' + I(d.state === 'downloading' ? 'x' : 'trash') + '</button></li>';
  }
  draw(h + '</ul></div>');
  paint(view);
}

// Settings: the soundtrack language and the subtitles, kept on the server for every device; then about Catfin
const LANG_NAMES = { eng: 'English', dut: 'Dutch', fre: 'French', ger: 'German', ita: 'Italian', jpn: 'Japanese', kor: 'Korean',
  por: 'Portuguese', rus: 'Russian', spa: 'Spanish', tur: 'Turkish' };
let prefsCache = null;
async function prefs(fresh = false) {
  if (!prefsCache || fresh) prefsCache = await get('/api/prefs');
  return prefsCache;
}
// the films' and series' settings, kept on the server: `of` is a list to choose from, `num` a number of your own (number())
const LANGS = Object.entries(LANG_NAMES);
const PREFS = [
  { key: 'audio', t: 'Soundtrack', of: [...LANGS, ['orig', 'The file’s own']], sub: 'English when a file doesn’t have it. Episodes that are ready take a minute or two each to switch.' },
  { key: 'subs', t: 'Subtitles', of: [['off', 'Off'], ...LANGS], sub: 'Shown when an episode has them. Switching them in the player changes this too.' },
  { key: 'keep_ahead', t: 'Next episodes ready', s: 'Only for series where you switched it on.', num: { min: 1, max: 50, unit: (n) => (n === 1 ? 'episode' : 'episodes') }, word: String },
  { key: 'keep_after', t: 'Clear watched episodes', s: 'Of those series. Your place and ticks stay.', num: { min: 1, max: 365, or: 1, unit: (n) => (n === 1 ? 'day later' : 'days later') }, extras: [['now', 'Right away'], ['never', 'Never']],
    word: (v) => 'After ' + (v === 1 ? 'a day' : v + ' days') },
  { key: 'still_watching', t: 'Ask if you’re still watching', s: 'When episodes go on by themselves and you touch nothing.', num: { min: 1, max: 50, or: 3, unit: (n) => (n === 1 ? 'episode' : 'episodes') }, extras: [[0, 'Never ask']],
    word: (v) => 'After ' + plural(v, 'episode') },
];
const prefRows = (p) => PREFS.map((r) => setRow('data-pref="' + r.key + '"', r.t, r.s, ((r.of || r.extras || []).find(([v]) => v === p[r.key]) || ['', r.word ? r.word(p[r.key]) : ''])[1])).join('');
function pickPref(key) {
  const r = PREFS.find((x) => x.key === key);
  if (r.num) return number(r.t, prefsCache[key], r.num, (v) => setPref(key, v), r.s, r.extras);
  choose(r.t, r.of.map(([v, word]) => ({ t: word, on: prefsCache[key] === v, go: () => setPref(key, v) })), r.sub || r.s);
}
async function setPref(key, v) {
  try {
    const r = prefsCache = await post('/api/prefs', { [key]: v });
    if ($('#prefs')) $('#prefs').innerHTML = prefRows(r);
    if (key === 'audio') toast(r.redo ? r.redo + ' ready episode' + (r.redo > 1 ? 's' : '') + ' switch to this soundtrack in a few minutes.' : 'Saved. New episodes get this soundtrack.', 4000);
    else toast('Saved', 1500);
  } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + HOST + '.' : e.message || e)); }
}
async function about() {
  const [s, p] = await Promise.all([load('/api/status'), prefs(true)]);
  let h = '<div class="page"><h1>Settings</h1>' +
    '<h2>Movies and series</h2><div class="sets" id="prefs">' + prefRows(p) + '</div>' +
    '<h2>Audiobooks <small>on this ' + THIS + '</small></h2>' + window.Books.settings() +
    '<h2>About Catfin</h2><dl class="kv">' +
    '<dt>Library</dt><dd>' + s.shows + ' series, ' + s.episodes + ' episodes, ' + plural(s.films, 'movie') + (s.books ? ', ' + plural(s.books, 'audiobook') : '') + '</dd>' +
    '<dt>Space</dt><dd>' + bytes(s.server_bytes) + ' used on ' + esc(HOST) + ', ' + bytes(s.free_bytes) + ' free</dd>' +
    (s.converting ? '<dt>Getting ready</dt><dd>' + esc(s.converting.rel_path.split('/').pop()) + ' · ' + Math.round((s.converting.progress || 0) * 100) + '%' + (s.convert_queue > 1 ? ' · ' + (s.convert_queue - 1) + ' more' : '') + '</dd>' : '') +
    '<dt>Version</dt><dd>' + esc(s.version) + '</dd></dl>' +
    '<div class="row-actions">' + (!s.app ? '' : window.Native ? (s.app > window.Native.version ? '<button class="btn main" id="newapp">Update the app</button>' : '')
      : device() === 'Phone' && /Android/i.test(navigator.userAgent) ? '<a class="btn main" href="/app/catfin.apk" download>Get the Android app</a>' : '') + '<button class="btn" id="rescan">Look for new files on ' + esc(HOST) + '</button></div>';
  if (s.problems.length) {
    h += '<h2>Files that can’t play</h2><ul class="list">' + s.problems.map((p) => '<li><span class="grow"><div class="t">' + esc(p.rel_path.split('/').pop()) + '</div><div class="d">' + esc(p.status) + (p.error ? ': ' + esc(p.error) : '') + '</div></span></li>').join('') + '</ul>';
  }
  draw(h + '<p class="credits">Pictures and descriptions: TVmaze, IMDb, Metahub, Wikipedia and Wikidata. Ratings: IMDb, Rotten Tomatoes. Books: Audible.</p></div>');
  window.Books.wireSettings(view);
  if ($('#newapp')) $('#newapp').addEventListener('click', () => { window.Native.update(); toast('Fetching it… Android then asks to install it.', 5000); });
  $('#rescan').addEventListener('click', async () => { await post('/api/rescan', {}); toast('Looking…'); setTimeout(() => route(), 3000); });
}

// ---------- clicks that change something (one listener for the page)
async function act(fn, done) {
  try { const r = await fn(); if (done) toast(done(r)); } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + '.' : e.message || e)); }
  route();
}
const getReady = (item, season) => act(() => post('/api/get', { item, season }), (r) => !r.queued ? 'Nothing left to get ready'
  : driveOn ? 'Getting ready' + (waitFor(r.bytes) ? ', ' + waitFor(r.bytes) : '') + '. It carries on by itself.' : 'Gets ready once the drive is plugged in.');
const stopReady = (item, season) => act(() => post('/api/cancel', { item, season }), () => 'Stopped');
// (one at a time from its menu, where the row already said what it does; a whole season asks first)
async function freeUp(item, season, n = 1) {
  if (n > 1 && !(await ask({ title: 'Free up space?', text: plural(n, 'ready episode') + ' would have to get ready again before you can watch them. They stay in your collection, and so do your place and ticks.', ok: 'Free up', danger: true }))) return;
  return act(() => post('/api/remove', { item, season }), (r) => r.removed ? bytes(r.bytes) + ' freed' + (r.kept ? '. ' + r.kept + ' kept: not on the drive any more.' : '') : 'Kept: it’s not on the drive any more, so this is the only copy.');
}
async function download(ids) {
  let later = 0;
  for (const id of ids) {
    try { if ((await toPhone(id)) === 'later') later += 1; } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + HOST + '.' : e.message || e)); return route(); }
  }
  toast(!later ? 'Downloading to this ' + THIS + '…' : later === ids.length ? 'It gets ready first, then downloads by itself. Keep Catfin open, or open it again later.'
    : 'Downloading. ' + later + ' still have to get ready and follow by themselves.', later ? 7000 : 2500);
  return route();
}
async function dropDownload(fid) {
  await window.Offline.remove(fid);
  toast('Deleted from this ' + THIS, 1500);
  return route();
}
document.addEventListener('click', async (ev) => {
  const t = (sel) => ev.target.closest(sel);
  const m = t('[data-menu]');
  if (m) {
    ev.preventDefault();
    const e = (lastShow ? lastShow.seasons.flatMap((s) => s.episodes) : []).concat(lastItem || []).reverse().find((x) => x.id === m.dataset.menu);
    if (e) menu(e.kind === 'episode' ? epLabel(e) + (e.episode_title ? ' · ' + e.episode_title : '') : e.title, menuRows(e));
    return;
  }
  const more = t('[data-more]');
  if (more) { more.classList.toggle('open'); return; }
  const pref = t('[data-pref]');
  if (pref) { pickPref(pref.dataset.pref); return; }
  // Select mode on a show page: tick episodes, then act on all of them from the bar at the bottom
  if (t('[data-pick-start]')) return pick(t('[data-pick-start]').dataset.pickStart, []);
  if (t('[data-pick-done]')) { picking = null; leavePick(); return renderShow(lastShow); }
  if (t('[data-pick-all]')) {
    const ids = t('[data-pick-all]').dataset.pickAll.split(',');
    const all = ids.every((i) => picking.ids.has(i));
    ids.forEach((i) => (all ? picking.ids.delete(i) : picking.ids.add(i)));
    return renderShow(lastShow);
  }
  const pk = t('[data-pick]');
  if (pk && picking) {
    const i = pk.dataset.pick;
    picking.ids.has(i) ? picking.ids.delete(i) : picking.ids.add(i);
    pk.classList.toggle('picked', picking.ids.has(i));
    const bar = $('.pickbar');
    if (bar) bar.outerHTML = pickBar(lastShow);
    return;
  }
  const bulk = t('[data-bulk]');
  if (bulk && picking) {
    const chosen = lastShow.seasons.flatMap((s) => s.episodes).filter((e) => picking.ids.has(e.id));
    const kind = bulk.dataset.bulk;
    const nRemove = chosen.filter((e) => e.where === 'server').length;
    if (kind === 'remove' && !(await ask({ title: 'Free up space?', text: plural(nRemove, 'ready episode') + ' would have to get ready again before you can watch ' + (nRemove > 1 ? 'them' : 'it') + '. Nothing leaves your collection.', ok: 'Free up', danger: true }))) return;
    bulk.disabled = true;
    try {
      for (const e of chosen) {
        if (kind === 'get' && (e.where === 'drive' || e.where === 'failed')) await post('/api/get', { item: e.id });
        else if (kind === 'phone' && ((canDownload(e) && !window.Offline.byItem(e.id)) || phoneLater(e))) await toPhone(e.id);
        else if (kind === 'remove' && e.where === 'server') await post('/api/remove', { item: e.id });
        else if (kind === 'watched') await post('/api/watched', { item: e.id, watched: true });
      }
      toast({ get: driveOn ? 'Getting ready. It carries on by itself.' : 'Gets ready once the drive is plugged in.', phone: 'Downloading to this ' + THIS + '; what isn’t ready yet follows by itself', remove: 'Done. They are still in your collection.', watched: 'Marked as watched' }[kind], 5000);
    } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + '.' : e.message || e)); }
    picking = null;
    leavePick();
    return route();
  }
  const star = t('.stars button');
  if (star) {
    ev.preventDefault();
    const box = star.parentElement;
    const v = Number(star.dataset.v);
    const rating = box.querySelectorAll('button.on').length * 2 === v ? 0 : v;  // the same star again clears it
    box.querySelectorAll('button').forEach((b) => b.classList.toggle('on', Number(b.dataset.v) <= rating));
    try { await post('/api/rating', { item: box.dataset.rate, rating }); } catch (e) { toast(esc(e.message)); }
    return;
  }
  const w = t('button[data-watch]');
  if (w) {
    ev.preventDefault();
    const on = !w.classList.contains('on');
    w.classList.toggle('on', on);
    try { await post('/api/watched', { item: w.dataset.watch, watched: on }); if (!location.hash.startsWith('#/film')) route(); } catch (e) { toast(esc(e.message)); }
    return;
  }
  const keepBtn = t('[data-keep]');
  if (keepBtn) {
    const on = keepBtn.getAttribute('aria-checked') !== 'true';
    keepBtn.setAttribute('aria-checked', on);
    keepBtn.disabled = true;
    return act(async () => [await post('/api/keep', { item: keepBtn.dataset.keep, on }), await prefs()], ([r, p]) => !r.on ? 'Off. What’s ready stays.'
      : 'On.' + (r.queued ? ' ' + plural(r.queued, 'episode') + (driveOn ? ' getting ready now.' : ' get ready once the drive is plugged in.') : (p.keep_ahead > 1 ? ' The next ' + p.keep_ahead + ' are ready.' : ' The next one is ready.')));
  }
  const b = t('[data-get],[data-phone],[data-unphone]');
  if (!b) return;
  ev.preventDefault();
  if (b.dataset.get) return getReady(b.dataset.get, b.dataset.s !== undefined ? Number(b.dataset.s) : undefined);
  if (b.dataset.phone) return download([b.dataset.phone]);
  const dl = Object.values(window.Offline.all()).find((x) => x.fid === b.dataset.unphone);
  if (dl && dl.state === 'done' && !(await ask({ title: 'Delete the download?', text: 'It frees ' + bytes(dl.size) + ' on this ' + THIS + '. You can still stream it, and download it again.', ok: 'Delete', danger: true }))) return;
  return dropDownload(b.dataset.unphone);
});

// ---------- press and hold an episode: Select mode, with that episode ticked (as in a phone's gallery)
let holdTimer = null, held = false, holdAt = null;
document.addEventListener('pointerdown', (ev) => {
  const row = ev.target.closest('.eps:not(.picking) .ep[data-ep]');
  if (!row || !lastShow || ev.button > 0 || ev.target.closest('button')) return;
  holdAt = [ev.clientX, ev.clientY];
  clearTimeout(holdTimer);
  holdTimer = setTimeout(() => {
    held = true;
    if (navigator.vibrate) navigator.vibrate(15);
    pick(lastShow.id, [row.dataset.ep]);
  }, 500);
});
document.addEventListener('pointermove', (ev) => {
  if (holdAt && Math.hypot(ev.clientX - holdAt[0], ev.clientY - holdAt[1]) > 10) { clearTimeout(holdTimer); holdAt = null; }  // a scroll, not a hold
});
['pointerup', 'pointercancel'].forEach((t) => document.addEventListener(t, () => { clearTimeout(holdTimer); holdAt = null; }));
document.addEventListener('click', (ev) => { if (held) { held = false; ev.preventDefault(); ev.stopPropagation(); } }, true);
document.addEventListener('contextmenu', (ev) => { if (ev.target.closest('.ep[data-ep]')) ev.preventDefault(); });  // no link menu on a long press

// ---------- the frame: tab bar, top bar, router
function frame() {
  $('#gear').innerHTML = I('sliders');
  $('#tabs').innerHTML = [['#/', 'home', 'Home'], ['#/books', 'book', 'Books'], ['#/drive', 'drive', 'Drive'], ['#/downloads', 'download', 'Downloads'], ['#/about', 'sliders', 'Settings']]
    .map(([href, ic, word]) => '<a href="' + href + '">' + I(ic) + word + '</a>').join('');
  const top = $('#top');
  const onScroll = () => top.classList.toggle('solid', window.scrollY > 40 || !view.querySelector('.hero'));
  window.addEventListener('scroll', onScroll, { passive: true });
  return onScroll;
}
const topBar = frame();

// The first page is taking long: what is on this device is there to play meanwhile
function slowStart() {
  if (!Object.keys(window.Offline.all()).length) return;
  if (drawn === null) downloads('slow').then(topBar);
  else if (drawn === '#/' && !$('#slow')) {
    view.insertAdjacentHTML('afterbegin', '<a class="note" id="slow" href="#/downloads">' + I('phone') + '<span class="grow"><b>Slow connection.</b> Still waiting for ' + esc(HOST) + '. See what’s on this device.</span></a>');
  }
}

async function route(fresh = false, place = null) {  // `place`: where the page was left ({ y, rows }), when going back to it
  const hash = location.hash || '#/';
  const [, page, id] = hash.split('/');
  const room = ['books', 'book', 'listen'].includes(page);
  const section = '#/' + (room ? 'books' : ['drive', 'downloads', 'about'].includes(page) ? page : '');
  dress = () => { document.body.classList.toggle('listening', page === 'listen'); window.Books.moved(room); };
  if (page === 'play') window.Books.pause();
  document.querySelectorAll('.top nav a, .tabs-bar a').forEach((a) => a.classList.toggle('on', a.getAttribute('href') === section));
  if (page !== 'play') { window.Player.stop(); document.body.classList.remove('playing'); hideToast(); }
  const first = drawn === null, slow = first && page !== 'play' && setTimeout(() => { if ((location.hash || '#/') === hash) slowStart(); }, 4000);
  try {
    if (!page) await home();
    else if (SHELVES[page]) await library(page);
    else if (page === 'show') await show(id);
    else if (page === 'film') await film(id);
    else if (page === 'episode') await episode(id);
    else if (page === 'play') { if (!$('.player', view)) draw(''); await window.Player.open(id, view); }
    else if (page === 'drive') await driveView();
    else if (page === 'downloads') await downloads(!navigator.onLine);
    else if (page === 'about') await about();
    else if (page === 'books') await window.Books.page();
    else if (page === 'book') await window.Books.bookPage(id);
    else if (page === 'listen') await window.Books.listen(id);
    else location.hash = '#/';
  } catch (e) {
    if ((location.hash || '#/') === hash) {
      errorView(e);
      if (e instanceof NoNetwork && page !== 'play') retry(location.hash);
    }
  } finally { clearTimeout(slow); }
  if ((location.hash || '#/') !== hash) return;  // gone on to another page meanwhile
  if (page !== 'play' && place) {
    putRows(place.rows);
    window.scrollTo(0, place.y);
    requestAnimationFrame(() => window.scrollTo(0, place.y));  // once more after the layout has settled
  } else if (page !== 'play' && fresh && !first) window.scrollTo(0, 0);  // (the first page may have been scrolled already)
  topBar();
  window.Offline.pickUp();  // anything waiting to download that the server has ready by now
}

// a running phone download: refresh the page it shows on, at most twice a second
let repaint;
window.Offline.onChange(() => {
  if (location.hash.startsWith('#/play')) return;
  clearTimeout(repaint);
  repaint = setTimeout(() => {
    const h = location.hash;
    if (h === '#/downloads') downloads(!navigator.onLine).catch(() => {});
    else if (h.startsWith('#/book/')) window.Books.repaintDownload();
    else if (h.startsWith('#/show') || h.startsWith('#/film') || h.startsWith('#/episode')) route();
  }, 500);
});

window.Catfin = { get, soon, post, toast, hideToast, esc, clock, bytes, epLabel, device, route, NoNetwork, stillOf, minutes, ask,
  sheet, waitFor: (item) => { driveRate = item.drive_rate || 0; return waitFor(item.size); }, prefs, setPrefs: (p) => { prefsCache = p; }, host: () => HOST,
  load, draw, layer, closeLayers, menu, choose, number, setRow, ring, stars, paint, plural, download, dropDownload, THIS };
// the server's name from its config (the last one known is used meanwhile, and offline)
prefs().then((p) => {
  if (!p.server_name || p.server_name === HOST) return;
  HOST = p.server_name;
  try { localStorage.setItem('catfin.host', HOST); } catch (_) { /* no storage */ }
  route();
}).catch(() => {});

// Coming back (from a video, an episode card, a show) lands where you had scrolled to, every row where you had slid it;
// going somewhere new starts at the top. "Back" = the page before this one in the trail of pages visited, however it was reached.
if (history.scrollRestoration) history.scrollRestoration = 'manual';  // (the browser's own would move the page you are leaving)
const places = {};                 // by address: { y, rows }
const trail = [];
let lastY = 0;
window.addEventListener('scroll', () => { if (!document.body.classList.contains('playing')) lastY = window.scrollY; }, { passive: true });
window.addEventListener('hashchange', (e) => {
  const from = new URL(e.oldURL).hash || '#/';
  if (drawn === from) places[from] = { y: lastY, rows: rowsNow() };  // (not when it never got as far as the screen)
  while (layers.length) layers.pop().close();
  const to = location.hash || '#/';
  const back = trail.length >= 2 && trail[trail.length - 2] === to;
  if (back) trail.pop(); else if (trail[trail.length - 1] !== to) trail.push(to);
  route(!back, back ? places[to] : null);
});
// Catfin opened straight onto a deeper page (a video, a show): put Home underneath it, so the phone's back button
// goes to Home instead of out of the app
(function homeUnderneath() {
  const start = location.hash || '#/';
  if (start !== '#/' && /^#\/((play|show|film|episode|book|listen)\/|series|movies)/.test(start) && history.length <= 2) {
    history.replaceState(null, '', '#/');
    history.pushState(null, '', start);
    trail.push('#/');
  }
  trail.push(start);
})();
// Leaving a page the way the back button would: a real step back when the trail has a page behind this one (the
// show, Home ...); otherwise to `fallback`, in place of this page
async function goBack(fallback) {
  await closeLayers();
  if (trail.length >= 2) history.back();
  else location.replace(location.pathname + location.search + fallback);
}
window.Catfin.goBack = goBack;
window.Books.wake();
route(true);
// A newer Catfin arrived behind this page (sw.js): loaded at once while nothing has been touched yet, else it is there the next time
let touched = false;
['pointerdown', 'keydown', 'wheel'].forEach((t) => window.addEventListener(t, () => { touched = true; }, { capture: true, passive: true }));
function renew() {
  if (touched || performance.now() > 20000 || ['#/play', '#/listen'].some((p) => location.hash.startsWith(p))) return;
  try {
    if (Date.now() - sessionStorage.getItem('catfin.renewed') < 60000) return;  // (never round and round)
    sessionStorage.setItem('catfin.renewed', Date.now());
  } catch (_) { return; }
  location.reload();
}
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('message', (e) => { if (e.data && e.data.type === 'new-shell') renew(); });
  navigator.serviceWorker.register(window.Native ? '/sw.js?app=1' : '/sw.js').then(() => { window.Offline.resume(); window.Offline.flush(); window.Books.sendMarks(); }).catch(() => {});
}
