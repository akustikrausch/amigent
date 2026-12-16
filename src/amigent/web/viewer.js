// Amigent viewer: draws the Amiga's tiles, sends mouse and keys back.
(() => {
  "use strict";

  const UI = window.amigentUI;
  const { store, t, MAC } = UI;
  const $ = (id) => document.getElementById(id);
  const token = new URLSearchParams(location.search).get("t") || "";
  const canvas = $("screen");
  const ctx = canvas.getContext("2d", { alpha: false });
  const stage = $("stage");
  const toast = UI.toast;

  // ---------------------------------------------------------------- text

  function applyLanguage() {
    UI.translate();
    for (const el of document.querySelectorAll("[data-mod]")) {
      const name = t(el.dataset.name);
      el.setAttribute("aria-label", name);
      el.title = `${name}. ${t("mod_tip")}`;
    }
    // "Right Amiga+O on the Amiga": what a panel button presses
    for (const el of document.querySelectorAll("[data-combo]")) {
      const keys = el.dataset.combo.split("+").map((part) => (
        { lamiga: t("lamiga"), ramiga: t("ramiga"), ctrl: t("key_ctrl") }[part] ?? part.toUpperCase()));
      el.title = t("combo_tip", { key: keys.join("+") });
    }
    for (const el of document.querySelectorAll("kbd[data-ctrl]")) el.textContent = `${t("key_ctrl")}-${el.dataset.ctrl}`;
    for (const el of document.querySelectorAll('[data-combo^="ramiga+"] kbd')) {
      el.insertAdjacentHTML("afterbegin", '<svg class="a" aria-hidden="true"><use href="#a-outline"/></svg>');
    }
    const select = $("language");
    select.replaceChildren(new Option(t("language_auto"), "auto"));
    for (const [code, name] of Object.entries(UI.LANGUAGES)) select.append(new Option(name, code));
    select.value = store.get("lang", "auto");
    const menu = $("lang-menu");
    menu.replaceChildren();
    for (const [code, name] of [["auto", t("language_auto")], ...Object.entries(UI.LANGUAGES)]) {
      const item = document.createElement("button");
      item.setAttribute("role", "menuitemradio");
      item.setAttribute("aria-checked", String(select.value === code));
      item.textContent = name;
      if (code !== "auto") item.lang = code;
      item.addEventListener("click", () => setLanguage(code));
      menu.append(item);
    }
    $("m-lang-now").textContent = select.value === "auto" ? t("language_auto") : UI.LANGUAGES[select.value];
    paintTheme();
  }

  function setLanguage(code) {
    store.set("lang", code);
    location.reload();
  }

  function paintTheme() {
    const now = UI.theme();
    $("theme").value = now;
    for (const item of document.querySelectorAll("[data-theme-value]")) {
      item.setAttribute("aria-checked", String(item.dataset.themeValue === now));
    }
    $("m-theme-now").textContent = t(`theme_${now}`);
  }

  function setTheme(value) {
    UI.setTheme(value);
    paintTheme();
  }

  let capabilityEpoch = 0;

  function invalidateHearCapabilities() {
    capabilityEpoch += 1;
    amiga = {};
    showHear(null);
  }

  // ---------------------------------------------------------------- update

  // A newer Amigent: a banner until answered; Later keeps it in the More menu and in About.
  let offer = null;
  let bannerShown = "";
  let version = "";

  function showUpdate(info) {
    if (!info || !info.version) return;
    offer = info;
    const title = t("update_available", { version: info.version, current: info.current });
    $("update-title").textContent = title;
    $("update-page").href = info.page;
    $("about-update-text").textContent = title;
    $("about-update-page").href = info.page;
    const list = $("about-update-notes");
    list.replaceChildren();
    for (const line of (info.notes || "").split("\n").filter(Boolean).slice(0, 5)) {
      const item = document.createElement("li");
      item.textContent = line.replace(/^- /, "");
      list.append(item);
    }
    if (bannerShown !== info.version) {
      bannerShown = info.version;
      $("update").hidden = false;
    }
    paintUpdate();
  }

  function paintUpdate() {
    const on = !!offer;
    $("m-update").hidden = $("m-update-sep").hidden = !on;
    $("more-dot").hidden = !on;
    $("about-update").hidden = !on;
    $("about-update-notes").hidden = !on;
    if (on) $("m-update-text").textContent = t("menu_update", { version: offer.version });
    $("more").setAttribute("aria-label", t(on ? "more_update" : "more"));
    $("more").title = $("more").getAttribute("aria-label");
    $("st-version").textContent = version ? `Amigent ${version}${on ? " · " + t("update_ready") : ""}` : "";
    $("st-version").classList.toggle("ready", on);
  }

  async function answerUpdate(action) {
    $("update").hidden = true;
    if (action === "skip") offer = null;
    paintUpdate();
    const reply = await fetch(api("/api/update"), { method: "POST", body: action }).catch(() => null);
    if (!reply || !reply.ok) {
      const said = reply ? (await reply.json().catch(() => ({}))).error : "";
      if (action === "now") toast(said || t("update_failed"), true);
      return;
    }
    if (action === "now") toast(t("update_running"));
  }
  for (const action of ["now", "later", "skip"]) {
    $(`update-${action}`).addEventListener("click", () => answerUpdate(action));
  }
  $("about-update-now").addEventListener("click", () => {
    $("about-dialog").close();
    answerUpdate("now");
  });

  // ---------------------------------------------------------------- link

  let ws = null;
  let socketOpen = false;
  let amigaOnline = null;
  let host = "";
  let address = "";
  let reason = "";  // why the Amiga does not answer: a reason_* key from the PC side
  let amiga = {};
  let stats = {};

  // The PC side sends a key (reason_*) for why the Amiga does not answer; only
  // keys the locales know are shown, anything else stays off the page.
  function shownLinkReason(key) {
    return /^reason_[a-z_]+$/.test(key) && UI.knows(key) ? t(key) : "";
  }

  function send(op) {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(op));
  }

  function connect() {
    ws = new WebSocket(`ws://${location.host}/ws?t=${encodeURIComponent(token)}`);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => { socketOpen = true; showState(); showHear(amiga); };
    ws.onclose = () => {
      socketOpen = false;
      if (turnState) turnsReset();
      stopHear(false);
      invalidateHearCapabilities();
      showState();
      setTimeout(connect, 1000);
    };
    ws.onmessage = (event) => {
      if (typeof event.data === "string") onEvent(JSON.parse(event.data));
      else onBinary(event.data);
    };
  }

  function where() {
    return address && address !== host ? `${host} (${address})` : host;
  }

  // A program without the OS (WHDLoad) runs: the Amiga is fine, only away (#2).
  let noOs = null;

  function noOsText(n) {
    const time = new Date(n.since * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return [t("noos_body", { program: n.program, time }),
      n.quit_key ? t("noos_key", { key: n.quit_key }) : t("noos_key_usual")].join(" ");
  }

  // The capture device for the Amiga's own video output (#3): shown instead of
  // amigentd's picture when the OS is off or a chipset screen is in front, or on request.
  let captureCfg = { device: "", auto: true, ffmpeg: false };
  let captureManual = null;  // the person's own choice until the reason changes
  let lastOutput = null;
  let captureReason = "";
  // Both outputs at once (#3): the capture picture small in a corner, kept per browser.
  let captureCorner = false;
  try { captureCorner = localStorage.getItem("amigent.captureCorner") === "1"; } catch (e) { /* private mode */ }

  function captureWanted() {
    if (!captureCfg.device) return false;
    if (captureManual !== null) return captureManual;
    return captureCfg.auto && (!!noOs || !!(lastOutput && lastOutput.moved));
  }

  function paintCapture() {
    const reasonNow = noOs ? "noos" : lastOutput && lastOutput.moved ? "chipset" : "";
    if (reasonNow !== captureReason) {
      captureReason = reasonNow;
      captureManual = null;
    }
    const show = captureWanted();
    const corner = !show && captureCorner && !!captureCfg.device;
    const img = $("capture-img");
    if ((show || corner) && img.hidden) img.src = api("/capture.mjpg", { n: Date.now() });
    if (!show && !corner && !img.hidden) img.removeAttribute("src");
    img.hidden = !(show || corner);
    img.classList.toggle("corner", corner);
    $("capture-pill").hidden = !show;
    $("capture-text").textContent = noOs ? t("capture_pill_noos") : t("capture_pill");
    $("capture-pill").title = noOs ? noOsText(noOs) : "";
    $("output-show").hidden = !(captureCfg.device && !show && lastOutput && lastOutput.moved);
    $("m-capture-show").hidden = !captureCfg.device;
    $("m-capture-show").setAttribute("aria-checked", String(show));
    $("m-capture-corner").hidden = !captureCfg.device;
    $("m-capture-corner").setAttribute("aria-checked", String(captureCorner));
    showState();
  }

  function showState() {
    const overlay = $("overlay");
    let message = "";
    const capturing = !$("capture-img").hidden && !$("capture-img").classList.contains("corner");
    if (!socketOpen) message = t("disconnected");
    else if (amigaOnline === false && noOs && capturing) message = "";
    else if (amigaOnline === false && noOs) message = t("noos_title");
    else if (amigaOnline === false) message = t("offline");
    else if (amigaOnline === null) message = t("connecting");
    overlay.classList.toggle("show", message !== "");
    $("overlay-text").textContent = message;
    // Say where it connects to, and why it failed: a missing key looks like a hang otherwise.
    $("overlay-reason").textContent = !socketOpen ? "" : amigaOnline === false && noOs ? noOsText(noOs)
      : amigaOnline === false ? shownLinkReason(reason)
      : amigaOnline === null && address ? where() : "";
    $("offline-actions").hidden = !(socketOpen && amigaOnline === false && !noOs);
    const up = socketOpen && amigaOnline;
    const waiting = socketOpen && amigaOnline === null;
    // away on purpose (a program without the OS): not the red of a fault
    const away = socketOpen && amigaOnline === false && !!noOs;
    $("machine-dot").className = "dot " + (up ? "ok" : waiting ? "" : away ? "away" : "bad");
    $("machine-name").textContent = host || "Amiga";
    const state = up ? t("machines_online") : waiting ? t("machines_checking") : away ? t("noos_state") : t("state_offline");
    $("machine-sub").textContent = up ? [amiga.os, amiga.cpu && amiga.cpu + (amiga.fpu_state && !["none", ""].includes(amiga.fpu_state) ? " + FPU" : "")].filter(Boolean).join(" · ") || state : state;
    $("machine").setAttribute("aria-label", t("machine_switch", { name: host || "Amiga", state }));
    $("machine").title = up ? [where(), systemLine(amiga), cpuLine(amiga)].filter(Boolean).join("\n") : "";
    // the machine menu shows this window's own view of its Amiga, which is fresher than the list's
    window.amigentCurrent = { online: socketOpen ? amigaOnline : false, os: amiga.os || "",
      name: host || "Amiga", silent: socketOpen && amigaOnline === false && !noOs };  // silent: replay.js offers the last pictures
    document.dispatchEvent(new Event("amigent-current"));
  }

  function showPaused(seconds) {
    $("paused").hidden = !seconds;
    const m = Math.floor(seconds / 60), s = String(seconds % 60).padStart(2, "0");
    if (seconds) $("paused-text").textContent = t("paused", { time: `${m}:${s}` });
    $("about-picture").textContent = seconds ? t("picture_paused", { time: `${m}:${s}` }) : t("picture_live");
  }

  // null when SYSINFO did not send an integer. 0 is a real reading.
  function knownBytes(value) {
    if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
    if (typeof value === "number") return Number.isInteger(value) && value >= 0 ? value : null;
    if (typeof value !== "string" || !/^\d+$/.test(value.trim())) return null;
    return Number(value.trim());
  }

  function bytes(n) {
    if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
    if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(n >= 100 * 1024 ** 2 ? 0 : 1)} MB`;
    return `${Math.round(n / 1024)} KB`;
  }

  function systemLine(info) {
    return [info.os, info.kickstart && t("kickstart_n", { version: info.kickstart }),
      info.workbench && t("workbench_n", { version: info.workbench })].filter(Boolean).join(", ");
  }

  const cpuLine = UI.cpuLine;

  function apolloMachine(info) {
    return !!(info && (info.os === "ApolloOS" || String(info.cpu || "").includes("68080")));
  }

  // Hear is visible only for an active Apollo connection with protocol >= 6
  // and SYSINFO audio=49 (CMD_AUDIO opcode 49). Legacy audio=1 stays hidden.
  function infoHearEligible(info) {
    if (!info || typeof info !== "object") return false;
    if (!apolloMachine(info)) return false;
    const proto = Number(info.daemon_protocol);
    if (!Number.isFinite(proto) || proto < 6) return false;
    return String(info.audio || "") === "49";
  }

  function hearEligible(info) {
    return !!(socketOpen && amigaOnline === true && infoHearEligible(info));
  }

  let toldOutdated = false;

  function showAmiga(info) {
    const epoch = capabilityEpoch;
    if (!info || typeof info !== "object") {
      showHear(null);
      return;
    }
    amiga = info;
    if (info.pc_outdated && !toldOutdated) {
      toldOutdated = true;
      toast(t("pc_outdated"), true);
    }
    const chip = knownBytes(info.chip_free);
    const fast = bytes(knownBytes(info.fast_free) ?? 0);
    const memory = chip === null ? t("mem_fast_only", { fast }) : t("mem_line", { chip: bytes(chip), fast });
    $("about-system").textContent = systemLine(info) || "–";
    $("about-cpu").textContent = cpuLine(info) || "–";
    // Family comes from the file SYSINFO named, never from this machine's OS or CPU. After an
    // update that file may already be the replacement while the connected process is the old one,
    // so a match is shown as a named file, not as the proven running binary.
    const unknown = t("not_reported");
    const family = info.daemon_family || unknown;
    const version = info.daemon_version || unknown;
    $("about-daemon").textContent = info.daemon_identity === "named file"
      ? `${family} (${t("named_file")}) · ${version}` : `${family} · ${version}`;
    $("about-protocol").textContent = info.daemon_protocol ? String(info.daemon_protocol) : unknown;
    $("about-daemon-cpu").textContent = info.daemon_target || unknown;
    const caps = info.daemon_capabilities || [];
    $("about-daemon-caps").textContent = caps.length ? caps.join(", ") : unknown;
    $("about-memory").textContent = memory;
    $("about-tcp").textContent = info.tcp ? `bsdsocket.library ${info.tcp}` : "–";
    const list = $("about-volumes");
    list.replaceChildren();
    for (const v of info.volumes || []) {
      const row = document.createElement("div");
      row.className = "vol";
      row.textContent = `${v.name}:`;
      const free = document.createElement("span");
      free.textContent = t("free_of", { free: bytes(v.free), size: bytes(v.size) });
      row.append(free);
      list.append(row);
    }
    if (!list.children.length) list.textContent = "–";
    $("st-mem").textContent = bytes((chip ?? 0) + (knownBytes(info.fast_free) ?? 0));
    $("st-free").hidden = false;
    if (epoch !== capabilityEpoch) return;
    showHear(amiga);
    showLink();
    showState();
    turnsPoll();
  }

  // the Connection tab: what the PC knows about the line to this Amiga
  function showLink() {
    const link = amiga.link || {};
    $("about-address").textContent = where() || "–";
    $("about-port").textContent = link.port || "–";
    $("about-tls").textContent = link.tls === undefined ? "–" : t(link.tls ? "link_tls_on" : "link_tls_off");
    $("about-link-protocol").textContent = link.protocol || "–";
    const warn = amiga.pc_outdated ? t("pc_outdated") : link.amiga_outdated ? t("amiga_outdated") : "";
    $("about-warn").textContent = warn;
    $("about-warn").hidden = !warn;
    $("about-versions").textContent = version
      ? amiga.amigentd ? t("version_line", { pc: version, amiga: amiga.amigentd }) : t("version_pc", { pc: version })
      : "–";
  }

  // The screen picker: Intuition's screens, front one first, plus the two Amiga screen keys.
  let screenMenu = null;

  function showHear(info) {
    const button = $("hear");
    const offered = hearEligible(info);
    button.hidden = !offered;
    if (!offered && hearing) stopHear(true);
  }

  function showScreens(list) {
    const pick = $("screen-pick");
    pick.hidden = list.length < 2;
    const box = $("screen-list");
    box.replaceChildren();
    for (const s of list) {
      const item = document.createElement("button");
      item.setAttribute("role", "menuitemradio");
      item.setAttribute("aria-checked", String(!!s.front));
      item.textContent = `${s.title || t("screen_untitled")} · ${s.w}×${s.h}`;
      item.addEventListener("click", () => {
        send({ t: "screen", handle: s.handle });
        canvas.focus();
      });
      box.append(item);
      if (s.front) $("screen-name").textContent = item.textContent;
    }
    pick.setAttribute("aria-label", `${t("screen_select")}: ${$("screen-name").textContent}`);
    screenMenu?.refresh();
  }

  // Which video output the picture is on (#1): a chipset screen in front of a
  // graphics card leaves the card's monitor; say so once, and keep a pill.
  function showOutput(o, told) {
    lastOutput = o || null;
    const moved = !!(o && o.moved);
    $("output-pill").hidden = !moved;
    if (!moved) return;
    const mode = o.mode ? ` · ${o.mode}` : "";
    $("output-text").textContent = t("output_pill") + mode;
    const limits = (o.limits || []).map((l) => t(`output_limit_${l}`)).join(" ");
    $("output-pill").title = [t("output_moved", { mode: o.mode || t("output_chipset") }), limits].filter(Boolean).join(" ");
    if (told) toast([t("output_moved", { mode: o.mode || t("output_chipset") }), limits].filter(Boolean).join(" "));
  }

  function showOutputAndCapture(o, told) {
    showOutput(o, told);
    paintCapture();
  }

  function onEvent(m) {
    switch (m.type) {
      case "hello":
        host = m.host;
        document.title = `Amigent · ${host}`;
        if (m.version) {
          version = m.version;
          $("about-version").textContent = m.version;
        }
        address = m.address || host;
        $("about-host").textContent = where();
        reason = m.reason || "";
        if (m.update_done) toast(m.update_done.ok ? t("update_done") : t("update_failed"), !m.update_done.ok);
        if (m.update) showUpdate(m.update);
        paintUpdate();
        amigaOnline = m.online;
        if (turnState) turnsReset();
        showScreens(m.screens || []);
        if (m.online && m.amiga && m.amiga.os !== undefined) showAmiga(m.amiga);
        else invalidateHearCapabilities();
        noOs = m.no_os || null;
        if (m.capture) captureCfg = m.capture;
        showOutputAndCapture(m.output, false);
        if (m.w) setSize(m.w, m.h);
        showLink();
        showState();
        showHear(amiga);
        send({ t: "colour", mode: colourMode });
        winLayout = null;
        askLayout(true);
        break;
      case "size":
        setSize(m.w, m.h);
        winLayout = null;  // another screen: its windows are not these
        break;
      case "update":
        showUpdate(m.update);
        break;
      case "amiga":
        if (amigaOnline !== true) {
          // Stale capability while disconnected / connecting — ignore for Hear.
          return;
        }
        showAmiga(m);
        break;
      case "screens":
        showScreens(m.screens);
        break;
      case "output":
        showOutputAndCapture(m, true);
        break;
      case "no_os":
        noOs = m.no_os || null;
        paintCapture();
        break;
      case "capture":
        captureCfg = m.capture;
        paintCapture();
        break;
      case "online":
        amigaOnline = m.online;
        reason = m.reason || "";
        if (turnState) turnsReset();
        if (!m.online) {
          stopHear(false);
          invalidateHearCapabilities();
        } else {
          showHear(amiga);
        }
        showState();
        break;
      case "audio":
        if (!m.on) stopHear(false);
        break;
      case "address":
        stopHear(false);
        invalidateHearCapabilities();
        address = m.address;
        $("about-host").textContent = where();
        showLink();
        break;
      case "windows":
        winLayout = m;
        layoutSeq++;
        break;
      case "stats":
        stats = m;
        response.ping(m.rtt);
        paintColour(m.picture);
        $("st-size").textContent = `${m.w}×${m.h}`;
        $("about-screen").textContent = `${m.w} × ${m.h}`;
        $("st-rate").textContent = `${m.kbps.toFixed(1)} KB/s`;
        $("st-rtt").textContent = `${m.rtt.toFixed(0)} ms`;
        $("about-speed").textContent = $("st-rate").textContent;
        $("about-ping").textContent = $("st-rtt").textContent;
        showPaused(m.paused || 0);
        break;
      case "upload":
        onUpload(m);
        break;
      case "transfers":
        onTransfers(m.items || []);
        break;
      case "toast":
        toast(m.text ? `${t(m.key)}: ${m.text}` : t(m.key), m.key.endsWith("failed"));
        break;
    }
  }

  // ---------------------------------------------------------------- picture

  const LUT = new Uint32Array(256);
  for (let v = 0; v < 256; v++) {
    const r = Math.floor((v & 7) * 255 / 7);
    const g = Math.floor(((v >> 3) & 7) * 255 / 7);
    const b = Math.floor(((v >> 6) & 3) * 255 / 3);
    LUT[v] = 0xff000000 | (b << 16) | (g << 8) | r;
  }

  // Pictures and tiles must land in the order they came: a snapshot decodes
  // asynchronously, so everything after it waits for it.
  let drawing = Promise.resolve();

  // The status bar's response time and picture changes a second (live.js). Both count what
  // an animation frame really showed; a hidden page shows nothing and counts nothing.
  const response = new window.amigentLive.ResponseMeter();
  const changes = new window.amigentLive.ChangeRate();
  let shownFrame = 0;
  let rateTimer = 0;

  function inputSent(event) {
    response.input(event.timeStamp);
  }

  function pictureDrawn() {
    response.picture(performance.now());
    if (!shownFrame) shownFrame = requestAnimationFrame(pictureShown);
  }

  function pictureShown() {
    shownFrame = 0;
    const now = performance.now();
    changes.frame(now);
    const ms = response.frame(now);
    if (ms) {
      $("st-lag").textContent = `${ms.toFixed(0)} ms`;
      $("about-lag").textContent = $("st-lag").textContent;
      $("st-lag-box").hidden = false;
    }
    landDrag();
    if (!rateTimer) rateTimer = setInterval(paintRate, 500);
  }

  function paintRate() {
    const now = performance.now();
    const n = changes.rate(now);
    if (n && changes.going(now)) $("st-fps").textContent = $("about-fps").textContent = `${n}/s`;
    $("st-fps-box").hidden = !n;
    if (!n && !changes.frames.length) {
      clearInterval(rateTimer);
      rateTimer = 0;
    }
  }

  function onBinary(buffer) {
    const kind = new Uint8Array(buffer, 0, 1)[0];
    if (kind === 1 || kind === 2 || kind === 3) layoutStale = true;
    if (kind === 1) {
      drawing = drawing.then(() => { drawTiles(buffer); pictureDrawn(); });
    } else if (kind === 3) {
      drawing = drawing.then(() => { drawPixels(buffer); pictureDrawn(); });
    } else if (kind === 5 && hearing && buffer.byteLength >= 5) {
      const view = new DataView(buffer);
      playPcm(view.getUint32(1), new Uint8Array(buffer, 5));
    } else if (kind === 2) {
      drawing = drawing
        .then(() => createImageBitmap(new Blob([new Uint8Array(buffer, 1)], { type: "image/png" })))
        .then((bitmap) => { ctx.drawImage(bitmap, 0, 0); pictureDrawn(); })
        .catch(() => {});
    }
  }

  // One block of memory for every region, reused and only ever grown: regions come in many
  // shapes, and a picture buffer each would pile up.
  let scratch = new ArrayBuffer(0);

  function tileImage(w, h) {
    const n = w * h;
    if (scratch.byteLength < n * 4) scratch = new ArrayBuffer(n * 4);
    return { image: new ImageData(new Uint8ClampedArray(scratch, 0, n * 4), w, h), pixels: new Uint32Array(scratch, 0, n) };
  }

  function drawTiles(buffer) {
    const view = new DataView(buffer);
    const bytes = new Uint8Array(buffer);
    let at = 1;
    while (at < buffer.byteLength) {
      const x = view.getUint16(at), y = view.getUint16(at + 2);
      const w = view.getUint16(at + 4), h = view.getUint16(at + 6);
      const size = view.getUint32(at + 8);
      const data = bytes.subarray(at + 12, at + 12 + size);
      at += 12 + size;
      const { image, pixels } = tileImage(w, h);
      if (size === w * h && size !== 0) {
        for (let i = 0; i < size; i++) pixels[i] = LUT[data[i]];
      } else {
        let p = 0;
        for (let i = 0; i + 1 < size; i += 2) {
          const run = data[i] + 1;
          pixels.fill(LUT[data[i + 1]], p, p + run);
          p += run;
        }
      }
      ctx.putImageData(image, x, y);
      landsOn(x, y, w, h);
    }
  }

  // Message 3: regions the PC already decoded (bitplanes, HAM), three bytes a pixel.
  function drawPixels(buffer) {
    const view = new DataView(buffer);
    const bytes = new Uint8Array(buffer);
    let at = 1;
    while (at < buffer.byteLength) {
      const x = view.getUint16(at), y = view.getUint16(at + 2);
      const w = view.getUint16(at + 4), h = view.getUint16(at + 6);
      at += 8;
      const { image, pixels } = tileImage(w, h);
      for (let i = 0, n = w * h; i < n; i++, at += 3) {
        pixels[i] = 0xff000000 | (bytes[at + 2] << 16) | (bytes[at + 1] << 8) | bytes[at];
      }
      ctx.putImageData(image, x, y);
      landsOn(x, y, w, h);
    }
  }

  let hearing = false;
  let audioCtx = null, player = null, playerBoot = null;
  const playerQueue = [];
  const WORKLET = `
class AmigentPcm extends AudioWorkletProcessor {
  constructor() {
    super();
    this.cap = 48000 * 8;
    this.L = new Float32Array(this.cap);
    this.R = new Float32Array(this.cap);
    this.w = 0;
    this.r = 0;
    this.rate = 48000;
    this.started = false;
    this.port.onmessage = (e) => {
      const pcm = e.data.pcm;
      const n = pcm.length >> 1;
      if (e.data.rate) this.rate = e.data.rate;
      if (this.w - this.r + n >= this.cap) this.r = this.w + n - this.cap + 1;
      for (let i = 0; i < n; i++) {
        const at = this.w % this.cap;
        this.L[at] = pcm[i * 2];
        this.R[at] = pcm[i * 2 + 1];
        this.w++;
      }
    };
  }
  process(_inputs, outputs) {
    const ch = outputs[0];
    if (!ch || !ch[0]) return true;
    const L = ch[0];
    const R = ch[1] || ch[0];
    if (!this.started) {
      if (this.w - this.r < this.rate * 0.25) {
        L.fill(0);
        if (ch[1]) R.fill(0);
        return true;
      }
      this.started = true;
    }
    const step = this.rate / sampleRate;
    for (let i = 0; i < L.length; i++) {
      if (this.w - this.r < 2) {
        L[i] = 0;
        if (ch[1]) R[i] = 0;
        continue;
      }
      const i0 = Math.floor(this.r);
      const f = this.r - i0;
      const a = i0 % this.cap;
      const b = (i0 + 1) % this.cap;
      L[i] = this.L[a] * (1 - f) + this.L[b] * f;
      if (ch[1]) R[i] = this.R[a] * (1 - f) + this.R[b] * f;
      this.r += step;
    }
    return true;
  }
}
registerProcessor("amigent-pcm", AmigentPcm);
`;

  function playPcm(rate, pcm) {
    if (!hearing || !pcm.byteLength || pcm.byteLength % 4) return;
    const samples = pcm.byteLength / 4;
    const out = new Float32Array(samples * 2);
    const view = new DataView(pcm.buffer, pcm.byteOffset, pcm.byteLength);
    for (let i = 0; i < samples; i++) {
      out[i * 2] = view.getInt16(i * 4, true) / 32768;
      out[i * 2 + 1] = view.getInt16(i * 4 + 2, true) / 32768;
    }
    const item = { rate: rate || 48000, pcm: out };
    if (player) {
      player.port.postMessage(item, [out.buffer]);
      return;
    }
    playerQueue.push(item);
    if (!playerBoot) {
      if (!audioCtx) audioCtx = new AudioContext();
      if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
      playerBoot = audioCtx.audioWorklet.addModule(url).then(() => {
        URL.revokeObjectURL(url);
        if (!hearing) return;
        player = new AudioWorkletNode(audioCtx, "amigent-pcm", { outputChannelCount: [2] });
        player.connect(audioCtx.destination);
        for (const queued of playerQueue) player.port.postMessage(queued, [queued.pcm.buffer]);
        playerQueue.length = 0;
      }).catch(() => { URL.revokeObjectURL(url); playerBoot = null; });
    }
  }

  function stopHear(tell) {
    hearing = false;
    const button = $("hear");
    if (button) button.setAttribute("aria-pressed", "false");
    playerQueue.length = 0;
    playerBoot = null;
    if (player) {
      try { player.disconnect(); } catch (_) {}
      player = null;
    }
    if (audioCtx) {
      const ctx = audioCtx;
      audioCtx = null;
      try { ctx.close(); } catch (_) {}
    }
    if (tell) send({ t: "audio", on: false });
  }

  function setSize(w, h) {
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, w, h);
    }
    layout();
  }

  let fit = store.get("fit", "1") === "1";

  function layout() {
    const w = canvas.width, h = canvas.height;
    const scale = fit ? Math.min(stage.clientWidth / w, stage.clientHeight / h) : 1;
    canvas.style.width = `${Math.max(1, Math.floor(w * scale))}px`;
    canvas.style.height = `${Math.max(1, Math.floor(h * scale))}px`;
    canvas.classList.toggle("sharp", scale >= 1);
    stage.classList.toggle("actual", !fit);
    $("fit").setAttribute("aria-pressed", String(fit));
  }

  new ResizeObserver(layout).observe(stage);

  // ---------------------------------------------------------------- mouse

  let holdRight = false;
  const moves = new window.amigentLive.MovePacer((p) => send({ t: "move", ...p }));

  function amigaPoint(event) {
    const r = canvas.getBoundingClientRect();
    const x = Math.round((event.clientX - r.left) * canvas.width / r.width);
    const y = Math.round((event.clientY - r.top) * canvas.height / r.height);
    return { x: Math.max(0, Math.min(canvas.width - 1, x)), y: Math.max(0, Math.min(canvas.height - 1, y)) };
  }

  function buttons(event) {
    // Browser and Amiga use the same bits: 1 left, 2 right, 4 middle.
    return ((event ? event.buttons : 0) & 7) | (holdRight ? 2 : 0);
  }

  canvas.addEventListener("pointermove", (event) => {
    if (relative) return;
    if (dragging) {
      dragTo(event);
      return;
    }
    askLayout(false);
    if (!RAW_MOVES) moves.put(amigaPoint(event));
  });

  // Browsers hold pointermove back until the next animation frame; where there is
  // pointerrawupdate (Chrome, Edge), a move goes out as soon as the mouse reports it.
  const RAW_MOVES = "onpointerrawupdate" in window;
  if (RAW_MOVES) {
    canvas.addEventListener("pointerrawupdate", (event) => {
      if (!relative && !dragging) moves.put(amigaPoint(event));
    });
  }

  canvas.addEventListener("pointerdown", (event) => {
    canvas.focus();
    moves.drop();
    if (!relative && startDrag(event)) {
      event.preventDefault();
      return;
    }
    if (!relative) {
      canvas.setPointerCapture(event.pointerId);
      send({ t: "move", ...amigaPoint(event) });
    }
    send({ t: "buttons", mask: buttons(event) });
    inputSent(event);
    event.preventDefault();
  });

  canvas.addEventListener("pointerup", (event) => {
    if (dragging) {
      endDrag(event);
      return;
    }
    moves.drop();
    if (!relative) send({ t: "move", ...amigaPoint(event) });
    send({ t: "buttons", mask: buttons(event) });
  });

  canvas.addEventListener("pointercancel", () => { if (dragging) cancelDrag(); });
  canvas.addEventListener("pointerenter", () => askLayout(!winLayout));

  // ---------------------------------------------------------------- windows as an outline

  // A press on a window's drag bar or size gadget draws an outline here, and the
  // window moves on the Amiga once, when the button comes up (amigentd 1.8.0,
  // WINDOW_BOX): over a slow line it does not crawl through a dozen pictures. A
  // press that does not move is a click as ever. The layout comes from the
  // viewer and is asked for again when the picture changed and the pointer is
  // over it, at most every LAYOUT_EVERY ms, and once more at each press, so the
  // drop is checked against the newest one.
  const LAYOUT_EVERY = 2000;
  const DRAG_SLOP = 3;  // Amiga pixels a press may wander and still be a click
  let outlineOn = store.get("outline", "1") === "1";
  let winLayout = null;
  let layoutSeq = 0;
  let layoutAsked = -LAYOUT_EVERY;
  let layoutStale = true;
  let dragging = null;

  function askLayout(now) {
    if (!outlineOn || amigaOnline !== true) return;
    const at = performance.now();
    if (!now && (!layoutStale || at - layoutAsked < LAYOUT_EVERY)) return;
    layoutAsked = at;
    layoutStale = false;
    send({ t: "windows" });
  }

  function inside(box, x, y) {
    return !!box && x >= box[0] && y >= box[1] && x < box[0] + box[2] && y < box[1] + box[3];
  }

  // The window on top at x, y and which part of it is there; null when that is no drag.
  function hitWindow(layout, x, y) {
    for (const w of layout ? layout.windows : []) {
      if (!inside(w.box, x, y)) continue;
      if (w.other.some((box) => inside(box, x, y))) return null;
      if (inside(w.size, x, y)) return { w, part: "size" };
      if (inside(w.drag, x, y)) return { w, part: "drag" };
      return null;
    }
    return null;
  }

  function startDrag(event) {
    if (!outlineOn || event.button !== 0 || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey ||
        holdRight || gameMode || !winLayout) return false;
    const p = amigaPoint(event);
    const hit = hitWindow(winLayout, p.x, p.y);
    if (!hit) return false;
    if (landing) endLanding();
    dragging = { id: hit.w.id, part: hit.part, x0: p.x, y0: p.y, box: hit.w.box, min: hit.w.min, max: hit.w.max,
                 dx: 0, dy: 0, seq: layoutSeq };
    canvas.setPointerCapture(event.pointerId);
    askLayout(true);
    return true;
  }

  // dx, dy as the Amiga will take them: on the screen, within the window's limits.
  function clampDrag(d, dx, dy) {
    const [x, y, w, h] = d.box;
    if (d.part === "drag") {
      dx = Math.max(-x, Math.min(canvas.width - w - x, dx));
      dy = Math.max(-y, Math.min(canvas.height - h - y, dy));
    } else {
      const maxW = Math.min(canvas.width - x, d.max[0] || Infinity), maxH = Math.min(canvas.height - y, d.max[1] || Infinity);
      dx = Math.max(d.min[0], Math.min(maxW, w + dx)) - w;
      dy = Math.max(d.min[1], Math.min(maxH, h + dy)) - h;
    }
    return [dx, dy];
  }

  function dragBox(d) {
    const [x, y, w, h] = d.box;
    return d.part === "drag" ? [x + d.dx, y + d.dy, w, h] : [x, y, w + d.dx, h + d.dy];
  }

  function dragTo(event) {
    const p = amigaPoint(event);
    [dragging.dx, dragging.dy] = clampDrag(dragging, p.x - dragging.x0, p.y - dragging.y0);
    const moved = Math.abs(p.x - dragging.x0) > DRAG_SLOP || Math.abs(p.y - dragging.y0) > DRAG_SLOP;
    if (!moved && $("win-outline").hidden) return;
    const r = canvas.getBoundingClientRect(), s = stage.getBoundingClientRect();
    const k = r.width / canvas.width;
    const box = dragBox(dragging);
    const o = $("win-outline").style;
    o.left = `${r.left - s.left + stage.scrollLeft + box[0] * k}px`;
    o.top = `${r.top - s.top + stage.scrollTop + box[1] * k}px`;
    o.width = `${box[2] * k}px`;
    o.height = `${box[3] * k}px`;
    $("win-outline").hidden = false;
    $("drag-pill").hidden = false;
  }

  function stopDrag() {
    dragging = null;
    $("win-outline").hidden = true;
    $("drag-pill").hidden = true;
  }

  function cancelDrag() {
    stopDrag();
  }

  // After the drop the outline stays where the window will be until the picture shows
  // it there (or LANDING ms have passed): otherwise the window seems to jump back first.
  const LANDING = 1000;
  let landing = null;  // { box, hit } while a dropped window is on its way

  function keepOutline(d) {
    const mine = landing = { box: dragBox(d), hit: false };
    $("win-outline").hidden = false;
    $("win-outline").classList.add("landing");
    setTimeout(() => { if (landing === mine) endLanding(); }, LANDING);
  }

  function endLanding() {
    landing = null;
    $("win-outline").classList.remove("landing");
    if (!dragging) $("win-outline").hidden = true;
  }

  // a region was drawn: does it touch the place the window goes to?
  function landsOn(x, y, w, h) {
    if (!landing) return;
    const [bx, by, bw, bh] = landing.box;
    if (x < bx + bw && bx < x + w && y < by + bh && by < y + h) landing.hit = true;
  }

  function landDrag() {
    if (landing && landing.hit) endLanding();
  }

  function endDrag(event) {
    const d = dragging;
    const p = amigaPoint(event);
    stopDrag();
    if (Math.abs(p.x - d.x0) <= DRAG_SLOP && Math.abs(p.y - d.y0) <= DRAG_SLOP) {  // a click after all
      send({ t: "move", x: d.x0, y: d.y0 });
      send({ t: "buttons", mask: 1 });
      send({ t: "buttons", mask: 0 });
      inputSent(event);
      return;
    }
    if (layoutSeq > d.seq) {  // a newer layout came meanwhile: still that window, still there?
      const hit = hitWindow(winLayout, d.x0, d.y0);
      if (!hit || hit.w.id !== d.id || hit.part !== d.part) {
        toast(t("drag_moved"), true);
        return;
      }
    }
    if (d.dx || d.dy) {
      send({ t: "window_box", id: d.id, part: d.part, dx: d.dx, dy: d.dy, x: p.x, y: p.y });
      inputSent(event);
      keepOutline(d);
    }
    send({ t: "move", ...p });
  }

  // Esc lets a drag go without moving anything, and never reaches the Amiga.
  window.addEventListener("keydown", (event) => {
    if (dragging && event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
      cancelDrag();
    }
  }, true);

  function setOutline(on) {
    outlineOn = on;
    store.set("outline", on ? "1" : "0");
    $("m-outline").setAttribute("aria-checked", String(on));
    if (!on) {
      winLayout = null;
      if (dragging) cancelDrag();
    }
  }
  $("m-outline").addEventListener("click", () => setOutline(!outlineOn));
  setOutline(outlineOn);

  // ---------------------------------------------------------------- colours

  // Graphics card screens come in full colour (amigentd 1.8.0). "auto" lets
  // tiles of many colours come as RGB332 while someone works over a slow line
  // and makes them exact when the screen is still; "full" always exact; "fast"
  // the 256 colours of before. Chipset screens are exact whatever is chosen.
  let colourMode = ["auto", "full", "fast"].includes(store.get("colour", "auto")) ? store.get("colour", "auto") : "auto";
  const COLOUR_NAMES = { auto: "colour_auto", full: "colour_exact", fast: "colour_fast" };

  function setColour(mode) {
    colourMode = mode;
    store.set("colour", mode);
    send({ t: "colour", mode });
    paintColourMenus();
  }

  function paintColourMenus() {
    for (const item of document.querySelectorAll("[data-colour-value]")) {
      item.setAttribute("aria-checked", String(item.dataset.colourValue === colourMode));
    }
    $("m-colour-now").textContent = t(COLOUR_NAMES[colourMode]);
  }

  function paintColour(picture) {
    const chip = $("st-colour");
    const kind = picture ? picture.kind : "";
    chip.hidden = kind !== "full" && kind !== "rgb332";
    if (chip.hidden) return;
    let text;
    if (kind === "full") {
      const exact = 100 - (picture.rough || 0);
      text = exact < 100 ? t("colour_sharpening", { n: exact }) : t("colour_full");
      chip.style.setProperty("--exact", `${exact}%`);
      chip.classList.toggle("rough", exact < 100);
      chip.classList.remove("reduced");
    } else {
      text = t({ memory: "colour_332_memory", old: "colour_332_old" }[picture.why] || "colour_332");
      chip.classList.remove("rough");
      chip.classList.add("reduced");
    }
    $("st-colour-text").textContent = text;
  }

  for (const item of document.querySelectorAll("[data-colour-value]")) {
    item.addEventListener("click", () => setColour(item.dataset.colourValue));
  }
  paintColourMenus();

  canvas.addEventListener("contextmenu", (event) => event.preventDefault());

  let wheel = 0;
  canvas.addEventListener("wheel", (event) => {
    event.preventDefault();
    wheel += event.deltaMode === 0 ? event.deltaY / 100 : event.deltaY;
    const steps = Math.trunc(wheel);
    if (steps) {
      wheel -= steps;
      send({ t: "wheel", dy: steps });
    }
  }, { passive: false });

  $("hold-right").addEventListener("click", () => {
    holdRight = !holdRight;
    $("hold-right").setAttribute("aria-pressed", String(holdRight));
    send({ t: "buttons", mask: buttons() });
  });

  $("middle").addEventListener("click", () => {
    send({ t: "buttons", mask: 4 | buttons() });
    send({ t: "buttons", mask: buttons() });
    canvas.focus();
  });

  // Games read mouse movement, not the pointer position: capture the mouse and send deltas.
  let relative = false;
  let relX = 0, relY = 0;
  const relMoves = new window.amigentLive.MovePacer(() => {
    const dx = Math.round(relX), dy = Math.round(relY);
    relX -= dx;
    relY -= dy;
    if (dx || dy) send({ t: "rel", dx, dy });
  });
  // Game mode = captured mouse + direct keys; letting the mouse go (Esc) ends it.
  let gameMode = false;
  let directBefore = false;

  for (const button of document.querySelectorAll("[data-pause]")) {
    button.addEventListener("click", () => {
      send({ t: "pause", seconds: Number(button.dataset.pause) });
      canvas.focus();
    });
  }
  $("resume").addEventListener("click", () => send({ t: "pause", seconds: 0 }));

  function capture(on) {
    if (on && document.pointerLockElement !== canvas) {
      const asked = canvas.requestPointerLock();
      if (asked && asked.catch) asked.catch(() => {});
    } else if (!on && document.pointerLockElement === canvas) {
      document.exitPointerLock();
    }
  }

  function setGame(on) {
    if (on === gameMode) return;
    gameMode = on;
    if (on) {
      directBefore = direct;
      setDirect(true, false);
      capture(true);
    } else {
      setDirect(directBefore, false);
      capture(false);
    }
    paintGame();
  }

  function paintGame() {
    $("game-mode").setAttribute("aria-checked", String(gameMode));
    $("rel-mouse").setAttribute("aria-checked", String(relative));
    $("kb-direct").setAttribute("aria-checked", String(direct));
    const pill = gameMode || relative;
    $("game-pill").hidden = !pill;
    $("game-pill-text").textContent = t(gameMode ? "game_pill" : "mouse_pill");
    stage.classList.toggle("game", gameMode);
  }

  $("game-mode").addEventListener("click", () => setGame(!gameMode));
  $("rel-mouse").addEventListener("click", () => capture(!relative));

  document.addEventListener("pointerlockchange", () => {
    relative = document.pointerLockElement === canvas;
    if (relative) canvas.focus();
    else {
      send({ t: "buttons", mask: buttons() });
      if (gameMode) setGame(false);
    }
    paintGame();
  });

  document.addEventListener("pointerlockerror", () => {
    if (gameMode) setGame(false);
    toast(t("not_supported"), true);
  });

  canvas.addEventListener("mousemove", (event) => {
    if (!relative) return;
    relX += event.movementX;
    relY += event.movementY;
    relMoves.put(true);
  });

  // ---------------------------------------------------------------- keys

  const Q = { lshift: 1, rshift: 2, caps: 4, ctrl: 8, lalt: 16, ralt: 32, lamiga: 64, ramiga: 128 };

  const SPECIAL = {
    Enter: 0x44, NumpadEnter: 0x43, Backspace: 0x41, Tab: 0x42, Escape: 0x45, Delete: 0x46,
    ArrowUp: 0x4c, ArrowDown: 0x4d, ArrowRight: 0x4e, ArrowLeft: 0x4f, Insert: 0x5f, Help: 0x5f,
    F1: 0x50, F2: 0x51, F3: 0x52, F4: 0x53, F5: 0x54, F6: 0x55, F7: 0x56, F8: 0x57, F9: 0x58, F10: 0x59,
  };
  // Amiga editors use Shift with the cursor keys for these.
  const SHIFTED = { PageUp: 0x4c, PageDown: 0x4d, Home: 0x4f, End: 0x4e };

  const MODIFIERS = {
    ShiftLeft: [0x60, Q.lshift], ShiftRight: [0x61, Q.rshift], CapsLock: [0x62, Q.caps],
    ControlLeft: [0x63, Q.ctrl], ControlRight: [0x63, Q.ctrl], AltLeft: [0x64, Q.lalt],
    AltRight: [0x65, Q.ralt], MetaLeft: [0x66, Q.lamiga], MetaRight: [0x67, Q.ramiga],
    ContextMenu: [0x67, Q.ramiga],
  };
  // Cmd is the shortcut key on a Mac, as Right Amiga is on the Amiga.
  if (MAC) MODIFIERS.MetaLeft = MODIFIERS.MetaRight;
  const CMD = MAC ? Q.ramiga : Q.lamiga;

  // Key positions for direct mode. The key left of Return is the ISO one (# on German keyboards).
  const POSITIONS = {
    Backquote: 0x00, Digit1: 0x01, Digit2: 0x02, Digit3: 0x03, Digit4: 0x04, Digit5: 0x05,
    Digit6: 0x06, Digit7: 0x07, Digit8: 0x08, Digit9: 0x09, Digit0: 0x0a, Minus: 0x0b, Equal: 0x0c,
    IntlYen: 0x0d, Numpad0: 0x0f, KeyQ: 0x10, KeyW: 0x11, KeyE: 0x12, KeyR: 0x13, KeyT: 0x14,
    KeyY: 0x15, KeyU: 0x16, KeyI: 0x17, KeyO: 0x18, KeyP: 0x19, BracketLeft: 0x1a, BracketRight: 0x1b,
    Numpad1: 0x1d, Numpad2: 0x1e, Numpad3: 0x1f, KeyA: 0x20, KeyS: 0x21, KeyD: 0x22, KeyF: 0x23,
    KeyG: 0x24, KeyH: 0x25, KeyJ: 0x26, KeyK: 0x27, KeyL: 0x28, Semicolon: 0x29, Quote: 0x2a,
    Backslash: 0x2b, Numpad4: 0x2d, Numpad5: 0x2e, Numpad6: 0x2f, IntlBackslash: 0x30, KeyZ: 0x31,
    KeyX: 0x32, KeyC: 0x33, KeyV: 0x34, KeyB: 0x35, KeyN: 0x36, KeyM: 0x37, Comma: 0x38,
    Period: 0x39, Slash: 0x3a, NumpadDecimal: 0x3c, Numpad7: 0x3d, Numpad8: 0x3e, Numpad9: 0x3f,
    Space: 0x40, NumpadSubtract: 0x4a, NumpadDivide: 0x5c, NumpadMultiply: 0x5d, NumpadAdd: 0x5e,
  };

  let direct = false;
  let held = 0;            // qualifiers of physically held modifier keys
  const down = new Set();  // codes we pressed in direct mode
  let sticky = 0, locked = 0;

  function useSticky() {
    const q = sticky | locked;
    if (sticky) {
      sticky = 0;
      paintMods();
    }
    return q;
  }

  function paintMods() {
    for (const el of document.querySelectorAll("[data-mod]")) {
      const bit = Number(el.dataset.mod);
      el.setAttribute("aria-pressed", String(!!((sticky | locked) & bit)));
      el.classList.toggle("locked", !!(locked & bit));
    }
  }

  for (const el of document.querySelectorAll("[data-mod]")) {
    const bit = Number(el.dataset.mod);
    el.addEventListener("click", () => {
      if (locked & bit) locked &= ~bit;
      else sticky ^= bit;
      paintMods();
      canvas.focus();
    });
    el.addEventListener("dblclick", () => {
      sticky &= ~bit;
      locked |= bit;
      paintMods();
    });
  }

  function altGraph(event) {
    return event.getModifierState && event.getModifierState("AltGraph");
  }

  // The Amiga keys held down; also when the browser saw no keydown for them.
  function amigaKeys(event) {
    const q = held & (Q.lamiga | Q.ramiga);
    return q || (event.metaKey ? CMD : 0);
  }

  function qualifiers(event) {
    let q = amigaKeys(event) | (held & Q.caps);
    if (event.shiftKey) q |= held & Q.rshift ? Q.rshift : Q.lshift;
    if (!altGraph(event)) {
      if (event.ctrlKey) q |= Q.ctrl;
      if (event.altKey) q |= Q.lalt;
    }
    return q;
  }

  function onKey(event, isDown) {
    if (document.activeElement !== canvas) return;
    const code = event.code;

    if (MODIFIERS[code]) {
      const [raw, bit] = MODIFIERS[code];
      held = isDown ? held | bit : held & ~bit;
      if (MAC && !isDown && code.startsWith("Meta")) {
        // macOS sends no keyup for keys let go while Cmd was held
        for (const k of down) send({ t: "key", code: k, down: false, q: held });
        down.clear();
      }
      if (direct && !(isDown && event.repeat)) send({ t: "key", code: raw, down: isDown, q: held });
      event.preventDefault();
      return;
    }

    if (direct) {
      const raw = POSITIONS[code] ?? SPECIAL[code] ?? SHIFTED[code];
      if (raw === undefined) return;
      event.preventDefault();
      if (isDown) down.add(raw); else down.delete(raw);
      send({ t: "key", code: raw, down: isDown, q: held | locked, repeat: event.repeat });
      if (isDown && !event.repeat) inputSent(event);
      return;
    }

    // text mode
    if (SPECIAL[code] !== undefined || SHIFTED[code] !== undefined) {
      event.preventDefault();
      const shifted = SHIFTED[code] !== undefined;
      const raw = shifted ? SHIFTED[code] : SPECIAL[code];
      const q = qualifiers(event) | (shifted ? Q.lshift : 0) | (isDown ? useSticky() : locked);
      send({ t: "key", code: raw, down: isDown, q, repeat: event.repeat });
      if (isDown && !event.repeat) inputSent(event);
      return;
    }
    if (!isDown || event.key.length !== 1) return;
    const pasteKey = MAC ? event.metaKey : event.ctrlKey && !altGraph(event);
    if (pasteKey && event.key.toLowerCase() === "v" && !(sticky | locked)) return; // paste below
    event.preventDefault();
    let q = useSticky();
    if (!altGraph(event) && !(MAC && event.altKey)) {
      if (event.ctrlKey) q |= Q.ctrl;
      if (event.altKey) q |= Q.lalt;
    }
    q |= amigaKeys(event);
    // repeats are marked so a thin wire can drop them instead of queueing a runaway cursor
    send({ t: "char", c: event.key, q, repeat: event.repeat });
    if (!event.repeat) inputSent(event);
  }

  window.addEventListener("keydown", (event) => onKey(event, true));
  window.addEventListener("keyup", (event) => onKey(event, false));

  document.addEventListener("paste", (event) => {
    if (document.activeElement !== canvas) return;
    const text = event.clipboardData.getData("text");
    if (text) send({ t: "text", s: text });
    event.preventDefault();
  });

  function releaseAll() {
    for (const raw of down) send({ t: "key", code: raw, down: false, q: 0 });
    down.clear();
    held = 0;
    send({ t: "buttons", mask: holdRight ? 2 : 0 });
  }

  canvas.addEventListener("blur", releaseAll);
  window.addEventListener("blur", releaseAll);


  function setDirect(on, remember = true) {
    direct = on;
    if (remember) store.set("direct", on ? "1" : "0");
    releaseAll();
    paintGame();
    canvas.focus();
  }

  $("kb-direct").addEventListener("click", () => setDirect(!direct));

  // Program shortcuts: a fixed chord. Panel keys: with the modifiers picked for the next key.
  const MOD_NAMES = [[Q.lshift, "shift"], [Q.ctrl, "ctrl"], [Q.lalt, "alt"], [Q.lamiga, "lamiga"], [Q.ramiga, "ramiga"]];

  for (const el of document.querySelectorAll("[data-combo]")) {
    el.addEventListener("click", () => {
      send({ t: "combo", k: el.dataset.combo });
      canvas.focus();
    });
  }
  for (const el of document.querySelectorAll("[data-key]")) {
    el.addEventListener("click", () => {
      const q = useSticky();
      const mods = MOD_NAMES.filter(([bit]) => q & bit).map(([, name]) => name);
      send({ t: "combo", k: [...mods, el.dataset.key].join("+") });
      canvas.focus();
    });
  }

  function openType() {
    $("type-dialog").showModal();
    $("type-text").focus();
  }
  $("type").addEventListener("click", openType);
  $("m-type").addEventListener("click", openType);

  $("type-text").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) $("type-dialog").close("type");
  });

  $("type-dialog").addEventListener("close", () => {
    const text = $("type-text").value;
    if ($("type-dialog").returnValue === "type" && text) {
      send({ t: "text", s: text });
      $("type-text").value = "";
    }
    canvas.focus();
  });

  // ---------------------------------------------------------------- view

  function toggleFit() {
    fit = !fit;
    store.set("fit", fit ? "1" : "0");
    layout();
    canvas.focus();
  }
  $("fit").addEventListener("click", toggleFit);
  $("m-fit").addEventListener("click", toggleFit);
  new MutationObserver(() => $("m-fit").setAttribute("aria-checked", $("fit").getAttribute("aria-pressed")))
    .observe($("fit"), { attributes: true, attributeFilter: ["aria-pressed"] });

  $("hear").addEventListener("click", () => {
    if (hearing) {
      stopHear(true);
      return;
    }
    if (!hearEligible(amiga)) {
      showHear(amiga);
      return;
    }
    hearing = true;
    $("hear").setAttribute("aria-pressed", "true");
    if (!audioCtx) audioCtx = new AudioContext();
    audioCtx.resume().catch(() => {});
    send({ t: "audio", on: true });
  });

  $("fullscreen").addEventListener("click", () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else document.documentElement.requestFullscreen().catch(() => {});
  });

  document.addEventListener("fullscreenchange", () => {
    // In full screen the browser can hand over the Windows keys, which become the Amiga keys.
    if (!navigator.keyboard || !navigator.keyboard.lock) return;
    if (document.fullscreenElement) navigator.keyboard.lock().catch(() => {});
    else navigator.keyboard.unlock();
  });

  function screenshot() {
    canvas.toBlob((blob) => {
      const a = document.createElement("a");
      const stamp = new Date().toISOString().slice(0, 19).replace(/[-:T]/g, "");
      a.href = URL.createObjectURL(blob);
      a.download = `amiga-${stamp}.png`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    });
  }
  $("shot").addEventListener("click", screenshot);
  $("m-shot").addEventListener("click", screenshot);

  function setPanel(on) {
    document.body.classList.toggle("no-panel", !on);
    $("panel-toggle").setAttribute("aria-pressed", String(on));
    store.set("panel", on ? "1" : "0");
    layout();
  }

  $("panel-toggle").addEventListener("click", () => setPanel(document.body.classList.contains("no-panel")));

  UI.tabs($("panel-tabs"), { remember: "tab", onChange: () => requestAnimationFrame(layout) });

  // ---------------------------------------------------------------- menus and About

  const aboutTabs = UI.tabs($("about-tabs"), { remember: "about-tab" });

  function openAbout(tab) {
    if (tab) aboutTabs.select(tab);
    showLink();
    if (!$("about-dialog").open) $("about-dialog").showModal();
  }

  screenMenu = UI.menu($("screen-pick"), $("screen-menu"), { align: "start" });
  UI.menu($("more"), $("more-menu"), { align: "end" });
  UI.menu($("st-colour"), $("colour-menu"), { align: "end" });

  $("m-update").addEventListener("click", () => openAbout("ab-tab-amigent"));
  $("m-keys").addEventListener("click", () => openAbout("ab-tab-keys"));
  $("m-donate").addEventListener("click", () => window.open($("about-donate").href, "_blank", "noopener"));
  $("m-about").addEventListener("click", () => openAbout("ab-tab-amigent"));
  $("status-link").addEventListener("click", () => openAbout("ab-tab-link"));
  $("st-version").addEventListener("click", () => openAbout("ab-tab-amigent"));
  // ---------------------------------------------------------------- disks (#64)

  // A finding in the page's language when it knows the key, else as Amigent wrote it.
  function diskFinding(f) {
    return f.key && UI.knows(f.key) ? t(f.key, f.values) : f.text;
  }

  function diskSize(bytes) {
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
    return sizeText(bytes);
  }

  function diskBar(disk) {
    const bar = document.createElement("div");
    bar.className = "disk-bar";
    bar.setAttribute("role", "img");
    const names = disk.partitions.map((p) => `${p.name} ${p.fs} ${diskSize(p.length)}`).join(", ");
    bar.setAttribute("aria-label", t("disks_bar", { disk: disk.label, parts: names || "–" }));
    const size = disk.size || 1;
    disk.partitions.forEach((p, i) => {
      const seg = document.createElement("span");
      seg.className = `part c${i % 6}` + (p.mounted ? "" : " unmounted");
      seg.style.left = `${(100 * p.offset) / size}%`;
      seg.style.width = `${Math.max(0.6, (100 * p.length) / size)}%`;
      seg.title = `${p.name}: ${p.fs}, ${diskSize(p.length)}` + (p.mounted ? "" : ` (${t("disks_unmounted")})`);
      seg.textContent = p.name;
      bar.append(seg);
    });
    return bar;
  }

  function showDisks(data) {
    const box = $("disks-map");
    box.replaceChildren();
    if (data.off) {
      const p = document.createElement("p");
      p.className = "note";
      p.textContent = t(data.off === "switch" ? "disks_off" : data.off === "read_only" ? "disks_read_only" : "disks_old");
      return box.append(p);
    }
    if (!data.disks.length) {
      const p = document.createElement("p");
      p.className = "note";
      p.textContent = t("disks_none");
      return box.append(p);
    }
    for (const disk of data.disks) {
      const card = document.createElement("div");
      card.className = "disk";
      const head = document.createElement("div");
      head.className = "disk-title";
      head.textContent = disk.error
        ? t("disks_no_open", { disk: disk.label, error: disk.error })
        : `${disk.label} · ${diskSize(disk.disk_size || disk.size)}` + (disk.table ? ` · ${disk.table}` : "");
      card.append(head);
      if (!disk.error) card.append(diskBar(disk));
      const list = document.createElement("ul");
      list.className = "disk-findings";
      for (const f of disk.findings) {
        if (disk.error && f.key === "dk_no_open") continue;
        const li = document.createElement("li");
        li.textContent = diskFinding(f);
        list.append(li);
      }
      if (!disk.findings.length && !disk.error) {
        const li = document.createElement("li");
        li.className = "ok";
        li.textContent = t("disks_sound");
        list.append(li);
      }
      card.append(list);
      box.append(card);
    }
  }

  $("disks-show").addEventListener("click", async () => {
    const button = $("disks-show");
    button.disabled = true;
    $("disks-map").replaceChildren(note(t("disks_reading")));
    try {
      const reply = await fetch(api("/api/disks"));
      const data = await reply.json();
      if (!reply.ok) throw new Error(data.error);
      showDisks(data);
    } catch (error) {
      $("disks-map").replaceChildren();
      toast(t("disks_failed", { error: error.message }), true);
    } finally {
      button.disabled = false;
    }
  });

  $("about-close").addEventListener("click", () => $("about-dialog").close());
  $("about-dialog").addEventListener("close", () => canvas.focus());
  $("language").addEventListener("change", () => setLanguage($("language").value));
  $("theme").addEventListener("change", () => setTheme($("theme").value));
  for (const item of document.querySelectorAll("[data-theme-value]")) {
    item.addEventListener("click", () => setTheme(item.dataset.themeValue));
  }

  // the offline overlay: somewhere else to go
  $("try-other").addEventListener("click", () => window.amigentMachines?.openMenu());
  $("try-address").addEventListener("click", () => window.amigentMachines?.open({ connect: true }));
  $("try-manage").addEventListener("click", () => window.amigentMachines?.open());

  // ---------------------------------------------------------------- restart

  $("capture-back").addEventListener("click", () => { captureManual = false; paintCapture(); canvas.focus(); });
  $("output-show").addEventListener("click", () => { captureManual = true; paintCapture(); });
  $("m-capture-corner").addEventListener("click", () => {
    captureCorner = !captureCorner;
    try { localStorage.setItem("amigent.captureCorner", captureCorner ? "1" : "0"); } catch (e) { /* private mode */ }
    paintCapture();
  });
  $("m-capture-show").addEventListener("click", () => {
    captureManual = !captureWanted();
    paintCapture();
  });
  $("capture-img").addEventListener("error", () => {
    if ($("capture-img").hidden) return;
    toast(t("capture_failed"), true);
    if ($("capture-img").classList.contains("corner")) captureCorner = false;  // for this page only
    else captureManual = false;
    paintCapture();
  });

  // Lists the devices into the open dialog; Search again runs it once more after plugging one in.
  async function listCaptureDevices() {
    const select = $("capture-device");
    const error = $("capture-error");
    const keep = select.value || captureCfg.device;
    $("capture-rescan").disabled = true;
    const reply = await fetch(api("/api/capture", { list: 1 })).catch(() => null);
    const got = reply && reply.ok ? await reply.json() : { devices: [], error: t("capture_failed") };
    const names = [...new Set([...(got.devices || []), ...(keep ? [keep] : [])])];
    select.replaceChildren(new Option(t("capture_none"), ""), ...names.map((name) => new Option(name, name)));
    select.value = keep;
    const problem = got.ffmpeg === false ? t("capture_no_ffmpeg") : got.error || (got.devices && got.devices.length ? "" : t("capture_no_devices"));
    error.textContent = problem;
    error.hidden = !problem;
    $("capture-rescan").disabled = false;
  }
  $("m-capture").addEventListener("click", () => {
    $("capture-device").replaceChildren(new Option(t("capture_none"), ""));
    $("capture-device").value = "";
    $("capture-auto").checked = captureCfg.auto;
    $("capture-error").hidden = true;
    $("capture-dialog").showModal();
    listCaptureDevices();
  });
  $("capture-rescan").addEventListener("click", listCaptureDevices);
  $("capture-dialog").addEventListener("close", async () => {
    if ($("capture-dialog").returnValue !== "save") return;
    const body = JSON.stringify({ device: $("capture-device").value, auto: $("capture-auto").checked });
    const reply = await fetch(api("/api/capture"), { method: "POST", body }).catch(() => null);
    if (!reply || !reply.ok) toast(t("capture_failed"), true);
  });

  $("m-restart").addEventListener("click", () => $("restart-dialog").showModal());
  $("restart-dialog").addEventListener("close", () => {
    if ($("restart-dialog").returnValue === "ok") send({ t: "restart" });
    canvas.focus();
  });

  // ---------------------------------------------------------------- problem report
  // The PC makes the text; this page only shows it and saves what the user saw.

  let reportAsked = 0;
  function reportChoices(save) {
    const body = { save };
    for (const box of document.querySelectorAll("#report-dialog [data-group]")) body[box.dataset.group] = box.checked;
    if (body.pictures) body.picture = canvas.toDataURL("image/png");
    return body;
  }
  async function reportPreview() {
    const asked = ++reportAsked;
    $("report-save").disabled = true;
    $("report-preview").textContent = t("report_making");
    const picture = $("report-picture");
    picture.hidden = !document.querySelector('#report-dialog [data-group="pictures"]').checked;
    if (!picture.hidden) picture.src = canvas.toDataURL("image/png");
    const reply = await fetch(api("/api/report"), { method: "POST", body: JSON.stringify(reportChoices(false)) }).catch(() => null);
    if (asked !== reportAsked) return;  // a newer choice is on its way
    const got = reply ? await reply.json().catch(() => ({})) : {};
    if (!reply || !reply.ok) {
      $("report-preview").textContent = `${t("report_failed")}${got.error ? ": " + got.error : ""}`;
      return;
    }
    $("report-preview").textContent = got.text;
    for (const span of document.querySelectorAll("#report-dialog [data-count]")) {
      const n = (got.found || {})[span.dataset.count] || 0;
      span.textContent = n ? `(${n})` : "";
    }
    $("report-save").disabled = false;
  }
  async function reportSave() {
    $("report-save").disabled = true;
    try {
      const reply = await fetch(api("/api/report"), { method: "POST", body: JSON.stringify(reportChoices(true)) });
      if (!reply.ok) throw new Error((await reply.json().catch(() => ({}))).error || reply.status);
      const name = (reply.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await reply.blob());
      link.download = name ? name[1] : "amigent-report.txt";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      $("report-dialog").close();
      toast(t("report_saved"));
    } catch (error) {
      toast(`${t("report_failed")}: ${error.message}`, true);
      $("report-save").disabled = false;
    }
  }
  $("m-report").addEventListener("click", () => {
    for (const box of document.querySelectorAll("#report-dialog [data-group]")) box.checked = false;
    $("report-dialog").showModal();
    reportPreview();
  });
  for (const box of document.querySelectorAll("#report-dialog [data-group]")) box.addEventListener("change", reportPreview);
  $("report-save").addEventListener("click", reportSave);
  $("report-dialog").addEventListener("close", () => canvas.focus());

  // ---------------------------------------------------------------- files

  let chosen = [];
  let folderPath = store.get("folder", "RAM:");

  function api(path, params = {}) {
    const query = new URLSearchParams({ t: token, ...params });
    return `${path}?${query}`;
  }

  function sizeText(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  function parentOf(path) {
    if (path.endsWith(":")) return null;
    const trimmed = path.replace(/\/$/, "");
    const cut = Math.max(trimmed.lastIndexOf("/"), trimmed.lastIndexOf(":"));
    return cut < 0 ? null : trimmed.slice(0, cut + (trimmed[cut] === ":" ? 1 : 0));
  }

  function joinPath(folder, name) {
    return folder.endsWith(":") || folder.endsWith("/") ? folder + name : `${folder}/${name}`;
  }

  function note(text) {
    const li = document.createElement("li");
    li.className = "note";
    li.textContent = text;
    return li;
  }

  async function browse(path) {
    folderPath = path;
    $("folder").value = path;
    pickFile(null);
    const list = $("folders");
    list.replaceChildren(note(t("loading")));
    try {
      const reply = await fetch(api("/api/folders", { path }));
      const data = await reply.json();
      if (!reply.ok) throw new Error(data.error);
      const chips = $("volumes");
      chips.replaceChildren();
      for (const volume of ["RAM:", ...data.volumes.filter((v) => v !== "RAM Disk:")]) {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.textContent = volume;
        if (path.toLowerCase().startsWith(volume.toLowerCase())) chip.setAttribute("aria-current", "true");
        chip.addEventListener("click", () => browse(volume));
        chips.append(chip);
      }
      list.replaceChildren();
      const parent = parentOf(path);
      if (parent) list.append(folderItem("..", parent, true));
      for (const name of data.folders) list.append(folderItem(name, joinPath(path, name)));
      if (getting) for (const file of data.files) list.append(fileItem(file, joinPath(path, file.name)));
      if (!data.folders.length && !(getting && data.files.length)) list.append(note(t(getting ? "no_files" : "no_folders")));
    } catch {
      list.replaceChildren(note(t("folder_error")));
      const parent = parentOf(path);
      if (parent) list.prepend(folderItem("..", parent, true));
    }
  }

  function folderItem(name, path, up = false) {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = up ? "row up" : "row";
    button.textContent = name;
    button.addEventListener("click", () => browse(path));
    li.append(button);
    return li;
  }

  // A file in the folder list while getting: select it, then Get (or double-click).
  let picked = null;

  function pickFile(item) {
    picked = item;
    for (const el of $("folders").querySelectorAll("button.file")) {
      el.setAttribute("aria-pressed", String(item !== null && el === item.button));
    }
    $("get-go").disabled = !item;
  }

  function fileItem(file, path) {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "row file";
    button.setAttribute("aria-pressed", "false");
    button.textContent = file.name;
    const size = document.createElement("span");
    size.textContent = sizeText(file.size);
    button.append(size);
    const item = { button, file, path };
    button.addEventListener("click", () => pickFile(item));
    button.addEventListener("dblclick", () => { pickFile(item); getPicked(); });
    li.append(button);
    return li;
  }

  async function getPicked() {
    if (!picked) return;
    const { file, path } = picked;
    toast(t("getting", { path }));
    try {
      const reply = await fetch(api("/api/download", { path }));
      if (!reply.ok) throw new Error((await reply.json()).error);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await reply.blob());
      link.download = file.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } catch (error) {
      toast(t("failed", { path, error: error.message }), true);
    }
  }
  $("get-go").addEventListener("click", getPicked);

  let getting = false;

  function setMode(get) {
    getting = get;
    $("send-title").textContent = t(get ? "get_title" : "send_title");
    $("send-files").hidden = get;
    $("send-go").hidden = get;
    $("get-go").hidden = !get;
    $("get-hint").hidden = !get;
    $("send-cancel").textContent = t(get ? "close" : "cancel");
  }

  function openGet() {
    setMode(true);
    $("send-dialog").showModal();
    browse(folderPath);
  }

  function openSend(files) {
    chosen = [...files].filter((f) => f.size >= 0);
    if (!chosen.length) return;
    setMode(false);
    const list = $("send-files");
    list.replaceChildren();
    for (const f of chosen) {
      const li = document.createElement("li");
      li.textContent = f.name;
      const size = document.createElement("span");
      size.textContent = sizeText(f.size);
      li.append(size);
      list.append(li);
    }
    $("send-dialog").showModal();
    browse(folderPath);
  }

  $("folder").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      browse($("folder").value.trim() || "RAM:");
    }
  });

  $("send-dialog").addEventListener("close", async () => {
    canvas.focus();
    if (getting) store.set("folder", folderPath);
    if (getting || $("send-dialog").returnValue !== "send") return;
    const folder = $("folder").value.trim() || "RAM:";
    store.set("folder", folder);
    folderPath = folder;
    let plan = null;
    try {
      plan = await previewPlan(chosen, folder);
    } catch (error) {
      // an Amiga without a preview (amigactld only): send as before, asking before a file is replaced
      toast(t("preview_failed", { error: error.message }), true);
      for (const file of chosen) await upload(file, folder);
      return;
    }
    const files = chosen;
    const picked = await showPlan(plan, files);
    canvas.focus();
    for (const i of picked) await upload(files[i], folder, false, plan.token);
  });

  // ---------------------------------------------------------------- preview (#75)

  // CRC-32 as zlib computes it: a file the Amiga has already is then known as unchanged
  const CRC_TABLE = (() => {
    const table = new Uint32Array(256);
    for (let n = 0; n < 256; n++) {
      let c = n;
      for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      table[n] = c >>> 0;
    }
    return table;
  })();
  const CRC_MAX = 32 * 1024 * 1024;

  async function crc32(file) {
    const data = new Uint8Array(await file.arrayBuffer());
    let c = 0xffffffff;
    for (let i = 0; i < data.length; i++) c = CRC_TABLE[(c ^ data[i]) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  }

  async function previewPlan(list, folder) {
    toast(t("preview_checking"));
    const files = [];
    for (const f of list) {
      const entry = { name: f.name, size: f.size, mtime: f.lastModified };
      if (f.size <= CRC_MAX) entry.crc = await crc32(f);
      files.push(entry);
    }
    const reply = await fetch(api("/api/preview"), { method: "POST", body: JSON.stringify({ folder, files }) });
    const data = await reply.json();
    if (!reply.ok) throw new Error(data.error);
    return data;
  }

  function timeText(seconds) {
    if (seconds < 60) return `${seconds} s`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
    return `${Math.floor(seconds / 3600)} h ${Math.floor(seconds % 3600 / 60)} min`;
  }

  // The plan in a dialog; resolves to the indexes of the files to send ([] for cancel).
  function showPlan(plan, files) {
    const c = plan.counts;
    const lines = [t("preview_counts", { new: c.new, changed: c.changed, same: c.same, newer: c.newer })];
    if (plan.bytes) {
      lines.push(t("preview_time", { size: sizeText(plan.bytes), time: timeText(plan.seconds) }));
    } else {
      lines.push(t("preview_nothing"));
    }
    if (plan.free !== null && plan.free !== undefined) {
      const room = { volume: plan.volume, needed: sizeText(Math.max(plan.needed, 0)), free: sizeText(plan.free) };
      lines.push(t(plan.needed > plan.free ? "preview_no_room" : "preview_room", room));
    }
    $("preview-summary").textContent = lines.join(" · ");
    const problems = $("preview-problems");
    problems.replaceChildren();
    for (const text of plan.problems.filter((p) => !p.startsWith("not enough room"))) {
      const li = document.createElement("li");
      li.textContent = t("preview_problem", { text });
      problems.append(li);
    }
    problems.hidden = !problems.children.length;
    const list = $("preview-files");
    list.replaceChildren();
    const boxes = [];
    plan.items.forEach((item, i) => {
      const li = document.createElement("li");
      li.className = `state-${item.state}` + (item.problem ? " problem" : "");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = item.state !== "same" && !item.problem;
      box.disabled = item.state === "same" || !!item.problem;
      box.setAttribute("aria-label", t("preview_include", { name: item.rel }));
      boxes.push(box);
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = item.rel;
      const state = document.createElement("span");
      state.className = "state";
      state.textContent = `${t(`state_${item.state}`)} · ${sizeText(item.size)}`;
      li.append(box, name, state);
      const notes = [...new Set(item.codes)].map((code) => t(`note_${code}`));
      if (item.guarded) notes.push(t("note_guarded"));
      if (item.problem_code) notes.unshift(t(`problem_${item.problem_code}`));
      if (notes.length) {
        const more = document.createElement("small");
        more.textContent = notes.join(" · ");
        li.append(more);
      }
      list.append(li);
    });
    const go = $("preview-go");
    const update = () => { go.disabled = !boxes.some((b) => b.checked); };
    for (const b of boxes) b.addEventListener("change", update);
    update();
    $("preview-dialog").returnValue = "";
    $("preview-dialog").showModal();
    return new Promise((resolve) => {
      $("preview-dialog").addEventListener("close", () => {
        if ($("preview-dialog").returnValue !== "send") return resolve([]);
        resolve(boxes.map((b, i) => (b.checked ? i : -1)).filter((i) => i >= 0 && i < files.length));
      }, { once: true });
    });
  }

  const MAX_UPLOAD = 512 * 2 ** 20; // webserver.MAX_UPLOAD: larger files are refused before they are sent

  async function upload(file, folder, overwrite = false, plan = "") {
    if (file.size > MAX_UPLOAD) {
      toast(t("too_large", { path: file.name, mb: MAX_UPLOAD >> 20 }), true);
      return;
    }
    try {
      const params = { folder, name: file.name, overwrite: overwrite ? "1" : "0" };
      if (plan) params.plan = plan;
      const reply = await fetch(api("/api/upload", params), {
        method: "POST",
        body: file,
      });
      const data = await reply.json();
      if (reply.status === 409 && data.changed) {
        toast(t("preview_changed", { path: data.path }), true);
        return;
      }
      if (reply.status === 409) {
        const yes = await UI.ask({ title: t("exists_title"), text: t("exists", { path: data.path }), ok: t("replace") });
        canvas.focus();
        if (yes) await upload(file, folder, true);
        return;
      }
      if (!reply.ok) throw new Error(data.error);
    } catch (error) {
      toast(t("failed", { path: file.name, error: error.message }), true);
    }
  }

  const rows = new Map();
  const pacedRows = new Map(); // a copy's id -> the row that shows it
  const transferRows = new Map(); // copies of the agent, shown here with their speed

  function onUpload(m) {
    let row = rows.get(m.id);
    if (!row) {
      row = document.createElement("div");
      row.className = "upload";
      row.innerHTML = `<div class="name"><b></b><span></span></div><div class="bar"><i></i></div>`;
      row.querySelector("b").textContent = m.path;
      $("uploads").prepend(row);
      rows.set(m.id, row);
    }
    if (m.pacer) pacedRows.set(m.pacer, row);
    const percent = m.size ? Math.round(100 * (m.done || 0) / m.size) : 100;
    row.querySelector(".bar i").style.width = `${m.state === "queued" ? 0 : percent}%`;
    const status = row.querySelector("span");
    if (m.state === "queued") status.textContent = t("queued");
    else if (m.state === "sending") status.textContent = `${percent}% · ${sizeText(m.size)}`;
    else if (m.state === "done") {
      row.classList.add("done");
      status.textContent = m.warning || t("upload_done", { size: sizeText(m.size) });
      toast(m.warning || t("saved", { path: m.path }));
      setTimeout(() => { row.remove(); rows.delete(m.id); }, 10000);
    } else if (m.state === "failed") {
      row.classList.add("failed");
      status.textContent = t("upload_failed");
      toast(t("failed", { path: m.path, error: m.error }), true);
    }
  }

  // ---------------------------------------------------------------- copies and their speed (#80)

  const SPEEDS = ["full", "polite", "50%", "25%", "10%"];

  function speedName(limit) {
    if (limit === "full") return t("speed_full");
    if (limit === "polite") return t("speed_polite");
    return limit;
  }

  function controlsFor(row, item) {
    let box = row.querySelector(".speed");
    if (!box) {
      box = document.createElement("div");
      box.className = "speed";
      const select = document.createElement("select");
      select.setAttribute("aria-label", t("transfer_speed"));
      select.addEventListener("change", () => send({ t: "transfer", id: box.dataset.id, limit: select.value }));
      const pause = document.createElement("button");
      pause.type = "button";
      pause.addEventListener("click", () => send({ t: "transfer", id: box.dataset.id, paused: box.dataset.paused !== "1" }));
      const rate = document.createElement("span");
      box.append(select, pause, rate);
      row.append(box);
    }
    box.dataset.id = item.id;
    box.dataset.paused = item.paused ? "1" : "0";
    const select = box.querySelector("select");
    const options = SPEEDS.includes(item.limit) ? SPEEDS : [...SPEEDS, item.limit];
    if (select.dataset.options !== options.join("|")) {
      select.replaceChildren(...options.map((v) => new Option(speedName(v), v)));
      select.dataset.options = options.join("|");
    }
    if (document.activeElement !== select) select.value = item.limit;
    box.querySelector("button").textContent = t(item.paused ? "transfer_resume" : "transfer_pause");
    box.querySelector("button").hidden = item.pausable === false;
    const allowed = item.allowed_kbs ? ` / ${item.allowed_kbs} KB/s` : "";
    box.querySelector("span").textContent = item.paused ? t("transfer_paused") : `${item.kbs} KB/s${allowed}`;
  }

  function onTransfers(items) {
    const seen = new Set();
    for (const item of items) {
      seen.add(item.id);
      let row = pacedRows.get(item.id);
      if (!row || !row.isConnected) {
        row = transferRows.get(item.id);
        if (!row) {
          row = document.createElement("div");
          row.className = "upload transfer";
          row.innerHTML = `<div class="name"><b></b><span></span></div><div class="bar"><i></i></div>`;
          $("uploads").prepend(row);
          transferRows.set(item.id, row);
        }
        row.querySelector("b").textContent = item.label;
        const percent = item.total ? Math.min(100, Math.round(100 * item.done / item.total)) : 0;
        row.querySelector(".bar i").style.width = `${percent}%`;
        row.querySelector(".name span").textContent = item.total
          ? `${percent}% · ${sizeText(item.total)}` : sizeText(item.wire);
      }
      controlsFor(row, item);
    }
    for (const [id, row] of transferRows) {
      if (!seen.has(id)) { row.remove(); transferRows.delete(id); }
    }
    for (const [id, row] of pacedRows) {
      if (!seen.has(id)) { row.querySelector(".speed")?.remove(); pacedRows.delete(id); }
    }
  }

  $("upload").addEventListener("click", () => $("file").click());
  $("download").addEventListener("click", openGet);
  $("m-get").addEventListener("click", openGet);

  // ---------------------------------------------------------------- a backup image (#67)

  const imageView = { image: store.get("image", ""), partition: "", folder: "", picked: null };

  function imageRow(text, cls, onClick, aside = "") {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = `row ${cls}`;
    const name = document.createElement("b");
    name.textContent = text;
    button.append(name);
    if (aside) {
      const span = document.createElement("span");
      span.textContent = aside;
      button.append(span);
    }
    button.addEventListener("click", () => onClick(button));
    li.append(button);
    return li;
  }

  function imagePick(entry, button) {
    imageView.picked = entry;
    for (const el of $("image-files").querySelectorAll("button.row")) {
      el.setAttribute("aria-pressed", String(entry !== null && el === button));
    }
    const ok = entry !== null && entry.kind === "file";
    $("image-save").disabled = !ok;
    $("image-back").disabled = !ok;
    $("image-picked").hidden = !ok;
    if (!ok) return;
    $("image-info").textContent = t("images_info", {
      size: sizeText(entry.size), date: entry.date, protection: entry.protection,
      comment: entry.comment || "–" });
    $("image-target").value = `${imageView.label}:${entry.path}`;
    const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
    $("image-backup").value = `${imageView.label}:amigent-restore/${stamp}`;
  }

  async function imageBrowse(folder = imageView.folder, partition = imageView.partition) {
    const image = $("image-path").value.trim();
    const list = $("image-files");
    imagePick(null);
    if (!image) {
      list.replaceChildren(note(t("images_none")));
      return;
    }
    store.set("image", image);
    imageView.image = image;
    const pattern = $("image-search").value.trim();
    list.replaceChildren(note(t("loading")));
    try {
      const reply = await fetch(api("/api/image", { image, partition, folder, pattern }));
      const data = await reply.json();
      if (!reply.ok) throw new Error(data.error);
      Object.assign(imageView, { partition: data.partition, folder: data.folder, label: data.label });
      const chips = $("image-parts");
      chips.replaceChildren();
      for (const p of data.partitions) {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.textContent = p.label ? `${p.name} (${p.label})` : `${p.name} · ${p.fs}`;
        chip.disabled = !p.readable;
        if (!p.readable) chip.title = t("images_not_read", { name: p.name, fs: p.fs });
        if (p.name === data.partition) chip.setAttribute("aria-current", "true");
        chip.addEventListener("click", () => imageBrowse("", p.name));
        chips.append(chip);
      }
      list.replaceChildren();
      if (!data.partition) {
        list.append(note(t("images_pick_partition")));
        return;
      }
      if (data.folder && !pattern) {
        const up = data.folder.includes("/") ? data.folder.slice(0, data.folder.lastIndexOf("/")) : "";
        list.append(imageRow("..", "up", () => imageBrowse(up)));
      }
      for (const entry of data.entries) {
        if (entry.kind === "dir") {
          list.append(imageRow(entry.name, "dir", () => { $("image-search").value = ""; imageBrowse(entry.path); }));
        } else if (entry.kind === "file") {
          list.append(imageRow(entry.name, "file", (button) => imagePick(entry, button),
            `${sizeText(entry.size)} · ${entry.date.slice(0, 10)}`));
        } else {
          list.append(imageRow(`${entry.name} → ${entry.target}`, "link", (button) => imagePick(entry, button)));
        }
      }
      if (!data.entries.length) list.append(note(t("images_empty")));
      if (data.more) list.append(note(t("images_more", { count: data.more })));
    } catch (error) {
      list.replaceChildren(note(t("images_failed", { error: error.message })));
    }
  }

  async function openImages() {
    $("image-path").value = imageView.image;
    $("images-dialog").showModal();
    try {
      const reply = await fetch(api("/api/images"));
      const data = await reply.json();
      const choices = $("image-choices");
      choices.replaceChildren();
      for (const image of data.images || []) {
        const option = document.createElement("option");
        option.value = image.path;
        option.label = [image.machine, image.created, sizeText(image.size)].filter(Boolean).join(" · ");
        choices.append(option);
      }
      if (!$("image-path").value && data.images && data.images.length) $("image-path").value = data.images[0].path;
    } catch {
      // the list only helps; a typed path works without it
    }
    imageBrowse("", "");
  }

  async function imageSave() {
    const entry = imageView.picked;
    if (!entry) return;
    try {
      const reply = await fetch(api("/api/image/file", {
        image: imageView.image, partition: imageView.partition, path: entry.path }));
      if (!reply.ok) throw new Error((await reply.json()).error);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await reply.blob());
      link.download = entry.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } catch (error) {
      toast(t("failed", { path: entry.path, error: error.message }), true);
    }
  }

  async function imageBack() {
    const entry = imageView.picked;
    if (!entry) return;
    const target = $("image-target").value.trim();
    $("image-back").disabled = true;
    toast(t("images_back_going", { path: target }));
    try {
      const body = JSON.stringify({ image: imageView.image, partition: imageView.partition, path: entry.path,
                                    amiga_path: target, backup: $("image-backup").value.trim() });
      const reply = await fetch(api("/api/image/restore"), { method: "POST", body });
      const data = await reply.json();
      if (!reply.ok) throw new Error(data.error);
      toast(t("images_back_done", { path: target }));
    } catch (error) {
      toast(t("failed", { path: target, error: error.message }), true);
    } finally {
      $("image-back").disabled = false;
    }
  }

  $("m-images").addEventListener("click", openImages);
  $("image-path").addEventListener("change", () => imageBrowse("", ""));
  $("image-search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); imageBrowse(imageView.folder); }
  });
  $("image-search").addEventListener("search", () => imageBrowse(imageView.folder));
  $("image-save").addEventListener("click", imageSave);
  $("image-back").addEventListener("click", imageBack);
  $("images-dialog").addEventListener("close", () => canvas.focus());

  // ---------------------------------------------------------------- turns (amigentd 1.8.0)

  // Who has the turn on a shared Amiga, and a button that pauses every AI agent.
  // Asked every ten seconds while the page is seen; a person always may act.
  let turnState = null;
  let turnsBusy = false;  // one poll at a time: a long file copy holds the line to the Amiga
  let turnsGen = 0;       // a click makes answers of polls started before it stale

  function turnsReset() {
    turnState = null;
    showTurns();
  }

  async function turnsPoll() {
    const link = amiga.link || {};
    if (!socketOpen || !amigaOnline || document.hidden || (link.protocol || 0) < 7) {
      if (turnState) turnsReset();
      return;
    }
    if (turnsBusy) return;
    turnsBusy = true;
    const gen = turnsGen;
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), 8000);
    let state = null;
    try {
      const reply = await fetch(api("/api/turns"), { signal: stop.signal });
      state = reply.ok ? await reply.json() : null;
    } catch {
      state = null;
    } finally {
      clearTimeout(timer);
      turnsBusy = false;
    }
    if (gen !== turnsGen) return;
    if (state && state.busy) return;  // the line was taken: keep what is shown
    turnState = state;
    showTurns();
  }

  function showTurns() {
    const on = !!(turnState && turnState.supported);
    const button = $("agents");
    const chip = $("turn-chip");
    const menu = $("m-agents");
    button.hidden = !on;
    menu.hidden = !on;
    const off = on && turnState.hands_off;
    button.setAttribute("aria-pressed", String(off));
    menu.setAttribute("aria-checked", String(off));
    $("agents-label").textContent = t(off ? "agents_paused" : "agents_pause");
    $("m-agents-text").textContent = t(off ? "agents_paused" : "agents_pause");
    const turn = on && turnState.turn;
    chip.hidden = !turn;
    if (turn) {
      chip.textContent = t(turnState.waiting ? "turn_chip_line" : "turn_chip",
                           { name: turn.name, left: turn.left, n: turnState.waiting });
      chip.title = turn.why ? chip.textContent + ": " + turn.why : chip.textContent;
    }
  }

  async function agentsToggle() {
    const pause = !(turnState && turnState.hands_off);
    turnsGen++;
    try {
      const reply = await fetch(api("/api/turns"), { method: "POST", body: pause ? "off" : "on" });
      let data = null;
      try { data = await reply.json(); } catch { data = null; }
      if (!reply.ok || !data) throw new Error((data && data.error) || reply.statusText || String(reply.status));
      turnsGen++;
      turnState = data;
      showTurns();
      toast(t(pause ? "agents_paused_toast" : "agents_go_toast"));
    } catch (error) {
      toast(t("agents_failed", { error: error.message }), true);
    } finally {
      canvas.focus();
    }
  }
  $("agents").addEventListener("click", agentsToggle);
  $("m-agents").addEventListener("click", agentsToggle);
  setInterval(turnsPoll, 10000);
  document.addEventListener("visibilitychange", turnsPoll);

  // ---------------------------------------------------------------- clipboard

  async function clipGet() {
    try {
      const reply = await fetch(api("/api/clipboard"));
      const data = await reply.json();
      if (!reply.ok) throw new Error(data.error);
      if (!data.text) return toast(t("clip_empty"));
      await navigator.clipboard.writeText(data.text);
      toast(t("clip_got"));
    } catch (error) {
      toast(t("clip_failed", { error: error.message }), true);
    } finally {
      canvas.focus();
    }
  }

  async function clipPut() {
    try {
      const text = await navigator.clipboard.readText();
      if (!text) return toast(t("clip_empty"));
      const reply = await fetch(api("/api/clipboard"), { method: "POST", body: text });
      if (!reply.ok) throw new Error((await reply.json()).error);
      toast(t("clip_put_done"));
    } catch (error) {
      toast(t("clip_failed", { error: error.message }), true);
    } finally {
      canvas.focus();
    }
  }

  for (const el of document.querySelectorAll("[data-clip]")) {
    el.addEventListener("click", el.dataset.clip === "get" ? clipGet : clipPut);
  }

  $("file").addEventListener("change", () => {
    openSend($("file").files);
    $("file").value = "";
  });

  let dragDepth = 0;
  stage.addEventListener("dragenter", (event) => {
    if (![...event.dataTransfer.types].includes("Files")) return;
    dragDepth++;
    $("drop").classList.add("show");
  });
  stage.addEventListener("dragleave", () => {
    if (--dragDepth <= 0) { dragDepth = 0; $("drop").classList.remove("show"); }
  });
  stage.addEventListener("dragover", (event) => event.preventDefault());
  stage.addEventListener("drop", (event) => {
    event.preventDefault();
    dragDepth = 0;
    $("drop").classList.remove("show");
    openSend(event.dataTransfer.files);
  });

  // ---------------------------------------------------------------- start

  if (store.get("direct", "0") === "1") setDirect(true);
  if (store.get("panel", "1") === "0") setPanel(false);
  layout();
  canvas.focus();
  // Texts first: state messages before that would show their keys.
  UI.ready.then(() => {
    applyLanguage();
    paintColourMenus();
    paintGame();
    paintUpdate();
    showPaused(0);
    showState();
    connect();
  });
})();
