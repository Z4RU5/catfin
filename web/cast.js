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
    if (s && s.note && s.note !== (was && was.note)) Catfin.toast(Catfin.esc(s.note), 6000);  // (the sound came back to the TV)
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
          (on ? '<div class="delay"><p>' + (s.sound.state === 'making' ? 'Preparing the sound for ' + Catfin.esc(s.sound.name) + '… The TV plays it meanwhile.' :
            'The speaker plays <b>' + (s.sound.delay / 1000).toFixed(2) + ' s</b> ahead, for the time it takes to be heard.') + '</p>' +
            '<div class="sheet-btns"><button class="btn main" data-a="tune">' + I('volume') + 'Tune it by watching</button></div></div>' : '') +
          '<div class="sheet-btns"><button class="btn" data-a="no">Done</button></div>';
        box.querySelectorAll('[data-id]').forEach((b) => b.addEventListener('click', async () => {
          try { await send('sound', { device: b.dataset.id || null }); } catch (e) { Catfin.toast(Catfin.esc(e.message)); }
          look();
        }));
        box.querySelector('[data-a=no]').addEventListener('click', () => close(null));
        const m = box.querySelector('[data-a=tune]');
        if (m) m.addEventListener('click', () => { close(null); tune(); });
      };
      look();
    });
  }

  // ---------- tuning by eye and ear: the TV shows things hitting each other, the speaker plays the hits; the buttons move
  // the sound until each lands with its picture. Kept for this TV and speaker (the server stores it at once).
  async function tune() {
    if (s && !s.sound) {
      Catfin.toast('Choose a speaker for the sound first: the cast button, then “Sound on …”.', 7000);
      return;
    }
    if (!s && !connected() && !(await choose())) return;
    const where = s ? s.device : tv;
    try { await send('tune', { device: where.id }); } catch (e) { Catfin.toast(Catfin.esc(e instanceof Catfin.NoNetwork ? 'No connection to ' + Catfin.host() + '.' : e.message), 7000); return; }
    let was = null, seen = false;  // was: the delay before (ms), once the speaker is there
    let want = null, last = 0, chain = Promise.resolve(), soon = null;  // want: the delay asked for (ms), shown at once; last: the last tap
    const on = () => s && s.item === 'measure' && s.sound;
    const said = (ms) => ms === 0 ? 'with the picture' : Math.abs(ms) + ' ms ' + (ms > 0 ? 'earlier' : 'later');
    await Catfin.sheet('Tune the sound', (box, close) => {
      const ms = (v) => (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v) + ' ms';
      box.innerHTML = '<div class="tune">' +
        '<p class="tune-help">Watch the hits on ' + Catfin.esc(where.name) + ' and listen. Each change starts the clip again on both for a second, so it’s exact. Sound comes after the flash: tap <b>earlier</b>. Sound comes before it: tap <b>later</b>.</p>' +
        '<div class="tune-now"><b></b><small></small></div>' +
        '<div class="tune-keys">' + [-50, -10, 10, 50].map((d) => '<button class="btn" data-d="' + d + '"><b>' + Math.abs(d) + ' ms</b><small>' + (d > 0 ? 'earlier' : 'later') + '</small></button>').join('') + '</div>' +
        '<div class="sheet-btns"><button class="btn" data-a="undo" hidden></button><button class="btn main" data-a="done">Done</button></div></div>';
      const big = box.querySelector('.tune-now b'), note = box.querySelector('.tune-now small'), undo = box.querySelector('[data-a=undo]');
      const keys = box.querySelectorAll('[data-d]');
      const paint = () => {
        if (on() && was === null) { was = s.sound.delay; want = was; }
        const ready = on() && s.state === 'playing' && s.sound.state === 'playing';
        big.textContent = want === null ? '…' : ms(want);
        note.textContent = !ready ? (seen && last ? 'Starting both again, ' + said(last) + '…' : 'Starting on ' + where.name + '…') : last ? 'Moved ' + said(last) + '. Listen to a few hits.' : want < 0 ? 'The sound is held back this much' : want > 0 ? 'The sound is sent this much ahead' : 'No offset';
        keys.forEach((b) => { b.disabled = !on(); });
        undo.hidden = want === null || want === was;
        if (!undo.hidden) undo.textContent = 'Back to ' + ms(was);
      };
      keys.forEach((b) => b.addEventListener('click', () => move(want + Number(b.dataset.d), Number(b.dataset.d))));
      undo.addEventListener('click', () => move(was, was - want));
      box.querySelector('[data-a=done]').addEventListener('click', () => close(null));
      // each tap goes to the server at once, one after another (never two at a time), and shows straight away
      // taps in quick succession add up and go together: each change starts the clip again on both, together (a second or two)
      const move = (to, by) => {
        if (want === null) return;
        last = want === to ? 0 : (soon ? last : 0) + by;
        want = to;
        paint();
        clearTimeout(soon);
        soon = setTimeout(() => {
          soon = null;
          chain = chain.then(() => send('sound', { delay: want })).catch((e) => Catfin.toast(Catfin.esc(e.message))).then(() => { if (box.isConnected) paint(); });
        }, 700);
      };
      paint();
      const started = performance.now();
      const t = setInterval(() => {
        if (!box.isConnected) return clearInterval(t);
        refresh().then(() => {
          if (on()) { seen = true; if (box.isConnected) paint(); }
          else if (seen || performance.now() - started > 60e3) { Catfin.toast(seen ? 'The tuning stopped on the TV.' : 'The tuning didn’t start on ' + Catfin.esc(where.name) + '.', 6000); close(null); }
        });
      }, 1000);
    });
    await new Promise((r) => setTimeout(r, soon ? 750 : 0));  // (a tap still waiting goes first)
    await chain;
    const end = on() ? { delay: s.sound.delay, name: s.sound.name } : null;
    try { if (on()) await send('measured'); } catch (_) { /* nothing was playing any more */ }
    if (end && was !== null && end.delay !== was) Catfin.toast((end.delay > 0 ? '+' : end.delay < 0 ? '−' : '') + Math.abs(end.delay) + ' ms kept for ' + Catfin.esc(where.name) + ' and ' + Catfin.esc(end.name) + '.', 4000);
  }

  // ---------- measuring how much later the speaker is heard
  // The server plays a clip: the TV clicks low (1 kHz) every 3 s, the speaker high (3 kHz) halfway between, each
  // through its own player, kept together as a film's sound is. This phone listens to both at once, where its owner
  // sits; how far the high clicks are from 1.5 s after the low ones is what the speaker is late (or early), up to 1.5 s
  // either way. Twice: the second time only checks the first.
  const LOW = 1000, HIGH = 3000, EVERY = 3;
  const ROUNDS = 5, STEADY = 4, AGREE = 40;  // checks at most; seconds in step before listening; ms two checks must agree within
  function goertzel(x, from, n, f, sr) {
    const w = 2 * Math.PI * f / sr, c = 2 * Math.cos(w);
    let a = 0, b = 0;
    for (let i = from; i < from + n; i++) { const t = x[i] + c * a - b; b = a; a = t; }
    return a * a + b * b - c * a * b;
  }
  // When a click starts, in seconds after the last multiple of EVERY in the recording, and how clearly it stands out
  function onset(x, sr, f) {
    const n = Math.round(sr * 0.01), hop = Math.round(sr * 0.001), bins = EVERY * 1000;  // 10 ms windows, every 1 ms
    const fold = new Float64Array(bins), count = new Float64Array(bins);
    for (let i = 0; i + n <= x.length; i += hop) {
      const k = Math.floor(((i + n / 2) / sr % EVERY) / EVERY * bins);
      fold[k] += goertzel(x, i, n, f, sr);
      count[k] += 1;
    }
    for (let k = 0; k < bins; k++) fold[k] /= count[k] || 1;
    let top = 0;
    for (let k = 1; k < bins; k++) if (fold[k] > fold[top]) top = k;
    const sorted = Array.from(fold).sort((p, q) => p - q), floor = sorted[bins >> 1];
    const half = floor + (fold[top] - floor) / 2;
    let k = top;  // back from the loudest moment to where it rose through half: the start
    for (let i = 0; i < bins / 2 && fold[(k - 1 + bins) % bins] > half; i++) k = (k - 1 + bins) % bins;
    const prev = fold[(k - 1 + bins) % bins], at = k - (fold[k] - half) / Math.max(fold[k] - prev, 1e-12);
    return { at: (at + bins) % bins / bins * EVERY, clear: fold[top] / Math.max(floor, 1e-12) };
  }
  // How much later the speaker is heard than the TV (seconds; below 0: earlier), or null when the clicks weren't clear
  function apart(x, sr) {
    const low = onset(x, sr, LOW), high = onset(x, sr, HIGH);
    if (low.clear < 8 || high.clear < 8) return low.clear < 8 && high.clear >= 8 ? 'tv' : high.clear < 8 && low.clear >= 8 ? 'speaker' : null;
    let d = high.at - low.at - EVERY / 2;
    while (d < -EVERY / 2) d += EVERY;
    while (d >= EVERY / 2) d -= EVERY;
    return d;
  }
  async function listen(seconds) {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    try {
      await ctx.resume();
      const src = ctx.createMediaStreamSource(stream), proc = ctx.createScriptProcessor(4096, 1, 1), parts = [];
      let got = 0;
      const want = Math.round(seconds * ctx.sampleRate);
      await new Promise((done) => {
        proc.onaudioprocess = (e) => {
          if (got >= want) return;
          parts.push(new Float32Array(e.inputBuffer.getChannelData(0)));
          got += e.inputBuffer.length;
          if (got >= want) done();
        };
        src.connect(proc);
        proc.connect(ctx.destination);  // (some browsers only run it when it leads somewhere; it outputs silence)
      });
      src.disconnect(); proc.disconnect();
      const x = new Float32Array(got);
      let at = 0;
      for (const p of parts) { x.set(p, at); at += p.length; }
      return { x, sr: ctx.sampleRate };
    } finally {
      stream.getTracks().forEach((t) => t.stop());
      ctx.close();
    }
  }
  async function measure(box) {
    const say = (html) => { box.innerHTML = '<p class="cast-wait"><span class="dot"></span>' + html + '</p>'; };
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      Catfin.toast(window.Native ? 'The app can’t use the microphone yet. Open Catfin in Chrome on this phone to measure.' : 'This browser can’t use the microphone.', 7000);
      return;
    }
    say('Starting… Allow the microphone if asked.');
    let was = null;
    try {
      (await navigator.mediaDevices.getUserMedia({ audio: true })).getTracks().forEach((t) => t.stop());  // (asks now, not in the middle)
      await send('measure');
      was = s && s.sound ? s.sound.delay : 0;  // ms: kept if the rounds don't agree
      const found = [];  // per round: the delay (ms) that would put the speaker exactly with the TV
      const pause = (ms) => new Promise((r) => setTimeout(r, ms));
      let done = null, again = 0;
      for (let round = 1; round <= ROUNDS && done === null; round++) {
        say('Clicks from the TV and ' + Catfin.esc(s.sound.name) + '. Hold the phone where you sit and keep quiet…' + (round > 1 ? ' (check ' + round + ')' : ''));
        // the two must have stayed in step by themselves for a while: what is heard then is the speaker's own delay
        const end = performance.now() + 60e3;
        while (!(s && s.item === 'measure' && s.state === 'playing' && s.sound && s.sound.state === 'playing' && s.sound.steady >= STEADY)) {
          if (!s || s.item !== 'measure' && performance.now() > end - 40e3) throw new Error('The clicks didn’t start.');
          if (performance.now() > end) throw new Error('The TV and ' + Catfin.esc(s.sound ? s.sound.name : 'the speaker') + ' didn’t settle into step. Nothing was changed.');
          await pause(500);
          await refresh();
        }
        if (s.position > s.duration - 30 && again++ < 3) { await send('measure'); round--; continue; }  // (the clip is nearly over: from the start)
        // left alone while it listens; the server notes how far apart the two say they are, and that is added to what is heard
        const used = s.sound.delay;
        await send('listen');
        const { x, sr } = await listen(16);
        const d = apart(x, sr);
        await send('listened', { d: typeof d === 'number' ? Math.round(d * 1000) : null });
        if (!s || s.item !== 'measure' || !s.sound) throw new Error('The clicks stopped before the phone was done.');
        if (d === 'tv') throw new Error('The phone heard the speaker but not the TV. Turn the TV up a little and try again.');
        if (d === 'speaker') throw new Error('The phone heard the TV but not ' + Catfin.esc(s.sound.name) + '. Turn it up a little and try again.');
        if (d === null) throw new Error('The clicks weren’t clear enough. Turn both up a little, or hold the phone closer, and try again.');
        found.push(used + d * 1000 + (s.sound.heard || 0));
        const n = found.length;
        if (n >= 2 && Math.abs(found[n - 1] - found[n - 2]) <= AGREE) done = (found[n - 1] + found[n - 2]) / 2;
        else if (Math.abs(found[n - 1] - used) > 15) await send('sound', { delay: Math.round(found[n - 1]) });  // (closer for the next check)
      }
      if (done === null) {
        await send('sound', { delay: was });
        throw new Error('The checks didn’t agree (' + found.map((f) => Math.round(f - was) + ' ms').join(', ') + '), so the setting stays as it was. Try again somewhere quieter.');
      }
      await send('sound', { delay: Math.round(done) });
      await send('measured');
      const by = Math.round(done - was);
      Catfin.toast(Math.abs(by) <= 15 ? 'Measured: it was already right.' : 'Measured: ' + Catfin.esc(s && s.sound ? s.sound.name : 'the speaker') + ' was ' + Math.abs(by) + ' ms ' +
        (by > 0 ? 'late' : 'early') + '. Two checks agreed, and it’s set now.', 8000);
    } catch (e) {
      try { if (typeof was === 'number') await send('sound', { delay: was }); } catch (_) { /* gone */ }
      try { await send('measured'); } catch (_) { /* nothing was playing any more */ }
      Catfin.toast(Catfin.esc(e && e.name === 'NotAllowedError' ? 'The microphone wasn’t allowed.' : e.message), 7000);
    }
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

  return { apart, tune, refresh, send, load, video, choose, leave, setVolume, louder, disconnect, remote, browsing: () => browsing, menu: ours, ready: () => !!s || (available && !!connected()), session: () => s, available: () => available, onChange: (fn) => { listener = fn; } };
})();
