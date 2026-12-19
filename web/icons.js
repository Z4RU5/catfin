// Catfin's icons: simple line drawings on a 24-unit grid, drawn in the text colour. icon('play') gives the <svg>.
'use strict';

window.icon = (() => {
  // the 10 in the 10 s icons: real type, centred on the circle's middle (12, 13) by the SVG itself
  const TEN = '<text x="12" y="13" text-anchor="middle" dominant-baseline="central" fill="currentColor" stroke="none" ' +
    'font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif" font-size="8.2" font-weight="700">10</text>';
  const P = {
    play: ['fill', '<path d="M7.5 4.8v14.4a.8.8 0 0 0 1.2.7l11.6-7.2a.8.8 0 0 0 0-1.4L8.7 4.1a.8.8 0 0 0-1.2.7z"/>'],
    pause: ['fill', '<rect x="6" y="4.5" width="4.2" height="15" rx="1"/><rect x="13.8" y="4.5" width="4.2" height="15" rx="1"/>'],
    back: ['', '<path d="M15 5l-7 7 7 7"/>'],
    replay: ['', '<path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3"/><path d="M4.5 4.5v4h4"/>'],
    forward: ['', '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>'],
    skip: ['', '<path d="M4.5 6.5l6 5.5-6 5.5M12.5 6.5l6 5.5-6 5.5"/>'],
    rewind: ['', '<path d="M19.5 6.5l-6 5.5 6 5.5M11.5 6.5l-6 5.5 6 5.5"/>'],    next: ['fill', '<path d="M5.5 5.3v13.4a.7.7 0 0 0 1.1.6l9.4-6.7a.7.7 0 0 0 0-1.2L6.6 4.7a.7.7 0 0 0-1.1.6z"/><rect x="16.5" y="5" width="2.6" height="14" rx=".8"/>'],
    cc: ['', '<rect x="3" y="5.5" width="18" height="13" rx="2.5"/><path d="M10.5 10.3a2 2 0 1 0 0 3.4M17 10.3a2 2 0 1 0 0 3.4"/>'],
    full: ['', '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>'],
    unfull: ['', '<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>'],
    check: ['', '<path d="M5 12.5l4.5 4.5L19 7.5"/>'],
    download: ['', '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 20h14"/>'],
    phone: ['', '<rect x="7" y="2.5" width="10" height="19" rx="2.2"/><path d="M11 18.2h2"/>'],
    drive: ['', '<path d="M3.5 14.5L6 6.5a1.5 1.5 0 0 1 1.4-1h9.2a1.5 1.5 0 0 1 1.4 1l2.5 8"/><rect x="3.5" y="14" width="17" height="5.5" rx="1.6"/><path d="M16.5 16.8h.01"/>'],
    server: ['', '<rect x="4" y="4" width="16" height="7" rx="1.6"/><rect x="4" y="13" width="16" height="7" rx="1.6"/><path d="M8 7.5h.01M8 16.5h.01"/>'],
    trash: ['', '<path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 12.5h9l1-12.5"/>'],
    // ready to watch: a play sign in a ring that is being drawn
    ready: ['', '<path d="M12 3.5a8.5 8.5 0 1 1-7.36 4.25"/><path fill="currentColor" stroke="none" d="M10 8.7v6.6a.5.5 0 0 0 .76.43l5.2-3.3a.5.5 0 0 0 0-.86l-5.2-3.3a.5.5 0 0 0-.76.43z"/>'],
    more: ['fill', '<circle cx="5.5" cy="12" r="1.7"/><circle cx="12" cy="12" r="1.7"/><circle cx="18.5" cy="12" r="1.7"/>'],
    x: ['', '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>'],
    star: ['fill', '<path d="M12 3.6l2.5 5.3 5.8.7-4.3 4 1.1 5.7L12 16.5l-5.1 2.8L8 13.6l-4.3-4 5.8-.7z"/>'],
    home: ['', '<path d="M4 10.5L12 4l8 6.5V20h-5.5v-5.5h-5V20H4z"/>'],
    sliders: ['', '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>'],
    info: ['', '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>'],
    volume: ['', '<path d="M4 9.5v5h3.5L12 18V6L7.5 9.5z"/><path d="M15.5 9a4.5 4.5 0 0 1 0 6"/>'],
    mute: ['', '<path d="M4 9.5v5h3.5L12 18V6L7.5 9.5z"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>'],
    // 10 s back and forward: a circle with the arrowhead at the top and the 10 inside
    replay10: ['', '<path d="M12 5a8 8 0 1 1-6.93 4M14 3l-2 2 2 2"/>' + TEN],
    forward10: ['', '<path d="M12 5a8 8 0 1 0 6.93 4M10 3l2 2-2 2"/>' + TEN],
    remote: ['', '<rect x="7.5" y="2.5" width="9" height="19" rx="2.6"/><circle cx="12" cy="8" r="2"/><path d="M10.5 14h.01M13.5 14h.01M10.5 17.2h.01M13.5 17.2h.01"/>'],
    cast: ['', '<path d="M3.5 8V6.5A1.5 1.5 0 0 1 5 5h14a1.5 1.5 0 0 1 1.5 1.5v11A1.5 1.5 0 0 1 19 19h-5"/><path d="M3.5 11.5A7.5 7.5 0 0 1 11 19M3.5 15.2A3.8 3.8 0 0 1 7.3 19M3.5 19h.01"/>'],
    book: ['', '<path d="M12 6.5C10 5 7.2 4.5 4 4.8v13.4c3.2-.3 6 .2 8 1.7 2-1.5 4.8-2 8-1.7V4.8C16.8 4.5 14 5 12 6.5z"/><path d="M12 6.5v13.4"/>'],
    moon: ['', '<path d="M19.5 14.2A8 8 0 0 1 9.8 4.5a8 8 0 1 0 9.7 9.7z"/>'],
    bookmark: ['', '<path d="M6.5 4h11v16L12 16l-5.5 4z"/>'],
    list: ['', '<path d="M9 6.5h11M9 12h11M9 17.5h11M4.5 6.5h.01M4.5 12h.01M4.5 17.5h.01"/>'],
    go: ['', '<path d="M9 5l7 7-7 7"/>'],
    search: ['', '<circle cx="10.8" cy="10.8" r="6.3"/><path d="M15.5 15.5L20 20"/>'],
    sort: ['', '<path d="M4.5 7h15M7.5 12h9M10.5 17h3"/>'],
    down: ['', '<path d="M5 9l7 7 7-7"/>'],
    prev: ['fill', '<path d="M18.5 5.3v13.4a.7.7 0 0 1-1.1.6L8 12.6a.7.7 0 0 1 0-1.2l9.4-6.7a.7.7 0 0 1 1.1.6z"/><rect x="4.9" y="5" width="2.6" height="14" rx=".8"/>'],
    pip: ['', '<rect x="3" y="5" width="18" height="14" rx="2"/><rect x="12" y="11.5" width="6.5" height="5" rx="1" class="f"/>'],
  };
  function icon(name, cls = '') {
    const [kind, body] = P[name] || P.info;
    return '<svg class="i' + (kind ? ' ' + kind : '') + (cls ? ' ' + cls : '') + '" viewBox="0 0 24 24" aria-hidden="true">' + body + '</svg>';
  }
  // the audiobook player's two buttons: the 10 s circles with any number of seconds in them (-15, 30 ...)
  icon.step = (s) => icon(s < 0 ? 'replay10' : 'forward10').replace('>10<', '>' + Math.abs(s) + '<').replace('"8.2"', Math.abs(s) > 99 ? '"6.2"' : '"8.2"');
  return icon;
})();
