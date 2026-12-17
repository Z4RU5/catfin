// Drives headless Chrome over DevTools to test Catfin's phone downloads against the local dev server:
// download an episode (or an audiobook), go offline, play and seek it from the device, save a position offline, come back online.
import { spawn } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const BASE = process.argv[2] || 'http://localhost:8098';
const ITEM = process.argv[3];
const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const PORT = 9333;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const profile = mkdtempSync(join(tmpdir(), 'catfin-cdp-'));
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, '--no-first-run',
  '--autoplay-policy=no-user-gesture-required', 'about:blank'], { stdio: 'ignore' });

let ws, nextId = 1;
const waiting = new Map();
async function connect() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      const page = list.find((t) => t.type === 'page');
      if (page) {
        ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
        ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && waiting.has(d.id)) { waiting.get(d.id)(d); waiting.delete(d.id); } };
        return;
      }
    } catch (_) { /* not up yet */ }
    await sleep(250);
  }
  throw new Error('no chrome');
}
function send(method, params = {}) {
  const id = nextId++;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((r) => waiting.set(id, r));
}
async function js(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.result && r.result.exceptionDetails) return { error: r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description };
  return r.result && r.result.result && r.result.result.value;
}
const log = (k, v) => console.log(k.padEnd(28), JSON.stringify(v));

try {
  await connect();
  await send('Page.enable');
  await send('Network.enable');
  await send('Page.navigate', { url: BASE + '/' });
  await sleep(3000);
  log('sw controller (1st load)', await js('!!navigator.serviceWorker.controller'));
  await send('Page.reload');
  await sleep(3000);
  log('sw controller (reload)', await js('!!navigator.serviceWorker.controller'));
  log('backgroundFetch present', await js('navigator.serviceWorker.ready.then(r => !!r.backgroundFetch)'));
  log('supported()', await js('window.Offline.supported()'));
  const book = await js(`fetch('/api/item/${ITEM}').then(r => r.json()).then(d => d.kind === 'book')`);
  const player = book ? 'window.Books._el' : "document.querySelector('video')";
  log('start download', await js(`window.Offline.start('${ITEM}').then(() => 'started', e => 'error: ' + e.message)`));
  let state;
  for (let i = 0; i < 120; i++) {
    state = await js(`(window.Offline.byItem('${ITEM}') || {}).state`);
    if (state === 'done' || state === 'failed' || state === undefined) break;
    await sleep(500);
  }
  log('download state', state);
  log('cached keys', await js("caches.open('catfin-offline').then(c => c.keys()).then(k => k.map(r => new URL(r.url).pathname))"));
  log('storage', await js('window.Offline.space()'));

  // offline: no network for the page
  await send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await send('Page.navigate', { url: BASE + (book ? '/#/listen/' : '/#/play/') + ITEM });
  await sleep(4000);
  log('offline: api reachable?', await js("fetch('/api/home').then(() => true, () => false)"));
  log('offline: player', await js(`(async () => { const v = ${player}; if (!v || !v.currentSrc) return document.querySelector('main').innerText.slice(0, 400);
      v.muted = true; await v.play().catch(e => String(e)); await new Promise(r => setTimeout(r, 1500));
      v.currentTime = 60; await new Promise(r => setTimeout(r, 6000));
      return { src: v.currentSrc.replace(location.origin, ''), t: Math.round(v.currentTime), paused: v.paused, err: v.error && v.error.code, ready: v.readyState,
               title: document.querySelector('.player .title, .listen h1').textContent, cover: (document.querySelector('.lart img') || {}).naturalWidth }; })()`));
  if (book) log('offline: bookmark', await js("document.querySelector('[data-l=mark]').click(), localStorage.getItem('catfin.marks')"));
  await js(player + '.pause()');
  await sleep(1500);
  log('offline: pending saves', await js("JSON.parse(localStorage.getItem('catfin.pending') || '{}')"));
  log('offline: downloads page', await js(`(async () => { location.hash = '#/'; await new Promise(r => setTimeout(r, 2500)); return document.querySelector('main').innerText.slice(0, 160); })()`));

  // back online: the saved place goes to the server
  await send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await sleep(3000);
  await js("window.Offline.flush()");
  await sleep(1500);
  log('online: pending after', await js("JSON.parse(localStorage.getItem('catfin.pending') || '{}')"));
  if (book) log('online: bookmarks', await js(`fetch('/api/item/${ITEM}').then(r => r.json()).then(d => d.bookmarks.map(m => Math.round(m.position)))`));
  log('online: server has position', await js(`fetch('/api/item/${ITEM}').then(r => r.json()).then(d => Math.round(d.position))`));
  log('delete download', await js(`(async () => { const d = window.Offline.byItem('${ITEM}'); await window.Offline.remove(d.fid);
      const k = await (await caches.open('catfin-offline')).keys(); return { left: k.length, meta: window.Offline.byItem('${ITEM}') }; })()`));
} catch (e) {
  console.error('FAILED', e);
} finally {
  try { ws && ws.close(); } catch (_) {}
  chrome.kill();
}
