// Catfin's menu on the TV: the page a Chromecast shows while nothing plays (server/tvmenu.py serves it). The phone is the
// remote control: its buttons arrive over one line that stays open (`keys`), each the moment it is pressed. A page here is a
// few rows of things, one of them has the ring around it; pages lie on a stack, Back takes the top one off. What is picked plays in
// Google's own player, which takes this page's place; afterwards it is opened anew and goes back to where it was.
// (A keyboard works too: arrows, Enter, Escape, H, space.) A Chromecast's browser may be years old: plain JavaScript.
// It is also very slow. So: where everything is gets measured once, when a page is drawn; a button then only moves things
// by `transform`, in one step (an animation stutters there), and every button is shown by itself, also when several arrive
// together. What it is slowest at is painting: a button that comes while something big is being painted waits for it. So most
// buttons move the ring and nothing else (a row turns over like a page when the ring leaves it), the big picture stays the same
// on a page, and words and pictures follow once nobody presses, a little at a time;
// pictures come in the size they're shown.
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
  const read = (path, opts) => fetch(path, Object.assign({ cache: 'no-store' }, opts)).then((r) => r.text().then((text) => {
    const d = JSON.parse(text);
    if (!r.ok) throw new Error(d.error || 'That didn’t work.');
    return { text, d };
  }));
  const tell = (path, body) => read(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then((r) => r.d);
  // a page that may be wanted next is fetched while the ring rests on it, so that OK shows it at once
  let ahead = null;
  function view(path) {
    if (ahead && ahead.path === path && Date.now() - ahead.t < 10e3) return ahead.got;
    return read(path);
  }
  function fetchAhead(path) {
    if (ahead && ahead.path === path && Date.now() - ahead.t < 10e3) return;
    ahead = { path, t: Date.now(), got: read(path) };
    ahead.got.catch(() => { ahead = null; });
  }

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
  // (the same markup as the app's hero(), facts(), poster(): app.css draws both)
  function facts(x, more) {
    const year = x.kind === 'show' && x.first_year ? x.first_year + (x.ended === x.first_year ? '' : '–' + (x.ended || '')) : x.year || x.first_year;
    const parts = [year].concat(more || [], (x.genres || []).slice(0, 3).join(', ')).filter(Boolean).map((p) => '<span>' + esc(p) + '</span>');
    if (x.imdb) parts.push('<span class="chip imdb"><b>IMDb</b>' + x.imdb.toFixed(1) + '</span>');
    if (x.rt) parts.push('<span class="chip rt"><b>RT</b>' + esc(x.rt) + '</span>');
    return parts.length ? '<div class="facts">' + parts.join('') + '</div>' : '';
  }
  const about = (o) => (o.kicker ? '<div class="kicker">' + esc(o.kicker) + '</div>' : '') + '<h1>' + esc(o.title) + '</h1>' +
    (o.sub ? '<div class="sub">' + esc(o.sub) + (o.dim ? ' <span class="dim">· ' + esc(o.dim) + '</span>' : '') + '</div>' : '') + (o.facts || '') +
    (o.pct ? '<div class="bar"><i style="width:' + o.pct + '%"></i></div>' : '') + (o.text ? '<p class="sum">' + esc(o.text) + '</p>' : '');

  // ---------- things: { id, html, info, pic, ok, seen, to }  (to: the page OK opens)
  const pct = (x) => (x.duration ? Math.min(100, Math.round(100 * x.position / x.duration)) : 0);
  const bar = (x) => {
    const p = pct(x), done = x.watched && !(x.position > 30);
    return '<div class="bar seen' + (done ? ' done' : p ? '' : ' none') + '"><i style="width:' + (done ? 100 : p) + '%"></i></div>';
  };
  // pictures in the order they are tried: one that isn't there gives way to the next (data-src: fetched once it is near)
  const card = (cls, list, word, under, name, meta) => '<div class="card' + cls + '"><div class="img"><div class="noart">' + esc(word) + '</div><img alt="" decoding="async" data-src="' +
    esc(list.filter(Boolean).map(url).join(' ')) + '"></div>' + under + '<div class="name">' + esc(name) + '</div><div class="meta">' + esc(meta) + '</div></div>';
  const frame = (x, at) => (x.file_id && x.duration ? '/thumb/' + x.file_id + '/' + at + '.jpg' : null);
  const early = (x) => frame(x, Math.round(x.duration * 0.12 / 10) * 10);  // (the same seconds as in the app, whose pictures these are)

  function poster(x) {
    const show = x.kind === 'show', away = show ? !x.on_server : !ready(x), n = show ? x.seasons.length : 0;
    const word = x.gone ? 'Not on the drive' : !show ? state(x) || x.year || x.first_year : away ? (x.busy ? 'Getting ready' : 'Not ready yet') : n === 1 && x.seasons[0] !== 1 ? 'Season ' + x.seasons[0] : n + (n === 1 ? ' season' : ' seasons');
    return { id: x.id, pic: art(x).backdrop, to: PATH[show ? 'show' : 'film'](x.id),
      html: card(away ? ' away' : '', [art(x).poster], x.title, '', x.title, word),
      info: about({ title: x.title, facts: facts(x, show ? [] : [minutes(x.duration)]), text: x.summary }),
      ok: () => open(show ? 'show' : 'film', x.id) };
  }
  function goingOn(x) {
    const series = x.kind === 'episode', of = series ? x.show : x;
    return { id: x.id, pic: art(of).backdrop, to: ready(x) ? null : PATH[series ? 'show' : 'film'](of.id),
      html: card(' wide' + (ready(x) ? '' : ' away'), [going(x) && frame(x, Math.floor(x.position / 10) * 10), art(x).still, early(x), art(of).backdrop], of.title, bar(x),
        of.title, (series ? 'S' + x.season + ' E' + x.episode + ' · ' : '') + (state(x) || (going(x) ? left(x) : 'Up next'))),
      info: about({ kicker: going(x) ? 'Continue watching' : 'Up next', title: of.title, sub: series ? ep(x) : going(x) ? left(x) : '', dim: series && going(x) ? left(x) : '',
        facts: series ? '' : facts(x, [minutes(x.duration)]), pct: going(x) ? pct(x) : 0, text: x.summary || of.summary }),
      ok: () => (ready(x) ? start(x, of.title) : open(series ? 'show' : 'film', of.id)) };
  }
  // Series and Movies: the two tiles on Home, and the page with all of them (the app's doors() and library())
  const SHELVES = { series: { kind: 'show', name: 'Series' }, movies: { kind: 'film', name: 'Movies' } };
  const allOf = (d, kind) => (kind === 'show' ? d.shows : d.films).concat(d.watched.concat(d.stopped).filter((x) => x.kind === kind));
  const doors = (d) => Object.keys(SHELVES).map((id) => [id, SHELVES[id].name, allOf(d, SHELVES[id].kind)]).filter((s) => s[2].length).map((s) => {
    const pic = art(s[2].find((x) => art(x).backdrop)).backdrop;
    return { id: s[0], pic, html: '<div class="door">' + (pic ? '<img alt="" decoding="async" data-src="' + esc(url(pic)) + '">' : '') + '<b>' + s[1] + '</b><small>' + s[2].length + '</small></div>',
      info: about({ title: s[1], sub: s[2].length + (s[2].length === 1 ? ' title' : ' titles') }), ok: () => open('library', s[0]) };
  });
  const byTitle = (a, b) => a.title.replace(/^(the|an?) /i, '').localeCompare(b.title.replace(/^(the|an?) /i, ''), undefined, { numeric: true });
  const yearOf = (x) => x.year || x.first_year || 0;
  const SORTS = [['Recently added', (a, b) => (b.added || 0) - (a.added || 0)], ['Title', () => 0], ['Release year', (a, b) => yearOf(b) - yearOf(a)], ['IMDb rating', (a, b) => (b.imdb || 0) - (a.imdb || 0)]];
  const SHOWN = [['All', () => true], ['Ready to watch', (x) => (x.kind === 'show' ? x.on_server > 0 : ready(x))], ['Not watched', (x) => (x.kind === 'show' ? x.watched < x.total : !x.watched)],
    ['Watched', (x) => (x.kind === 'show' ? x.watched === x.total : x.watched)]];
  const ACROSS = 8;
  const button = (id, icon, word, ok) => ({ id, html: '<span class="btn' + (id === 'play' ? ' main' : '') + '">' + I(icon) + esc(word) + '</span>', ok });
  // what can be done with one episode or film
  function buttons(x, title, which) {
    if (!ready(x)) return [button('play', busy(x) ? 'down' : 'ready', busy(x) || x.where === 'gone' || x.where === 'server' ? state(x) : 'Get' + (which || ' it') + ' ready', () => fetchIt(x))];
    const out = [button('play', 'play', (going(x) ? 'Resume' : 'Play') + which, () => start(x, title))];
    if (going(x)) out.push(button('again', 'replay', 'From the start', () => start(x, title, true)));
    return out;
  }

  // ---------- pages: { kind, id, text, rows: [{ name, items, c }], r, info, pic, snap, busy }; r and c: where the highlight is
  const build = {
    home: (d) => ({ snap: true, pic: (d.continue.map((x) => art(x.kind === 'episode' ? x.show : x)).concat(d.shows.map(art), d.films.map(art)).find((a) => a.backdrop) || {}).backdrop, rows: [['Continue watching', d.continue.map(goingOn)], ['Library', doors(d)], ['Series', d.shows.map(poster)], ['Movies', d.films.map(poster)], ['Watched', d.watched.filter((x) => !x.gone).map(poster)]]
      .filter((r) => r[1].length).map((r) => ({ name: r[0], items: r[1] })),
    busy: d.continue.concat(d.films).some(busy) || d.shows.some((s) => s.busy) }),
    library: (d, page) => {
      const all = allOf(d, SHELVES[page.id].kind), sort = page.sort || 0, shown = page.shown || 0;
      const list = all.filter(SHOWN[shown][1]).sort((a, b) => SORTS[sort][1](a, b) || byTitle(a, b)), rows = [];
      const change = (what, v) => { page[what] = v; make(page, d); draw(); };
      rows.push({ name: 'shown', cls: 'seasons', at: 'f' + shown, items: SHOWN.map((s, i) => ({ id: 'f' + i, html: '<button class="' + (i === shown ? 'on' : '') + '">' + s[0] + '</button>',
        seen: () => { if ((page.shown || 0) !== i) change('shown', i); }, ok: () => move('down') }))
        .concat({ id: 'sort', html: '<button class="sort">' + I('sort') + SORTS[sort][0] + '</button>', ok: () => change('sort', (sort + 1) % SORTS.length) }) });
      for (let i = 0; i < list.length; i += ACROSS) rows.push({ name: 'g' + i, grid: true, items: list.slice(i, i + ACROSS).map(poster) });
      return { rows, head: SHELVES[page.id].name, empty: list.length ? '' : 'Nothing matches.', busy: all.some((x) => (x.kind === 'show' ? x.busy : busy(x))) };
    },
    show: (d, page) => {
      const all = [].concat.apply([], d.seasons.map((s) => s.episodes)), up = all.find((e) => e.id === d.up_next);
      if (!d.seasons.some((s) => s.season === page.season)) page.season = up ? up.season : d.seasons[0].season;
      const rows = up ? [{ name: 'do', items: buttons(up, d.title, ' S' + up.season + ' E' + up.episode) }] : [];
      if (d.seasons.length > 1) {
        rows.push({ name: 'seasons', at: 's' + page.season, items: d.seasons.map((s) => ({ id: 's' + s.season, html: '<button class="' + (s.season === page.season ? 'on' : '') + '">Season ' + s.season + '</button>',
          seen: () => { if (page.season !== s.season) { page.season = s.season; make(page, d); draw(); } }, ok: () => move('down') })) });
      }
      rows.push({ name: 'episodes', at: up && up.id, items: d.seasons.find((s) => s.season === page.season).episodes.map((e) => ({ id: e.id,
        html: card(' wide' + (ready(e) ? '' : ' away'), [art(e).still, early(e), art(d).backdrop], 'Episode ' + e.episode, bar(e), e.episode + '  ' + (e.episode_title || 'Episode ' + e.episode),
          state(e) || (going(e) ? left(e) : minutes(e.duration))),
        info: about({ title: d.title, sub: ep(e), facts: facts({ imdb: e.imdb }, [minutes(e.duration), going(e) ? left(e) : e.watched ? 'Watched' : '']), text: e.summary }), ok: () => (ready(e) ? start(e, d.title) : fetchIt(e)) })) });
      return { rows, pic: art(d).backdrop, busy: all.some(busy),
        info: about({ title: d.title, facts: facts(d, [d.seasons.length > 1 ? d.seasons.length + ' seasons' : '', d.watched ? d.watched + ' of ' + d.total + ' watched' : '']), text: d.summary }) };
    },
    film: (d) => ({ rows: [{ name: 'do', items: buttons(d, d.title, '') }], pic: art(d).backdrop, busy: busy(d),
      info: about({ title: d.title, facts: facts(d, [minutes(d.duration || (d.runtime && d.runtime * 60)), d.stereo ? '3D' : '', going(d) ? left(d) : '']), pct: going(d) ? pct(d) : 0, text: d.summary }) }),
  };
  const PATH = { home: () => 'home', library: () => 'home', show: (id) => 'show/' + id, film: (id) => 'item/' + id };
  const stack = [];
  const top = () => stack[stack.length - 1];
  const kept = (p) => Object.assign({ kind: p.kind, id: p.id, shown: p.shown, sort: p.sort }, at(p));  // what it takes to open it again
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
  const same = (text) => text.replace(/, "n": \d+, "place": .*$/, '');  // (Home's answer ends with things that aren't on the page)
  async function open(kind, id, goal) {
    const mine = ++asked, page = { kind, id, shown: goal && goal.shown, sort: goal && goal.sort };
    try {
      const first = kind === 'library' && stack[0];  // (Home has it all already)
      const got = first ? { d: first.data, text: first.text } : await view(PATH[kind](id));
      if (mine !== asked) return null;
      page.text = same(got.text);
      make(page, got.d, goal);
      stack.push(page);
      draw();
      return got.d;
    } catch (e) { if (mine === asked && stack.length) notice(e.message); return null; }
  }
  async function refresh() {
    const page = top();
    try {
      const got = await read(PATH[page.kind](page.id));
      if (top() !== page || same(got.text) === page.text) { if (top() === page) again(page); return; }
      if (pressing() && page.busy) return again(page);
      page.text = same(got.text);
      make(page, got.d);
      draw();
    } catch (_) { /* as it was */ }
  }

  // ---------- on the screen
  let lookAgain = null;
  const pressing = () => Date.now() - lastMove < 3000;  // (drawing a page anew is the slowest thing of all: never in between)
  function again(page) {
    clearTimeout(lookAgain);
    if (page.busy) lookAgain = setTimeout(() => { if (top() !== page || resting) return; if (pressing()) again(page); else refresh(); }, FRESH);
  }
  let drawn = null;
  function draw() {
    const page = top(), box = $('#rows');
    document.body.classList.toggle('lib', page.kind === 'library');
    const html = page.rows.length ? '<div class="all">' + (page.head ? '<h1>' + esc(page.head) + '</h1>' : '') + page.rows.map((r) => '<section class="shelf">' + (page.snap && r.name !== 'Library' ? '<h2>' + esc(r.name) + '</h2>' : '') +
      '<div class="strip' + (r.cls || r.name === 'seasons' ? ' seasons' : r.grid ? ' eight' : r.name === 'Library' || r.name === 'do' ? ' roomy' : '') + '">' + r.items.map((x) => x.html).join('') + '</div></section>').join('') + (page.empty ? '<p class="empty">' + page.empty + '</p>' : '') + '</div><div id="ring"></div>'
      : '<p class="empty">Nothing here yet. Plug the drive into the server, and what’s on it shows up here.</p>';
    if (html !== drawn) { drawn = html; box.innerHTML = html; }  // (news that can't be seen here costs nothing)
    if (page.rows.length) measure(page);
    light();
    again(page);
  }
  // Where everything is, read once: asking the browser for it at every button is what makes a slow one stutter
  const RING = 6;  // (3 px of ring, 3 px between it and the thing)
  function measure(page) {
    const all = document.querySelectorAll('#rows .shelf');
    page.h = $('#rows').clientHeight;
    page.rows.forEach((r, i) => {
      const el = all[i], strip = el.lastElementChild;
      r.el = el;
      r.strip = strip;
      r.y = el.offsetTop;
      r.h = el.offsetHeight;
      r.x = r.on = null;  // what is set on them now
      r.els = [].slice.call(strip.children);
      r.boxes = r.els.map((it) => ({ x: it.offsetLeft, w: it.offsetWidth }));
      const first = r.els[0], img = first.querySelector('.img');
      r.ringY = strip.offsetTop + first.offsetTop;
      r.ringH = img ? img.offsetHeight : first.offsetHeight;
      r.round = img ? 15 : 13;
      const end = r.boxes[r.boxes.length - 1];
      r.far = Math.max(0, end.x + end.w + 48 - 1280);
    });
    page.y = page.wide = null;
  }
  const slide = (el, x, y) => { el.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0)'; };
  // How far a row is turned: it stays while the thing is in sight, else that becomes the first one (or the last, going back)
  function place(r, box) {
    const x = r.x || 0, fits = (v) => Math.min(r.far, Math.max(0, v));
    if (r.x !== null && box.x >= x + 40 && box.x + box.w <= x + 1240) return x;
    return fits(box.x < x ? box.x + box.w - 1170 : box.x - 110);  // (a little of the next one shows)
  }
  // The ring where it belongs, and the rows slid so that it can be seen. Only what changes is touched.
  let after = null, backTimer = null, lastMove = 0;
  function light() {
    const page = top(), r = page.rows[page.r];
    if (!r) { $('#info').innerHTML = ''; return; }
    const y = page.snap ? r.y - 2 : Math.max(0, r.y + r.h - page.h), box = r.boxes[r.c];
    const x = place(r, box);
    if (r.x === null) page.rows.forEach((o) => { if (o !== r) { o.x = place(o, o.boxes[o.c]); slide(o.strip, -o.x, 0); } });
    if (r.x !== x) { r.x = x; slide(r.strip, -x, 0); }
    if (page.y !== y) { page.y = y; slide($('#rows .all'), 0, -y); }
    page.rows.forEach((o, i) => {
      const on = 'shelf' + (o === r ? ' on' : !page.snap && i < page.r && o.y < y ? ' past' : '');  // (cut off at the top)
      if (o.on !== on) { o.on = on; o.el.className = on; }
    });
    const ring = $('#ring'), wide = box.w + 'x' + r.ringH;
    if (page.wide !== wide) {
      page.wide = wide;
      ring.style.width = box.w + 2 * RING + 'px';
      ring.style.height = r.ringH + 2 * RING + 'px';
      ring.style.borderRadius = r.round + 'px';
    }
    slide(ring, box.x - x - RING, r.ringY - y - RING);
    // the words at the top, the pictures further on: once this is on the screen, and not for what is only passed
    const now = Date.now(), quick = now - lastMove < 450;
    lastMove = now;
    clearTimeout(after);
    clearTimeout(backTimer);
    after = setTimeout(settle, quick ? 450 : 250);
  }
  let told = null;
  function settle() {
    const page = top(), r = page.rows[page.r], x = r && r.items[r.c];
    if (!x || !r.els) return;
    const info = x.info || page.info || '';
    if (info !== told) { told = info; $('#info').innerHTML = info; }
    // then the pictures, two at a time, the nearest first; then the big one; then the page OK would open. A button stops it.
    const near = [];
    page.rows.forEach((o, i) => { if (i >= page.r - 1 && i <= page.r + 2) o.els.forEach((el, k) => { if (k > o.c - 8 && k < o.c + 14 && el.querySelector('img[data-src]')) near.push([Math.abs(k - o.c) + (o === r ? 0 : 5), el]); }); });
    near.sort((a, b) => a[0] - b[0]);
    const rest = () => {
      if (top() !== page) return;
      if (near.length) { near.splice(0, 2).forEach((p) => picture(p[1])); after = setTimeout(rest, 60); return; }
      backdrop(url(page.pic) || null);
      after = setTimeout(() => { if (top() !== page) return; if (x.to) fetchAhead(x.to); if (x.seen) x.seen(); }, 250);
    };
    clearTimeout(after);
    after = setTimeout(rest, 30);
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
  let shown = null;
  function backdrop(src) {
    clearTimeout(backTimer);
    if (src === shown) return;
    backTimer = setTimeout(() => {  // (not for everything the ring only passes)
      shown = src;
      const box = $('.hero .pic'), old = [].slice.call(box.children);
      const gone = () => old.forEach((i) => i.remove());
      if (!src) return gone();
      const img = new Image();
      img.src = src;
      // (unpacked first, beside everything else; then it is there in one step)
      img.decode().then(() => { if (shown === src) { box.appendChild(img); gone(); } }, () => { if (shown === src) gone(); });
    }, 450);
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
    try { await tell('play', { item: x.id, start: !!over, place: stack.map(kept) }); } catch (e) { done(); notice(e.message); }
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
  let moved = false;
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
      if (page.rows[page.r].grid) page.rows[page.r].c = r.grid ? Math.min(r.c, page.rows[page.r].items.length - 1) : 0;  // (straight up and down)
    }
    moved = true;
  }
  function home() {
    stack.length = 1;
    top().r = 0;
    top().rows.forEach((r) => { r.c = 0; });
    draw();
    refresh();
  }
  let hinted = false;
  function press(key) {
    if (awake() || starting || !top()) return;  // (the first button only lights the screen)
    if (!hinted) { hinted = true; $('#hint').classList.add('off'); }
    if (['up', 'down', 'left', 'right'].indexOf(key) >= 0) return move(key);
    show();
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
  function show() { if (moved) { moved = false; light(); } }

  // ---------- the remote's buttons, and a keyboard's
  // Buttons that arrive together are still shown one after the other, quickly, but so that the eye sees each step
  const STEP = 45;
  const line = [];
  let stepping = false, count = 0, worst = 0, paint = 0, long = 0;  // paint: a button's own time; long: the longest time the page was busy
  try { new PerformanceObserver((l) => l.getEntries().forEach((e) => { long = Math.max(long, Math.round(e.duration)); })).observe({ entryTypes: ['longtask'] }); } catch (_) { /* an old browser */ }
  function device() {
    let gpu = '';
    try { const g = document.createElement('canvas').getContext('webgl'), x = g.getExtension('WEBGL_debug_renderer_info'); gpu = g.getParameter(x.UNMASKED_RENDERER_WEBGL); g.getExtension('WEBGL_lose_context').loseContext(); } catch (_) { /* none */ }
    const v = navigator.userAgent.match(/(Chrome|CrKey)[/][0-9.]+/g) || [];
    return [window.innerWidth + 'x' + window.innerHeight + ' at ' + window.devicePixelRatio, 'screen ' + screen.width + 'x' + screen.height, navigator.hardwareConcurrency + ' cores', (navigator.deviceMemory || '?') + ' GB', gpu].concat(v).join(', ');
  }
  function step() {
    const b = line.shift();
    stepping = !!b;
    if (!b) return;
    const began = performance.now();
    press(b.key);
    show();
    requestAnimationFrame(() => setTimeout(() => {  // (now it is on the screen)
      const ms = Math.round(performance.now() - b.t);
      paint = Math.max(paint, Math.round(performance.now() - began));
      count += 1;
      worst = Math.max(worst, ms);
      if (Date.now() - told_at >= 3000) {  // now and then: how long it took (the server's log)
        told_at = Date.now();
        here('?n=' + b.n + '&ms=' + ms + '&c=' + count + '&worst=' + worst + '&paint=' + paint + '&long=' + long);
        count = worst = paint = long = 0;
      }
      setTimeout(step, line.length > 8 ? 0 : line.length ? STEP : 0);
    }, 0));
  }
  let n = 0, told_at = 0;
  function listen() {
    const source = new EventSource('keys?after=' + n);  // (it comes back by itself, and says which button it heard last)
    source.onmessage = (e) => {
      n = +e.lastEventId;
      line.push({ key: e.data, n, t: performance.now() });
      if (!stepping) step();
    };
    setInterval(here, 20e3, '');
    setTimeout(() => here('?about=' + encodeURIComponent(device())), 1000);
  }
  const here = (more) => { fetch('here' + more, { cache: 'no-store' }).catch(() => {}); };  // (the page is still there)
  const KEYS = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'ok', Escape: 'back', Backspace: 'back', h: 'home', ' ': 'play' };
  document.addEventListener('keydown', (e) => { if (KEYS[e.key]) { e.preventDefault(); press(KEYS[e.key]); show(); } });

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
    if (window.innerWidth !== 1280) document.body.style.zoom = window.innerWidth / 1280;
    tick();
    setInterval(tick, 1000);
    setTimeout(stayOpen, 5000);  // (Google's script is big: first the menu)
    let d = null;
    while (!(d = await open('home', null))) await new Promise((ok) => setTimeout(ok, 2000));
    n = d.n;
    $('#hint').textContent = 'Your phone is the remote';
    if (d.notice) notice(d.notice);
    const place = d.place || [];
    if (place.length > 1) {  // (from Home itself: what was watched last stands first there)
      make(top(), d, place[0]);
      draw();
      for (let i = 1; i < place.length; i++) await open(place[i].kind, place[i].id, i < place.length - 1 ? place[i] : null);  // (the last one's highlight: what comes next)
    }
    listen();
  })();
})();
