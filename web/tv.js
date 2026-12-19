// Catfin's menu on the TV: the page a Chromecast shows while nothing plays (server/tvmenu.py serves it). The phone is the
// remote control: its buttons arrive through `keys`, one waiting question after the other. A page here is a few rows of
// things, one of them has the highlight; pages lie on a stack, Back takes the top one off. What is picked plays in
// Google's own player, which takes this page's place; afterwards it is opened anew and goes back to where it was.
// (A keyboard works too: arrows, Enter, Escape, H, space.) A Chromecast's browser may be years old: plain JavaScript.
'use strict';

(() => {
  const $ = (s) => document.querySelector(s);
  const I = (n) => window.icon(n);
  const REST = 5 * 60e3;    // after this long without a button the screen goes dark, with the time on it
  const FRESH = 10e3;       // how often a page looks again while something on it is getting ready
  const esc = (s) => String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const url = (u) => (u ? u.replace(/^\//, '') : null);  // ("/art/…" in the app is "art/…" below this page)
  const art = (x) => (x && x.art) || {};

  // ---------- the server
  const ask = (path, opts) => fetch(path, Object.assign({ cache: 'no-store' }, opts)).then((r) => r.json().then((d) => {
    if (!r.ok) throw new Error(d.error || 'That didn’t work.');
    return d;
  }));
  const tell = (path, body) => ask(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

  // ---------- words
  function minutes(sec) {
    const m = Math.round((sec || 0) / 60);
    return !m ? '' : m >= 60 ? Math.floor(m / 60) + ' h' + (m % 60 ? ' ' + (m % 60) + ' min' : '') : m + ' min';
  }
  const left = (x) => { const s = (x.duration || 0) - x.position; return s > 60 ? minutes(s) + ' left' : 'almost done'; };
  const ep = (x) => 'S' + x.season + ' E' + x.episode + (x.episode_title ? ' · ' + x.episode_title : '');
  const going = (x) => x.position > 30 && !x.watched;
  const ready = (x) => x.where === 'server' && x.playable;
  const busy = (x) => x.where === 'queued' || x.where === 'copying' || (x.where === 'server' && !x.playable && ['new', 'needs_convert', 'converting'].indexOf(x.status) >= 0);
  const state = (x) => (ready(x) ? '' : x.where === 'copying' && x.copy && x.copy.size ? 'Getting ready ' + Math.floor(100 * x.copy.done / x.copy.size) + '%'
    : busy(x) ? 'Getting ready' : x.where === 'gone' ? 'Not on the drive' : x.where === 'server' ? 'Can’t be played' : 'Not ready yet');
  function facts(x, more) {
    const year = x.kind === 'show' && x.first_year ? x.first_year + (x.ended === x.first_year ? '' : '–' + (x.ended || '')) : x.year || x.first_year;
    return '<div class="facts">' + [year].concat(more || [], (x.genres || []).slice(0, 3).join(', ')).filter(Boolean).map((p) => '<span>' + esc(p) + '</span>').join('') +
      (x.imdb ? '<span><b>IMDb</b>' + x.imdb.toFixed(1) + '</span>' : '') + (x.rt ? '<span class="rt"><b>RT</b>' + esc(x.rt) + '</span>' : '') + '</div>';
  }
  const about = (title, sub, line, text) => '<h1>' + esc(title) + '</h1>' + (sub ? '<div class="sub">' + esc(sub) + '</div>' : '') + (line || '') + (text ? '<p>' + esc(text) + '</p>' : '');

  // ---------- things: { id, html, cls, info, pic, ok, seen }
  const bar = (x) => {
    const p = x.duration ? Math.min(100, Math.round(100 * x.position / x.duration)) : 0, done = x.watched && !(x.position > 30);
    return '<div class="bar' + (done ? ' done' : p ? '' : ' none') + '"><i style="width:' + (done ? 100 : p) + '%"></i></div>';
  };
  // pictures in the order they are tried: one that isn't there gives way to the next (data-src: fetched once it is near)
  const pic = (list, word) => '<div class="pic"><span>' + esc(word) + '</span><img alt="" data-src="' + esc(list.filter(Boolean).map(url).join(' ')) + '"></div>';
  const frame = (x, at) => (x.file_id && x.duration ? '/thumb/' + x.file_id + '/' + at + '.jpg' : null);
  const early = (x) => frame(x, Math.round(x.duration * 0.12 / 10) * 10);  // (the same seconds as in the app, whose pictures these are)

  function poster(x) {
    const show = x.kind === 'show', away = show ? !x.on_server : !ready(x), n = show ? x.seasons.length : 0;
    const word = !show ? state(x) || x.year || x.first_year : away ? (x.busy ? 'Getting ready' : 'Not ready yet') : n === 1 && x.seasons[0] !== 1 ? 'Season ' + x.seasons[0] : n + (n === 1 ? ' season' : ' seasons');
    return { id: x.id, cls: away ? 'away' : '', pic: art(x).backdrop,
      html: pic([art(x).poster], x.title) + '<div class="n">' + esc(x.title) + '</div><div class="m">' + esc(word) + '</div>',
      info: about(x.title, '', facts(x, show ? [] : [minutes(x.duration)]), x.summary),
      ok: () => open(show ? 'show' : 'film', x.id) };
  }
  function goingOn(x) {
    const series = x.kind === 'episode', of = series ? x.show : x;
    return { id: x.id, cls: 'wide' + (ready(x) ? '' : ' away'), pic: art(of).backdrop,
      html: pic([going(x) && frame(x, Math.floor(x.position / 10) * 10), art(x).still, early(x), art(of).backdrop], of.title) + bar(x) +
        '<div class="n">' + esc(of.title) + '</div><div class="m">' + esc((series ? 'S' + x.season + ' E' + x.episode + ' · ' : '') + (state(x) || (going(x) ? left(x) : 'Up next'))) + '</div>',
      info: about(of.title, series ? ep(x) : '', facts(series ? {} : x, [going(x) ? left(x) : minutes(x.duration)]), x.summary || of.summary),
      ok: () => (ready(x) ? start(x, of.title) : open(series ? 'show' : 'film', of.id)) };
  }
  const button = (id, icon, word, ok) => ({ id, cls: 'btn', html: I(icon) + '<span>' + esc(word) + '</span>', ok });
  // what can be done with one episode or film
  function buttons(x, title, which) {
    if (!ready(x)) return [button('play', busy(x) ? 'down' : 'ready', busy(x) || x.where === 'gone' || x.where === 'server' ? state(x) : 'Get' + (which || ' it') + ' ready', () => fetchIt(x))];
    const out = [button('play', 'play', (going(x) ? 'Resume' : 'Play') + which, () => start(x, title))];
    if (going(x)) out.push(button('again', 'replay', 'From the start', () => start(x, title, true)));
    return out;
  }

  // ---------- pages: { kind, id, rows: [{ name, items, c }], r, info, pic, snap, busy }; r and c: where the highlight is
  const build = {
    home: (d) => ({ snap: true, rows: [['Continue watching', d.continue.map(goingOn)], ['Series', d.shows.map(poster)], ['Movies', d.films.map(poster)], ['Watched', d.watched.filter((x) => !x.gone).map(poster)]]
      .filter((r) => r[1].length).map((r) => ({ name: r[0], items: r[1] })),
    busy: d.continue.concat(d.films).some(busy) || d.shows.some((s) => s.busy) }),
    show: (d, page) => {
      const all = [].concat.apply([], d.seasons.map((s) => s.episodes)), up = all.find((e) => e.id === d.up_next);
      if (!d.seasons.some((s) => s.season === page.season)) page.season = up ? up.season : d.seasons[0].season;
      const rows = up ? [{ name: 'do', items: buttons(up, d.title, ' S' + up.season + ' E' + up.episode) }] : [];
      if (d.seasons.length > 1) {
        rows.push({ name: 'seasons', at: 's' + page.season, items: d.seasons.map((s) => ({ id: 's' + s.season, cls: 'tab' + (s.season === page.season ? ' pick' : ''), html: 'Season ' + s.season,
          seen: () => { if (page.season !== s.season) { page.season = s.season; make(page, d); draw(); } }, ok: () => move('down') })) });
      }
      rows.push({ name: 'episodes', at: up && up.id, items: d.seasons.find((s) => s.season === page.season).episodes.map((e) => ({ id: e.id, cls: 'wide' + (ready(e) ? '' : ' away'),
        html: pic([art(e).still, early(e), art(d).backdrop], 'Episode ' + e.episode) + bar(e) + '<div class="n">' + esc(e.episode + '. ' + (e.episode_title || 'Episode ' + e.episode)) + '</div><div class="m">' +
          esc(state(e) || (going(e) ? left(e) : minutes(e.duration))) + '</div>',
        info: about(d.title, ep(e), facts({ imdb: e.imdb }, [minutes(e.duration), e.watched ? 'Watched' : '']), e.summary), ok: () => (ready(e) ? start(e, d.title) : fetchIt(e)) })) });
      return { rows, pic: art(d).backdrop, busy: all.some(busy),
        info: about(d.title, '', facts(d, [d.seasons.length > 1 ? d.seasons.length + ' seasons' : '', d.watched ? d.watched + ' of ' + d.total + ' watched' : '']), d.summary) };
    },
    film: (d) => ({ rows: [{ name: 'do', items: buttons(d, d.title, '') }], pic: art(d).backdrop, busy: busy(d),
      info: about(d.title, '', facts(d, [minutes(d.duration || (d.runtime && d.runtime * 60)), d.stereo ? '3D' : '', going(d) ? left(d) : '']), d.summary) }),
  };
  const PATH = { home: () => 'home', show: (id) => 'show/' + id, film: (id) => 'item/' + id };
  const stack = [];
  const top = () => stack[stack.length - 1];
  const at = (page) => { const r = page.rows[page.r]; return r ? { row: r.name, item: r.items[r.c].id } : {}; };

  // A page's data made into rows. Every row keeps its place, and the highlight stays on the same thing (`goal`: { row, item })
  function make(page, d, goal) {
    const old = page.rows || [], was = page.r || 0;
    if (!goal && old.length) goal = at(page);
    page.data = d;
    Object.assign(page, build[page.kind](d, page));
    const find = (r, id) => r.items.findIndex((x) => x.id === id);
    page.rows.forEach((r) => {
      const before = old.find((o) => o.name === r.name), same = before ? find(r, before.items[before.c].id) : -1;
      r.c = Math.max(0, same >= 0 ? same : find(r, r.at));
    });
    page.r = Math.min(was, Math.max(0, page.rows.length - 1));
    const i = goal ? page.rows.findIndex((r) => r.name === goal.row) : -1;
    if (i >= 0) {
      page.r = i;
      const c = find(page.rows[i], goal.item);
      if (c >= 0) page.rows[i].c = c;
    }
  }
  let asked = 0;
  async function open(kind, id, goal) {
    const mine = ++asked, page = { kind, id };
    try {
      const d = await ask(PATH[kind](id));
      if (mine !== asked) return null;
      make(page, d, goal);
      stack.push(page);
      draw();
      return d;
    } catch (e) { if (mine === asked && stack.length) notice(e.message); return null; }
  }
  async function refresh() {
    const page = top();
    try {
      const d = await ask(PATH[page.kind](page.id));
      if (top() === page) { make(page, d); draw(); }
    } catch (_) { /* as it was */ }
  }

  // ---------- on the screen
  let lookAgain = null;
  function draw() {
    const page = top();
    $('#rows').innerHTML = page.rows.length ? '<div class="all">' + page.rows.map((r) => '<div class="row">' + (page.snap ? '<h2>' + esc(r.name) + '</h2>' : '') + '<div class="strip">' +
      r.items.map((x) => '<div class="it ' + x.cls + '">' + x.html + '</div>').join('') + '</div></div>').join('') + '</div>'
      : '<p class="empty">Nothing here yet. Plug the drive into the server, and what’s on it shows up here.</p>';
    light();
    clearTimeout(lookAgain);
    if (page.busy) lookAgain = setTimeout(() => { if (top() === page && !resting) refresh(); }, FRESH);
  }
  // The highlight: where it is, what it says above, and the rows slid so that it can be seen
  function light() {
    const page = top(), all = $('#rows .all');
    if (!all) { $('#info').innerHTML = ''; return; }
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize), rows = all.children;
    const row = rows[page.r], y = page.snap ? row.offsetTop - 0.6 * rem : Math.max(0, row.offsetTop + row.offsetHeight - $('#rows').clientHeight);
    for (let i = 0; i < rows.length; i++) {
      const r = page.rows[i], strip = rows[i].lastElementChild, on = i === page.r;
      rows[i].className = 'row' + (on ? ' on' : '') + (i < page.r && rows[i].offsetTop < y ? ' past' : '');
      for (let k = 0; k < r.items.length; k++) {
        const el = strip.children[k];
        el.classList.toggle('on', on && k === r.c);
        if (Math.abs(i - page.r) < 3 && Math.abs(k - r.c) < 10) picture(el);
      }
      const it = strip.children[r.c], end = strip.lastElementChild, far = Math.max(0, end.offsetLeft + end.offsetWidth + 4 * rem - $('#rows').clientWidth);
      strip.style.transform = 'translateX(' + -Math.min(far, Math.max(0, it.offsetLeft - (r.c ? 8 : 4) * rem)) + 'px)';  // (a little of the one before it stays)
    }
    all.style.transform = 'translateY(' + -y + 'px)';
    const r = page.rows[page.r], x = r.items[r.c];
    $('#info').innerHTML = x.info || page.info || '';
    backdrop(url(x.pic || page.pic) || null);
  }
  function picture(el) {
    const img = el.querySelector('img[data-src]');
    if (!img) return;
    const list = img.getAttribute('data-src').split(' ').filter(Boolean);
    img.removeAttribute('data-src');
    const next = () => { const u = list.shift(); if (u) img.src = u; else img.remove(); };
    img.onerror = next;
    img.onload = () => { const word = img.previousElementSibling; if (word) word.remove(); };
    next();
  }
  let shown = null, backTimer = null;
  function backdrop(src) {
    if (src === shown) return;
    shown = src;
    clearTimeout(backTimer);
    backTimer = setTimeout(() => {  // (not for everything the highlight only passes)
      const pics = document.querySelectorAll('#back img'), now = pics[0].classList.contains('in') ? pics[0] : pics[1], next = now === pics[0] ? pics[1] : pics[0];
      const swap = (ok) => { if (shown !== src) return; now.classList.remove('in'); next.classList.toggle('in', ok); };
      if (!src) return swap(false);
      next.onload = () => swap(true);
      next.onerror = () => swap(false);
      if (next.getAttribute('src') === src) swap(next.complete && next.naturalWidth > 0); else next.src = src;
    }, 250);
  }
  let noticeTimer = null;
  function notice(text) {
    $('#notice').textContent = text;
    $('#notice').classList.add('in');
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => $('#notice').classList.remove('in'), 6000);
  }

  // ---------- doing things
  let starting = null;
  async function start(x, title, over) {
    if (starting) return;
    $('#start p').textContent = title;
    $('#start').classList.add('in');
    const done = () => { clearTimeout(starting); starting = null; $('#start').classList.remove('in'); };
    starting = setTimeout(done, 50000);  // (by then the server has opened this page anew, or given up)
    try { await tell('play', { item: x.id, start: !!over, place: stack.map((p) => Object.assign({ kind: p.kind, id: p.id }, at(p))) }); } catch (e) { done(); notice(e.message); }
  }
  async function fetchIt(x) {
    if (x.where === 'gone') return notice('This isn’t on the drive any more.');
    if (busy(x)) return notice('It’s getting ready. You can play it here in a moment.');
    if (x.where === 'server') return notice('This video can’t be played.');
    try {
      await tell('ready', { item: x.id });
      notice(top().data.drive_connected ? 'Getting ready. It takes a few minutes.' : 'It gets ready once the drive is plugged in.');
      refresh();
    } catch (e) { notice(e.message); }
  }
  function move(key) {
    const page = top(), r = page.rows[page.r];
    if (!r) return;
    const by = key === 'left' || key === 'up' ? -1 : 1;
    if (key === 'left' || key === 'right') {
      if (!r.items[r.c + by]) return;
      r.c += by;
    } else {
      if (!page.rows[page.r + by]) return;
      page.r += by;
    }
    light();
    const row = page.rows[page.r], x = row.items[row.c];
    if (x.seen) x.seen();
  }
  function home() {
    stack.length = 1;
    top().r = 0;
    top().rows.forEach((r) => { r.c = 0; });
    draw();
    refresh();
  }
  function press(key) {
    if (awake() || starting || !top()) return;  // (the first button only lights the screen)
    $('#hint').classList.add('off');
    if (['up', 'down', 'left', 'right'].indexOf(key) >= 0) return move(key);
    if (key === 'back' || key === 'home') {
      asked += 1;  // (a page still on its way isn't wanted any more)
      if (key === 'home' || stack.length === 1) return home();
      stack.pop();
      draw();
      return refresh();
    }
    const r = top().rows[top().r];
    if (r) r.items[r.c].ok();
  }

  // ---------- the remote's buttons, and a keyboard's
  let n = 0;
  async function listen() {
    for (;;) {
      try {
        const r = await ask('keys?after=' + n);
        n = r.n;
        r.keys.forEach(press);
      } catch (_) { await new Promise((ok) => setTimeout(ok, 1500)); }
    }
  }
  const KEYS = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'ok', Escape: 'back', Backspace: 'back', h: 'home', ' ': 'play' };
  document.addEventListener('keydown', (e) => { if (KEYS[e.key]) { e.preventDefault(); press(KEYS[e.key]); } });

  // ---------- the clock, and the dark screen (a picture that stands still for hours marks some TVs)
  let resting = false, last = Date.now();
  function awake() {
    last = Date.now();
    if (!resting) return false;
    resting = false;
    $('#rest').classList.remove('in');
    refresh();
    return true;
  }
  function tick() {
    const now = new Date(), t = now.getHours() + ':' + ('0' + now.getMinutes()).slice(-2);
    if ($('#clock').textContent !== t) {
      $('#clock').textContent = t;
      const s = $('#rest span');
      s.textContent = t;
      s.style.left = (8 + Math.random() * 70) + '%';
      s.style.top = (10 + Math.random() * 70) + '%';
    }
    if (!resting && !starting && Date.now() - last > REST) { resting = true; $('#rest').classList.add('in'); }
  }

  // ---------- on a Chromecast: it closes an app it hears nothing from, or that plays nothing for ten minutes. So this
  // page says it is the receiver now (DashCast, which opened it, is gone), and "plays" a small picture now and then, unseen.
  function stayOpen() {
    if (navigator.userAgent.indexOf('CrKey') < 0) return;
    const s = document.createElement('script');
    s.src = 'https://www.gstatic.com/cast/sdk/libs/caf_receiver/v3/cast_receiver_framework.js';
    s.onload = () => {
      const f = window.cast && window.cast.framework;
      if (!f) return;
      const player = document.createElement('cast-media-player');
      player.style.display = 'none';
      document.body.appendChild(player);
      const context = f.CastReceiverContext.getInstance(), manager = context.getPlayerManager();
      const still = () => {
        const q = new f.messages.LoadRequestData();
        q.autoplay = true;
        q.requestId = 0;
        q.media = new f.messages.MediaInformation();
        q.media.contentId = new URL('icon.png', location.href).href;
        q.media.contentType = 'image/png';
        q.media.streamType = f.messages.StreamType.NONE;
        Promise.resolve(manager.load(q)).catch(() => {});
      };
      context.addEventListener(f.system.EventType.READY, () => { still(); setInterval(still, 8 * 60e3); });
      const options = new f.CastReceiverOptions();
      options.disableIdleTimeout = true;
      options.statusText = 'Catfin';
      context.start(options);
    };
    document.head.appendChild(s);
  }

  // ---------- the beginning: Home, then on to where it was when the last video started
  (async () => {
    tick();
    setInterval(tick, 1000);
    stayOpen();
    let d = null;
    while (!(d = await open('home', null))) await new Promise((ok) => setTimeout(ok, 2000));
    n = d.n;
    $('#hint').textContent = 'Your phone is the remote';
    if (d.notice) notice(d.notice);
    const place = d.place || [];
    if (place.length > 1) {  // (from Home itself: what was watched last stands first there)
      make(top(), d, place[0]);
      draw();
      await open(place[1].kind, place[1].id);  // its highlight: what comes next
    }
    listen();
  })();
})();
