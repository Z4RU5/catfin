// Playing on a Chromecast: the server drives it (server/catfin_cast.py), this page is only the remote control and may be
// closed meanwhile. Cast.video(item) looks like a <video> to the player (player.js), so the same buttons, seek bar,
// Skip intro and subtitles panel work on the TV. Also here: choosing the TV, and the small bar that shows on every other
// page while something plays there. The button at the top of the app connects first, with nothing playing yet. What is opened on
// this device then plays on that TV, until it is disconnected (or forgotten for a few hours). The TV can also show Catfin's
// own menu (tv.js), with this page as the remote for it (remote()): when asked to, or always (`always`, a choice per device).
'use strict';

window.Cast = (() => {
  const I = (n) => window.icon(n);
  let s = null;            // what plays there, as the server last told it, and `at`: when it told it
  let menu = null;         // the TV shows Catfin's menu: { device, state, volume, muted }
  let available = false;   // does this server have the cast agent
  let listener = () => {};
  let gen = 0;             // an answer asked for before the latest command is old news
  let hold = {};           // just pressed: state, volume, muted, position: { v, until }, kept until the TV has followed
  let tv = null;           // the TV this device is connected to: { id, name, t: last used }
  try { tv = JSON.parse(localStorage.getItem('catfin.tv')); } catch (_) { /* none */ }
  const ALWAYS = 'catfin.tvmenu';
  let always = false;      // the menu opens on the TV by itself when connecting, and comes back after a video
  try { always = localStorage.getItem(ALWAYS) === '1'; } catch (_) { /* no storage */ }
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
  // the menu, where it is on the TV this device is connected to
  const ours = () => (menu && tv && menu.device.id === tv.id ? menu : null);
  function disconnect() {
    const id = tv && tv.id;
    connect(null);
    if (id && !s) send('close', { device: id }).catch(() => {});  // (a video there plays on, as it always did)
  }
  // plays this there: on the TV something plays on already, else on the connected one
  function load(item) {
    return send('load', { item, menu: always, device: s ? s.device.id : (connected() || {}).id });
  }

  // ---------- the server
  function take(r) {
    if (!r || r.available === undefined) return;
    available = r.available;
    const was = s, had = ours();
    s = r.session || null;
    menu = r.menu || null;
    if (ours() && performance.now() < (hold.volume || {}).until) menu.volume = hold.volume.v;
    if (ours() && performance.now() < (hold.muted || {}).until) menu.muted = hold.muted.v;
    if (s) {
      s.at = performance.now();
      if (tv && tv.id === s.device.id && Date.now() - tv.t > 60e3) connect(tv);  // still in use
      for (const [k, h] of Object.entries(hold)) {
        if (s.at < h.until && s.item === h.item && (k !== 'state' || ['playing', 'paused'].includes(s.state))) s[k] = h.v;
      }
    }
    run();
    paintRemote();
    if (had && !s && !menu && r.ended && r.ended.why) Catfin.toast(Catfin.esc(r.ended.why), 6000);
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

  // while something plays, or the menu is there: the clock every half second, the server every second
  function run() {
    paintBar();
    volumeKeys();
    if (!s && !ours()) { clearInterval(timer); timer = null; return; }
    if (timer) return;
    timer = setInterval(() => {
      if (document.hidden) return;
      beat += 1;
      if (beat % 2) refresh(); else if (s) listener(s, null);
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
    const on = s || ours();
    if (on) on.volume = level;
    keep('volume', level, 2000);
    if (on && on.muted && level > 0) { on.muted = false; keep('muted', false, 2000); }  // (the server does the same)
    clearTimeout(volumeTimer);
    volumeTimer = setTimeout(() => tell('volume', { level }), 120);
  }

  function louder(by) {
    const on = s || ours();
    if (!on || on.volume === null) return;
    setVolume(Math.max(0, Math.min(1, Math.round((on.volume + by) * 100) / 100)));
    if (s) listener(s, null); else paintRemote();
  }
  // in the Android app: the phone's own volume buttons, on every page while the TV plays or shows the menu
  let keys = false;
  function volumeKeys() {
    const tvOn = s || ours(), on = !!tvOn && tvOn.volume !== null;
    if (!window.Native || on === keys) return;
    keys = on;
    window.Native.casting(on, (by) => {
      louder(by * 0.05);
      const now = s || ours();
      if (now && !remoteBox && !document.body.classList.contains('playing')) Catfin.toast(Catfin.esc(now.device.name) + ': sound ' + Math.round(now.volume * 100) + '%', 1200);
    });
  }

  // ---------- choosing
  // Which Chromecast? Starts the video there; true once the server has taken it on.
  // Without a video it connects, and the TV shows the menu.
  function choose(id, position) {
    return Catfin.sheet(id ? 'Play on a TV' : 'Connect to a TV', (box, close) => {
      const start = async (device, name) => {
        box.innerHTML = '<p class="cast-wait"><span class="dot"></span>Starting on ' + Catfin.esc(name) + '…</p>';
        try { if (id) await send('load', { item: id, device, position, menu: always }); else if (always) await send('menu', { device }); else if (!s && menu && menu.device.id !== device) await send('close', { device: menu.device.id }); connect({ id: device, name }); close(true); } catch (e) { look(e.message); }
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
  // While it plays there: 'here' (carry on on this device), 'stop', or null.
  function leave() {
    return Catfin.sheet('Playing on ' + s.device.name, (box, close) => {
      box.innerHTML = '<div class="sheet-btns"><button class="btn" data-v="stop">Stop</button><button class="btn main" data-v="here">Carry on here</button></div>';
      box.querySelectorAll('[data-v]').forEach((b) => b.addEventListener('click', () => close(b.dataset.v)));
    });
  }

  // the button at the top of the app
  async function button() {
    if (s) { location.hash = '#/play/' + s.item; return; }
    if (ours()) return remote();
    if (connected()) return manage();
    if (!await choose()) return;
    if (always) remote(); else Catfin.toast('Connected to ' + Catfin.esc(tv.name) + '. What you open plays there.');
  }
  async function manage() {
    const what = await Catfin.sheet('Connected to ' + tv.name, (box, close) => {
      box.innerHTML = '<p>What you open on this device plays on ' + Catfin.esc(tv.name) + '.</p><ul class="choices plain"><li><button data-v="menu"><span>Show Catfin’s menu on the TV<small>This device is the remote for it</small></span></button></li>' +
        '<li><button data-v="always" aria-pressed="' + always + '"><span>Open that menu whenever I connect<small>' + (always ? 'On' : 'Off') + '</small></span></button></li></ul>' +
        '<div class="sheet-btns"><button class="btn" data-v="other">Another TV</button><button class="btn main" data-v="off">Disconnect</button></div>';
      box.querySelectorAll('[data-v]').forEach((b) => b.addEventListener('click', () => {
        if (b.dataset.v !== 'always') return close(b.dataset.v);
        always = !always;
        try { localStorage.setItem(ALWAYS, always ? '1' : '0'); } catch (_) { /* this visit only */ }
        b.setAttribute('aria-pressed', always);
        b.querySelector('small').textContent = always ? 'On' : 'Off';
      }));
    });
    if (what === 'menu') remote();
    else if (what === 'off') { await closeRemote(); disconnect(); }
    else if (what === 'other' && await choose()) { if (always || remoteBox) remote(); run(); paintRemote(); }  // (the remote is for that one now)
  }

  // ---------- the remote for the menu on the TV: it lies over the page it was opened on (a layer: back puts it away)
  let remoteBox = null, leaveRemote = null;
  let browsing = false;  // the remote was put away for the app's own pages: after a video it doesn't come back by itself
  // Every press goes off by itself at once, without waiting for the answer to the one before. They are numbered, so that
  // the server can put them back in order when one overtakes another.
  const hand = Math.random().toString(36).slice(2, 12);
  let pressed = 0, unanswered = 0, took = 0;  // took: how long the last answer needed (for the server's log)
  async function pressKey(key) {
    if (!connected()) return;
    if (navigator.vibrate) navigator.vibrate(8);
    const no = ++pressed, t = performance.now();
    unanswered += 1;
    tv.t = Date.now();
    gen += 1;
    try {
      const r = await Catfin.post('/api/cast', { do: 'key', key, device: tv.id, from: hand, no, took });
      took = Math.round(performance.now() - t);
      if (no === pressed) { gen += 1; take(r); }  // (an older answer knows less)
      if (r.error) throw new Error(r.error);
    } catch (e) {
      if (no === pressed) Catfin.toast(Catfin.esc(e instanceof Catfin.NoNetwork ? 'No connection to ' + Catfin.host() + '.' : e.message));
    } finally { unanswered -= 1; }
  }
  function remote() {
    if (remoteBox || !connected()) return;
    browsing = false;
    if (!s && !ours()) send('menu', { device: tv.id }).catch((e) => Catfin.toast(Catfin.esc(e instanceof Catfin.NoNetwork ? 'No connection to ' + Catfin.host() + '.' : e.message), 6000));
    const key = (k, icon, label, cls = '') => '<button class="' + cls + '" data-key="' + k + '" aria-label="' + label + '">' + I(icon) + '</button>';
    const box = remoteBox = document.createElement('div');
    box.className = 'remote';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-label', 'Remote control');
    box.innerHTML = '<div class="head"><button class="pbtn" data-r="close" aria-label="Put the remote away">' + I('down') + '</button><p aria-live="polite"><small></small><b></b></p><button class="pbtn on" data-r="tv" aria-label="The TV">' + I('cast') + '</button></div>' +
      '<div class="pad">' + key('up', 'down', 'Up', 'up') + key('left', 'back', 'Left', 'left') + '<button class="ok" data-key="ok">OK</button>' + key('right', 'back', 'Right', 'right') + key('down', 'down', 'Down', 'down') + '</div>' +
      '<div class="keys"><button data-key="back">' + I('back') + '<small>Back</small></button><button data-key="play">' + I('play') + '<small>Play</small></button><button data-key="home">' + I('home') + '<small>Home</small></button></div>' +
      '<div class="vol"><button class="pbtn" data-r="mute" aria-label="Sound on the TV"></button><input type="range" min="0" max="100" aria-label="Volume on the TV"></div>' +
      '<button class="btn also" data-r="app">' + I('phone') + 'Browse on this device</button>';
    document.body.appendChild(box);
    leaveRemote = Catfin.layer(() => { if (remoteBox) browsing = true; dropRemote(); });
    // an arrow held down goes on by itself
    let held = null;
    const letGo = () => { clearTimeout(held); held = null; };
    box.addEventListener('pointerdown', (e) => {
      const b = e.target.closest('[data-key]');
      if (!b || e.button > 0) return;
      const k = b.dataset.key;
      let more = 40;  // (should the finger's leaving ever get lost)
      const again = () => { if (document.hidden || !remoteBox || !more--) return letGo(); if (unanswered < 4) pressKey(k); held = setTimeout(again, 130); };
      letGo();
      pressKey(k);
      if (['up', 'down', 'left', 'right'].includes(k)) held = setTimeout(again, 380);
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach((t) => box.addEventListener(t, letGo));
    box.addEventListener('contextmenu', (e) => e.preventDefault());
    box.addEventListener('click', (e) => {
      const b = e.target.closest('button');
      if (!b) return;
      if (b.dataset.key) { if (e.detail === 0) pressKey(b.dataset.key); }  // (from a keyboard: there was no pointer)
      else if (b.dataset.r === 'close' || b.dataset.r === 'app') { browsing = true; closeRemote(); }
      else if (b.dataset.r === 'tv') manage();
      else if (b.dataset.r === 'mute' && ours()) { const on = !menu.muted; menu.muted = on; keep('muted', on, 2000); tell('volume', { muted: on }); paintRemote(); }
    });
    const vol = box.querySelector('.vol input');
    vol.addEventListener('input', () => setVolume(vol.value / 100));
    remoteShown = '';
    paintRemote();
    run();
  }
  let remoteShown = '';
  function paintRemote() {
    if (!remoteBox) return;
    if (s) {  // something plays there now: the player is the remote for that
      const to = '#/play/' + s.item;
      closeRemote().then(() => { if (s && location.hash !== to) location.hash = to; });
      return;
    }
    if (!tv) { closeRemote(); return; }
    const m = ours(), on = m && m.volume !== null;
    const want = [tv.name, m && m.state, on, m && m.muted].join();
    if (want !== remoteShown) {
      remoteShown = want;
      remoteBox.querySelector('.head small').textContent = !m ? 'Press any button to open the menu on' : m.state === 'open' ? 'Remote for' : 'Opening the menu on';
      remoteBox.querySelector('.head b').textContent = tv.name;
      remoteBox.classList.toggle('wait', !!m && m.state !== 'open');
      remoteBox.querySelector('.vol').style.visibility = on ? '' : 'hidden';
      remoteBox.querySelector('[data-r=mute]').innerHTML = I(m && m.muted ? 'mute' : 'volume');
    }
    const v = remoteBox.querySelector('.vol input');
    if (on && !v.matches(':active')) v.value = m.muted ? 0 : Math.round(m.volume * 100);
  }
  function dropRemote() {
    const box = remoteBox;
    if (!box) return;
    remoteBox = null;
    box.classList.add('out');
    setTimeout(() => box.remove(), 200);
  }
  function closeRemote() {
    if (!remoteBox) return Promise.resolve();
    dropRemote();
    return leaveRemote();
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
    const want = s ? [s.item, s.device.id, paused].join() : on ? ['connected', on.id, !!ours()].join() : '';
    if (want === shown) return;
    shown = want;
    if (!on) return;
    if (!s) {
      bar.innerHTML = '<button class="what" data-c="' + (ours() ? 'remote' : 'manage') + '">' + I('cast') + '<span class="grow"><b>Connected to ' + Catfin.esc(on.name) + '</b><span>What you open plays there</span></span></button><button class="btn" data-c="remote">' + I('remote') + (ours() ? 'Remote' : 'TV menu') + '</button>' +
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
    if (b.dataset.c === 'off') disconnect();
    else if (b.dataset.c === 'remote') remote();
    else if (b.dataset.c === 'manage') manage();
    else if (b.dataset.c === 'stop') tell('stop');
    else { press(s.state === 'paused' ? 'playing' : 'paused'); paintBar(); }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('load', () => { document.getElementById('casttop').addEventListener('click', button); refresh(); });

  return { refresh, send, load, video, choose, leave, setVolume, louder, disconnect, remote, browsing: () => browsing, menu: ours, ready: () => !!s || (available && !!connected()), session: () => s, available: () => available, onChange: (fn) => { listener = fn; } };
})();
