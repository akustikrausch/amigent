// What the live picture needs besides drawing: when a mouse move goes out, how long an
// input took to show, and how many picture changes a second were drawn. No page in here.
(() => {
  "use strict";

  // A move goes out the moment it happens, but at most one every `gap` ms; the newest wins.
  // Waiting for the next animation frame cost up to 16 ms each time. 60 a second are as many
  // as before and as Intuition looks at, so a slow Amiga has no more to do.
  class MovePacer {
    constructor(send, gap = 16, clock = { now: () => performance.now(), later: setTimeout, cancel: clearTimeout }) {
      this.send = send;
      this.gap = gap;
      this.clock = clock;
      this.last = -Infinity;
      this.pending = null;
      this.timer = 0;
    }

    put(move) {
      const wait = this.last + this.gap - this.clock.now();
      if (wait <= 0 && !this.timer) {
        this.last = this.clock.now();
        this.send(move);
        return;
      }
      this.pending = move;
      if (!this.timer) this.timer = this.clock.later(() => this.flush(), Math.max(0, wait));
    }

    flush() {
      this.timer = 0;
      const move = this.pending;
      this.pending = null;
      if (move === null) return;
      this.last = this.clock.now();
      this.send(move);
    }

    // a click or a drag says itself where the pointer is
    drop() {
      if (this.timer) this.clock.cancel(this.timer);
      this.timer = 0;
      this.pending = null;
    }
  }

  // Response: from a click or key, at the time the browser got it, to the animation frame
  // that shows the next picture change. A picture that comes sooner than the line needs
  // for one round trip was on its way before the Amiga knew of the input, so it does not
  // count. An input that changes nothing within `giveUp` ms is not counted either.
  class ResponseMeter {
    constructor(giveUp = 3000) {
      this.giveUp = giveUp;
      this.from = 0;
      this.shown = 0;
      this.answered = false;
      this.trips = [];
    }

    ping(ms) {
      if (!(ms > 0)) return;
      this.trips.push(ms);
      if (this.trips.length > 30) this.trips.shift();
    }

    input(at) {
      if (!this.from || at - this.from > this.giveUp) {
        this.from = at;
        this.answered = false;
      }
    }

    picture(at) {
      if (!this.from || this.answered) return;
      const floor = this.trips.length ? Math.min(...this.trips) * 0.9 : 0;
      if (at - this.from >= floor) this.answered = true;
    }

    // the frame that shows what was drawn; the smoothed ms when that ended a measurement, else 0
    frame(at) {
      if (!this.answered) return 0;
      const ms = at - this.from;
      this.from = 0;
      this.answered = false;
      if (ms > this.giveUp) return 0;
      this.shown = this.shown ? this.shown * 0.6 + ms * 0.4 : ms;
      return this.shown;
    }
  }

  // Picture changes a second: animation frames in which the picture was drawn on, however
  // many tiles each brought. 0 while nothing moves: a clock that ticks is not movement.
  class ChangeRate {
    constructor(span = 1000) {
      this.span = span;
      this.frames = [];
    }

    frame(at) {
      this.frames.push(at);
    }

    rate(now) {
      while (this.frames.length && this.frames[0] <= now - this.span) this.frames.shift();
      const n = this.frames.length;
      return n > 1 ? Math.round(n * 1000 / this.span) : 0;
    }

    // still going? When it stops, the last full number stays readable instead of counting down
    going(now) {
      return this.frames.length > 0 && now - this.frames[this.frames.length - 1] < this.span * 0.3;
    }
  }

  const live = { MovePacer, ResponseMeter, ChangeRate };
  if (typeof module !== "undefined") module.exports = live;
  else window.amigentLive = live;
})();
