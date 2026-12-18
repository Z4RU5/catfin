// Catfin's phone downloads: an episode, a film or an audiobook kept inside the installed app, for when there is no network.
// The videos live in Cache Storage ('catfin-offline', keyed /offline/<file id>), where the service worker answers the
// player's range requests from them. What is downloaded (titles, numbers, sizes, where you are) is kept in
// localStorage. Chrome's Background Fetch carries a download on (with a notification) when the app is closed;
// without it, the download runs while the app is open. Positions saved while offline wait and are sent when back.
'use strict';

window.Offline = (() => {
  const KEY = 'catfin.downloads';
  const PENDING = 'catfin.pending';
  const CACHE = 'catfin-offline';
  const N = window.Native;  // the Android app: it downloads by itself, to files of its own (Downloads.kt), and answers /offline/ from them
  const listeners = new Set();
  const running = new Map(); // fid -> {abort, done, total}

  function load(key) { try { return JSON.parse(localStorage.getItem(key) || '{}'); } catch (_) { return {}; } }
  function store(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (_) { /* full or blocked */ } }
  function all() { return load(KEY); }
  function emit() { listeners.forEach((fn) => { try { fn(); } catch (_) { /* a view that went away */ } }); }
  function onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }

  function byItem(itemId) { return Object.values(all()).find((d) => d.id === itemId) || null; }
  function ready(itemId) { const d = byItem(itemId); return d && d.state === 'done' ? d : null; }
  function progress(fid) {
    const r = running.get(fid);
    return r ? { done: r.done, total: r.total } : null;
  }
  // (a download works as soon as the service worker is registered; playing it needs the page to be under the worker's
  // control, which a page is from its next load on, so no reload is asked for first)
  function supported() { return !!N || 'caches' in window && 'serviceWorker' in navigator && window.isSecureContext; }

  // "Download" on something that isn't ready on the server yet (still on the drive, coming over, being converted): it
  // is remembered here, and the download starts by itself once the server has it ready, as long as the app is open
  const WANT = 'catfin.want-phone';
  function wants() { return load(WANT); }
  function wanted(itemId) { return !!wants()[itemId]; }
  function want(itemId) { const w = wants(); w[itemId] = Date.now(); store(WANT, w); emit(); }
  function unwant(itemId) { const w = wants(); delete w[itemId]; store(WANT, w); emit(); }
  let checking = false;
  async function pickUp() {
    if (checking || !navigator.onLine) return;
    checking = true;
    try {
      for (const id of Object.keys(wants())) {
        if (byItem(id)) { unwant(id); continue; }
        let it;
        try { it = await Catfin.get('/api/item/' + id); } catch (_) { break; }
        if (it.where === 'gone') { unwant(id); continue; }
        if (it.where === 'server' && it.file && ['ok', 'converted'].includes(it.file.status)) {
          unwant(id);
          try { await start(id); } catch (e) { Catfin.toast(Catfin.esc(e.message || e)); }
        }
      }
    } finally { checking = false; }
  }
  setInterval(pickUp, 20000);

  function put(fid, patch) {
    const d = all();
    d[fid] = Object.assign(d[fid] || {}, patch);
    store(KEY, d);
    emit();
  }

  async function start(itemId) {
    const it = await Catfin.get('/api/item/' + itemId);
    const f = it.file;
    if (!f || !['ok', 'converted'].includes(f.status) || it.where !== 'server') throw new Error('Only what is on ' + Catfin.host() + ' and ready can be downloaded.');
    if (N && N.room() < f.size * 1.05) throw new Error('Not enough space on this phone for ' + Catfin.bytes(f.size) + '.');
    if (!N && navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
    if (!N && navigator.storage && navigator.storage.estimate) {
      const est = await navigator.storage.estimate();
      if (est.quota && est.quota - est.usage < f.size * 1.05) throw new Error('Not enough space on this phone for ' + Catfin.bytes(f.size) + '.');
    }
    const subs = (f.subtitles || []).map((s) => ({ url: s.url, local: '/offline/' + f.id + '/' + s.url.split('/').pop(), lang: s.lang, label: s.label }));
    put(f.id, {
      id: it.id, fid: f.id, kind: it.kind, title: it.title, show: it.show || null, season: it.season, episode: it.episode,
      episode_title: it.episode_title, year: it.year, stereo: it.stereo, duration: f.duration || it.duration, size: f.size,
      mime: f.mime || 'video/mp4', vcodec: f.vcodec, acodec: f.acodec, subs, next: it.next, position: it.position || 0,
      watched: it.watched, segments: it.segments || {}, state: 'downloading', at: Date.now(),
      book: it.kind === 'book' ? { author: it.author, narrator: it.narrator, series: it.series, year: it.year, summary: it.summary, stars: it.stars, cover: it.cover, tint: it.tint,
        chapters: it.chapters, bookmarks: it.bookmarks, rating: it.rating } : undefined,
    });
    const urls = ['/media/' + f.id].concat(subs.map((s) => s.url), it.cover ? [it.cover] : []);
    const title = it.show ? it.show.title + ' ' + Catfin.epLabel(it) : it.title;
    if (N) {
      running.set(f.id, { abort() {}, done: 0, total: f.size });
      N.download({ fid: f.id, title, size: f.size, mime: f.mime || 'video/mp4', files: urls.map((url, i) => ({ url, name: i ? url.split('/').pop() : 'main' })) });
      return;
    }
    const reg = await navigator.serviceWorker.ready;
    if (reg.backgroundFetch) {
      try {
        const bf = await reg.backgroundFetch.fetch('dl-' + f.id, urls, {
          title: title + ' · Catfin',
          icons: [{ src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' }],
          downloadTotal: f.size + (urls.length - 1) * 2 * 1024 * 1024,  // (a ceiling: one byte over and Chrome stops it)
        });
        follow(bf, f.id, f.size);
        return;
      } catch (e) { /* not allowed here (desktop, a permission): download in the page instead */ }
    }
    await foreground(f.id, urls, f.size);
  }

  function follow(bf, fid, size) {
    running.set(fid, { abort: () => bf.abort(), done: bf.downloaded || 0, total: size });
    bf.addEventListener('progress', () => {
      const r = running.get(fid);
      if (r) r.done = bf.downloaded;
      if (bf.result === 'failure') { running.delete(fid); put(fid, { state: 'failed', why: bf.failureReason || 'failed' }); }
      emit();
    });
  }

  async function foreground(fid, urls, size) {
    const ctl = new AbortController();
    const r = { abort: () => ctl.abort(), done: 0, total: size };
    running.set(fid, r);
    emit();
    try {
      const cache = await caches.open(CACHE);
      for (const url of urls) {
        const res = await fetch(url, { signal: ctl.signal, cache: 'no-store' });
        if (!res.ok) throw new Error('Error ' + res.status + ' for ' + url);
        const key = url.startsWith('/media/') ? '/offline/' + fid : '/offline/' + fid + '/' + url.split('/').pop();
        let counted = res.body;
        if (url.startsWith('/media/')) {
          let last = 0;
          counted = res.body.pipeThrough(new TransformStream({
            transform(chunk, c) { r.done += chunk.byteLength; if (Date.now() - last > 500) { last = Date.now(); emit(); } c.enqueue(chunk); },
          }));
        }
        await cache.put(key, new Response(counted, { headers: { 'Content-Type': res.headers.get('Content-Type') || 'application/octet-stream' } }));
      }
      running.delete(fid);
      put(fid, { state: 'done', done_at: Date.now() });
    } catch (e) {
      running.delete(fid);
      await remove(fid, true);
      if (e.name !== 'AbortError') Catfin.toast('The download stopped: ' + Catfin.esc(e.message || e));
      emit();
    }
  }

  async function remove(fid, keepQuiet) {
    const r = running.get(fid);
    if (r) { try { await r.abort(); } catch (_) { /* already over */ } running.delete(fid); }
    if (N) N.drop(fid); else await dropCached(fid);
    const d = all();
    delete d[fid];
    store(KEY, d);
    if (!keepQuiet) emit();
  }
  async function dropCached(fid) {
    try {
      const reg = await navigator.serviceWorker.getRegistration();
      const bf = reg && reg.backgroundFetch && await reg.backgroundFetch.get('dl-' + fid);
      if (bf) await bf.abort();
    } catch (_) { /* none */ }
    const cache = await caches.open(CACHE);
    for (const req of await cache.keys()) {
      const p = new URL(req.url).pathname;
      if (p === '/offline/' + fid || p.startsWith('/offline/' + fid + '/')) await cache.delete(req);
    }
  }

  // a download that went on in the background: pick its progress up again when the app opens
  async function resume() {
    if (N) {
      N.follow(took);
      const now = N.downloads();
      for (const d of Object.values(all())) if (d.state !== 'done' || !now[d.fid]) took(now[d.fid] || { fid: d.fid, state: 'failed', why: 'interrupted' });
      return;
    }
    if (!('serviceWorker' in navigator)) return;
    const reg = await navigator.serviceWorker.ready;
    for (const d of Object.values(all())) {
      if (d.state !== 'downloading' || running.has(d.fid)) continue;
      const bf = reg.backgroundFetch && await reg.backgroundFetch.get('dl-' + d.fid).catch(() => null);
      if (bf && bf.result === '') follow(bf, d.fid, d.size);
      else if (await (await caches.open(CACHE)).match('/offline/' + d.fid)) put(d.fid, { state: 'done' });
      else put(d.fid, { state: 'failed', why: 'interrupted' });
    }
  }

  function took(s) {  // how one of the app's downloads stands
    if (!all()[s.fid]) return;
    if (s.state === 'downloading') { running.set(s.fid, { abort() {}, done: s.done, total: s.total }); return emit(); }
    running.delete(s.fid);
    if (all()[s.fid].state === s.state) return;
    put(s.fid, s.state === 'done' ? { state: 'done', done_at: Date.now() } : { state: 'failed', why: s.why });
  }

  // positions: kept on the phone for downloads, and queued for the server while offline
  function savePosition(itemId, position, duration, watched) {
    const d = byItem(itemId);
    if (d) put(d.fid, { position, watched: d.kind === 'book' && !position ? watched : watched || d.watched });
  }
  function queue(body) {
    const p = load(PENDING);
    const before = p[body.item];
    p[body.item] = Object.assign({}, body, { at: Date.now() });
    if (before && before.heard) p[body.item].heard = (body.heard || 0) + before.heard;  // (the time listened adds up)
    store(PENDING, p);
  }
  function pending(itemId) { return !!load(PENDING)[itemId]; }
  let flushing = false;
  async function flush() {
    if (flushing || !navigator.onLine) return;
    flushing = true;
    try {
      const p = load(PENDING);
      for (const [item, body] of Object.entries(p)) {
        await Catfin.post('/api/progress', { item, position: body.position, duration: body.duration, device: body.device, base: body.base, heard: body.heard, day: body.day });
        const now = load(PENDING);
        if (now[item] && now[item].at === body.at) { delete now[item]; store(PENDING, now); }
      }
    } catch (_) { /* still offline: next time */ } finally { flushing = false; }
  }

  async function space() {
    const used = Object.values(all()).filter((d) => d.state === 'done').reduce((n, d) => n + (d.size || 0), 0);
    if (N) return { used, usage: 0, quota: N.room() };
    const est = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : {};
    return { used, usage: est.usage, quota: est.quota };
  }

  navigator.serviceWorker && navigator.serviceWorker.addEventListener('message', (e) => {
    const m = e.data || {};
    if (m.type === 'download-done') { running.delete(m.fid); put(m.fid, { state: 'done', done_at: Date.now() }); }
    if (m.type === 'download-failed') { running.delete(m.fid); put(m.fid, { state: 'failed', why: m.why }); }
  });
  window.addEventListener('online', () => { flush(); pickUp(); });

  return { patch: put, all, byItem, ready, progress, start, remove, resume, onChange, savePosition, queue, pending, flush, space, supported,
    want, unwant, wanted, wants, pickUp };
})();
