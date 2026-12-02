// Notices (#78): what ended or went wrong on an Amiga, as the system's own notification.
// Every Amigent page loads this. Notifications stay off until the user allows them once;
// meanwhile, and while the page has the focus, a notice is a toast and a line in the list.
(async () => {
  "use strict";
  const UI = window.amigentUI;
  const { t } = UI;
  await UI.ready;
  const token = new URLSearchParams(location.search).get("t") || "";
  const api = (path, extra = "") => `${path}?t=${encodeURIComponent(token)}${extra}`;
  const POLL_MS = 5000;
  const KINDS = ["job", "copy", "update", "restart", "disk", "guru", "memory", "offline", "agent"];
  const listeners = new Set();
  let last = null, enabled = false, list = [], unseen = 0;

  const supported = () => "Notification" in window && window.isSecureContext !== false;
  const permission = () => (supported() ? Notification.permission : "unsupported");
  const changed = () => listeners.forEach((fn) => fn());

  function title(n) {
    const kind = KINDS.includes(n.kind) ? t(`nt_ev_${n.kind}`) : n.kind;
    return `${n.name}: ${kind}`;
  }

  function show(n) {
    const away = document.visibilityState !== "visible" || !document.hasFocus();
    if (n.notify && enabled && away && permission() === "granted") {
      try {
        const note = new Notification(title(n), { body: n.text, tag: `amigent-${n.id}`,
          silent: !!n.silent, icon: "icon.png" });
        note.onclick = () => { window.focus(); note.close(); };
        return;
      } catch { /* some browsers want a service worker for this; the toast says it instead */ }
    }
    if (n.notify) UI.toast(`${title(n)} – ${n.text}`, ["guru", "disk", "offline", "memory"].includes(n.kind));
  }

  async function poll() {
    try {
      const reply = await fetch(api("/api/notices", last === null ? "" : `&after=${last}`));
      if (!reply.ok) return;
      const data = await reply.json();
      enabled = !!data.enabled;
      const first = last === null;
      last = data.last;
      if (!data.notices.length && !first) return;
      for (const n of data.notices) {
        if (list.some((x) => x.id === n.id)) continue;
        list.push(n);
        if (!first) { unseen++; show(n); }
      }
      list = list.slice(-50);
      changed();
    } catch { /* the PC side is gone; the page says so elsewhere */ }
  }

  // Asks the browser once, from a click; off again with set(false).
  async function set(on) {
    if (on && supported() && Notification.permission === "default") {
      try { await Notification.requestPermission(); } catch { /* an old browser: callback style only */ }
    }
    const wanted = on && permission() === "granted";
    try {
      const reply = await fetch(api("/api/dashboard"), { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ notify: wanted }) });
      if (reply.ok) enabled = !!(await reply.json()).notify;
    } catch { /* stays as it was */ }
    changed();
    return enabled;
  }

  window.amigentNotices = {
    KINDS,
    get list() { return list.slice().reverse(); },
    get enabled() { return enabled; },
    get unseen() { return unseen; },
    seen() { unseen = 0; changed(); },
    permission, set, title,
    onChange(fn) { listeners.add(fn); },
  };
  await poll();
  setInterval(poll, POLL_MS);
})();
