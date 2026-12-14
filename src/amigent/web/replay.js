// The replay of a hang (1.9.0): the watchdog's last pictures on a timeline, with what is
// known about the end. It reads this PC's disk through the viewer and asks the Amiga nothing.
(() => {
  "use strict";

  // ---------------------------------------------------------------- the timeline, without a page

  // Seconds of a recording onto an axis in which a long gap or silence does not squeeze
  // the pictures: it gets at most a quarter of their length, its label tells the real one.
  function makeAxis(rec) {
    const frames = rec.frames, quiet = rec.silence;
    const lastFrame = frames.length ? frames[frames.length - 1].at : null;
    const last = quiet.last_answer ?? lastFrame ?? quiet.noticed ?? 0;
    const start = frames.length ? Math.min(frames[0].at, last) : last;
    const parts = [];
    let at = start;
    for (const gap of rec.gaps) {
      if (gap.from > at) parts.push({ kind: "pictures", from: at, to: gap.from });
      parts.push({ kind: "gap", from: gap.from, to: gap.to, gap });
      at = gap.to;
    }
    if (last > at) parts.push({ kind: "pictures", from: at, to: last });
    if (quiet.noticed > last) parts.push({ kind: "silence", from: last, to: quiet.noticed });
    const seen = parts.reduce((sum, p) => sum + (p.kind === "pictures" ? p.to - p.from : 0), 0);
    const most = Math.max(6, seen / 4);
    let x = 0;
    for (const p of parts) {
      p.x0 = x;
      x += p.kind === "pictures" ? p.to - p.from : Math.min(p.to - p.from, most);
      p.x1 = x;
    }
    const length = x;
    const end = parts.length ? parts[parts.length - 1].to : start;
    const toX = (time) => {
      for (const p of parts) if (time <= p.to) return p.x0 + Math.max(0, time - p.from) / (p.to - p.from) * (p.x1 - p.x0);
      return length;
    };
    const partAt = (pos) => parts.find((p) => pos < p.x1) ?? parts[parts.length - 1] ?? null;
    const toTime = (pos) => {
      const p = partAt(pos);
      return p ? p.from + Math.min(1, Math.max(0, pos - p.x0) / (p.x1 - p.x0)) * (p.to - p.from) : start;
    };
    return { start, end, last, length, parts, toX, toTime, partAt, inside: (time) => time >= start && time <= end };
  }

  // The picture that was on at a time: the newest one not later than it; -1 before the first.
  function frameAt(frames, time) {
    let found = -1;
    for (let i = 0; i < frames.length && frames[i].at <= time + 0.005; i++) found = i;
    return found;
  }

  // Everything with a moment inside the recording, in order. What is unknown has no marker.
  function marksOf(rec, axis) {
    const marks = [];
    if (rec.change.state === "known") marks.push({ kind: "change", at: rec.change.at });
    for (const c of rec.clicks.items ?? []) marks.push({ kind: "click", at: c.at });
    for (const c of rec.control.items ?? []) marks.push({ kind: "control", at: c.at });
    if (axis.parts.some((p) => p.kind === "silence")) marks.push({ kind: "silence", at: axis.last });
    return marks.filter((m) => axis.inside(m.at)).map((m) => ({ ...m, x: axis.toX(m.at) })).sort((a, b) => a.x - b.x);
  }

  // Markers closer than a symbol's width stand side by side; their times stay as they are.
  function spread(places, width, room) {
    const out = [];
    for (const p of places) out.push(Math.max(p, out.length ? out[out.length - 1] + room : 0));
    let limit = width;
    for (let i = out.length - 1; i >= 0; i--) { out[i] = Math.min(out[i], limit); limit = out[i] - room; }
    return out;
  }

  if (typeof module !== "undefined") { module.exports = { makeAxis, frameAt, marksOf, spread }; return; }

  // ---------------------------------------------------------------- the window

  const UI = window.amigentUI;
  const { t, store } = UI;
  const $ = (id) => document.getElementById(id);
  const token = new URLSearchParams(location.search).get("t") || "";
  const api = (path, params = {}) => `${path}?${new URLSearchParams({ t: token, ...params })}`;
  const SIGNS = { change: "◆", click: "●", control: "⇄", silence: "■", gap: "▨" };
  const WHO = { A: "replay_who_agent", P: "replay_who_person", S: "replay_who_script", "-": "replay_who_nobody", H: "replay_who_paused", "": "replay_who_unknown" };
  const SPEEDS = [1, 2, 4];
  const dialog = $("replay-dialog");
  let list = [], rec = null, axis = null, marks = [], pictures = [], pos = 0, speed = 1, timer = 0, ticked = 0, asked = 0;

  const locale = () => document.documentElement.lang || undefined;
  const clock = (s) => new Date(s * 1000).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const day = (s) => new Date(s * 1000).toLocaleDateString(locale(), { day: "numeric", month: "long", year: "numeric" });
  const moment = (s) => new Date(s * 1000).toLocaleString(locale(), { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const span = (s) => (s < 120 ? t("replay_seconds", { s: Math.round(s) }) : t("replay_minutes", { m: Math.floor(Math.round(s) / 60), s: Math.round(s) % 60 }));

  async function fetchList() {
    const reply = await fetch(api("/api/replays"));
    if (!reply.ok) throw new Error(String(reply.status));
    return (await reply.json()).recordings;
  }

  // ---- pictures: loaded when needed, a few ahead, kept while the window is open

  function pictureAt(i) {
    const frame = rec.frames[i];
    if (!pictures[i] && frame && !frame.missing) {
      const img = new Image();
      img.alt = "";
      img.onerror = () => { frame.missing = true; if (dialog.open) paint(); };
      img.src = api("/api/replay/picture", { id: rec.id, name: frame.name });
      pictures[i] = img;
    }
    return pictures[i];
  }

  // ---- painting

  const percent = (x) => `${(axis.length ? 100 * x / axis.length : 0).toFixed(3)}%`;

  function element(tag, cls, text = "") {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  }

  function fact(kind, title, text, at = null) {
    const reachable = at !== null && axis.inside(at);
    const box = element(reachable ? "button" : "div", "fact");
    const sign = element("span", `mark ${kind}`, SIGNS[kind]);
    sign.setAttribute("aria-hidden", "true");
    box.append(sign, element("b", "", title),
      element("small", "", at !== null && !reachable && at < axis.start ? `${text} ${t("replay_before")}` : text));
    if (reachable) box.addEventListener("click", () => go(axis.toX(at) + (kind === "gap" ? 0.01 : 0)));
    const item = element("li");
    item.append(box);
    return item;
  }

  function facts() {
    const out = [], { change, clicks, control, silence } = rec;
    out.push(change.state === "known" ? fact("change", t("replay_change"), t("replay_change_at", { a: clock(change.after), b: clock(change.at) }), change.at)
      : fact("change", t("replay_change"), change.state === "none" ? t("replay_change_none", { time: clock(change.since) }) : t("replay_change_unknown")));
    if (clicks.state === "known") {
      for (const c of clicks.items) out.push(fact("click", t(c.confirmed || clicks.items.length < 2 ? "replay_click" : "replay_click_later"), t(c.confirmed ? "replay_click_at" : "replay_click_unsure", { time: clock(c.at) }), c.at));
    } else out.push(fact("click", t("replay_click"), clicks.state === "none" && clicks.since ? t("replay_click_none", { time: clock(clicks.since) }) : t("replay_unrecorded")));
    if (control.state === "known") {
      const c = control.items[control.items.length - 1];
      const when = c.at - c.after >= 1 ? t("replay_change_at", { a: clock(c.after), b: clock(c.at) }) : clock(c.at);
      out.push(fact("control", t("replay_control"), `${when}: ${t(WHO[c.from])} → ${t(WHO[c.to])}`, c.at));
    } else out.push(fact("control", t("replay_control"), control.state === "none" && control.since ? t("replay_control_none", { time: clock(control.since) })
      : t(control.state === "unknown" ? "replay_control_unknown" : "replay_unrecorded")));
    out.push(silence.last_answer ? fact("silence", t("replay_silence"), t("replay_silence_at", { a: clock(silence.last_answer), b: silence.noticed ? clock(silence.noticed) : "?" }), silence.last_answer)
      : fact("silence", t("replay_silence"), t("replay_silence_unknown")));
    for (const gap of rec.gaps) {
      out.push(fact("gap", t("replay_gap", { span: span(gap.to - gap.from) }), `${clock(gap.from)} – ${clock(gap.to)}, ${t(`replay_gap_${gap.why}`)}`, gap.from));
    }
    if (!rec.details) out.push(fact("gap", t("replay_damaged_title"), t("replay_damaged")));
    if (rec.undated) out.push(fact("gap", t("replay_damaged_title"), t("replay_undated", { n: rec.undated })));
    return out;
  }

  function layMarks() {
    const width = $("replay-marks").parentElement.clientWidth || 1;
    const places = spread(marks.map((m) => m.x / (axis.length || 1) * width), width, 15);
    $("replay-marks").replaceChildren(...marks.map((m, i) => {
      const el = element("span", `mark ${m.kind}`, SIGNS[m.kind]);
      el.style.left = `${places[i]}px`;
      return el;
    }));
  }

  function build() {
    const when = rec.silence.last_answer ?? rec.silence.noticed;
    $("replay-sub").textContent = [window.amigentCurrent?.name, when && day(when),
      rec.silence.last_answer && t("replay_last_answer", { time: clock(rec.silence.last_answer) })].filter(Boolean).join(" · ");
    const zones = [];
    for (const p of axis.parts.filter((part) => part.kind !== "pictures")) {
      const zone = element("div", `replay-zone ${p.kind}`);
      const label = element("span", `replay-zone-label ${p.kind}`, p.kind === "gap" ? t("replay_gap", { span: span(p.to - p.from) })
        : t("replay_zone_silence", { span: span(p.to - p.from) }));
      for (const el of [zone, label]) { el.style.left = percent(p.x0); el.style.width = percent(p.x1 - p.x0); }
      zones.push(zone, label);
    }
    $("replay-zones").replaceChildren(...zones);
    $("replay-ticks").replaceChildren(...rec.frames.map((f) => {
      const tick = element("span", "replay-tick");
      tick.style.left = percent(axis.toX(f.at));
      return tick;
    }));
    layMarks();
    $("replay-facts").replaceChildren(...facts());
    $("replay-slider").max = axis.length || 1;
    const none = !rec.frames.length;
    $("replay-empty").hidden = !none;
    $("replay-empty-title").textContent = t("replay_nopics_title");
    $("replay-empty-text").textContent = t("replay_nopics");
    for (const id of ["replay-prev", "replay-play", "replay-next", "replay-speed"]) $(id).disabled = none;
  }

  function paint() {
    const time = axis.toTime(pos), part = axis.partAt(pos), frames = rec.frames;
    const i = Math.max(frameAt(frames, time), frames.length ? 0 : -1);
    const silent = part?.kind === "silence" && pos > part.x0 + 0.005;
    const gap = part?.kind === "gap" && pos > part.x0 + 0.005 ? part : null;
    const missing = i >= 0 && frames[i].missing;
    if (i >= 0) {
      const img = missing ? null : pictureAt(i);
      if ($("replay-picture").firstChild !== img) $("replay-picture").replaceChildren(...(img ? [img] : []));
      for (let ahead = 1; ahead <= 4; ahead++) pictureAt(i + ahead);
      $("replay-picture").setAttribute("aria-label", t("replay_picture", { time: clock(frames[i].at) }));
    } else $("replay-picture").replaceChildren();
    document.querySelector(".replay-view").classList.toggle("away", silent || !!gap);
    const note = i < 0 ? "" : silent ? t("replay_in_silence", { time: clock(frames[i].at) })
      : gap ? t("replay_in_gap", { a: clock(gap.from), b: clock(gap.to) }) : missing ? t("replay_missing") : "";
    if ($("replay-note").textContent !== note) $("replay-note").textContent = note;
    $("replay-note").hidden = !note;
    const count = i < 0 ? t("replay_nopics_title") : silent ? t("replay_silence") : t("replay_count", { n: i + 1, of: frames.length });
    $("replay-now").textContent = clock(time);
    $("replay-count").textContent = count;
    $("replay-slider").value = pos;
    $("replay-slider").setAttribute("aria-valuetext", `${clock(time)}, ${count}`);
    $("replay-head").style.left = percent(pos);
    $("replay-play").textContent = t(timer ? "replay_pause" : "replay_play");
    $("replay-speed").textContent = `${speed}×`;
  }

  // ---- moving

  function stop() {
    if (timer) cancelAnimationFrame(timer);
    timer = 0;
  }

  function go(to) {
    stop();
    pos = Math.min(axis.length, Math.max(0, to));
    paint();
  }

  // Plays into the first moments of the silence, so the end says what it is.
  const playEnd = () => Math.min(axis.length, axis.toX(axis.last) + 1);

  function play() {
    if (!rec.frames.length) return;
    if (pos >= playEnd() - 0.01) pos = 0;
    ticked = performance.now();
    const turn = (now) => {
      pos += Math.max(0, now - ticked) / 1000 * speed;
      ticked = now;
      if (pos >= playEnd()) { pos = playEnd(); timer = 0; } else timer = requestAnimationFrame(turn);
      paint();
    };
    timer = requestAnimationFrame(turn);
    paint();
  }

  const toggle = () => { if (timer) { stop(); paint(); } else play(); };

  const isAway = () => document.querySelector(".replay-view").classList.contains("away");

  function step(way) {
    const frames = rec.frames;
    if (!frames.length) return;
    const here = Math.max(0, frameAt(frames, axis.toTime(pos)));
    if (way > 0) go(here < frames.length - 1 ? axis.toX(frames[here + 1].at) : axis.length);
    // out of a gap or the silence the way back leads to the picture before it
    else go(axis.toX(frames[isAway() ? here : Math.max(0, here - 1)].at));
  }

  function jump(way) {
    const next = way > 0 ? marks.find((m) => m.x > pos + 0.02) : marks.slice().reverse().find((m) => m.x < pos - 0.02);
    if (next) go(next.x);
  }

  dialog.addEventListener("keydown", (event) => {
    event.stopPropagation();  // nothing pressed here is for the Amiga
    if (!rec || event.ctrlKey || event.altKey || event.metaKey || event.target.tagName === "SELECT") return;
    const onButton = event.target.tagName === "BUTTON";
    const act = { ArrowLeft: () => step(-1), ArrowRight: () => step(1), PageUp: () => jump(-1), PageDown: () => jump(1),
      Home: () => go(0), End: () => go(axis.length) }[event.key] ?? (event.key === " " && !onButton ? toggle : null);
    if (!act) return;
    event.preventDefault();
    act();
  });
  $("replay-slider").addEventListener("input", () => go(Number($("replay-slider").value)));
  $("replay-play").addEventListener("click", toggle);
  $("replay-prev").addEventListener("click", () => step(-1));
  $("replay-next").addEventListener("click", () => step(1));
  $("replay-speed").addEventListener("click", () => { speed = SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length]; paint(); });
  $("replay-close").addEventListener("click", () => dialog.close());
  $("replay-pick").addEventListener("change", () => show($("replay-pick").value));
  dialog.addEventListener("close", () => { stop(); asked++; rec = null; pictures = []; $("replay-picture").replaceChildren(); $("screen").focus(); });
  window.addEventListener("resize", () => { if (rec) layMarks(); });

  // ---- opening

  function blank(title, text) {
    stop();
    rec = null;
    document.querySelector(".replay-body").classList.add("blank");
    for (const id of ["replay-controls", "replay-facts-box", "replay-badge", "replay-note"]) $(id).hidden = true;
    $("replay-picture").replaceChildren();
    $("replay-sub").textContent = window.amigentCurrent?.name ?? "";
    $("replay-empty").hidden = false;
    $("replay-empty-title").textContent = title;
    $("replay-empty-text").textContent = text;
  }

  async function show(id) {
    stop();
    const mine = ++asked;
    let got;
    try {
      const reply = await fetch(api("/api/replay", { id }));
      if (!reply.ok) throw new Error(String(reply.status));
      got = await reply.json();
    } catch {
      if (mine === asked) blank(t("replay_failed"), "");
      return;
    }
    if (mine !== asked || !dialog.open) return;
    rec = got;
    pictures = [];
    axis = makeAxis(rec);
    marks = marksOf(rec, axis);
    document.querySelector(".replay-body").classList.remove("blank");
    for (const part of ["replay-controls", "replay-facts-box", "replay-badge"]) $(part).hidden = false;
    $("replay-badge").hidden = !rec.frames.length;
    build();
    const near = rec.frames[frameAt(rec.frames, axis.last - 10)] ?? rec.frames[0];
    go(near ? axis.toX(near.at) : 0);  // the last ten seconds matter most
    $("replay-slider").focus();
  }

  async function open(id = "") {
    if (!dialog.open) dialog.showModal();
    const mine = ++asked;
    try { list = await fetchList(); } catch { if (mine === asked) blank(t("replay_failed"), ""); return; }
    if (mine !== asked || !dialog.open) return;
    $("replay-pick-box").hidden = !list.length;
    $("replay-pick").replaceChildren(...list.map((r) => new Option(r.noticed ? moment(r.noticed) : r.id, r.id)));
    if (!list.length) { blank(t("replay_none_title"), t("replay_norecord")); $("replay-close").focus(); return; }
    const chosen = list.some((r) => r.id === id) ? id : list[0].id;
    $("replay-pick").value = chosen;
    store.set("replaySeen", list[0].id);
    $("replay-pill").hidden = true;
    await show(chosen);
  }

  // ---------------------------------------------------------------- the way in, after a hang

  let wasOnline = null, silentSince = 0, watching = 0, offered = "";

  // The recording of this outage. How long it has lasted is known only if this page saw the
  // Amiga online before; otherwise the newest one counts if it is open and from the last day.
  function ofThisOutage(found) {
    const newest = found[0];
    if (!newest?.noticed) return null;
    if (silentSince) return newest.noticed >= silentSince - 300 ? newest : null;
    return !newest.back && Date.now() / 1000 - newest.noticed < 86400 ? newest : null;
  }

  async function lookSilent() {
    let found;
    try { found = await fetchList(); } catch { return; }
    if (!window.amigentCurrent?.silent) return;
    const mine = ofThisOutage(found);
    $("replay-entry").hidden = !mine;
    $("replay-norecord").hidden = !!mine;
    if (!mine || offered === mine.id) return;
    offered = mine.id;
    $("replay-entry-text").textContent = [moment(mine.noticed), mine.pictures ? t("replay_entry", { n: mine.pictures }) : t("replay_entry_none")].join(" · ");
    $("replay-thumb").hidden = true;
    if (!mine.pictures) return;
    try {
      const got = await (await fetch(api("/api/replay", { id: mine.id }))).json();
      const last = got.frames.filter((f) => !f.missing).pop();
      if (last && offered === mine.id) {
        $("replay-thumb").src = api("/api/replay/picture", { id: mine.id, name: last.name });
        $("replay-thumb").hidden = false;
      }
    } catch { /* the button still opens it */ }
  }

  async function lookBack() {
    let found;
    try { found = await fetchList(); } catch { return; }
    const newest = found[0];
    if (!window.amigentCurrent?.online || !newest?.back || store.get("replaySeen", "") === newest.id) return;
    if (Date.now() / 1000 - newest.back > 600) return;
    $("replay-pill-text").textContent = t("replay_back", { name: window.amigentCurrent.name,
      span: span(newest.back - (newest.last_answer ?? newest.noticed)) });
    $("replay-pill").hidden = false;
    $("replay-pill-open").onclick = () => open(newest.id);
    $("replay-pill-close").onclick = () => { store.set("replaySeen", newest.id); $("replay-pill").hidden = true; $("screen").focus(); };
  }

  function follow() {
    const { online, silent } = window.amigentCurrent ?? {};
    if (silent && !watching) {
      silentSince = wasOnline ? Date.now() / 1000 : 0;
      $("replay-pill").hidden = true;
      lookSilent();
      watching = setInterval(lookSilent, 5000);
    } else if (!silent && watching) {
      clearInterval(watching);
      watching = 0;
      offered = "";
      $("replay-entry").hidden = $("replay-norecord").hidden = true;
    }
    if (online && !wasOnline) for (const wait of [0, 4000, 15000, 40000]) setTimeout(lookBack, wait);  // the watchdog notes the return a little later
    wasOnline = online === true;
  }

  UI.ready.then(() => {
    $("m-replay").addEventListener("click", () => open());
    $("replay-open").addEventListener("click", () => open(offered));
    document.addEventListener("amigent-current", follow);
    follow();
  });
})();
