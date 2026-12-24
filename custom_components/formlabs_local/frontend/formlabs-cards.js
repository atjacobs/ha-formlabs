/*
 * Formlabs (Local) cards for Home Assistant.
 *
 *   type: custom:formlabs-print-card   current job, camera, materials
 *   type: custom:formlabs-jobs-card    queue, history and archive with print buttons
 *
 * Bundled with the formlabs_local integration, which registers this file as a
 * dashboard resource. No build step, no dependencies.
 */
const DOMAIN = "formlabs_local";
const VERSION = "0.5.0";
// Home Assistant's /api/file_upload takes up to 100 MB; bigger files use the integration's own upload.
const FILE_UPLOAD_MAX = 100 * 1024 * 1024;

const ACTIVE = new Set(["preparing", "preheating", "preprint", "printing", "pausing", "paused", "aborting"]);
const STATE_COLORS = {
  printing: "var(--info-color, #039be5)", preprint: "var(--info-color, #039be5)",
  preparing: "var(--info-color, #039be5)", preheating: "var(--info-color, #039be5)",
  paused: "var(--warning-color, #ffa600)", pausing: "var(--warning-color, #ffa600)",
  aborting: "var(--warning-color, #ffa600)", finished: "var(--success-color, #43a047)",
  ready: "var(--success-color, #43a047)", error: "var(--error-color, #db4437)",
  offline: "var(--disabled-text-color, #9e9e9e)",
};
const ACTIVITY = {
  heating: { icon: "mdi:fire", color: "var(--state-climate-heat-color, #ff8100)", label: "Heating" },
  mixing: { icon: "mdi:rotate-right", color: "var(--info-color, #039be5)", label: "Mixing" },
  dispensing: { icon: "mdi:water", color: "var(--info-color, #039be5)", label: "Filling" },
  sleeping: { icon: "mdi:sleep", color: "var(--secondary-text-color, #727272)", label: "Asleep" },
};
const RESULT_COLORS = {
  finished: "var(--success-color, #43a047)", canceled: "var(--secondary-text-color, #727272)",
  failed: "var(--error-color, #db4437)",
};

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function fmtDuration(seconds) {
  if (seconds == null || isNaN(seconds)) return "";
  seconds = Math.max(0, Math.round(seconds));
  if (seconds > 0 && seconds < 60) return "<1m";
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  if (h && m === 60) return `${h + 1}h`;
  return h ? `${h}h ${m}m` : `${m}m`;
}

function fmtTime(hass, iso, withDate = true) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const lang = hass?.locale?.language || navigator.language;
  const sameDay = new Date().toDateString() === d.toDateString();
  const opts = withDate && !sameDay
    ? { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }
    : { hour: "numeric", minute: "2-digit" };
  return d.toLocaleString(lang, opts);
}

function stateLabel(hass, entityId, state) {
  const obj = hass.states[entityId];
  if (obj && hass.formatEntityState) {
    try { return hass.formatEntityState(obj); } catch (e) { /* older frontend */ }
  }
  return String(state || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

function toast(el, message) {
  el.dispatchEvent(new CustomEvent("hass-notification", { detail: { message }, bubbles: true, composed: true }));
}

function moreInfo(el, entityId) {
  if (!entityId) return;
  el.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
}

/** entity ids of one Formlabs device, keyed by translation_key */
function deviceEntities(hass, deviceId) {
  const out = {};
  if (!hass || !deviceId) return out;
  for (const [entityId, entry] of Object.entries(hass.entities || {})) {
    if (entry.device_id === deviceId && entry.platform === DOMAIN && entry.translation_key) {
      out[entry.translation_key] = entityId;
    }
  }
  return out;
}

function allFormlabsDevices(hass) {
  const out = [];
  for (const entry of Object.values(hass?.entities || {})) {
    if (entry.platform === DOMAIN && entry.device_id && !out.includes(entry.device_id)) out.push(entry.device_id);
  }
  return out;
}

function firstFormlabsDevice(hass) {
  for (const entry of Object.values(hass?.entities || {})) {
    if (entry.platform === DOMAIN && entry.device_id) return entry.device_id;
  }
  return undefined;
}

const signedCache = new Map();
async function signPath(hass, path) {
  if (!path) return null;
  const hit = signedCache.get(path);
  if (hit && hit.expires > Date.now()) return hit.url;
  try {
    const res = await hass.callWS({ type: "auth/sign_path", path, expires: 3600 });
    signedCache.set(path, { url: res.path, expires: Date.now() + 3000 * 1000 });
    return res.path;
  } catch (e) {
    return null;
  }
}

const SHARED_CSS = `
  :host { display: block; }
  ha-card { overflow: hidden; }
  .header { display: flex; align-items: center; gap: 8px; padding: 12px 16px 8px; }
  .header .title { font-size: 1.15em; font-weight: 500; flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
  .chip { display: inline-flex; align-items: center; gap: 4px; border-radius: 12px; padding: 2px 10px; font-size: 0.8em; font-weight: 500; color: #fff; white-space: nowrap; }
  .muted { color: var(--secondary-text-color); }
  .small { font-size: 0.85em; }
  button.icon { background: none; border: none; color: var(--secondary-text-color); cursor: pointer; padding: 6px; border-radius: 50%; line-height: 0; }
  button.icon:hover { background: var(--secondary-background-color); color: var(--primary-text-color); }
  button.icon[disabled] { opacity: 0.4; cursor: default; }
  button.icon.primary { color: var(--primary-color); }
  button.text { background: none; border: 1px solid var(--divider-color); color: var(--primary-text-color); border-radius: 16px; padding: 4px 12px; cursor: pointer; font: inherit; font-size: 0.85em; display: inline-flex; align-items: center; gap: 4px; }
  button.text.active { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  ha-icon { --mdc-icon-size: 20px; }
  .bar { height: 8px; border-radius: 4px; background: var(--secondary-background-color, #eee); overflow: hidden; }
  .bar > div { height: 100%; background: var(--primary-color); border-radius: 4px; transition: width 1s; }
  .banner { margin: 0 16px 8px; padding: 8px 12px; border-radius: 8px; background: rgba(219, 68, 55, 0.12); color: var(--error-color, #db4437); display: flex; gap: 8px; align-items: flex-start; }
  .empty { padding: 24px 16px; text-align: center; color: var(--secondary-text-color); }
`;

/* ------------------------------------------------------------------------- */
/* Current job card                                                          */
/* ------------------------------------------------------------------------- */
class FormlabsPrintCard extends HTMLElement {
  static getConfigElement() { return document.createElement("formlabs-print-card-editor"); }

  static getStubConfig(hass) { return { device_id: firstFormlabsDevice(hass) }; }

  setConfig(config) {
    this._config = { show_camera: true, show_materials: true, default_view: "auto", camera_refresh: 10, ...config };
    this._view = null;
    this._mediaKey = null;
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() { return 6; }

  getGridOptions() { return { columns: 12, min_columns: 6, rows: "auto" }; }

  connectedCallback() {
    this._timer = setInterval(() => this._refreshSnapshot(), 1000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    // Stop an MJPEG stream when the card goes away.
    const img = this.shadowRoot?.querySelector(".media img");
    if (img) img.src = "";
    this._mediaKey = null;
  }

  _ensureSkeleton() {
    if (this._root) return;
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${SHARED_CSS}
        .media { position: relative; background: var(--secondary-background-color, #f2f2f2); display: flex; align-items: center; justify-content: center; aspect-ratio: 4 / 3; max-height: 420px; overflow: hidden; }
        .media img { width: 100%; height: 100%; object-fit: contain; display: block; }
        .media .placeholder { color: var(--secondary-text-color); display: flex; flex-direction: column; align-items: center; gap: 8px; }
        .media .placeholder ha-icon { --mdc-icon-size: 48px; opacity: 0.5; }
        .views { position: absolute; bottom: 8px; right: 8px; display: flex; gap: 4px; }
        .views button.text { background: rgba(0,0,0,0.55); color: #fff; border-color: transparent; }
        .views button.text.active { background: var(--primary-color); }
        .body { padding: 12px 16px 16px; display: flex; flex-direction: column; gap: 10px; }
        .job { display: flex; align-items: baseline; gap: 8px; }
        .job .name { font-weight: 500; flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
        .job .pct { font-weight: 500; font-variant-numeric: tabular-nums; }
        .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(90px, 1fr)); gap: 8px; }
        .stat { cursor: pointer; }
        .stat .label { font-size: 0.75em; color: var(--secondary-text-color); text-transform: uppercase; letter-spacing: 0.03em; }
        .stat .value { font-variant-numeric: tabular-nums; }
        .materials { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 16px; border-top: 1px solid var(--divider-color); padding-top: 10px; }
        .mat { cursor: pointer; min-width: 0; }
        .mat .value { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .mat .bar { height: 4px; margin-top: 4px; }
      </style>
      <ha-card>
        <div class="header"></div>
        <div class="banner-slot"></div>
        <div class="media"></div>
        <div class="body"></div>
      </ha-card>`;
    this._root = root;
    root.addEventListener("click", (ev) => this._onClick(ev));
  }

  async _onClick(ev) {
    const action = ev.target.closest("[data-action=preheat]");
    if (action) {
      const entityId = deviceEntities(this._hass, this._config.device_id || firstFormlabsDevice(this._hass)).preheat;
      try {
        await this._hass.callService("button", "press", { entity_id: entityId });
        toast(this, "Preheating");
      } catch (err) {
        toast(this, err.message || String(err));
      }
      return;
    }
    const target = ev.target.closest("[data-view],[data-more]");
    if (!target) return;
    if (target.dataset.view) {
      this._view = target.dataset.view;
      this._render();
    } else if (target.dataset.more) {
      moreInfo(this, target.dataset.more);
    }
  }

  _views(e) {
    const views = [];
    const thumb = e.job_thumbnail && this._hass.states[e.job_thumbnail];
    if (thumb && thumb.state !== "unavailable") views.push("model");
    const cam = this._config.show_camera && e.camera && this._hass.states[e.camera];
    if (cam && cam.state !== "unavailable") views.push("camera", "live");
    return views;
  }

  _render() {
    if (!this._hass || !this._config) return;
    this._ensureSkeleton();
    const hass = this._hass;
    const deviceId = this._config.device_id || firstFormlabsDevice(hass);
    const e = deviceEntities(hass, deviceId);
    const root = this._root;
    if (!e.status) {
      root.querySelector(".header").innerHTML = `<div class="title">Formlabs</div>`;
      root.querySelector(".body").innerHTML = `<div class="empty">Choose a Formlabs printer in the card settings.</div>`;
      return;
    }
    const st = (k) => (e[k] ? hass.states[e[k]] : undefined);
    const status = st("status");
    const state = status?.state;
    const active = ACTIVE.has(state);
    const device = hass.devices?.[deviceId];
    const title = this._config.title || device?.name_by_user || device?.name || "Formlabs";

    // header
    const color = STATE_COLORS[state] || "var(--secondary-text-color)";
    const activity = (status?.attributes?.activity || []).filter((a) => a !== "heating" || !e.heating);
    if (e.heating && st("heating")?.state === "on") activity.unshift("heating");
    const activityChips = activity.map((a) => {
      const look = ACTIVITY[a] || { icon: "mdi:information-outline", color: "var(--secondary-text-color)", label: a };
      return `<span class="chip" style="background:${look.color}" title="${esc(look.label)}" data-more="${esc(a === "heating" && e.heating ? e.heating : e.status)}"><ha-icon icon="${look.icon}" style="--mdc-icon-size:14px"></ha-icon>${esc(look.label)}</span>`;
    }).join("");
    const canPreheat = e.preheat && hass.states[e.preheat]?.state !== "unavailable" && !activity.includes("heating");
    const preheatBtn = canPreheat && this._config.show_preheat !== false
      ? `<button class="icon" title="Preheat resin" data-action="preheat"><ha-icon icon="mdi:fire"></ha-icon></button>` : "";
    root.querySelector(".header").innerHTML = `
      <div class="title" data-more="${esc(e.status)}">${esc(title)}</div>${preheatBtn}${activityChips}
      <span class="chip" style="background:${color}" data-more="${esc(e.status)}">${esc(stateLabel(hass, e.status, state))}</span>`;

    // problems
    const problem = st("problem");
    const issues = problem?.attributes?.issues || status?.attributes?.issues || [];
    root.querySelector(".banner-slot").innerHTML = problem?.state === "on" || state === "error"
      ? `<div class="banner" data-more="${esc(e.problem)}"><ha-icon icon="mdi:alert-circle"></ha-icon><div>${
        issues.length ? issues.map(esc).join("<br>") : "The printer reports a problem."}</div></div>` : "";

    // media
    const views = this._views(e);
    let view = this._view;
    if (!views.includes(view)) {
      const pref = this._config.default_view;
      view = views.includes(pref) ? pref : (active && views.includes("camera") ? "camera" : views[0]);
    }
    this._renderMedia(e, views, view);

    // body
    const job = st("job_name");
    const last = st("last_print");
    const pct = st("progress");
    const pctVal = pct && !isNaN(parseFloat(pct.state)) ? parseFloat(pct.state) : null;
    const remaining = st("time_remaining");
    const end = st("end_time");
    const layer = st("current_layer");
    const layers = st("total_layers");
    const start = st("start_time");
    let body = "";
    if (active || (job && job.state && !["unknown", "unavailable"].includes(job.state))) {
      const name = job && !["unknown", "unavailable"].includes(job.state) ? job.state : "Print";
      const stats = [];
      if (remaining && !isNaN(parseFloat(remaining.state))) stats.push(["Remaining", parseFloat(remaining.state) < 1 && ACTIVE.has(state) ? "<1m" : fmtDuration(parseFloat(remaining.state) * 60), e.time_remaining]);
      if (end && end.state && !["unknown", "unavailable"].includes(end.state)) stats.push(["Done at", fmtTime(hass, end.state), e.end_time]);
      if (layer && !isNaN(parseInt(layer.state))) {
        const total = layers && !isNaN(parseInt(layers.state)) ? ` / ${layers.state}` : "";
        stats.push(["Layer", `${layer.state}${total}`, e.current_layer]);
      } else if (layers && !isNaN(parseInt(layers.state))) {
        stats.push(["Layers", layers.state, e.total_layers]);
      }
      if (start && start.state && !["unknown", "unavailable"].includes(start.state)) stats.push(["Started", fmtTime(hass, start.state), e.start_time]);
      body += `
        <div class="job"><span class="name" data-more="${esc(e.job_name)}">${esc(name)}</span>
          ${pctVal != null ? `<span class="pct">${Math.round(pctVal)}%</span>` : ""}</div>
        ${pctVal != null ? `<div class="bar" data-more="${esc(e.progress)}"><div style="width:${pctVal}%"></div></div>` : ""}
        ${stats.length ? `<div class="stats">${stats.map(([l, v, id]) => `<div class="stat" data-more="${esc(id)}"><div class="label">${l}</div><div class="value">${esc(v)}</div></div>`).join("")}</div>` : ""}`;
    } else if (last && !["unknown", "unavailable"].includes(last.state)) {
      const a = last.attributes || {};
      const color2 = RESULT_COLORS[a.result] || "var(--secondary-text-color)";
      body += `<div class="job"><span class="muted small">Last print</span></div>
        <div class="job"><span class="name" data-more="${esc(e.last_print)}">${esc(last.state)}</span>
          ${a.result ? `<span class="chip" style="background:${color2}">${esc(a.result)}</span>` : ""}</div>
        <div class="muted small">${esc(fmtTime(hass, a.ended))}${a.started && a.ended ? ` · ${fmtDuration((new Date(a.ended) - new Date(a.started)) / 1000)}` : ""}</div>`;
    } else {
      body += `<div class="muted">No print running.</div>`;
    }
    if (this._config.show_materials) {
      const tank = st("tank_material");
      const cart = st("cartridge_material");
      const remainingMl = st("cartridge_remaining");
      const mats = [];
      if (tank) mats.push(`<div class="mat" data-more="${esc(e.tank_material)}"><div class="label muted small">Tank</div><div class="value">${esc(tank.state === "unknown" ? "None" : tank.state)}</div></div>`);
      if (cart) {
        const pctCart = remainingMl?.attributes?.percent;
        const ml = remainingMl && !isNaN(parseFloat(remainingMl.state)) ? ` · ${Math.round(parseFloat(remainingMl.state))} mL` : "";
        mats.push(`<div class="mat" data-more="${esc(e.cartridge_remaining || e.cartridge_material)}"><div class="label muted small">Cartridge</div>
          <div class="value">${esc(cart.state === "unknown" ? "None" : cart.state)}${ml}</div>
          ${pctCart != null ? `<div class="bar"><div style="width:${pctCart}%"></div></div>` : ""}</div>`);
      }
      if (mats.length) body += `<div class="materials">${mats.join("")}</div>`;
    }
    root.querySelector(".body").innerHTML = body;
  }

  _renderMedia(e, views, view) {
    const media = this._root.querySelector(".media");
    const hass = this._hass;
    let src = null;
    if (view === "model") {
      src = hass.states[e.job_thumbnail]?.attributes?.entity_picture;
    } else if (view === "camera") {
      src = hass.states[e.camera]?.attributes?.entity_picture;
    } else if (view === "live") {
      const token = hass.states[e.camera]?.attributes?.access_token;
      src = token ? `/api/camera_proxy_stream/${e.camera}?token=${token}` : null;
    }
    // Snapshot URLs carry a token that rotates; only rebuild the <img> when the view changes
    // (or the model image changes) so a live stream is not restarted on every state update.
    const key = `${view}|${view === "model" ? src : ""}|${views.join(",")}`;
    if (key === this._mediaKey) {
      this._cameraSrc = view === "camera" ? src : null;
      return;
    }
    this._mediaKey = key;
    this._cameraSrc = view === "camera" ? src : null;
    this._lastSnapshot = Date.now();
    if (!views.length) {
      media.style.display = "none";
      media.innerHTML = "";
      return;
    }
    media.style.display = "";
    const labels = { model: "Model", camera: "Camera", live: "Live" };
    const buttons = views.length > 1
      ? `<div class="views">${views.map((v) => `<button class="text ${v === view ? "active" : ""}" data-view="${v}">${labels[v]}</button>`).join("")}</div>`
      : "";
    media.innerHTML = src
      ? `<img alt="" src="${esc(src)}">${buttons}`
      : `<div class="placeholder"><ha-icon icon="mdi:printer-3d"></ha-icon></div>${buttons}`;
  }

  _refreshSnapshot() {
    if (!this._cameraSrc || !this._root) return;
    const every = Math.max(2, Number(this._config.camera_refresh) || 10) * 1000;
    if (Date.now() - (this._lastSnapshot || 0) < every) return;
    this._lastSnapshot = Date.now();
    const img = this._root.querySelector(".media img");
    if (!img) return;
    const sep = this._cameraSrc.includes("?") ? "&" : "?";
    const next = new Image();
    next.onload = () => { img.src = next.src; };
    next.src = `${this._cameraSrc}${sep}_t=${Date.now()}`;
  }
}

/* ------------------------------------------------------------------------- */
/* Queue / active / history card, for one printer or several                 */
/* ------------------------------------------------------------------------- */
const TAB_NAMES = { queue: "Queue", active: "Active", history: "History", archive: "Archive" };

class FormlabsJobsCard extends HTMLElement {
  static getConfigElement() { return document.createElement("formlabs-jobs-card-editor"); }

  static getStubConfig(hass) {
    const all = allFormlabsDevices(hass);
    return all.length > 1 ? { device_ids: all } : { device_ids: all.slice(0, 1) };
  }

  setConfig(config) {
    const tabs = config.tabs || ["queue", "active", "history", "archive"];
    this._config = { max_items: 25, confirm: true, ...config, tabs };
    this._tab = this._tab && tabs.includes(this._tab) ? this._tab
      : (config.default_tab && tabs.includes(config.default_tab) ? config.default_tab : tabs[0]);
    this._resubscribe();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._resubscribe();
  }

  getCardSize() { return 6; }

  getGridOptions() { return { columns: 12, min_columns: 6, rows: "auto" }; }

  connectedCallback() { this._resubscribe(); }

  disconnectedCallback() { this._unsubscribe(); }

  /** Configured printers: device_ids (list), device_id (older configs), or every Formlabs printer. */
  _deviceIds() {
    const c = this._config || {};
    let ids = c.device_ids?.length ? c.device_ids : (c.device_id ? [c.device_id] : allFormlabsDevices(this._hass));
    return [...new Set(ids.filter(Boolean))];
  }

  _unsubscribe() {
    for (const unsub of this._unsubs || []) unsub.then((u) => u()).catch(() => {});
    this._unsubs = [];
    this._subKey = null;
  }

  _resubscribe() {
    if (!this._hass || !this._config || !this.isConnected) return;
    const ids = this._deviceIds();
    const key = ids.join(",");
    if (this._subKey === key) return;
    this._unsubscribe();
    this._subKey = key;
    this._errors = {};
    this._data = {};
    if (!ids.length) { this._render(); return; }
    this._unsubs = ids.map((deviceId) => {
      const sub = this._hass.connection.subscribeMessage(
        (data) => { this._data[deviceId] = data; this._sign().then(() => this._render()); },
        { type: `${DOMAIN}/subscribe_jobs`, device_id: deviceId },
      );
      sub.catch((err) => { this._errors[deviceId] = err.message || String(err); this._render(); });
      return sub;
    });
  }

  /** Printers that have answered, in configured order. */
  _printers() { return this._deviceIds().map((id) => this._data?.[id]).filter(Boolean); }

  /** Where Print sends jobs, and whose queue/archive is shown. */
  _target() {
    const printers = this._printers();
    if (!printers.length) return null;
    const chosen = printers.find((p) => p.device_id === this._targetId);
    if (chosen) return chosen;
    // Default: the first printer that is ready, else the first one.
    return printers.find((p) => p.state === "ready" && !p.pending) || printers[0];
  }

  async _sign() {
    const items = [];
    for (const d of this._printers()) {
      items.push(...d.queue, ...d.archive, ...d.history);
      if (d.current) items.push(d.current);
      if (d.pending) items.push(d.pending);
    }
    this._signed = this._signed || {};
    await Promise.all(items.filter((i) => i.thumbnail && !this._signed[i.thumbnail]).map(async (i) => {
      this._signed[i.thumbnail] = await signPath(this._hass, i.thumbnail);
    }));
  }

  _ensureSkeleton() {
    if (this._root) return;
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${SHARED_CSS}
        .tabs { display: flex; gap: 4px; padding: 0 12px 8px; align-items: center; flex-wrap: wrap; }
        .tabs .spacer { flex: 1; }
        .target { display: flex; align-items: center; gap: 8px; padding: 0 16px 8px; font-size: 0.9em; }
        .target select { flex: 1; min-width: 0; font: inherit; padding: 4px 8px; border-radius: 8px; border: 1px solid var(--divider-color);
          background: var(--card-background-color, #fff); color: var(--primary-text-color); }
        .list { display: flex; flex-direction: column; }
        .row { display: flex; gap: 12px; align-items: center; padding: 8px 16px; border-top: 1px solid var(--divider-color); }
        .row.current { background: rgba(3, 155, 229, 0.06); }
        .thumb { width: 56px; height: 56px; flex: none; border-radius: 8px; background: var(--secondary-background-color, #f2f2f2); display: flex; align-items: center; justify-content: center; overflow: hidden; }
        .thumb img { width: 100%; height: 100%; object-fit: contain; }
        .thumb ha-icon { opacity: 0.4; }
        .info { flex: 1; min-width: 0; }
        .info .name { font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .info .meta { font-size: 0.85em; color: var(--secondary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .info .warn { font-size: 0.85em; color: var(--warning-color, #ffa600); }
        .actions { display: flex; flex: none; }
        .bar { height: 4px; margin-top: 4px; }
        .busy { opacity: 0.5; pointer-events: none; }
        input[type=file] { display: none; }
        .note { padding: 8px 16px; font-size: 0.85em; color: var(--secondary-text-color); }
        .error { color: var(--error-color, #db4437); }
      </style>
      <ha-card>
        <div class="header"></div>
        <div class="target-slot"></div>
        <div class="tabs"></div>
        <div class="content"></div>
        <input type="file" accept=".form">
      </ha-card>`;
    this._root = root;
    root.addEventListener("click", (ev) => this._onClick(ev));
    root.addEventListener("change", (ev) => {
      if (ev.target.matches("select[data-target]")) { this._targetId = ev.target.value; this._render(); }
    });
    root.querySelector("input[type=file]").addEventListener("change", (ev) => this._upload(ev.target));
    // A signed thumbnail link can go stale (e.g. across a Home Assistant restart): sign again, once.
    root.addEventListener("error", (ev) => {
      const img = ev.target;
      if (img?.tagName !== "IMG" || !img.dataset.path) return;
      const path = img.dataset.path;
      this._retried = this._retried || new Set();
      if (this._retried.has(path)) return;
      this._retried.add(path);
      signedCache.delete(path);
      delete this._signed[path];
      this._sign().then(() => this._render());
    }, true);
  }

  _active() {
    const out = [];
    for (const d of this._printers()) {
      if (d.current) out.push({ ...d.current, _printer: d, _kind: "current" });
      if (d.pending && !d.current) out.push({ ...d.pending, _printer: d, _kind: "pending" });
    }
    return out;
  }

  _history() {
    const out = [];
    for (const d of this._printers()) for (const j of d.history) out.push({ ...j, _printer: d });
    out.sort((a, b) => String(b.ended || b.started).localeCompare(String(a.ended || a.started)));
    return out;
  }

  _render() {
    if (!this._hass || !this._config) return;
    this._ensureSkeleton();
    const root = this._root;
    const printers = this._printers();
    const multi = this._deviceIds().length > 1;
    const target = this._target();
    const title = this._config.title ?? (multi || !target ? "Formlabs jobs" : `${target.printer} jobs`);
    root.querySelector(".header").innerHTML = `<div class="title">${esc(title)}</div>`;

    // printer picker
    const slot = root.querySelector(".target-slot");
    if (multi && printers.length > 1 && !["history"].includes(this._tab)) {
      const opts = printers.map((p) => {
        const bits = [p.printer, String(p.state || "").replace(/_/g, " "), p.tank_material].filter(Boolean);
        if (p.pending) bits.push("job waiting");
        return `<option value="${esc(p.device_id)}" ${p.device_id === target?.device_id ? "selected" : ""}>${esc(bits.join(" · "))}</option>`;
      }).join("");
      const current = slot.querySelector("select");
      // Don't rebuild while the user has the list open.
      if (!current || current !== root.activeElement) {
        slot.innerHTML = `<div class="target"><span class="muted">Send to</span><select data-target>${opts}</select></div>`;
      }
    } else {
      slot.innerHTML = "";
    }

    const active = this._active();
    const history = this._history();
    const counts = target ? { queue: target.queue.length, archive: target.archive.length, active: active.length, history: history.length } : {};
    const canUpload = !!target && ["queue", "archive"].includes(this._tab);
    root.querySelector(".tabs").innerHTML = this._config.tabs.map((t) =>
      `<button class="text ${t === this._tab ? "active" : ""}" data-tab="${t}">${TAB_NAMES[t] || t}${counts[t] != null ? ` (${counts[t]})` : ""}</button>`).join("")
      + `<span class="spacer"></span>`
      + (canUpload ? `<button class="icon primary" data-action="upload" title="Upload a .form file"><ha-icon icon="mdi:upload"></ha-icon></button>` : "")
      + (target ? `<button class="icon" data-action="refresh" title="Refresh"><ha-icon icon="mdi:refresh"></ha-icon></button>` : "");

    const content = root.querySelector(".content");
    const errors = Object.values(this._errors || {});
    if (!this._deviceIds().length) { content.innerHTML = `<div class="empty">Choose a Formlabs printer in the card settings.</div>`; return; }
    if (!printers.length) { content.innerHTML = errors.length ? `<div class="empty error">${esc(errors[0])}</div>` : `<div class="empty">Loading…</div>`; return; }
    let html = errors.map((e) => `<div class="note error">${esc(e)}</div>`).join("");
    if (target.library_error && ["queue", "archive", "history"].includes(this._tab)) html += `<div class="note error">${esc(target.library_error)}</div>`;
    if (this._tab === "queue") {
      html += this._fileRows(target, target.queue, "queue", "The queue is empty. Upload a .form file or drop one in the jobs folder's queue.");
    } else if (this._tab === "archive") {
      html += this._fileRows(target, target.archive, "archive", "Nothing archived yet. Printed files land here.");
    } else if (this._tab === "active") {
      html += this._activeRows(active, multi);
    } else {
      html += this._historyRows(history, multi);
    }
    content.innerHTML = html;
  }

  _thumb(item) {
    const url = item.thumbnail && this._signed?.[item.thumbnail];
    return `<div class="thumb">${url ? `<img loading="lazy" alt="" data-path="${esc(item.thumbnail)}" src="${esc(url)}">` : `<ha-icon icon="mdi:cube-outline"></ha-icon>`}</div>`;
  }

  _fileRows(target, files, folder, emptyText) {
    if (!files.length) return `<div class="empty">${emptyText}</div>`;
    return `<div class="list">${files.slice(0, this._config.max_items).map((f, index) => {
      const m = f.meta || {};
      const bits = [];
      if (m.error) bits.push(`<span class="error">${esc(m.error)}</span>`);
      if (f.material) bits.push(esc(f.material));
      if (m.print_time_s) bits.push(fmtDuration(m.print_time_s));
      if (m.layer_count) bits.push(`${m.layer_count} layers`);
      if (m.volume_ml) bits.push(`${m.volume_ml.toFixed(1)} mL`);
      if (!f.meta) bits.push("analyzing…");
      const when = fmtTime(this._hass, new Date(f.modified * 1000).toISOString());
      const mismatch = m.material_code && target.tank_material_code && m.material_code !== target.tank_material_code
        ? `<div class="warn">${esc(target.printer)} has ${esc(target.tank_material)} in the tank</div>` : "";
      const busy = this._busy === `${folder}/${f.name}` ? "busy" : "";
      return `<div class="row ${busy}">${this._thumb(f)}
        <div class="info"><div class="name" title="${esc(f.name)}">${folder === "queue" ? `${index + 1}. ` : ""}${esc(f.title)}</div>
          <div class="meta">${bits.join(" · ")}</div>${mismatch || `<div class="meta">${esc(when)}</div>`}</div>
        <div class="actions">
          <button class="icon primary" title="${target.can_print ? `Print on ${esc(target.printer)}` : "Printing needs PreFormServer"}" data-action="print" data-folder="${folder}" data-name="${esc(f.name)}" ${target.can_print ? "" : "disabled"}><ha-icon icon="mdi:printer-3d"></ha-icon></button>
          ${folder === "archive"
            ? `<button class="icon" title="Move to queue" data-action="move" data-folder="archive" data-to="queue" data-name="${esc(f.name)}"><ha-icon icon="mdi:tray-arrow-up"></ha-icon></button>`
            : ""}
          <button class="icon" title="Delete" data-action="delete" data-folder="${folder}" data-name="${esc(f.name)}"><ha-icon icon="mdi:delete-outline"></ha-icon></button>
        </div></div>`;
    }).join("")}</div>`;
  }

  _activeRows(active, multi) {
    if (!active.length) return `<div class="empty">Nothing printing. Jobs show up here from the moment they are sent.</div>`;
    return `<div class="list">${active.map((j) => {
      const who = multi ? `${esc(j._printer.printer)} · ` : "";
      if (j._kind === "pending") {
        const heating = (j._printer.activity || []).includes("heating") ? " · heating" : "";
        return `<div class="row current">${this._thumb(j)}
          <div class="info"><div class="name">${esc(j.name)}</div>
            <div class="meta">${who}<span class="chip" style="background:${STATE_COLORS.paused}">sent</span>
              waiting to start${heating} · ${esc(fmtTime(this._hass, j.sent))}</div>
            <div class="meta">Confirm on the printer's screen if it asks.</div></div></div>`;
      }
      const pct = j.progress != null ? Math.round(j.progress) : null;
      const color = STATE_COLORS[j.state] || STATE_COLORS.printing;
      const left = j.remaining_s ? ` · ${fmtDuration(j.remaining_s)} left` : "";
      const layers = j.current_layer != null && j.total_layers ? ` · layer ${j.current_layer}/${j.total_layers}` : "";
      return `<div class="row current">${this._thumb(j)}
        <div class="info"><div class="name">${esc(j.name)}</div>
          <div class="meta">${who}<span class="chip" style="background:${color}">${esc(String(j.state || "printing").replace(/_/g, " "))}</span>
            ${pct != null ? ` ${pct}%` : ""}${left}${layers}</div>
          ${pct != null ? `<div class="bar"><div style="width:${pct}%"></div></div>` : ""}</div></div>`;
    }).join("")}</div>`;
  }

  _historyRows(history, multi) {
    if (!history.length) return `<div class="empty">No finished prints yet. Prints are recorded from when the integration was set up.</div>`;
    const target = this._target();
    return `<div class="list">${history.slice(0, this._config.max_items).map((j) => {
      const color = RESULT_COLORS[j.result] || "var(--secondary-text-color)";
      const dur = j.started && j.ended ? fmtDuration((new Date(j.ended) - new Date(j.started)) / 1000) : "";
      const bits = [multi ? j._printer.printer : null, fmtTime(this._hass, j.ended || j.started), dur, j.material].filter(Boolean).map(esc);
      const busy = this._busy === `history/${j.id}` ? "busy" : "";
      const where = multi && target ? ` on ${target.printer}` : "";
      return `<div class="row ${busy}">${this._thumb(j)}
        <div class="info"><div class="name">${esc(j.name)}</div>
          <div class="meta"><span class="chip" style="background:${color}">${esc(j.result || "?")}</span> ${bits.join(" · ")}</div>
          ${j.error ? `<div class="meta error">${esc(j.error)}</div>` : ""}</div>
        <div class="actions">
          <button class="icon primary" title="${j.can_reprint ? `Print again${esc(where)}` : (target && !target.can_print ? "Printing needs PreFormServer" : "The file for this print is no longer in the job library")}" data-action="reprint" data-id="${esc(j.id)}" data-device="${esc(j._printer.device_id)}" ${j.can_reprint ? "" : "disabled"}><ha-icon icon="mdi:printer-3d"></ha-icon></button>
          <button class="icon" title="Remove from history" data-action="forget" data-id="${esc(j.id)}" data-device="${esc(j._printer.device_id)}"><ha-icon icon="mdi:close"></ha-icon></button>
        </div></div>`;
    }).join("")}</div>`;
  }

  async _onClick(ev) {
    const tab = ev.target.closest("[data-tab]");
    if (tab) { this._tab = tab.dataset.tab; this._render(); return; }
    const btn = ev.target.closest("[data-action]");
    if (!btn || btn.disabled) return;
    const { action, folder, name, id, to, device } = btn.dataset;
    const target = this._target();
    if (!target) return;
    const call = async (service, data, deviceId, busyKey, confirmText) => {
      if (confirmText && this._config.confirm && !window.confirm(confirmText)) return false;
      this._busy = busyKey;
      this._render();
      try {
        await this._hass.callService(DOMAIN, service, { device_id: deviceId, ...data });
        return true;
      } catch (err) {
        toast(this, err.message || String(err));
        return false;
      } finally {
        this._busy = null;
        this._render();
      }
    };
    const mismatchNote = (materialCode) => (materialCode && target.tank_material_code && materialCode !== target.tank_material_code
      ? `\n\nHeads up: ${target.printer} has ${target.tank_material} in the tank.` : "");
    switch (action) {
      case "upload": this._root.querySelector("input[type=file]").click(); break;
      case "refresh": await call("refresh_queue", {}, target.device_id, null); break;
      case "print": {
        const file = [...target.queue, ...target.archive].find((f) => f.folder === folder && f.name === name);
        const title = name.replace(/\.form$/i, "");
        const ok = await call("print_job", { file: name, folder }, target.device_id, `${folder}/${name}`,
          `Print "${title}" on ${target.printer}?${mismatchNote(file?.meta?.material_code)}`);
        if (ok) { toast(this, `Sent to ${target.printer}`); this._tab = this._config.tabs.includes("active") ? "active" : this._tab; this._render(); }
        break;
      }
      case "delete": await call("delete_file", { file: name, folder }, target.device_id, `${folder}/${name}`, `Delete ${name}?`); break;
      case "move": await call("move_file", { file: name, folder, to }, target.device_id, `${folder}/${name}`); break;
      case "reprint": {
        const job = this._history().find((j) => j.id === id && j._printer.device_id === device);
        if (!job) break;
        // Same printer: reprint from its history. Another printer: print the same file there.
        const ok = device === target.device_id
          ? await call("reprint", { history_id: id }, device, `history/${id}`, `Print "${job.name}" again on ${target.printer}?${mismatchNote(job.material_code)}`)
          : await call("print_job", { file: job.file.name, folder: job.file.folder, job_name: job.name, keep_in_queue: true },
            target.device_id, `history/${id}`, `Print "${job.name}" on ${target.printer}?${mismatchNote(job.material_code)}`);
        if (ok) toast(this, `Sent to ${target.printer}`);
        break;
      }
      case "forget": await call("remove_history", { history_id: id }, device, `history/${id}`); break;
      default: break;
    }
  }

  async _upload(input) {
    const file = input.files && input.files[0];
    input.value = "";
    const target = this._target();
    if (!file || !target) return;
    if (!/\.form$/i.test(file.name)) { toast(this, "Choose a PreForm .form file"); return; }
    const folder = this._tab === "archive" ? "archive" : "queue";
    this._busy = "upload";
    toast(this, `Uploading ${file.name}…`);
    const failed = async (resp) => {
      let msg = `Upload failed (${resp.status})`;
      try { msg = (await resp.json()).message || msg; } catch (e) { /* not JSON */ }
      return new Error(msg);
    };
    try {
      let added;
      if (file.size <= FILE_UPLOAD_MAX) {
        // Home Assistant's own upload, then the integration moves the file into the job library.
        const form = new FormData();
        form.append("file", file);
        const resp = await this._hass.fetchWithAuth("/api/file_upload", { method: "POST", body: form });
        if (!resp.ok) throw await failed(resp);
        const { file_id: fileId } = await resp.json();
        added = await this._hass.callWS({ type: `${DOMAIN}/add_file`, file_id: fileId, folder, entry_id: target.entry_id });
      } else {
        const resp = await this._hass.fetchWithAuth(
          `/api/${DOMAIN}/${target.entry_id}/upload?folder=${folder}&name=${encodeURIComponent(file.name)}`,
          { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } },
        );
        if (!resp.ok) throw await failed(resp);
        added = await resp.json();
      }
      toast(this, `${added.name || file.name} added to the ${folder}`);
    } catch (err) {
      toast(this, err.message || String(err));
    } finally {
      this._busy = null;
      this._render();
    }
  }
}
/* ------------------------------------------------------------------------- */
/* Editors                                                                    */
/* ------------------------------------------------------------------------- */
class FormlabsEditorBase extends HTMLElement {
  setConfig(config) { this._config = config; this._renderForm(); }

  set hass(hass) { this._hass = hass; this._renderForm(); }

  _renderForm() {
    if (!this._hass || !this._config) return;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (s) => this.constructor.labels[s.name] || s.name;
      this._form.addEventListener("value-changed", (ev) => {
        this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: ev.detail.value }, bubbles: true, composed: true }));
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    this._form.schema = this.constructor.schema;
    this._form.data = this._config;
  }
}

class FormlabsPrintCardEditor extends FormlabsEditorBase {
  static schema = [
    { name: "device_id", required: true, selector: { device: { integration: DOMAIN } } },
    { name: "title", selector: { text: {} } },
    { name: "default_view", selector: { select: { mode: "dropdown", options: [
      { value: "auto", label: "Automatic (camera while printing)" }, { value: "model", label: "Model" },
      { value: "camera", label: "Camera snapshots" }, { value: "live", label: "Live camera" }] } } },
    { name: "camera_refresh", selector: { number: { min: 2, max: 120, unit_of_measurement: "s", mode: "box" } } },
    { name: "show_camera", selector: { boolean: {} } },
    { name: "show_materials", selector: { boolean: {} } },
    { name: "show_preheat", selector: { boolean: {} } },
  ];

  static labels = {
    device_id: "Printer", title: "Title", default_view: "Picture", camera_refresh: "Snapshot refresh",
    show_camera: "Show camera", show_materials: "Show materials", show_preheat: "Show preheat button",
  };
}

class FormlabsJobsCardEditor extends FormlabsEditorBase {
  static schema = [
    { name: "device_ids", selector: { device: { integration: DOMAIN, multiple: true } } },
    { name: "title", selector: { text: {} } },
    { name: "tabs", selector: { select: { multiple: true, options: [
      { value: "queue", label: "Queue" }, { value: "active", label: "Active" },
      { value: "history", label: "History" }, { value: "archive", label: "Archive" }] } } },
    { name: "max_items", selector: { number: { min: 1, max: 500, mode: "box" } } },
    { name: "confirm", selector: { boolean: {} } },
  ];

  static labels = { device_ids: "Printers (empty: all)", title: "Title", tabs: "Tabs", max_items: "Items per list", confirm: "Confirm before printing or deleting" };
}

const define = (name, cls) => { if (!customElements.get(name)) customElements.define(name, cls); };
define("formlabs-print-card", FormlabsPrintCard);
define("formlabs-jobs-card", FormlabsJobsCard);
define("formlabs-print-card-editor", FormlabsPrintCardEditor);
define("formlabs-jobs-card-editor", FormlabsJobsCardEditor);

window.customCards = window.customCards || [];
for (const card of [
  { type: "formlabs-print-card", name: "Formlabs print", description: "Current print with model thumbnail, camera, progress and materials." },
  { type: "formlabs-jobs-card", name: "Formlabs jobs", description: "Queue, active jobs, history and archive for one or more printers, with a choice of where to print." },
]) {
  if (!window.customCards.some((c) => c.type === card.type)) {
    window.customCards.push({ ...card, preview: true, documentationURL: "https://github.com/atjacobs/ha-formlabs" });
  }
}
console.info(`%c FORMLABS-CARDS %c ${VERSION} `, "color:#fff;background:#f37021;font-weight:700", "color:#f37021;background:#fff");
