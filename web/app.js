// Catfin's app: one page, hash routes (#/, #/show/<id>, #/film/<id>, #/play/<id>, #/drive, #/downloads, #/about).
// Three places a video can be: on the drive (the shelf, remembered while it is unplugged), on the server (picked with
// "Get", streams anywhere) and on this phone (downloaded, plays without the network). Pictures and ratings come from
// the server (catfin_meta.py fetched them); a frame from where you stopped comes from /thumb.
'use strict';

const view = document.getElementById('view');
const $ = (sel, root = document) => root.querySelector(sel);
let driveOn = false;  // is the drive plugged into the server (from the last answer that said)
// what the app calls the server ("Get onto <name>"): server_name in its config, remembered for the next start
let HOST = 'the server';
try { HOST = localStorage.getItem('catfin.host') || HOST; } catch (_) { /* no storage */ }
const Host = () => HOST.charAt(0).toUpperCase() + HOST.slice(1);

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
async function get(url) {
  let r;
  try { r = await fetch(url, { cache: 'no-store' }); } catch (e) { throw new NoNetwork('offline'); }
  if (!r.ok) throw new Error(r.status === 403 ? 'Not allowed: Catfin is for its owner, over Tailscale.' : 'Error ' + r.status);
  return r.json();
}
async function post(url, body, keepalive = false) {
  let r;
  try {
    r = await fetch(url, { method: 'POST', keepalive, cache: 'no-store', headers: { 'Content-Type': 'application/json', 'X-Catfin': '1' }, body: JSON.stringify(body) });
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

// Catfin's own question box (the browser's confirm() looked foreign): a sheet from the bottom on a phone, a card on a
// computer. ask({title, text, ok, danger}) resolves true or false; Escape or a tap outside is "no".
function ask({ title, text, ok = 'OK', cancel = 'Cancel', danger = false }) {
  return new Promise((resolve) => {
    const wrap = document.createElement('div');
    wrap.className = 'sheet-wrap';
    wrap.innerHTML = '<div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-t"><h3 id="sheet-t">' + esc(title) + '</h3>' +
      (text ? '<p>' + esc(text) + '</p>' : '') + '<div class="sheet-btns"><button class="btn" data-a="no">' + esc(cancel) + '</button>' +
      '<button class="btn ' + (danger ? 'danger' : 'main') + '" data-a="yes">' + esc(ok) + '</button></div></div>';
    const done = (v) => {
      document.removeEventListener('keydown', key, true);
      wrap.classList.add('out');
      setTimeout(() => wrap.remove(), 180);
      resolve(v);
    };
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

// ---------- small pieces
function bar(p) { return p > 0 ? '<div class="bar"><i data-w="' + p + '"></i></div>' : ''; }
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
  if (it.where === 'gone') throw new Error('This isn’t on ' + esc(HOST) + ' or on the drive any more.');
  if (it.where === 'drive' || it.where === 'failed') await post('/api/get', { item: id });
  window.Offline.want(id);
  return 'later';
}
function onPhone(id) { return window.Offline.ready(id); }
function playable(x) { return x.where === 'server' || onPhone(x.id); }
// what can be done with an episode or film: small labelled buttons (an icon alone didn't say what it did)
function acts(e, opts = {}) {
  let h = '';
  const pill = (attr, ic, word, cls = '') => '<button class="pill ' + cls + '" ' + attr + '>' + I(ic) + '<span>' + word + '</span></button>';
  if (e.where === 'drive') h += opts.noGet ? '' : pill('data-get="' + e.id + '"', 'server', 'Get');
  else if (e.where === 'queued') h += pill('data-cancel="' + e.id + '"', 'x', driveOn ? 'Queued' : 'Waiting for drive', 'busy');
  else if (e.where === 'copying') {
    const p = e.copy && e.copy.size ? Math.floor((100 * e.copy.done) / e.copy.size) : 0;
    h += pill('data-cancel="' + e.id + '"', 'x', 'Copying ' + p + '%', 'busy');
  } else if (e.where === 'failed') h += pill('data-get="' + e.id + '" title="' + esc(e.copy && e.copy.message) + '"', 'server', 'Copy failed · retry', 'red');
  else if (e.where === 'gone') h += '<span class="state red">Gone</span>';
  const d = window.Offline.byItem(e.id);
  const run = d && window.Offline.progress(d.fid);
  if (d && d.state === 'done') h += pill('data-unphone="' + d.fid + '" title="Tap to delete it from this phone"', 'phone', 'On phone', 'on');
  else if (d && d.state === 'downloading') h += pill('data-unphone="' + d.fid + '"', 'x', (run && run.total ? Math.floor((100 * run.done) / run.total) + '%' : 'Starting'), 'busy');
  else if (window.Offline.wanted(e.id)) h += pill('data-unwant="' + e.id + '" title="It downloads to this phone once ' + esc(HOST) + ' has it ready (tap to cancel)"', 'download', 'Phone: waiting', 'busy');
  else if (canDownload(e) || phoneLater(e)) h += pill('data-phone="' + e.id + '"', 'download', 'Download');
  if (e.where === 'server' && !opts.noRemove) h += pill('data-remove="' + e.id + '" title="Takes ' + esc(HOST) + '\'s copy away; it stays on the drive"', 'trash', 'Remove');
  if (!opts.noTick) h += '<button class="iconbtn' + (e.watched ? ' on' : '') + '" data-watch="' + e.id + '" aria-pressed="' + !!e.watched + '" title="Watched" aria-label="Watched">' + I('check') + '</button>';
  return h;
}
function statusWord(e) {
  if (e.where !== 'server') return '';
  return { converting: 'Getting ready', needs_convert: 'Getting ready', unsupported: 'Can’t play yet', failed: 'Broken file', new: 'Checking' }[e.status] || '';
}
function errorView(e) {
  if (e instanceof NoNetwork && Object.keys(window.Offline.all()).length) return downloads(true);
  view.innerHTML = '<div class="page"><p class="empty">' + esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + ', and nothing downloaded on this device.' : e.message || e) + '</p></div>';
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
async function home() {
  const d = await get('/api/home');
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
      const away = !playable(c);
      h += '<a class="card wide' + (away ? ' away' : '') + '" href="#/play/' + c.id + '"><div class="img">' + img(whereYouStopped(c), title) +
        (away ? '<span class="badge tag">On the drive</span>' : '') + (c.position > 30 ? bar(pct(c)) : '') + '</div>' +
        '<div class="name">' + esc(title) + '</div><div class="meta">' + esc(sub) + '</div></a>';
    }
    h += '</div></section>';
  }
  const posters = (list, kind) => list.map((x) => {
    const away = kind === 'show' ? x.on_server === 0 : x.where !== 'server';
    const meta = kind === 'show'
      ? (x.busy ? 'Copying' : away ? 'On the drive' : x.watched === x.total ? 'Watched' : x.seasons + ' season' + (x.seasons > 1 ? 's' : ''))
      : (x.where === 'copying' || x.where === 'queued' ? 'Copying' : away ? 'On the drive' : [x.year || x.first_year, x.stereo ? '3D' : ''].filter(Boolean).join(' · '));
    const done = kind === 'show' ? x.total && x.watched === x.total : x.watched;
    return '<a class="card' + (away ? ' away' : '') + '" href="#/' + kind + '/' + x.id + '"><div class="img">' +
      (x.art.poster ? img(x.art.poster, x.title) : '<div class="noart">' + esc(x.title) + '</div>') +
      (done ? '<span class="done">' + I('check') + '</span>' : '') + '</div>' +
      '<div class="name">' + esc(x.title) + '</div><div class="meta">' + esc(meta) + '</div></a>';
  }).join('');
  if (d.shows.length) h += '<section class="shelf"><h2>Series</h2><div class="strip">' + posters(d.shows, 'show') + '</div></section>';
  if (d.films.length) h += '<section class="shelf"><h2>Films</h2><div class="strip">' + posters(d.films, 'film') + '</div></section>';
  if (!d.shows.length && !d.films.length) h += '<div class="page"><p class="empty">Nothing here yet. Plug the drive into ' + esc(HOST) + ': Catfin reads what’s on it, and you pick what comes over.</p></div>';
  view.innerHTML = h;
  paint(view);
}

function driveNote(d) {
  if (!d) return '';
  const copying = d.queue.find((q) => q.status === 'copying');
  const waiting = d.queue.filter((q) => q.status === 'queued').length;
  if (d.connected && copying) {
    const p = copying.size ? Math.floor((100 * copying.bytes_done) / copying.size) : 0;
    return '<a class="note" href="#/drive">' + I('drive') + '<span class="grow">Copying <b>' + esc(copying.title || copying.rel_path) + '</b> · ' + p + '%' +
      (waiting ? ', ' + waiting + ' more after it' : '') + bar(p) + '</span></a>';
  }
  if (!d.connected && waiting) {
    return '<a class="note" href="#/drive">' + I('drive') + '<span class="grow">' + waiting + ' file' + (waiting > 1 ? 's' : '') + ' waiting for the drive. Plug it into ' + esc(HOST) + ' and they come over.</span></a>';
  }
  return '';
}

let showSeason = {};
let lastShow = null;               // the show page's data, so ticking episodes in Select mode needs no new fetch
let picking = null;                // Select mode: { show: id, ids: Set of episode ids }
async function show(id) {
  lastShow = await get('/api/show/' + id);
  if (picking && picking.show !== id) picking = null;
  renderShow(lastShow);
}
function renderShow(d) {
  const id = d.id;
  driveOn = d.drive_connected;
  const seasons = d.seasons.map((s) => s.season);
  let sel = showSeason[id];
  if (!seasons.includes(sel)) {
    const up = d.seasons.find((s) => s.episodes.some((e) => e.id === d.up_next));
    sel = up ? up.season : seasons[0];
  }
  const upEp = d.seasons.flatMap((s) => s.episodes).find((e) => e.id === d.up_next);
  const eps = d.seasons.find((s) => s.season === sel).episodes;
  const label = seasons.length > 1 ? 'season ' + sel : 'all';
  const onDrive = eps.filter((e) => e.where === 'drive' || e.where === 'failed');
  const onServer = eps.filter((e) => e.where === 'server');
  const busy = eps.filter((e) => e.where === 'queued' || e.where === 'copying');
  const phoneable = eps.filter((e) => (canDownload(e) && !window.Offline.byItem(e.id)) || phoneLater(e));
  const sum = (list) => bytes(list.reduce((n, e) => n + (e.size || 0), 0));
  let primary = '';
  if (upEp) {
    const resume = upEp.position > 30 && !upEp.watched;
    primary = playable(upEp)
      ? '<a class="btn main" href="#/play/' + upEp.id + '">' + I('play') + (resume ? 'Resume ' : 'Play ') + epLabel(upEp) + '</a>'
      : '<button class="btn main" data-get="' + upEp.id + '">' + I('server') + 'Get ' + epLabel(upEp) + ' onto ' + esc(HOST) + '</button>';
  }
  let h = hero(d, {
    facts: facts(d, [seasons.length + ' season' + (seasons.length > 1 ? 's' : ''), d.network]),
    buttons: primary + '<button class="btn" data-watch-all="' + id + '" data-on="' + (d.watched === d.total ? 0 : 1) + '">' + I('check') +
      (d.watched === d.total ? 'Unwatch all' : 'Mark all watched') + '</button>',
    after: '<div class="row-actions">' + stars(id, d.rating) +
      // Keep ready: the next episodes come onto the server by themselves, watched ones leave it later (Settings)
      '<button class="pill' + (d.keep_ready ? ' on' : '') + '" data-keep="' + id + '" aria-pressed="' + !!d.keep_ready + '">' +
      I(d.keep_ready ? 'check' : 'server') + '<span>' + (d.keep_ready ? 'Keeping ready' : 'Keep ready') + '</span></button></div>',
    fallback: upEp ? stillOf(upEp) : null,
  });
  h += '<div class="page" style="padding-top:0">';
  const on = picking && picking.show === id;
  // the season tabs, and on the same line the way into Select mode (several episodes at once)
  h += '<div class="seasonbar"><div class="seasons" role="tablist">' + (seasons.length > 1
    ? seasons.map((s) => '<button role="tab" data-season="' + s + '" class="' + (s === sel ? 'on' : '') + '">Season ' + s + '</button>').join('') : '') + '</div>' +
    (on ? '<button class="pill on" data-pick-done>' + I('x') + '<span>Done</span></button>'
      : '<button class="pill" data-pick-start="' + id + '">' + I('check') + '<span>Select</span></button>') + '</div>';
  h += '<div class="row-actions">' + (on
    ? '<button class="link" data-pick-all="' + eps.map((e) => e.id).join(',') + '">' + I('check') + 'Select all of ' + label + '</button>'
    : (onDrive.length ? '<button class="link" data-get="' + id + '" data-s="' + sel + '">' + I('server') + 'Get ' + label + ' onto ' + esc(HOST) + ' · ' + sum(onDrive) + '</button>' : '') +
      (busy.length ? '<button class="link" data-cancel="' + id + '" data-s="' + sel + '">' + I('x') + 'Cancel ' + busy.length + ' waiting</button>' : '') +
      (phoneable.length ? '<button class="link" data-phone-all="' + phoneable.map((e) => e.id).join(',') + '">' + I('download') + 'Download ' + label + ' · ' + sum(phoneable) + '</button>' : '') +
      (onServer.length ? '<button class="link" data-remove="' + id + '" data-s="' + sel + '">' + I('trash') + 'Remove ' + label + ' from ' + esc(HOST) + '</button>' : '')) + '</div>';
  if (onDrive.length && !driveOn) h += '<p class="faint" style="font-size:13px;margin:6px 0 0">The drive isn’t plugged into ' + esc(HOST) + ': what you get comes over at the next plug-in.</p>';
  h += '<ul class="eps' + (on ? ' picking' : '') + '">';
  for (const e of eps) {
    const word = statusWord(e);
    const line = [minutes(e.duration), e.airdate ? new Date(e.airdate).getFullYear() : '', word].filter(Boolean).map((x) => '<span>' + esc(x) + '</span>').join('') +
      (e.imdb ? '<span class="chip imdb"><b>IMDb</b>' + e.imdb.toFixed(1) + '</span>' : '') + (e.position > 30 && !e.watched ? '<span>' + left(e) + '</span>' : '');
    const card = '#/episode/' + e.id;
    const tag = on ? 'span' : 'a';
    const picked = on && picking.ids.has(e.id);
    h += '<li class="ep' + (playable(e) ? '' : ' away') + (picked ? ' picked' : '') + '" data-ep="' + e.id + '"' + (on ? ' data-pick="' + e.id + '"' : '') + '>' +
      '<' + tag + ' class="thumb"' + (on ? '' : ' href="' + (playable(e) ? '#/play/' + e.id : card) + '" aria-label="' + (playable(e) ? 'Play' : 'Open') + ' episode ' + e.episode + '"') + '>' + img(stillOf(e)) +
      (on ? '<span class="tick">' + I('check') + '</span>' : '<span class="play">' + I(playable(e) ? 'play' : 'info') + '</span>') + (e.watched ? '' : bar(pct(e))) + '</' + tag + '>' +
      '<' + tag + (on ? '' : ' href="' + card + '"') + '><div class="t"><span class="n">' + e.episode + '</span>' + esc(e.episode_title || 'Episode ' + e.episode) + '</div>' +
      '<div class="facts">' + line + '</div></' + tag + '>' +
      '<div class="acts">' + (on ? '' : acts(e)) + '</div>' + (e.summary ? '<p class="sum">' + esc(e.summary) + '</p>' : '<span></span>') + '</li>';
  }
  h += '</ul></div>' + (on ? pickBar(d) : '');
  view.innerHTML = h;
  paint(view);
  view.querySelectorAll('[data-season]').forEach((b) => b.addEventListener('click', () => { showSeason[id] = Number(b.dataset.season); renderShow(d); }));
}

// the bar at the bottom in Select mode: what the ticked episodes can be, with their sizes
function pickBar(d) {
  const chosen = d.seasons.flatMap((s) => s.episodes).filter((e) => picking.ids.has(e.id));
  const sum = (list) => bytes(list.reduce((n, e) => n + (e.size || 0), 0));
  const get = chosen.filter((e) => e.where === 'drive' || e.where === 'failed');
  const phone = chosen.filter((e) => (canDownload(e) && !window.Offline.byItem(e.id)) || phoneLater(e));
  const onSrv = chosen.filter((e) => e.where === 'server');
  const btn = (act, ic, word, list) => list.length ? '<button class="btn" data-bulk="' + act + '">' + I(ic) + word + ' ' + list.length + (act === 'watched' ? '' : ' · ' + sum(list)) + '</button>' : '';
  return '<div class="pickbar"><div class="count">' + (chosen.length ? chosen.length + ' selected' : 'Tap episodes to select them') + '</div><div class="btns">' +
    btn('get', 'server', 'Get', get) + btn('phone', 'download', 'Download', phone) + btn('remove', 'trash', 'Remove', onSrv) +
    btn('watched', 'check', 'Watched', chosen) + '</div></div>';
}

// one episode on its own: a big still, the whole summary, everything that can be done with it
async function episode(id) {
  const e = await get('/api/item/' + id);
  if (e.kind !== 'episode') { location.hash = '#/film/' + id; return; }
  driveOn = e.drive_connected;
  const resume = e.position > 30 && !e.watched;
  const primary = playable(e)
    ? '<a class="btn main" href="#/play/' + id + '">' + I('play') + (resume ? 'Resume' : 'Play') + '</a>'
    : e.where === 'drive' || e.where === 'failed' ? '<button class="btn main" data-get="' + id + '">' + I('server') + 'Get onto ' + esc(HOST) + '</button>' : '';
  const notes = [];
  if (resume) notes.push(left(e));
  if (e.where === 'drive' && !driveOn) notes.push('On the drive: it comes over at the next plug-in.');
  if (e.where === 'server' && statusWord(e)) notes.push(statusWord(e) + ' (a minute or two)');
  let h = '<div class="page epcard fade-in"><a class="link" href="#/show/' + e.show.id + '">' + I('back') + esc(e.show.title) + '</a>' +
    '<div class="still">' + img(stillOf(e) || e.show.art.backdrop) + (resume ? bar(pct(e)) : '') +
    (playable(e) ? '<a class="bigplay" href="#/play/' + id + '" aria-label="Play">' + I('play') + '</a>' : '') + '</div>' +
    '<div class="dim" style="font-weight:600;margin-top:16px">' + esc(e.show.title) + ' · ' + epLabel(e) + '</div>' +
    '<h1 style="font-size:clamp(26px,5vw,40px);margin-top:4px">' + esc(e.episode_title || 'Episode ' + e.episode) + '</h1>' +
    '<div class="facts" style="margin-top:10px">' + [minutes(e.duration), e.airdate ? new Date(e.airdate).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' }) : '', e.size ? bytes(e.size) : '']
      .filter(Boolean).map((x) => '<span>' + esc(x) + '</span>').join('') + (e.imdb ? '<span class="chip imdb"><b>IMDb</b>' + e.imdb.toFixed(1) + '</span>' : '') + '</div>' +
    (e.summary ? '<p class="sumfull">' + esc(e.summary) + '</p>' : '') +
    '<div class="btns" style="display:flex;flex-wrap:wrap;gap:10px;margin-top:18px">' + primary +
    (e.where === 'server' ? '<button class="btn" data-remove="' + id + '">' + I('trash') + 'Remove from ' + esc(HOST) + '</button>' : '') + '</div>' +
    '<div class="row-actions">' + stars(id, e.rating) + '<span style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">' + acts(e, { noGet: true, noRemove: true }) + '</span></div>' +
    (notes.length ? '<p class="dim" style="font-size:13px;margin:12px 0 0">' + notes.map(esc).join(' · ') + '</p>' : '');
  if (e.prev || e.next) {
    const nb = e.next_brief;
    h += '<div class="neighbours">' + (e.prev ? '<a href="#/episode/' + e.prev + '"><span class="dim">Previous episode</span></a>' : '<span></span>') +
      (e.next ? '<a href="#/episode/' + e.next + '" class="nx"><span class="dim">Next</span>' + esc(nb ? epLabel(nb) + (nb.episode_title ? ' · ' + nb.episode_title : '') : '') + '</a>' : '') + '</div>';
  }
  view.innerHTML = h + '</div>';
  paint(view);
}

async function film(id) {
  const d = await get('/api/item/' + id);
  driveOn = d.drive_connected;
  const resume = d.position > 30 && !d.watched;
  const fallback = d.file_id && d.duration ? '/thumb/' + d.file_id + '/' + Math.round(d.duration * 0.3 / 10) * 10 + '.jpg' : null;
  const primary = playable(d)
    ? '<a class="btn main" href="#/play/' + id + '">' + I('play') + (resume ? 'Resume' : 'Play') + '</a>'
    : d.where === 'drive' || d.where === 'failed' ? '<button class="btn main" data-get="' + id + '">' + I('server') + 'Get onto ' + esc(HOST) + '</button>' : '';
  const notes = [];
  if (resume) notes.push(left(d));
  if (d.where === 'drive' && !driveOn) notes.push('On the drive: it comes over at the next plug-in.');
  if (d.where === 'queued' || d.where === 'copying') notes.push('Coming over from the drive.');
  if (d.file && statusWord(d)) notes.push(statusWord(d));
  if (d.stereo) notes.push('3D side by side: both eyes for now; a VR mode for headsets comes later.');
  view.innerHTML = hero(d, {
    facts: facts(d, [minutes(d.duration || (d.runtime && d.runtime * 60)), d.stereo ? '3D' : '']),
    buttons: primary + (d.where === 'server' ? '<button class="btn" data-remove="' + id + '">' + I('trash') + 'Remove</button>' : ''),
    after: '<div class="row-actions">' + stars(id, d.rating) + '<span style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">' + acts(d, { noGet: true, noRemove: true }) + '</span></div>' +
      (notes.length ? '<p class="dim" style="font-size:13px;margin:12px 0 0">' + notes.map(esc).join(' · ') + '</p>' : '') +
      (resume && d.where === 'server' ? '<div class="bar" style="max-width:280px;margin-top:10px"><i data-w="' + pct(d) + '"></i></div>' : ''),
    fallback,
  });
  paint(view);
}

let pollTimer;
function poll(hash, fn, ms) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(() => { if (location.hash === hash) fn().catch(() => {}); }, ms);
}

async function driveView() {
  const [d, s] = await Promise.all([get('/api/drive'), get('/api/status')]);
  let h = '<div class="page"><h1>Drive</h1>' +
    '<div class="note">' + I('drive') + '<span class="grow"><b>' + (d.connected ? 'Plugged into ' + esc(HOST) + '' : 'Not plugged in') + '</b><div class="dim" style="font-size:13px;margin-top:2px">' +
    (d.connected ? (esc(d.message || '') + ' It is only read: pull it whenever you like.')
      : d.last_seen ? 'Last seen ' + new Date(d.last_seen * 1000).toLocaleString() + '.' : 'Not seen yet.') + '</div></span></div>' +
    '<dl class="kv"><dt>On the drive</dt><dd>' + d.files + ' videos · ' + bytes(d.bytes) + '</dd><dt>On ' + esc(HOST) + '</dt><dd>' + bytes(s.server_bytes) + ' · ' + bytes(s.free_bytes) + ' free</dd></dl>';
  if (d.queue.length) {
    h += '<h2>Coming over</h2><ul class="list">' + d.queue.map((q) => {
      const p = q.size ? Math.floor((100 * q.bytes_done) / q.size) : 0;
      const what = q.status === 'copying' ? p + '%' + (d.speed_bps ? ' · ' + bytes(d.speed_bps) + '/s · ' + clock((q.size - q.bytes_done) / d.speed_bps) + ' left' : '')
        : q.status === 'failed' ? 'failed: ' + esc(q.message || '') : d.connected ? 'next' : 'waiting for the drive';
      return '<li><span class="grow"><div class="t">' + esc(q.title || q.rel_path) + '</div><div class="d">' + bytes(q.size) + ' · ' + what + '</div>' + (q.status === 'copying' ? bar(p) : '') + '</span></li>';
    }).join('') + '</ul>';
  } else {
    h += '<p class="empty">Nothing waiting. On a show or a film, “Get onto ' + esc(HOST) + '” brings it over; “Remove” frees the space again, and it stays on the drive.</p>';
  }
  view.innerHTML = h + '</div>';
  paint(view);
  poll('#/drive', driveView, 2000);
}

async function downloads(offline = false) {
  const list = Object.values(window.Offline.all()).sort((a, b) => (a.show ? a.show.title : a.title).localeCompare(b.show ? b.show.title : b.title) || (a.season - b.season) || (a.episode - b.episode));
  const sp = await window.Offline.space().catch(() => ({}));
  let h = '<div class="page"><h1>Downloads</h1>' + (offline ? '<div class="note">' + I('phone') + '<span class="grow"><b>Offline.</b> No connection to ' + esc(HOST) + ': here is what this device has.</span></div>' : '') +
    '<dl class="kv"><dt>On this device</dt><dd>' + bytes(sp.used || 0) + (sp.quota ? ' · room for about ' + bytes(Math.max(0, sp.quota - (sp.usage || 0))) + ' more' : '') + '</dd></dl>';
  if (!window.Offline.supported() && !offline) h += '<p class="dim" style="font-size:13px">Downloads need the address to start with https:// (the installed app always does).</p>';
  const waiting = Object.keys(window.Offline.wants()).length;
  if (waiting) {
    h += '<div class="note">' + I('download') + '<span class="grow"><b>' + waiting + ' waiting</b> to come onto ' + esc(HOST) + ' first. They download to this phone by themselves once ' + esc(HOST) + ' has them ready, while the app is open.</span></div>';
  }
  if (!list.length && !waiting) {
    h += '<p class="empty">Nothing downloaded yet. On any episode or film, tap <b>Download</b>: if it is still on the drive, it comes onto ' + esc(HOST) + ' first and then downloads here by itself. Best at home, on Wi-Fi.</p>';
  }
  h += '<ul class="list">';
  for (const d of list) {
    const run = window.Offline.progress(d.fid);
    const p = run && run.total ? Math.floor((100 * run.done) / run.total) : 0;
    const title = d.show ? d.show.title : d.title;
    const sub = (d.show ? epLabel(d) + (d.episode_title ? ' · ' + d.episode_title : '') + ' · ' : '') + bytes(d.size) + ' · ' +
      (d.state === 'done' ? (d.position > 30 ? clock(d.position) + ' in' : 'ready') : d.state === 'failed' ? 'failed (' + (d.why || '') + ')' : 'downloading ' + p + '%');
    h += '<li><a class="grow" href="' + (d.state === 'done' ? '#/play/' + d.id : '#/downloads') + '"><div class="t">' + esc(title) + '</div><div class="d">' + esc(sub) + '</div>' +
      (d.state === 'downloading' ? bar(p) : '') + '</a><button class="iconbtn" data-unphone="' + d.fid + '" aria-label="' + (d.state === 'downloading' ? 'Stop' : 'Delete') + '">' + I(d.state === 'downloading' ? 'x' : 'trash') + '</button></li>';
  }
  view.innerHTML = h + '</ul></div>';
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
async function about() {
  const [s, p] = await Promise.all([get('/api/status'), prefs(true)]);
  const choice = (kind, value, word, on) => '<li><button class="' + (on ? 'on' : '') + '" data-pref="' + kind + '" data-v="' + value + '">' + esc(word) + I('check') + '</button></li>';
  let h = '<div class="page"><h1>Settings</h1>' +
    '<h2>Sound</h2><ul class="choices">' + Object.entries(LANG_NAMES).map(([k, w]) => choice('audio', k, w, p.audio === k)).join('') +
    choice('audio', 'orig', 'The file’s own soundtrack', p.audio === 'orig') + '</ul>' +
    '<p class="setting-note">A browser plays one soundtrack per video, so ' + esc(HOST) + ' keeps this language when it gets an episode ready (English when a file doesn’t have it). Changing it redoes the episodes on ' + esc(HOST) + ' that have this language, a minute or two each.</p>' +
    '<h2>Subtitles</h2><ul class="choices">' + choice('subs', 'off', 'Off', p.subs === 'off') + Object.entries(LANG_NAMES).map(([k, w]) => choice('subs', k, w, p.subs === k)).join('') + '</ul>' +
    '<p class="setting-note">Shown whenever an episode has them in this language. In the player you can switch them for the moment; that becomes the setting.</p>' +
    '<h2>Keep ready</h2><ul class="choices">' + [2, 3, 5].map((n) => choice('keep_ahead', n, 'The next ' + n + ' episodes', p.keep_ahead === n)).join('') + '</ul>' +
    '<ul class="choices">' + [['now', 'Watched ones leave once you’ve finished them'], ['day', 'Watched ones leave a day later'], ['week', 'Watched ones leave a week later'], ['never', 'Watched ones stay']]
      .map(([k, w]) => choice('keep_after', k, w, p.keep_after === k)).join('') + '</ul>' +
    '<p class="setting-note">For the shows where you turn on Keep ready (on the show’s page): ' + esc(HOST) + ' fetches the next episodes from the drive by itself, and clears watched ones; the drive keeps them, and so do your place and ticks. Turning it off keeps what is there.</p>' +
    '<h2>About Catfin</h2><dl class="kv">' +
    '<dt>Library</dt><dd>' + s.shows + ' series, ' + s.episodes + ' episodes, ' + s.films + ' films</dd>' +
    '<dt>' + esc(Host()) + '</dt><dd>' + bytes(s.server_bytes) + ' of videos · ' + bytes(s.free_bytes) + ' free</dd>' +
    '<dt>Getting ready</dt><dd>' + (s.converting ? esc(s.converting.rel_path.split('/').pop()) + ' · ' + Math.round((s.converting.progress || 0) * 100) + '%' : 'nothing') +
    (s.convert_queue > 1 ? ' · ' + (s.convert_queue - 1) + ' more' : '') + '</dd>' +
    '<dt>This device</dt><dd>' + device() + '</dd><dt>Version</dt><dd>' + esc(s.version) + '</dd></dl>' +
    '<div class="row-actions"><button class="btn" id="rescan">Look for new files on ' + esc(HOST) + '</button></div>';
  if (s.problems.length) {
    h += '<h2>Files that can’t play</h2><ul class="list">' + s.problems.map((p) => '<li><span class="grow"><div class="t">' + esc(p.rel_path.split('/').pop()) + '</div><div class="d">' + esc(p.status) + (p.error ? ': ' + esc(p.error) : '') + '</div></span></li>').join('') + '</ul>';
  }
  view.innerHTML = h + '<p class="faint" style="font-size:12.5px;margin-top:40px">Pictures and descriptions: TVmaze, IMDb, Wikipedia and Wikidata. Ratings: IMDb, Rotten Tomatoes.</p></div>';
  $('#rescan').addEventListener('click', async () => { await post('/api/rescan', {}); toast('Looking…'); setTimeout(() => route(), 3000); });
}

// ---------- clicks that change something (one listener for the page)
async function act(fn, done) {
  try { const r = await fn(); if (done) toast(done(r)); } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + '.' : e.message || e)); }
  route();
}
document.addEventListener('click', async (ev) => {
  const t = (sel) => ev.target.closest(sel);
  const more = t('[data-more]');
  if (more) { more.classList.toggle('open'); return; }
  const pref = t('[data-pref]');
  if (pref) {
    const kind = pref.dataset.pref, v = pref.dataset.v;
    pref.closest('ul').querySelectorAll('button').forEach((b) => b.classList.toggle('on', b === pref));
    try {
      const r = await post('/api/prefs', { [kind]: kind === 'keep_ahead' ? Number(v) : v });
      prefsCache = r;
      if (kind === 'audio') toast(r.redo ? r.redo + ' episode' + (r.redo > 1 ? 's' : '') + ' on ' + esc(HOST) + ' get redone with this soundtrack.' : 'Saved. New episodes get this soundtrack.', 4000);
      else toast('Saved', 1500);
    } catch (e) { toast(esc(e.message || e)); }
    return;
  }
  // Select mode on a show page: tick episodes, then act on all of them from the bar at the bottom
  if (t('[data-pick-start]')) { picking = { show: t('[data-pick-start]').dataset.pickStart, ids: new Set() }; return renderShow(lastShow); }
  if (t('[data-pick-done]')) { picking = null; return renderShow(lastShow); }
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
    if (kind === 'remove' && !(await ask({ title: 'Remove ' + nRemove + ' episode' + (nRemove > 1 ? 's' : '') + ' from ' + esc(HOST) + '?',
      text: 'They stay on the drive, and so do your place and ticks. You can get them back any time.', ok: 'Remove', danger: true }))) return;
    bulk.disabled = true;
    try {
      for (const e of chosen) {
        if (kind === 'get' && (e.where === 'drive' || e.where === 'failed')) await post('/api/get', { item: e.id });
        else if (kind === 'phone' && ((canDownload(e) && !window.Offline.byItem(e.id)) || phoneLater(e))) await toPhone(e.id);
        else if (kind === 'remove' && e.where === 'server') await post('/api/remove', { item: e.id });
        else if (kind === 'watched') await post('/api/watched', { item: e.id, watched: true });
      }
      toast({ get: 'Coming over from the drive', phone: 'On their way to this phone: what is still on the drive comes onto ' + esc(HOST) + ' first', remove: 'Removed from ' + esc(HOST) + '', watched: 'Marked as watched' }[kind], 5000);
    } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + '.' : e.message || e)); }
    picking = null;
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
    const on = keepBtn.getAttribute('aria-pressed') !== 'true';
    keepBtn.disabled = true;
    return act(async () => [await post('/api/keep', { item: keepBtn.dataset.keep, on }), await prefs()], ([r, p]) => {
      const after = { now: 'once you’ve finished them', day: 'a day after you watch them', week: 'a week after you watch them', never: '' }[p.keep_after];
      if (!r.on) return 'Off. What’s on ' + esc(HOST) + ' stays' + (r.cancelled ? '; ' + r.cancelled + ' waiting cop' + (r.cancelled > 1 ? 'ies' : 'y') + ' dropped.' : '.');
      return 'The next ' + p.keep_ahead + ' episodes stay ready on ' + esc(HOST) + (after ? '; watched ones leave it ' + after : '') + '. Settings has the numbers.' +
        (r.queued ? ' ' + r.queued + ' coming over' + (driveOn ? '.' : ' when the drive is plugged in.') : '');
    });
  }
  const b = t('[data-watch-all],[data-get],[data-cancel],[data-remove],[data-phone],[data-phone-all],[data-unphone],[data-unwant]');
  if (!b) return;
  ev.preventDefault();
  const season = b.dataset.s !== undefined ? Number(b.dataset.s) : undefined;
  const body = (item) => (season !== undefined ? { item, season } : { item });
  if (b.dataset.watchAll) return act(() => post('/api/watched', { item: b.dataset.watchAll, watched: b.dataset.on === '1' }));
  if (b.dataset.get) return act(() => post('/api/get', body(b.dataset.get)), (r) => r.queued ? 'Coming over: ' + bytes(r.bytes) + (driveOn ? '' : ', at the next plug-in') : 'Nothing to get');
  if (b.dataset.cancel) return act(() => post('/api/cancel', body(b.dataset.cancel)), () => 'Cancelled');
  if (b.dataset.remove) {
    if (!(await ask({ title: season !== undefined ? 'Remove the whole season from ' + esc(HOST) + '?' : 'Remove from ' + esc(HOST) + '?',
      text: 'It stays on the drive, and so do your place and ticks. You can get it back any time.', ok: 'Remove', danger: true }))) return;
    return act(() => post('/api/remove', body(b.dataset.remove)), (r) => 'Removed, ' + bytes(r.bytes) + ' freed' + (r.kept ? '. ' + r.kept + ' kept: the drive no longer has ' + (r.kept > 1 ? 'them' : 'it') : ''));
  }
  if (b.dataset.phone || b.dataset.phoneAll) {
    const ids = (b.dataset.phone || b.dataset.phoneAll).split(',');
    let later = 0;
    for (const id of ids) {
      try { if ((await toPhone(id)) === 'later') later += 1; } catch (e) { toast(esc(e instanceof NoNetwork ? 'No connection to ' + esc(HOST) + '.' : e.message || e)); return route(); }
    }
    toast(later ? (later === ids.length ? 'Coming onto ' + esc(HOST) + ' first, then it downloads to this phone by itself. Keep the app open, or open it again later.'
      : 'Downloading; ' + later + ' still come onto ' + esc(HOST) + ' first and follow by themselves.') : 'Downloading to this phone…', later ? 7000 : 2500);
    return route();
  }
  if (b.dataset.unwant) {
    window.Offline.unwant(b.dataset.unwant);
    toast('Won’t download to this phone', 1500);
    return route();
  }
  if (b.dataset.unphone) {
    const dl = Object.values(window.Offline.all()).find((x) => x.fid === b.dataset.unphone);
    if (dl && dl.state === 'done' && !(await ask({ title: 'Delete from this phone?',
      text: 'It frees ' + bytes(dl.size) + ' here. It stays on ' + esc(HOST) + ', and you can download it again.', ok: 'Delete', danger: true }))) return;
    await window.Offline.remove(b.dataset.unphone);
    toast('Deleted from this device', 1500);
    return route();
  }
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
    picking = { show: lastShow.id, ids: new Set([row.dataset.ep]) };
    if (navigator.vibrate) navigator.vibrate(15);
    renderShow(lastShow);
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
  $('#tabs').innerHTML = [['#/', 'home', 'Home'], ['#/drive', 'drive', 'Drive'], ['#/downloads', 'download', 'Downloads'], ['#/about', 'sliders', 'Settings']]
    .map(([href, ic, word]) => '<a href="' + href + '">' + I(ic) + word + '</a>').join('');
  const top = $('#top');
  const onScroll = () => top.classList.toggle('solid', window.scrollY > 40 || !view.querySelector('.hero'));
  window.addEventListener('scroll', onScroll, { passive: true });
  return onScroll;
}
const topBar = frame();

async function route(fresh = false, restoreY = null) {
  const hash = location.hash || '#/';
  const [, page, id] = hash.split('/');
  const section = '#/' + (page && ['drive', 'downloads', 'about'].includes(page) ? page : '');
  document.querySelectorAll('.top nav a, .tabs-bar a').forEach((a) => a.classList.toggle('on', a.getAttribute('href') === section));
  if (page !== 'play') { window.Player.stop(); document.body.classList.remove('playing'); hideToast(); }
  try {
    if (!page) await home();
    else if (page === 'show') await show(id);
    else if (page === 'film') await film(id);
    else if (page === 'episode') await episode(id);
    else if (page === 'play') await window.Player.open(id, view);
    else if (page === 'drive') await driveView();
    else if (page === 'downloads') await downloads(!navigator.onLine);
    else if (page === 'about') await about();
    else location.hash = '#/';
  } catch (e) { errorView(e); }
  if (page !== 'play' && restoreY != null) {
    window.scrollTo(0, restoreY);
    requestAnimationFrame(() => window.scrollTo(0, restoreY));  // once more after the layout has settled
  } else if (page !== 'play' && fresh) window.scrollTo(0, 0);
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
    else if (h.startsWith('#/show') || h.startsWith('#/film') || h.startsWith('#/episode')) route();
  }, 500);
});

window.Catfin = { get, post, toast, hideToast, esc, clock, bytes, epLabel, device, route, NoNetwork, stillOf, minutes, ask,
  prefs, setPrefs: (p) => { prefsCache = p; }, host: () => HOST };
// the server's name from its config (the last one known is used meanwhile, and offline)
prefs().then((p) => {
  if (!p.server_name || p.server_name === HOST) return;
  HOST = p.server_name;
  try { localStorage.setItem('catfin.host', HOST); } catch (_) { /* no storage */ }
  route();
}).catch(() => {});

// Coming back (from a video, an episode card, a show) lands where you had scrolled to; going somewhere new starts at
// the top. "Back" = the page before this one in the trail of pages visited, however it was reached.
const scrollAt = {};
const trail = [];
let lastY = 0;
window.addEventListener('scroll', () => { if (!document.body.classList.contains('playing')) lastY = window.scrollY; }, { passive: true });
window.addEventListener('hashchange', (e) => {
  const from = new URL(e.oldURL).hash || '#/';
  scrollAt[from] = lastY;
  const to = location.hash || '#/';
  const back = trail.length >= 2 && trail[trail.length - 2] === to;
  if (back) trail.pop(); else if (trail[trail.length - 1] !== to) trail.push(to);
  route(!back, back ? scrollAt[to] : null);
});
// Catfin opened straight onto a deeper page (a video, a show): put Home underneath it, so the phone's back button
// goes to Home instead of out of the app
(function homeUnderneath() {
  const start = location.hash || '#/';
  if (start !== '#/' && /^#\/(play|show|film|episode)\//.test(start) && history.length <= 2) {
    history.replaceState(null, '', '#/');
    history.pushState(null, '', start);
    trail.push('#/');
  }
  trail.push(start);
})();
// Leaving a page the way the back button would: a real step back when the trail has a page behind this one (the
// show, Home ...); otherwise to `fallback`, in place of this page
function goBack(fallback) {
  if (trail.length >= 2) history.back();
  else location.replace(location.pathname + location.search + fallback);
}
window.Catfin.goBack = goBack;
route(true);
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').then(() => { window.Offline.resume(); window.Offline.flush(); }).catch(() => {});
}
