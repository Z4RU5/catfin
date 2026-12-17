// The player's own buffer. Given a plain file, a browser keeps only a little of it ready and draws a guess of how much;
// a heavy scene over a weak moment of the Wi-Fi then stops the video. Here the video arrives in short pieces (the
// server cuts them, server/fmp4.py) through Media Source Extensions, and up to AHEAD seconds are kept in memory, so
// the bar shows what is really there. Nothing is stored on the device. When this browser or this file can't do it,
// attach() answers false and the player uses the plain file.
'use strict';

window.Stream = (() => {
  const AHEAD = 240;                  // seconds
  const BUDGET = 110 * 1024 * 1024;   // bytes ahead; less when the browser says its memory for this is full
  const BEHIND = 40;                  // seconds kept behind, for the 10-second buttons
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  let now = null;  // what is playing: one Feed at a time

  class Feed {
    constructor(video, url, index, onGone) {
      Object.assign(this, { video, url, index, onGone, budget: BUDGET, alive: true, tried: new Set(), loading: -1, ctrl: null, poke: null });
      this.ms = new MediaSource();
      this.src = URL.createObjectURL(this.ms);
      this.onSeeking = () => this.seeking();
      this.onWaiting = () => this.overGap();
      video.addEventListener('seeking', this.onSeeking);
      video.addEventListener('waiting', this.onWaiting);
      this.ms.addEventListener('sourceopen', () => {
        URL.revokeObjectURL(this.src);
        this.run().catch((e) => { if (this.alive) console.warn('stream:', e); });
      }, { once: true });
      video.src = this.src;
    }

    close() {
      this.alive = false;
      if (this.ctrl) this.ctrl.abort();
      this.wake();
      this.video.removeEventListener('seeking', this.onSeeking);
      this.video.removeEventListener('waiting', this.onWaiting);
    }
    wake() { if (this.poke) this.poke(); }
    rest(ms) { return new Promise((r) => { const t = setTimeout(r, ms); this.poke = () => { clearTimeout(t); r(); }; }).then(() => { this.poke = null; }); }

    // ---------- which piece next
    get pieces() { return this.index.pieces; }
    end(i) { return i + 1 < this.pieces.length ? this.pieces[i + 1][0] : this.index.duration; }
    at(t) {  // the piece with second t
      let lo = 0, hi = this.pieces.length - 1;
      while (lo < hi) { const m = (lo + hi + 1) >> 1; if (this.pieces[m][0] <= t + 0.01) lo = m; else hi = m - 1; }
      return lo;
    }
    has(i) {  // is it in the buffer (all of it: an interrupted one is fetched again)
      const a = this.pieces[i][0], b = this.end(i), slack = Math.min(0.4, (b - a) / 4), r = this.sb.buffered;
      for (let k = 0; k < r.length; k++) if (r.start(k) <= a + slack && r.end(k) >= b - slack) return true;
      return false;
    }
    next() {
      const t = this.video.currentTime;
      let bytes = 0;
      for (let i = this.at(t); i < this.pieces.length; i++) {
        if (i > this.at(t) && (this.pieces[i][0] - t > AHEAD || bytes + this.pieces[i][1] > this.budget)) return -1;
        if (!this.has(i) && !this.tried.has(i)) return i;  // (tried: a piece that is there but shorter than it said)
        bytes += this.pieces[i][1];
      }
      return this.pieces.length;  // everything to the end is here
    }

    // ---------- filling the buffer
    async run() {
      this.sb = this.ms.addSourceBuffer('video/mp4; codecs="' + this.index.codecs + '"');
      const meta = new Promise((r) => this.video.addEventListener('loadedmetadata', r, { once: true }));
      await this.fetch('init.mp4');
      await meta;       // the player goes to where it was left, and the first piece fetched is the one for there
      await sleep(0);
      while (this.alive) {
        const i = this.next();
        if (i < 0) { await this.rest(1000); continue; }
        if (i >= this.pieces.length) {
          if (this.ms.readyState === 'open' && !this.sb.updating) this.ms.endOfStream();
          await this.rest(1000);
          continue;
        }
        this.loading = i;
        const ok = await this.fetch(i + '.m4s');
        this.loading = -1;
        if (ok) this.tried.add(i);
      }
    }

    // One piece, put into the buffer while it arrives. True when all of it is there; false when it was dropped for a
    // jump elsewhere. A network that is away is waited for.
    async fetch(name) {
      for (let wait = 500; this.alive; wait = Math.min(wait * 2, 5000)) {
        this.ctrl = new AbortController();
        const signal = this.ctrl.signal;
        let half = false;
        try {
          const res = await window.fetch(this.url + name + '?v=' + this.index.v, { signal });
          if (res.status === 409 || res.status === 404) { if (this.alive) { this.close(); this.onGone(); } return false; }
          if (!res.ok) throw new Error('HTTP ' + res.status);
          const reader = res.body.getReader();
          let held = [], size = 0;
          for (;;) {
            const { done, value } = await reader.read();
            if (value) { held.push(value); size += value.length; }
            if (size >= 256 * 1024 || (done && size)) {
              half = true;
              await this.put(await new Blob(held).arrayBuffer(), signal);
              held = [];
              size = 0;
            }
            if (done) return true;
          }
        } catch (e) {
          if (!this.alive) return false;
          if (half) { await this.idle(); if (this.ms.readyState === 'open') this.sb.abort(); }  // the half piece is closed off
          if (signal.aborted) return false;
          if (this.video.error) throw e;  // it can't be decoded: the player hears of it through the video's own error
          await this.rest(wait);
          if (name !== 'init.mp4' && this.next() !== parseInt(name, 10)) return false;  // moved on meanwhile
        }
      }
      return false;
    }

    async idle() { while (this.alive && this.sb.updating) await new Promise((r) => this.sb.addEventListener('updateend', r, { once: true })); }
    async remove(from, to) {
      await this.idle();
      if (!this.alive || to <= from) return;
      this.sb.remove(from, to);
      await this.idle();
      for (const i of this.tried) if (this.pieces[i][0] < to && this.end(i) > from) this.tried.delete(i);
    }
    async put(data, signal) {
      for (let full = 0; ; full++) {
        await this.idle();
        if (signal.aborted || !this.alive) throw new DOMException('', 'AbortError');
        const t = this.video.currentTime, r = this.sb.buffered;
        if (r.length && r.start(0) < t - BEHIND - 20) await this.remove(0, t - BEHIND);
        try {
          this.sb.appendBuffer(data);
          await this.idle();
          return;
        } catch (e) {
          if (e.name !== 'QuotaExceededError') throw e;
          // the browser's memory for this is full: what is behind goes, and from now on less is kept ahead
          if (!full) this.budget = Math.max(16 * 1024 * 1024, this.ahead() * 0.8);
          if (full === 1) await this.keepNear(t);
          else await this.remove(0, t - 5);
          if (full > 1) await this.rest(2000);
        }
      }
    }
    async keepNear(t) {  // stretches from before a jump that are far from here
      const far = [], r = this.sb.buffered;
      for (let k = 0; k < r.length; k++) if (r.start(k) > t + 1 || r.end(k) < t) far.push([r.start(k), r.end(k)]);
      for (const [a, b] of far) await this.remove(a, b);
    }
    ahead() {  // bytes that are there from here on
      let n = 0;
      for (let i = this.at(this.video.currentTime); i < this.pieces.length && this.has(i); i++) n += this.pieces[i][1];
      return n;
    }

    // ---------- the video's own events
    seeking() {
      for (const i of this.tried) if (!this.has(i)) this.tried.delete(i);  // (the browser may have let go of some)
      const i = this.at(this.video.currentTime);
      if (this.ctrl && this.loading >= 0 && this.loading !== i && !this.has(i)) this.ctrl.abort();
      this.wake();
    }
    overGap() {  // a hole of a frame or two between two pieces: step over it
      const t = this.video.currentTime, r = this.video.buffered;
      for (let k = 0; k < r.length; k++) {
        if (r.start(k) > t && r.start(k) - t < 0.5) { if (!this.video.seeking) this.video.currentTime = r.start(k) + 0.01; return; }
        if (r.start(k) <= t && r.end(k) > t + 0.1) return;
      }
      this.wake();
    }
  }

  // Starts `video` with the file at `url` ("/media/<id>/") in pieces. False: not here, or this was called again meanwhile
  // (null). onGone: the file has changed on the server, start again.
  let turn = 0;
  async function attach(video, url, onGone) {
    detach();
    const mine = turn;
    if (!window.MediaSource || !window.MediaSource.isTypeSupported || !window.ReadableStream) return false;
    let index;
    try {
      const res = await window.fetch(url + 'index.json', { cache: 'no-store' });
      if (!res.ok) return mine === turn ? false : null;
      index = await res.json();
    } catch (_) { return mine === turn ? false : null; }
    if (mine !== turn) return null;
    if (!MediaSource.isTypeSupported('video/mp4; codecs="' + index.codecs + '"')) return false;
    now = new Feed(video, url, index, onGone);
    return true;
  }
  function detach() {
    turn += 1;
    if (now) now.close();
    now = null;
  }

  return { attach, detach, active: () => !!now, feed: () => now };
})();
