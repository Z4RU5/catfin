// One tap on Download for an episode that is only on the drive: it should come onto the server, then download by itself.
//   node tools/cdp-want-test.mjs http://localhost:8098 <item id>   (against catfin.py --dev, with the drive agent running)
import { spawn } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const BASE = process.argv[2], ITEM = process.argv[3];
const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const PORT = 9334;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), 'catfin-cdp-'))}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
let ws, n = 1;
const wait = new Map();
for (let i = 0; i < 40 && !ws; i++) {
  try {
    const page = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find((t) => t.type === 'page');
    if (page) { ws = new WebSocket(page.webSocketDebuggerUrl); await new Promise((r) => { ws.onopen = r; }); }
  } catch (_) { await sleep(250); }
}
ws.onmessage = (m) => { const d = JSON.parse(m.data); if (wait.has(d.id)) { wait.get(d.id)(d); wait.delete(d.id); } };
const send = (method, params = {}) => { const id = n++; ws.send(JSON.stringify({ id, method, params })); return new Promise((r) => wait.set(id, r)); };
const js = async (e) => { const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true }); return r.result.exceptionDetails ? 'ERR ' + JSON.stringify(r.result.exceptionDetails.exception?.description) : r.result.result.value; };
const log = (k, v) => console.log(k.padEnd(26), JSON.stringify(v));
try {
  await send('Page.navigate', { url: BASE + '/#/episode/' + ITEM });
  await sleep(3500);
  log('buttons on the card', await js("[...document.querySelectorAll('.pill')].map(b => b.innerText)"));
  log('tap Download', await js("document.querySelector('[data-phone]').click(); new Promise(r => setTimeout(() => r(document.getElementById('toast').innerText), 1500))"));
  log('state after the tap', await js(`fetch('/api/item/${ITEM}').then(r => r.json()).then(d => d.where)`));
  log('remembered on the phone', await js('Object.keys(window.Offline.wants())'));
  let st;
  for (let i = 0; i < 40; i++) {
    await sleep(2000);
    st = await js(`({ where: null, dl: (window.Offline.byItem('${ITEM}') || {}).state || null, wants: Object.keys(window.Offline.wants()).length, pill: [...document.querySelectorAll('.pill')].map(b => b.innerText).join(' | ') })`);
    if (st.dl === 'done') break;
  }
  log('in the end', st);
} finally { ws.close(); chrome.kill(); }
