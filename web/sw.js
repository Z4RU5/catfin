// Catfin's service worker.
// - The app's shell: the copy kept here, at once, however slow the network is or without one. Each time Catfin opens,
//   the server's is fetched behind it, all files or none; when it is another one, the open page is told (app.js loads it).
// - Phone downloads: /offline/<file id> (and /offline/<file id>/<n>.vtt, .../cover.jpg) are answered from Cache Storage, with range
//   requests sliced out of the stored file, so the same <video> plays them. Background Fetch downloads land here.
// - Everything else, above all /media, /subs and /api, goes straight to the server untouched.
const SHELL = 'catfin-shell-v9';
const OFFLINE = 'catfin-offline';
const APP = new URL(self.location.href).searchParams.has('app');  // in the Android app: it answers /offline/ itself, from files
const FILES = ['/', '/app.js', '/app.css', '/native.js', '/player.js', '/cast.js', '/stream.js', '/offline.js', '/books.js', '/books.css', '/icons.js', '/manifest.webmanifest', '/icons/icon.svg', '/icons/icon-192.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(refresh().then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k.startsWith('catfin-shell') && k !== SHELL).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// The shell as the server has it now. Compared by content: a deploy gives every file a new date, also the unchanged ones.
async function refresh() {
  const cache = await caches.open(SHELL);
  const ask = async (f) => {
    const r = await fetch(f, { cache: 'no-cache', signal: AbortSignal.timeout(20000) });
    if (!r.ok) throw new Error(f + ': ' + r.status);
    return { f, r, bytes: new Uint8Array(await r.clone().arrayBuffer()) };
  };
  // (one first: on a network that doesn't answer, all of them at once would hold up what the page asks for)
  const now = [await ask(FILES[0])];
  now.push(...await Promise.all(FILES.slice(1).map(ask)));
  const first = !(await cache.match('/'));
  let changed = false;
  for (const x of now) {
    const old = await cache.match(x.f), was = old && new Uint8Array(await old.arrayBuffer());
    if (was && was.length === x.bytes.length && was.every((b, i) => b === x.bytes[i])) continue;
    changed = true;
    await cache.put(x.f, x.r);
  }
  if (changed && !first) await tell({ type: 'new-shell' });
}

async function fromOffline(request, path) {
  const cache = await caches.open(OFFLINE);
  const hit = await cache.match(path);
  if (!hit) return new Response('not downloaded', { status: 404 });
  const range = request.headers.get('Range');
  const type = hit.headers.get('Content-Type') || 'application/octet-stream';
  const blob = await hit.blob();
  const size = blob.size;
  const m = range && /^bytes=(\d*)-(\d*)$/.exec(range.trim());
  if (!m || (!m[1] && !m[2])) {
    return new Response(blob, { status: 200, headers: { 'Content-Type': type, 'Content-Length': String(size), 'Accept-Ranges': 'bytes' } });
  }
  let start, end;
  if (m[1]) { start = Number(m[1]); end = m[2] ? Math.min(Number(m[2]), size - 1) : size - 1; } else { start = Math.max(0, size - Number(m[2])); end = size - 1; }
  if (start >= size || start > end) return new Response(null, { status: 416, headers: { 'Content-Range': 'bytes */' + size } });
  return new Response(blob.slice(start, end + 1), {
    status: 206,
    headers: { 'Content-Type': type, 'Content-Length': String(end - start + 1), 'Content-Range': `bytes ${start}-${end}/${size}`, 'Accept-Ranges': 'bytes' },
  });
}

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/offline/')) {
    if (APP) return;
    e.respondWith(fromOffline(e.request, url.pathname));
    return;
  }
  if (!FILES.includes(url.pathname)) return;
  e.respondWith(caches.open(SHELL).then((c) => c.match(url.pathname)).then((hit) => hit || fetch(e.request)));
  if (e.request.mode === 'navigate') e.waitUntil(refresh().catch(() => {}));  // (no network: the next time)
});

// Background Fetch: the video (and its subtitles) arrived while the app may have been closed
async function tell(message) {
  for (const c of await self.clients.matchAll({ includeUncontrolled: true })) c.postMessage(message);
}
self.addEventListener('backgroundfetchsuccess', (e) => {
  const fid = e.registration.id.replace(/^dl-/, '');
  e.waitUntil((async () => {
    const cache = await caches.open(OFFLINE);
    for (const rec of await e.registration.matchAll()) {
      const res = await rec.responseReady;
      const p = new URL(rec.request.url).pathname;
      const key = p.startsWith('/media/') ? '/offline/' + fid : '/offline/' + fid + '/' + p.split('/').pop();
      await cache.put(key, res);
    }
    await tell({ type: 'download-done', fid });
    if (e.updateUI) await e.updateUI({ title: 'Downloaded · Catfin' });
  })());
});
self.addEventListener('backgroundfetchfail', (e) => {
  const fid = e.registration.id.replace(/^dl-/, '');
  e.waitUntil(tell({ type: 'download-failed', fid, why: e.registration.failureReason || 'failed' }));
});
self.addEventListener('backgroundfetchabort', (e) => {
  e.waitUntil(tell({ type: 'download-failed', fid: e.registration.id.replace(/^dl-/, ''), why: 'cancelled' }));
});
self.addEventListener('backgroundfetchclick', (e) => {
  e.waitUntil(self.clients.openWindow('/#/downloads'));
});
