// Your Amigas (#72): one live card per Amiga, actions for several at once, and the
// notices (#78). The PC side decides how often each Amiga is asked; this page only
// tells it which cards are on screen, so the others are left in peace.
(() => {
  "use strict";

  const UI = window.amigentUI;
  const { t } = UI;
  const $ = (id) => document.getElementById(id);
  const token = new URLSearchParams(location.search).get("t") || "";
  const POLL_MS = 5000;
  const BATCH_FILE_MAX = 64 * 2 ** 20; // fleet.BATCH_FILE_MAX: larger files are refused before they are sent
  const api = (path, extra = "") => `${path}?t=${encodeURIComponent(token)}${extra}`;
  const tiles = new Map();
  const selected = new Set();
  const onScreen = new Set();
  const told = new Map(); // id -> the problems already toasted
  const BAD = ["guru", "disk", "offline", "memory"];
  let rows = [];
  let prefs = { order: [], groups: {}, notify: false, notice_settings: {} };

  // ------------------------------------------------------------ what is on screen

  let seenObserver = null;
  if ("IntersectionObserver" in window) {
    seenObserver = new IntersectionObserver((entries) => {
      for (const e of entries) {
        const id = e.target.dataset.id;
        if (e.isIntersecting && !e.target.hidden) onScreen.add(id); else onScreen.delete(id);
      }
    }, { root: $("tiles"), threshold: 0.1 });
  }

  // The IDs of the cards someone can see; "" for none; null when the browser cannot tell.
  function looked() {
    if (document.visibilityState !== "visible") return "";
    if (!seenObserver) return null;
    return [...onScreen].filter((id) => [...tiles.values()].some((el) => el.dataset.id === id && !el.hidden)).join(",");
  }

  // ------------------------------------------------------------ numbers in the page's language

  function bytes(n) {
    if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
    if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(0)} MB`;
    return `${Math.round(n / 1024)} KB`;
  }

  const unit = (u) => new Intl.NumberFormat(UI.language, { style: "unit", unit: u, unitDisplay: "narrow" });
  function span(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    if (d) return `${unit("day").format(d)} ${unit("hour").format(h)}`;
    if (h) return `${unit("hour").format(h)} ${unit("minute").format(m)}`;
    return unit("minute").format(m);
  }
  function ago(at) {
    const s = Math.max(0, Date.now() / 1000 - at);
    const rtf = new Intl.RelativeTimeFormat(UI.language, { numeric: "auto" });
    if (s < 60) return rtf.format(-Math.round(s), "second");
    if (s < 3600) return rtf.format(-Math.round(s / 60), "minute");
    if (s < 86400) return rtf.format(-Math.round(s / 3600), "hour");
    return rtf.format(-Math.round(s / 86400), "day");
  }
  const celsius = (milli) => new Intl.NumberFormat(UI.language, { maximumFractionDigits: 0 }).format(milli / 1000);

  function problemText(p) {
    switch (p.kind) {
      case "offline": return p.reason ? `${t("dash_p_offline")}: ${p.reason}` : t("dash_p_offline");
      case "restart": return t("dash_p_restart", { time: ago(p.at) });
      case "guru": return t("dash_p_guru", { code: p.code });
      case "memory": return t(p.chip != null ? "dash_p_chip" : "dash_p_memory", { free: bytes(p.free) });
      case "disk": return t("dash_p_disk", { volume: p.volume, free: bytes(p.free) });
      case "hot": return t(p.throttled ? "dash_p_throttled" : "dash_p_hot", { deg: celsius(p.temp) });
      default: return p.text;
    }
  }
  const attention = (a) => (a.problems || []).length > 0 || (a.conflicts || []).length > 0;

  // ------------------------------------------------------------ the details, folded away

  function details(a) {
    const i = a.info || {};
    const lines = [
      [t("about_system"), [i.os, i.kickstart && t("kickstart_n", { version: i.kickstart }),
        i.workbench && t("workbench_n", { version: i.workbench })].filter(Boolean).join(", ")],
      [t("about_cpu"), UI.cpuLine(i)],
      [t("about_memory"), i.chip_total ? t("mem_detail", {
        chip: i.chip_free == null ? "–" : bytes(i.chip_free), chip_total: bytes(i.chip_total),
        fast: bytes(i.fast_free), fast_total: bytes(i.fast_total) }) : ""],
      [t("about_network"), i.tcp ? `bsdsocket.library ${i.tcp}` : ""],
      ...((a.volumes && a.volumes.length ? a.volumes : i.volumes) || []).map((v) =>
        [v.name + ":", t("free_of", { free: bytes(v.free), size: bytes(v.size) })]),
    ].filter(([, v]) => v);
    const dl = document.createElement("dl");
    for (const [k, v] of lines) {
      const dt = document.createElement("dt"); dt.textContent = k;
      const dd = document.createElement("dd"); dd.textContent = v;
      dl.append(dt, dd);
    }
    return dl;
  }

  // ------------------------------------------------------------ opening a card

  async function open(a, how) {
    let url;
    try {
      const reply = await fetch(api(`/api/open/${a.id}`));
      if (!reply.ok) throw new Error(reply.statusText);
      url = (await reply.json()).url;
    } catch { window.amigentMachines?.open(a.id); return; }
    if (how === "tab") window.open(url, "_blank", "noopener");
    else if (how === "beside") watchBeside(a, url);
    else location.assign(url);
  }

  // several remote desktops side by side, each in a frame of its own
  const beside = new Map();
  function watchBeside(a, url) {
    const box = $("beside");
    if (beside.has(a.id)) { beside.get(a.id).querySelector("button").focus(); return; }
    const pane = document.createElement("figure");
    pane.className = "pane";
    pane.innerHTML = '<figcaption><b></b><button class="icon" type="button"><svg><use href="#i-close"/></svg></button></figcaption><iframe></iframe>';
    pane.querySelector("b").textContent = a.name;
    const close = pane.querySelector("button");
    close.title = t("dash_close_beside", { name: a.name });
    close.setAttribute("aria-label", close.title);
    close.addEventListener("click", () => {
      pane.remove();
      beside.delete(a.id);
      box.hidden = beside.size === 0;
      tiles.get(a.id)?.querySelector(".open")?.focus();
    });
    const frame = pane.querySelector("iframe");
    frame.title = a.name;
    frame.src = url;
    box.append(pane);
    box.hidden = false;
    beside.set(a.id, pane);
    close.focus();
  }

  // ------------------------------------------------------------ dialogs of the dashboard

  function dialog(html) {
    const d = document.createElement("dialog");
    d.className = "machine-dialog dash-dialog";
    d.innerHTML = html;
    document.body.append(d);
    d.addEventListener("close", () => d.remove());
    return d;
  }

  async function post(path, body) {
    const reply = await fetch(api(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const value = await reply.json().catch(() => ({}));
    if (!reply.ok) throw new Error(value.error || reply.statusText);
    return value;
  }

  function showError(d, e) {
    const err = d.querySelector(".machine-error");
    err.textContent = e.message;
    err.hidden = false;
  }

  function askGroup(a) {
    const d = dialog(`<form method="dialog"><h2></h2><label for="group-name"></label>
      <input id="group-name" maxlength="40" autocomplete="off" list="group-names"><datalist id="group-names"></datalist>
      <p class="hint"></p><p class="machine-error" role="alert" hidden></p>
      <div class="buttons"><button type="button" class="cancel"></button><button class="primary" type="submit"></button></div></form>`);
    d.querySelector("h2").textContent = t("dash_group_title", { name: a.name });
    d.querySelector("label").textContent = t("dash_group_label");
    d.querySelector(".hint").textContent = t("dash_group_hint");
    d.querySelector(".cancel").textContent = t("machines_cancel");
    d.querySelector(".primary").textContent = t("machines_save");
    const input = d.querySelector("input");
    input.value = a.group || "";
    for (const g of new Set(Object.values(prefs.groups))) {
      const o = document.createElement("option");
      o.value = g;
      d.querySelector("datalist").append(o);
    }
    d.querySelector(".cancel").addEventListener("click", () => d.close());
    d.querySelector("form").addEventListener("submit", async (event) => {
      event.preventDefault();
      try {
        prefs = { ...prefs, ...(await post("/api/dashboard", { group: { id: a.id, name: input.value } })) };
        d.close();
        await refresh();
        tiles.get(a.id)?.querySelector(".open")?.focus();
      } catch (e) { showError(d, e); }
    });
    d.showModal();
    input.select();
  }

  function noticeSettings(a) {
    const s = prefs.notice_settings[a.id] || { kinds: {}, quiet_from: "", quiet_to: "", silent: false, amiga: false };
    const d = dialog(`<form method="dialog"><h2></h2><fieldset class="kinds"><legend></legend></fieldset>
      <fieldset class="quiet"><legend></legend><label><span class="from"></span> <input type="time" name="from"></label>
      <label><span class="to"></span> <input type="time" name="to"></label><p class="hint quiet-hint"></p></fieldset>
      <label class="check"><input type="checkbox" name="silent"> <span class="silent"></span></label>
      <label class="check"><input type="checkbox" name="amiga"> <span class="amiga"></span></label><p class="hint amiga-hint"></p>
      <p class="machine-error" role="alert" hidden></p>
      <div class="buttons"><button type="button" class="cancel"></button><button class="primary" type="submit"></button></div></form>`);
    d.querySelector("h2").textContent = t("nt_settings_title", { name: a.name });
    d.querySelector(".kinds legend").textContent = t("nt_kinds");
    for (const kind of window.amigentNotices?.KINDS || []) {
      const label = document.createElement("label");
      label.className = "check";
      label.innerHTML = '<input type="checkbox"> <span></span>';
      label.querySelector("input").name = kind;
      label.querySelector("input").checked = !!(s.kinds || {})[kind];
      label.querySelector("span").textContent = t(`nt_kind_${kind}`);
      d.querySelector(".kinds").append(label);
    }
    d.querySelector(".quiet legend").textContent = t("nt_quiet");
    d.querySelector(".from").textContent = t("nt_quiet_from");
    d.querySelector(".to").textContent = t("nt_quiet_to");
    d.querySelector(".quiet-hint").textContent = t("nt_quiet_hint");
    d.querySelector('[name="from"]').value = s.quiet_from || "";
    d.querySelector('[name="to"]').value = s.quiet_to || "";
    d.querySelector(".silent").textContent = t("nt_silent");
    d.querySelector('[name="silent"]').checked = !!s.silent;
    d.querySelector(".amiga").textContent = t("nt_amiga");
    d.querySelector('[name="amiga"]').checked = !!s.amiga;
    d.querySelector(".amiga-hint").textContent = t("nt_amiga_hint");
    d.querySelector(".cancel").textContent = t("machines_cancel");
    d.querySelector(".primary").textContent = t("machines_save");
    d.querySelector(".cancel").addEventListener("click", () => d.close());
    d.querySelector("form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const kinds = {};
      for (const box of d.querySelectorAll(".kinds input")) kinds[box.name] = box.checked;
      try {
        prefs.notice_settings[a.id] = await post("/api/notice-settings", { id: a.id, settings: {
          kinds, quiet_from: d.querySelector('[name="from"]').value, quiet_to: d.querySelector('[name="to"]').value,
          silent: d.querySelector('[name="silent"]').checked, amiga: d.querySelector('[name="amiga"]').checked } });
        d.close();
        UI.toast(t("nt_saved"));
      } catch (e) { showError(d, e); }
    });
    d.showModal();
  }

  // the bell: permission asked once, and the list of what happened
  function noticePanel() {
    const N = window.amigentNotices;
    if (!N) return;
    const d = dialog(`<header><h2></h2><button class="icon close" type="button"><svg><use href="#i-close"/></svg></button></header>
      <p class="state"></p><div class="buttons"><button class="toggle" type="button"></button></div><ol class="notice-list"></ol>`);
    d.querySelector("h2").textContent = t("nt_title");
    const close = d.querySelector(".close");
    close.title = t("machines_close");
    close.setAttribute("aria-label", close.title);
    close.addEventListener("click", () => d.close());
    const toggle = d.querySelector(".toggle");
    function paint() {
      const perm = N.permission();
      d.querySelector(".state").textContent = perm === "unsupported" ? t("nt_unsupported")
        : perm === "denied" ? t("nt_blocked") : N.enabled ? t("nt_on") : t("nt_allow_hint");
      toggle.hidden = perm === "unsupported" || perm === "denied";
      toggle.textContent = N.enabled ? t("nt_turn_off") : t("nt_allow");
      toggle.className = N.enabled ? "toggle" : "toggle primary";
      const ol = d.querySelector(".notice-list");
      ol.replaceChildren();
      for (const n of N.list) {
        const li = document.createElement("li");
        li.className = BAD.includes(n.kind) ? "bad" : "";
        const head = document.createElement("b");
        head.textContent = N.title(n);
        const when = document.createElement("time");
        when.textContent = ago(n.at);
        when.dateTime = new Date(n.at * 1000).toISOString();
        const body = document.createElement("span");
        body.textContent = n.text;
        li.append(head, " ", when, body);
        ol.append(li);
      }
      if (!N.list.length) {
        const li = document.createElement("li");
        li.textContent = t("nt_empty");
        ol.append(li);
      }
    }
    toggle.addEventListener("click", async () => { await N.set(!N.enabled); paint(); toggle.focus(); });
    N.onChange(() => { if (d.open) paint(); });
    paint();
    N.seen();
    d.showModal();
  }
  $("notice-button").addEventListener("click", noticePanel);
  function paintBell() {
    const n = window.amigentNotices?.unseen || 0;
    $("notice-count").hidden = !n;
    $("notice-count").textContent = n > 9 ? "9+" : String(n);
    $("notice-button").setAttribute("aria-label", n ? t("nt_button_n", { n }) : t("nt_button"));
  }

  // ------------------------------------------------------------ a card

  async function restart(a) {
    const yes = await UI.ask({ title: t("fleet_restart_title", { name: a.name }), text: t("restart_text"),
      ok: t("restart_go"), danger: true });
    if (yes) await runBatch("restart", [a]);
  }

  function tile(a) {
    let el = tiles.get(a.id);
    if (!el) {
      el = document.createElement("article");
      el.className = "tile";
      el.dataset.id = a.id;
      el.draggable = true;
      el.innerHTML = `<div class="shot-wrap"><label class="pick"><input type="checkbox"></label>
        <button class="open"><div class="shot"><img alt=""></div>
        <div class="meta"><b><span class="name"></span> <span class="star" hidden>★</span> <span class="group-tag" hidden></span></b>
        <span class="state"><i class="dot"></i><em></em></span><small class="specs"></small>
        <small class="live"></small><small class="agent" hidden></small></div></button></div>
        <ul class="problems" hidden></ul>
        <div class="tools"><button class="beside" type="button"></button><button class="tab" type="button"></button>
        <button class="more-details" type="button" aria-expanded="false"></button>
        <button class="more icon" type="button"><svg><use href="#i-more"/></svg></button></div>
        <div class="card-menu"><button role="menuitem" data-do="group"></button><button role="menuitem" data-do="notices"></button>
        <button role="menuitem" data-do="manage"></button><div class="sep" role="separator"></div>
        <button role="menuitem" data-do="restart" class="danger"></button></div>`;
      const pick = el.querySelector(".pick input");
      pick.addEventListener("change", () => {
        if (pick.checked) selected.add(el.amiga.id); else selected.delete(el.amiga.id);
        paintSelection();
      });
      const opener = el.querySelector(".open");
      opener.addEventListener("click", (event) => {
        open(el.amiga, event.ctrlKey || event.metaKey ? "tab" : event.shiftKey ? "beside" : "place");
      });
      opener.addEventListener("auxclick", (event) => { if (event.button === 1) open(el.amiga, "tab"); });
      el.querySelector(".beside").addEventListener("click", () => open(el.amiga, "beside"));
      el.querySelector(".tab").addEventListener("click", () => open(el.amiga, "tab"));
      el.querySelector(".more-details").addEventListener("click", (event) => {
        const opened = event.currentTarget.getAttribute("aria-expanded") !== "true";
        event.currentTarget.setAttribute("aria-expanded", String(opened));
        el.querySelector("dl")?.remove();
        if (opened) el.append(details(el.amiga));
      });
      const panel = el.querySelector(".card-menu");
      document.body.append(panel); // a popover, not clipped by the card
      UI.menu(el.querySelector(".more"), panel, { align: "end" });
      panel.querySelector('[data-do="group"]').addEventListener("click", () => askGroup(el.amiga));
      panel.querySelector('[data-do="notices"]').addEventListener("click", () => noticeSettings(el.amiga));
      panel.querySelector('[data-do="manage"]').addEventListener("click", () => window.amigentMachines?.open(el.amiga.id));
      panel.querySelector('[data-do="restart"]').addEventListener("click", () => restart(el.amiga));
      el.menu = panel;
      el.addEventListener("dragstart", (event) => {
        event.dataTransfer.setData("text/plain", String(el.amiga.id));
        event.dataTransfer.effectAllowed = "move";
        el.classList.add("dragging");
      });
      el.addEventListener("dragend", () => el.classList.remove("dragging"));
      el.addEventListener("dragover", (event) => { event.preventDefault(); event.dataTransfer.dropEffect = "move"; });
      el.addEventListener("drop", (event) => {
        event.preventDefault();
        const from = event.dataTransfer.getData("text/plain");
        if (from && from !== String(el.amiga.id)) moveTo(from, el.amiga.id);
      });
      seenObserver?.observe(el);
      tiles.set(a.id, el);
    }
    el.amiga = a;
    el.querySelector(".name").textContent = a.name;
    el.querySelector(".star").hidden = !a.default;
    const tag = el.querySelector(".group-tag");
    tag.hidden = !a.group;
    tag.textContent = a.group || "";
    const state = el.querySelector(".state");
    el.querySelector(".dot").className = "dot " + (a.online ? (attention(a) ? "warn" : "ok") : a.online === false ? "bad" : "");
    state.classList.toggle("bad", a.online === false);
    state.querySelector("em").textContent = a.conflicts?.length ? t("machines_conflict") : a.online ? a.host : a.online === false ? t("fleet_offline") : t("connecting");
    el.querySelector(".specs").textContent = a.online
      ? [a.os, a.cpu, a.free ? t("status_free", { size: bytes(a.free) }) : ""].filter(Boolean).join(" · ")
      : a.host;
    const live = [];
    if (a.online && a.uptime != null) live.push(t("dash_uptime", { time: span(a.uptime + (Date.now() / 1000 - a.uptime_at)) }));
    if (a.online && a.load != null) live.push(t("dash_load", { pct: Math.round(a.load) }));
    if (a.online && a.temp != null) live.push(t("dash_temp", { deg: celsius(a.temp) }));
    const disks = (a.volumes || []).filter((v) => v.size > 0).sort((x, y) => x.free / x.size - y.free / y.size);
    if (a.online && disks.length) live.push(t("dash_disk", { name: disks[0].name, free: bytes(disks[0].free) }));
    if (a.online && a.used) live.push(t("dash_in_use"));
    el.querySelector(".live").textContent = live.join(" · ");
    const agent = el.querySelector(".agent");
    const recent = a.agent && Date.now() / 1000 - a.agent.at < 6 * 3600;
    agent.hidden = !recent;
    if (recent) agent.textContent = t(a.agent.failed ? "dash_agent_failed" : "dash_agent", { did: a.agent.did, ago: ago(a.agent.at) });
    const problems = el.querySelector(".problems");
    problems.replaceChildren();
    for (const p of a.problems || []) {
      if (p.kind === "offline" && !p.reason) continue; // the state line says it already
      const li = document.createElement("li");
      li.textContent = problemText(p);
      li.className = p.kind;
      problems.append(li);
    }
    problems.hidden = !problems.children.length;
    el.classList.toggle("attention", attention(a));
    const opener = el.querySelector(".open");
    opener.title = t("fleet_open", { name: a.name });
    opener.setAttribute("aria-label", [opener.title, ...[...problems.children].map((li) => li.textContent)].join(". "));
    const pick = el.querySelector(".pick input");
    pick.setAttribute("aria-label", t("dash_select", { name: a.name }));
    pick.checked = selected.has(a.id);
    el.querySelector(".beside").textContent = t("dash_beside");
    el.querySelector(".beside").title = t("dash_beside_title", { name: a.name });
    el.querySelector(".tab").textContent = t("dash_tab");
    el.querySelector(".tab").title = t("dash_tab_title", { name: a.name });
    el.querySelector(".more-details").textContent = t("fleet_details");
    const more = el.querySelector(".more");
    more.title = t("dash_more_for", { name: a.name });
    more.setAttribute("aria-label", more.title);
    el.menu.querySelector('[data-do="group"]').textContent = t("dash_group");
    el.menu.querySelector('[data-do="notices"]').textContent = t("dash_notice_settings");
    el.menu.querySelector('[data-do="manage"]').textContent = t("fleet_manage");
    el.menu.querySelector('[data-do="restart"]').textContent = t("restart");
    el.menu.querySelector('[data-do="restart"]').disabled = !a.online;
    if (el.querySelector(".more-details").getAttribute("aria-expanded") === "true") {
      el.querySelector("dl")?.remove();
      el.append(details(a));
    }
    const image = el.querySelector("img");
    image.hidden = !a.preview;
    const shot = `${a.shot || 0}`;
    if (a.preview && image.dataset.shot !== shot) { // asked for only when the picture changed
      image.dataset.shot = shot;
      image.src = api(`/api/preview/${a.id}`, `&s=${shot}`);
    }
    el.classList.toggle("offline", a.online === false);
    // a problem that is new stands out once more as a toast, which screen readers say as well
    const now = (a.problems || []).filter((p) => p.kind !== "restart").map(problemText);
    const before = told.get(a.id);
    if (before) for (const text of now) if (!before.includes(text)) UI.toast(`${a.name}: ${text}`, true);
    told.set(a.id, now);
  }

  // ------------------------------------------------------------ order, groups, filters

  function ordered(list) {
    const rank = new Map(prefs.order.map((id, i) => [String(id), i]));
    const pos = (a) => (rank.has(String(a.id)) ? rank.get(String(a.id)) : 1e6);
    const sorted = list.slice().sort((x, y) => pos(x) - pos(y) || x.name.localeCompare(y.name, UI.language));
    const groups = [...new Set(sorted.map((a) => a.group).filter(Boolean))].sort((x, y) => x.localeCompare(y, UI.language));
    const out = groups.map((g) => ({ group: g, items: sorted.filter((a) => a.group === g) }));
    const rest = sorted.filter((a) => !a.group);
    if (rest.length) out.push({ group: groups.length ? t("dash_ungrouped") : "", items: rest });
    return out;
  }

  function matches(a) {
    const words = $("filter").value.trim().toLocaleLowerCase(UI.language);
    const show = $("show").value;
    if (show === "attention" && !attention(a)) return false;
    if (show === "online" && !a.online) return false;
    if (show === "offline" && a.online !== false) return false;
    return !words || [a.name, a.host, a.group, a.os].join(" ").toLocaleLowerCase(UI.language).includes(words);
  }

  function arrange() {
    const box = $("tiles");
    const focused = document.activeElement;
    const children = [];
    let shown = 0;
    for (const { group, items } of ordered(rows)) {
      const visible = items.filter(matches);
      if (group && visible.length) {
        const h = document.createElement("h2");
        h.className = "group";
        h.textContent = group;
        children.push(h);
      }
      for (const a of items) {
        const el = tiles.get(a.id);
        el.hidden = !visible.includes(a);
        children.push(el);
        shown += el.hidden ? 0 : 1;
      }
    }
    if (rows.length && !shown) {
      const p = document.createElement("p");
      p.className = "nothing";
      p.textContent = t("dash_nothing_shown");
      children.push(p);
    }
    // the DOM is only rebuilt when the order changed, so focus and pictures stay put
    const now = [...box.children];
    const same = now.length === children.length && now.every((el, i) => el === children[i]
      || (el.tagName === children[i].tagName && el.tagName !== "ARTICLE" && el.textContent === children[i].textContent));
    if (!same) {
      box.replaceChildren(...children);
      if (focused && box.contains(focused)) focused.focus();
    }
    paintSelection();
  }
  $("filter").addEventListener("input", arrange);
  $("show").addEventListener("change", arrange);

  async function saveOrder(ids) {
    prefs.order = ids.map(String);
    arrange();
    try { await post("/api/dashboard", { order: prefs.order }); } catch (e) { UI.toast(e.message, true); }
  }
  const currentOrder = () => ordered(rows).flatMap(({ items }) => items.map((a) => String(a.id)));
  function moveTo(fromId, toId) {
    const ids = currentOrder().filter((x) => x !== String(fromId));
    ids.splice(ids.indexOf(String(toId)), 0, String(fromId));
    saveOrder(ids);
  }

  // arrow keys walk the cards; Alt with an arrow moves the focused card
  $("tiles").addEventListener("keydown", (event) => {
    const card = event.target.closest(".tile");
    if (!card || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    if (event.target.matches("input")) return;
    const cards = [...$("tiles").querySelectorAll(".tile:not([hidden])")];
    const at = cards.indexOf(card);
    const across = Math.max(1, Math.round($("tiles").clientWidth / Math.max(card.offsetWidth, 1)));
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -across, ArrowDown: across, Home: -at, End: cards.length - 1 - at }[event.key];
    const target = cards[Math.max(0, Math.min(cards.length - 1, at + step))];
    event.preventDefault();
    if (event.altKey && target && target !== card) {
      const ids = currentOrder().filter((x) => x !== card.dataset.id);
      ids.splice(ids.indexOf(target.dataset.id) + (step > 0 ? 1 : 0), 0, card.dataset.id);
      saveOrder(ids).then(() => card.querySelector(".open").focus());
      UI.toast(t("dash_moved", { name: card.amiga.name }));
    } else target?.querySelector(".open").focus();
  });

  // ------------------------------------------------------------ several at once

  const shownRows = () => rows.filter((a) => !tiles.get(a.id)?.hidden);
  function targets() {
    const picked = rows.filter((a) => selected.has(a.id));
    return picked.length ? picked : shownRows();
  }
  function paintSelection() {
    for (const id of [...selected]) if (!tiles.has(id)) selected.delete(id);
    const n = targets().length;
    const shown = shownRows();
    $("select-all").checked = shown.length > 0 && shown.every((a) => selected.has(a.id));
    $("select-all").indeterminate = !$("select-all").checked && shown.some((a) => selected.has(a.id));
    const action = $("action").value;
    $("run-go").textContent = t(selected.size ? "dash_go_selected" : "dash_go_all", { n });
    $("run-go").disabled = !n || $("run").dataset.busy === "1";
    $("command").hidden = action !== "run";
    $("command").required = action === "run";
    $("file-fields").hidden = action !== "file";
  }
  $("action").addEventListener("change", paintSelection);
  $("select-all").addEventListener("change", () => {
    for (const a of shownRows()) {
      if ($("select-all").checked) selected.add(a.id); else selected.delete(a.id);
    }
    for (const [id, el] of tiles) el.querySelector(".pick input").checked = selected.has(id);
    paintSelection();
  });

  function result(r) {
    const art = document.createElement("article");
    art.className = r.state === "failed" || (r.state === "done" && r.rc > 5) ? "bad" : r.state === "done" ? "ok" : "";
    const head = document.createElement("header");
    const name = document.createElement("b");
    name.textContent = r.name;
    const rc = document.createElement("span");
    rc.className = "rc";
    rc.textContent = r.state === "waiting" ? t("dash_waiting") : r.state === "running" ? t("dash_working")
      : r.state === "failed" ? t("dash_failed", { error: r.error || "" })
        : r.rc != null ? t("fleet_rc", { rc: r.rc }) : r.path ? t("dash_copied", { path: r.path }) : t("dash_done");
    head.append(name, rc);
    art.append(head);
    if (r.output) {
      const pre = document.createElement("pre");
      pre.textContent = r.output;
      art.append(pre);
    }
    return art;
  }

  async function runBatch(action, chosen) {
    const ids = chosen.map((a) => a.id);
    let reply;
    if (action === "file") {
      const file = $("file").files[0];
      if (!file) { UI.toast(t("dash_no_file"), true); return; }
      if (file.size > BATCH_FILE_MAX) { UI.toast(t("too_large", { path: file.name, mb: BATCH_FILE_MAX >> 20 }), true); return; }
      const extra = `&ids=${encodeURIComponent(ids.join(","))}&folder=${encodeURIComponent($("folder").value)}`
        + `&name=${encodeURIComponent(file.name)}&overwrite=${$("overwrite").checked ? 1 : 0}`;
      reply = await fetch(api("/api/batch-file", extra), { method: "POST", body: file }).catch(() => null);
    } else {
      reply = await fetch(api("/api/batch"), { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ids, command: $("command").value, confirm: action === "restart" }) }).catch(() => null);
    }
    if (!reply) { UI.toast(t("fleet_offline"), true); return; }
    const batch = await reply.json().catch(() => ({}));
    if (!reply.ok) { UI.toast(batch.error || reply.statusText, true); return; }
    const box = $("results");
    box.hidden = false;
    let data = batch;
    for (;;) {
      box.replaceChildren(...data.results.map(result));
      if (data.done) break;
      await new Promise((r) => setTimeout(r, 1000));
      const next = await fetch(api(`/api/batch/${batch.id}`)).catch(() => null);
      if (!next || !next.ok) break;
      data = await next.json();
    }
    const failed = data.results.filter((r) => r.state === "failed").length;
    UI.toast(failed ? t("dash_batch_failed", { n: failed, total: data.results.length })
      : t("dash_batch_done", { total: data.results.length }), failed > 0);
  }

  $("run").addEventListener("submit", async (event) => {
    event.preventDefault();
    const action = $("action").value;
    const chosen = targets();
    if (!chosen.length || (action === "run" && !$("command").value.trim())) return;
    if (action === "restart" || action === "update") {
      const n = chosen.length;
      const yes = await UI.ask({
        title: t(action === "restart" ? "dash_restart_many_title" : "dash_update_title", { n }),
        text: `${chosen.map((a) => a.name).join(", ")}. ${action === "restart" ? t("restart_text") : t("dash_update_text")}`,
        ok: action === "restart" ? t("restart_go") : t("dash_update_go"), danger: action === "restart" });
      if (!yes) return;
    }
    $("run").dataset.busy = "1";
    paintSelection();
    try { await runBatch(action, chosen); } finally { $("run").dataset.busy = ""; paintSelection(); }
  });

  // ------------------------------------------------------------ the poll

  async function refresh() {
    try {
      const look = looked();
      const list = await (await fetch(api("/api/fleet", look === null ? "" : `&look=${encodeURIComponent(look)}`))).json();
      rows = list;
      list.forEach(tile);
      const live = new Set(list.map((a) => a.id));
      for (const [id, el] of tiles) if (!live.has(id)) { el.remove(); el.menu?.remove(); tiles.delete(id); }
      arrange();
      const up = list.filter((a) => a.online).length;
      const odd = list.filter(attention).length;
      const summary = t("fleet_summary", { up, total: list.length }) + (odd ? ` · ${t("dash_attention_n", { n: odd })}` : "");
      $("machine-sub").textContent = summary;
      $("machine-dot").className = "dot " + (odd ? (up ? "warn" : "bad") : up ? "ok" : list.length ? "bad" : "");
      $("machine").setAttribute("aria-label", t("machine_switch", { name: t("fleet_title"), state: summary }));
    } catch { /* fleet process gone; freeze the last frame */ }
  }

  UI.ready.then(async () => {
    UI.translate();
    document.title = `Amigent · ${t("fleet_title")}`;
    try { prefs = { ...prefs, ...(await (await fetch(api("/api/dashboard"))).json()) }; } catch { /* defaults */ }
    const bell = () => (window.amigentNotices ? window.amigentNotices.onChange(paintBell) : setTimeout(bell, 200));
    bell();
    paintBell();
    await refresh();
    setInterval(refresh, POLL_MS);
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refresh(); });
  });
})();
