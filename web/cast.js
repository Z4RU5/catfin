// Playing on a Chromecast: the server drives it (server/catfin_cast.py), this page is only the remote control and may be
// closed meanwhile. Cast.video(item) looks like a <video> to the player (player.js), so the same buttons, seek bar,
// Skip intro and subtitles panel work on the TV. Also here: choosing the TV, and the small bar that shows on every other
// page while something plays there. The button at the top of the app connects first, with nothing playing yet: from then
// on whatever is opened on this device plays on that TV, until it is disconnected (or forgotten for a few hours).
'use strict';

window.Cast = (() => {
  const I = (n) => window.icon(n);
  let s = null;            // what plays there, as the server last told it, and `at`: when it told it
  let available = false;   // does this server have the cast agent
  let listener = () => {};
  let gen = 0;             // an answer asked for before the latest command is old news
  let hold = {};           // just pressed: state, volume, muted, position: { v, until }, kept until the TV has followed
  let tv = null;           // the TV this device is connected to: { id, name, t: last used }
  try { tv = JSON.parse(localStorage.getItem('catfin.tv')); } catch (_) { /* none */ }
  let seekTimer = null, volumeTimer = null, timer = null, beat = 0;

  // ---------- connected to a TV
  const FORGET = 3 * 3600e3;
  function connected() {
    if (tv && Date.now() - tv.t > FORGET) connect(null);  // (tomorrow's episode on the phone must not start on the TV)
    return tv;
  }
  function connect(device) {
    tv = device && { id: device.id, name: device.name, t: Date.now() };
    try { if (tv) localStorage.setItem('catfin.tv', JSON.stringify(tv)); else localStorage.removeItem('catfin.tv'); } catch (_) { /* this visit only */ }
    paintBar();
  }
  // plays this there: on the TV something plays on already, else on the connected one
  function load(item) {
    return send('load', { item, device: s ? s.device.id : (connected() || {}).id });
  }

  // ---------- the server
  function take(r) {
    if (!r || r.available === undefined) return;
    available = r.available;
    const was = s;
    s = r.session || null;
    if (s) {
      s.at = performance.now();
      if (tv && tv.id === s.device.id && Date.now() - tv.t > 60e3) connect(tv);  // still in use
      for (const [k, h] of Object.entries(hold)) {
        if (s.at < h.until && s.item === h.item && (k !== 'state' || ['playing', 'paused'].includes(s.state))) s[k] = h.v;
      }
    }
    run();
    if (s && s.note && s.note !== (was && was.note)) Catfin.toast(Catfin.esc(s.note), 6000);  // (the sound came back to the TV)
    if (was && !s) {
      const e = r.ended || {};
      if (e.why) Catfin.toast(Catfin.esc(e.why), 6000);
      listener(null, e);
    } else if (s || was) listener(s, null);
  }
  async function refresh() {
    const g = gen;
    let r;
    try { r = await Catfin.get('/api/cast'); } catch (_) { return s; }  // no network: what we knew stands
    if (g === gen) take(r);
    return s;
  }
  async function send(what, more = {}) {
    gen += 1;
    const r = await Catfin.post('/api/cast', Object.assign({ do: what }, more));
    gen += 1;
    take(r);
    if (r.error) throw new Error(r.error);
    return s;
  }
  const tell = (what, more) => send(what, more).catch((e) => Catfin.toast(Catfin.esc(e instanceof Catfin.NoNetwork ? 'No connection to ' + Catfin.host() + '.' : e.message)));

  // while something plays: the clock every half second, the server every second
  function run() {
    paintBar();
    volumeKeys();
    if (!s) { clearInterval(timer); timer = null; return; }
    if (timer) return;
    timer = setInterval(() => {
      if (document.hidden || !s) return;
      beat += 1;
      if (beat % 2) refresh(); else listener(s, null);
    }, 500);
  }

  // ---------- the stand-in for a <video>
  function now() {
    if (!s) return 0;
    const p = s.position + (s.state === 'playing' ? (performance.now() - s.at) / 1000 : 0);
    return s.duration ? Math.min(p, s.duration) : p;
  }
  const keep = (k, v, ms) => { hold[k] = { v, until: performance.now() + ms, item: s && s.item }; };
  function press(state) {
    if (s) { s.position = now(); s.at = performance.now(); s.state = state; }
    keep('state', state, 2000);
    return tell(state === 'playing' ? 'play' : 'pause');
  }
  function video(item) {
    const subs = (item.file && item.file.subtitles) || [];
    return {
      textTracks: subs.map((t) => ({ language: (t.lang || 'und').slice(0, 3), label: t.label || t.lang, mode: 'disabled' })),
      buffered: { length: 0 }, ended: false,
      getAttribute: () => (s ? 'cast' : null),
      get duration() { return (s && s.duration) || item.duration || 0; },
      get paused() { return !s || s.state === 'paused' || s.state === 'ended'; },
      get currentTime() { return now(); },
      set currentTime(t) {  // several taps in a row become one jump
        if (!s) return;
        s.position = t;
        s.at = performance.now();
        keep('position', t, 1500);
        clearTimeout(seekTimer);
        seekTimer = setTimeout(() => tell('seek', { position: t }), 300);
      },
      get muted() { return !!s && s.muted; },
      set muted(on) { if (s) s.muted = on; keep('muted', on, 2000); tell('volume', { muted: on }); },
      play: () => press('playing'),
      pause: () => press('paused'),
    };
  }
  function setVolume(level) {
    if (s) s.volume = level;
    keep('volume', level, 2000);
    if (s && s.muted && level > 0) { s.muted = false; keep('muted', false, 2000); }  // (the server does the same)
    clearTimeout(volumeTimer);
    volumeTimer = setTimeout(() => tell('volume', { level }), 120);
  }

  function louder(by) {
    if (!s || s.volume === null) return;
    setVolume(Math.max(0, Math.min(1, Math.round((s.volume + by) * 100) / 100)));
    listener(s, null);
  }
  // in the Android app: the phone's own volume buttons, on every page while the TV plays
  let keys = false;
  function volumeKeys() {
    const on = !!s && s.volume !== null;
    if (!window.Native || on === keys) return;
    keys = on;
    window.Native.casting(on, (by) => {
      louder(by * 0.05);
      if (s && !document.body.classList.contains('playing')) Catfin.toast(Catfin.esc(s.device.name) + ': sound ' + Math.round(s.volume * 100) + '%', 1200);
    });
  }

  // ---------- choosing
  // Which Chromecast? Starts the video there; true once the server has taken it on.
  // Without a video it only connects.
  function choose(id, position) {
    return Catfin.sheet(id ? 'Play on a TV' : 'Connect to a TV', (box, close) => {
      const start = async (device, name) => {
        if (!id) { connect({ id: device, name }); return close(true); }
        box.innerHTML = '<p class="cast-wait"><span class="dot"></span>Starting on ' + Catfin.esc(name) + '…</p>';
        try { await send('load', { item: id, device, position }); connect({ id: device, name }); close(true); } catch (e) { look(e.message); }
      };
      const look = async (error) => {
        const head = error ? '<p>' + Catfin.esc(error) + '</p>' : '';
        box.innerHTML = head + '<p class="cast-wait"><span class="dot"></span>Looking for Chromecasts at home…</p>';
        let list = [], why = '';
        try { const r = await Catfin.get('/api/cast/devices', 30000); list = r.devices || []; why = r.error || ''; } catch (e) { why = e instanceof Catfin.NoNetwork ? 'No connection to ' + Catfin.host() + '.' : e.message; }
        box.innerHTML = head + (list.length
          ? '<ul class="choices">' + list.map((d, i) => '<li><button data-i="' + i + '"><span>' + I('cast') + '</span><span>' + Catfin.esc(d.name) +
              (d.model && d.model !== d.name ? '<small>' + Catfin.esc(d.model) + '</small>' : '') + '</span></button></li>').join('') + '</ul>'
          : '<p>' + Catfin.esc(why || 'No Chromecast found. It has to be plugged into a screen and into power, on the home Wi-Fi. It takes about a minute to wake up.') + '</p>') +
          '<div class="sheet-btns"><button class="btn" data-a="no">Cancel</button><button class="btn" data-a="again">Look again</button></div>';
        box.querySelectorAll('[data-i]').forEach((b) => b.addEventListener('click', () => start(list[b.dataset.i].id, list[b.dataset.i].name)));
        box.querySelector('[data-a=no]').addEventListener('click', () => close(null));
        box.querySelector('[data-a=again]').addEventListener('click', () => look());
      };
      look();
    });
  }
  // While it plays there: 'here' (carry on on this device), 'stop', or null. Also where its sound comes out.
  function leave() {
    return Catfin.sheet('Playing on ' + s.device.name, (box, close) => {
      const where = s.sound ? s.sound.name : 'the TV';
      box.innerHTML = '<ul class="choices plain"><li><button data-v="sound"><span>Sound on ' + Catfin.esc(where) + '<small>Play the sound on a speaker instead</small></span></button></li></ul>' +
        '<div class="sheet-btns"><button class="btn" data-v="stop">Stop</button><button class="btn main" data-v="here">Carry on here</button></div>';
      box.querySelectorAll('[data-v]').forEach((b) => b.addEventListener('click', () => {
        if (b.dataset.v === 'sound') { close(null); sound(); } else close(b.dataset.v);
      }));
    });
  }
  // The picture on the TV, the sound on a speaker (a Nest): the server keeps the two together.
  function sound() {
    return Catfin.sheet('Where the sound plays', (box, close) => {
      const look = async () => {
        box.innerHTML = '<p class="cast-wait"><span class="dot"></span>Looking for speakers at home…</p>';
        let list = [];
        try { list = ((await Catfin.get('/api/cast/devices', 30000)).devices || []).filter((d) => s && d.id !== s.device.id); } catch (_) { /* none, then */ }
        if (!s) return close(null);
        const on = s.sound && s.sound.id;
        const row = (id, name, note) => '<li><button data-id="' + Catfin.esc(id) + '" class="' + ((on || '') === id ? 'on' : '') + '"><span>' + Catfin.esc(name) +
          (note ? '<small>' + Catfin.esc(note) + '</small>' : '') + '</span>' + I('check') + '</button></li>';
        box.innerHTML = '<ul class="choices plain">' + row('', 'The TV itself') + list.map((d) => row(d.id, d.name, d.model !== d.name ? d.model : '')).join('') + '</ul>' +
          (on ? '<div class="delay"><p>The speaker is heard <b>' + (s.sound.delay / 1000).toFixed(2) + ' s</b> after the picture.</p>' +
            '<div class="sheet-btns"><button class="btn" data-d="-20">Sound earlier</button><button class="btn" data-d="20">Sound later</button></div></div>' : '') +
          '<div class="sheet-btns"><button class="btn" data-a="no">Done</button></div>';
        box.querySelectorAll('[data-id]').forEach((b) => b.addEventListener('click', async () => {
          try { await send('sound', { device: b.dataset.id || null }); } catch (e) { Catfin.toast(Catfin.esc(e.message)); }
          look();
        }));
        box.querySelectorAll('[data-d]').forEach((b) => b.addEventListener('click', async () => {
          try { await send('sound', { delay: s.sound.delay - Number(b.dataset.d) }); } catch (e) { Catfin.toast(Catfin.esc(e.message)); }
          look();
        }));
        box.querySelector('[data-a=no]').addEventListener('click', () => close(null));
      };
      look();
    });
  }

  // the button at the top of the app
  async function button() {
    if (s) { location.hash = '#/play/' + s.item; return; }
    if (!connected()) { await choose(); return; }
    const what = await Catfin.sheet('Connected to ' + tv.name, (box, close) => {
      box.innerHTML = '<p>What you open on this device plays on ' + Catfin.esc(tv.name) + '.</p><div class="sheet-btns"><button class="btn" data-v="other">Another TV</button><button class="btn main" data-v="off">Disconnect</button></div>';
      box.querySelectorAll('[data-v]').forEach((b) => b.addEventListener('click', () => close(b.dataset.v)));
    });
    if (what === 'off') connect(null);
    else if (what === 'other') await choose();
  }

  // ---------- the bar on the other pages
  let shown = '';
  function paintBar() {
    const bar = document.getElementById('castbar');
    const top = document.getElementById('casttop');
    const on = s ? s.device : connected();
    document.body.classList.toggle('casting', !!on);
    bar.hidden = !on;
    top.hidden = !available;
    top.classList.toggle('on', !!on);
    top.setAttribute('aria-label', on ? 'Connected to ' + on.name : 'Connect to a TV');
    if (!top.firstChild) top.innerHTML = I('cast');
    const paused = s && s.state === 'paused';
    if (s && s.duration) bar.style.setProperty('--at', (now() / s.duration * 100).toFixed(2) + '%');
    const want = s ? [s.item, s.device.id, paused].join() : on ? 'connected,' + on.id : '';
    if (want === shown) return;
    shown = want;
    if (!on) return;
    if (!s) {
      bar.innerHTML = '<span class="what">' + I('cast') + '<span class="grow"><b>Connected to ' + Catfin.esc(on.name) + '</b><span>Pick something to play there</span></span></span>' +
        '<button class="pbtn" data-c="off" aria-label="Disconnect">' + I('x') + '</button>';
      return;
    }
    bar.innerHTML = '<a href="#/play/' + s.item + '">' + (s.art ? '<img src="' + Catfin.esc(s.art) + '" alt="">' : I('cast')) + '<span class="grow"><b>' + Catfin.esc(s.title) + '</b><span>' + Catfin.esc((s.label ? s.label + ' · ' : '') + 'on ' + s.device.name) + '</span></span></a>' +
      '<button class="pbtn" data-c="toggle" aria-label="' + (paused ? 'Play' : 'Pause') + '">' + I(paused ? 'play' : 'pause') + '</button>' +
      '<button class="pbtn" data-c="stop" aria-label="Stop">' + I('x') + '</button><i class="at"></i>';
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest('#castbar [data-c]');
    if (!b) return;
    if (b.dataset.c === 'off') connect(null);
    else if (b.dataset.c === 'stop') tell('stop');
    else { press(s.state === 'paused' ? 'playing' : 'paused'); paintBar(); }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('load', () => { document.getElementById('casttop').addEventListener('click', button); refresh(); });

  return { refresh, send, load, video, choose, leave, setVolume, louder, disconnect: () => connect(null), ready: () => !!s || (available && !!connected()), session: () => s, available: () => available, onChange: (fn) => { listener = fn; } };
})();
