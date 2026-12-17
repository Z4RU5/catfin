// Catfin inside its Android app (android/): the way to what a page can't do by itself. There the app has its own book
// player (it goes on with the screen off, and feels a shake), keeps the downloads as files, and turns the screen.
// In a browser window.Native is null and every part of Catfin does its own work.
'use strict';

window.Native = window.CatfinApp ? (() => {
  const A = window.CatfinApp;
  const ask = (fn, ...a) => JSON.parse(A[fn](...a));
  let onBook = null, onDownload = null, onVolume = null;
  return {
    version: A.version(),
    device: A.device(),
    // the book player; each answers with how it stands after that (BookPlayer.state())
    state: () => ask('state'), open: (book) => ask('open', JSON.stringify(book)), play: () => ask('play'), pause: () => ask('pause'), close: (save) => ask('close', save),
    seek: (t) => ask('seek', t), skip: (d) => ask('skip', d), sleep: (len) => ask('sleep', len === null ? '' : String(len)), moreSleep: (s) => ask('moreSleep', s),
    doze: (d) => ask('doze', d ? JSON.stringify(d) : ''), adopt: (t, time) => ask('adopt', t, time), settings: (s) => ask('settings', JSON.stringify(s)),
    book: () => ask('book'),      // the open one, as open() got it; null: none
    places: () => ask('places'),  // { item: [position, duration] }: every book played on this phone, also while no page was open
    download: (job) => A.download(JSON.stringify(job)), drop: (fid) => A.drop(fid), downloads: () => ask('downloads'), room: () => A.room(),
    tint: (color) => A.tint(color), turn: (to) => A.turn(to), awake: (on) => A.awake(on), update: () => A.update(),
    // while a TV plays, the phone's volume buttons are the TV's: key(1 or -1) for each press (an older app hasn't got this)
    casting: (on, key) => { onVolume = on ? key : null; if (A.casting) A.casting(on); },
    key: (by) => { if (onVolume) onVolume(by); },
    // what the app says by itself
    listen: (book) => { onBook = book; }, follow: (download) => { onDownload = download; },
    take: (s) => { if (onBook) onBook(s); },
    took: (s) => { if (onDownload) onDownload(s); },
    left: () => document.querySelectorAll('video').forEach((v) => v.pause()),
  };
})() : null;
