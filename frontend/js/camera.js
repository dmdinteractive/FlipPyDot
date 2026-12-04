/**
 * camera.js — The Camera tab.
 *
 * Settings are rendered from the schema the server sends (/api/camera), so
 * adding a setting in camera.py needs no change here. Every edit is saved
 * immediately and the running mirror reads it on its next frame.
 *
 * While the tab is open it polls two live views: the raw camera image (with
 * the panel's crop marked) and a processed preview of what the panel would
 * show. Polling stops when you leave the tab, which lets the camera close.
 */

let CAM = {settings: {}, schema: [], defaults: {}};
let camPreview = null;
let camActive = false;
let camToken = 0;          // bumps on every enter, so stale poll loops exit
let camPreviewBusy = false;
let camSaveTimer = null;
let camPending = {};

async function camEnter() {
  if (camActive) return;
  camActive = true;
  if (!camPreview) {
    camPreview = new DotCanvas(document.getElementById("cam-preview"), {dot: 4, gap: 1});
    camPreview.blank?.();
  }
  const d = await get("/api/camera");
  if (d) {
    CAM = d;
    camRenderForm();
  }
  camScan();
  const tok = ++camToken;
  camLoop(tok);
  camSnapLoop(tok);
}

function camLeave() {
  camActive = false;
}

// ── settings form ─────────────────────────────────────────────────
function camRenderForm() {
  const host = document.getElementById("cam-form");
  if (!host) return;
  host.innerHTML = CAM.schema.map(sec => `
    <div class="sh-sm">${esc(sec.section.toUpperCase())}</div>
    <div class="cam-fields">${sec.params.map(camField).join("")}</div>`).join("");

  CAM.schema.forEach(sec => sec.params.forEach(p => {
    const inp = document.getElementById("camf-" + p.id);
    if (!inp) return;
    inp.addEventListener("input", () => {
      const v = p.type === "range" ? parseFloat(inp.value) : inp.value;
      const out = document.getElementById("camv-" + p.id);
      if (out) out.textContent = v;
      camSet({[p.id]: v});
    });
  }));
}

function camField(p) {
  const val = CAM.settings[p.id] ?? CAM.defaults[p.id];
  const help = p.help ? `<div class="ed-note cam-help">${esc(p.help)}</div>` : "";
  if (p.type === "select") {
    return `<div class="ff">
      <label class="fl">${esc(p.label.toUpperCase())}</label>
      <select class="fi" id="camf-${p.id}">${p.options.map(([v, l]) =>
        `<option value="${esc(v)}" ${String(v) === String(val) ? "selected" : ""}>${esc(l)}</option>`
      ).join("")}</select>${help}</div>`;
  }
  return `<div class="ff">
    <label class="fl">${esc(p.label.toUpperCase())}
      <span class="rv" id="camv-${p.id}">${val}</span></label>
    <input type="range" id="camf-${p.id}" min="${p.min}" max="${p.max}"
           step="${p.step}" value="${val}">${help}</div>`;
}

function camSet(changes) {
  Object.assign(CAM.settings, changes);
  Object.assign(camPending, changes);
  clearTimeout(camSaveTimer);
  camSaveTimer = setTimeout(async () => {
    const body = camPending;
    camPending = {};
    const r = await post("/api/camera/settings", body);
    if (r?.settings) CAM.settings = r.settings;
  }, 150);
}

async function camReset() {
  const r = await post("/api/camera/reset");
  if (r?.settings) {
    CAM.settings = r.settings;
    camRenderForm();
    camRenderDeviceInfo();
    toast("Camera settings reset", "ok");
  }
}

// ── devices ───────────────────────────────────────────────────────
let CAM_DEVICES = [];

async function camScan() {
  const sel = document.getElementById("cam-device");
  if (!sel) return;
  sel.innerHTML = "<option>Scanning…</option>";
  const d = await get("/api/camera/devices");
  CAM_DEVICES = d?.devices || [];
  const cur = CAM.settings.device ?? 0;

  const opts = CAM_DEVICES.map(dev =>
    `<option value="${dev.index}" ${dev.index === cur ? "selected" : ""}>
      ${dev.index} — ${esc(dev.name || "Camera")}</option>`);
  // Keep the saved device selectable even if it's unplugged right now.
  if (!CAM_DEVICES.some(dev => dev.index === cur)) {
    opts.unshift(`<option value="${cur}" selected>${cur} — not found</option>`);
  }
  sel.innerHTML = opts.join("");
  sel.onchange = () => {
    camSet({device: parseInt(sel.value, 10)});
    camRenderDeviceInfo();
  };
  camRenderDeviceInfo(d?.error);
}

function camRenderDeviceInfo(error) {
  const el = document.getElementById("cam-dev-info");
  if (!el) return;
  const dev = CAM_DEVICES.find(x => x.index === CAM.settings.device);
  const rows = [];
  if (dev) {
    if (dev.name)         rows.push(["NAME", dev.name]);
    if (dev.usb_location) rows.push(["USB LOCATION", dev.usb_location]);
    if (dev.vid_pid)      rows.push(["VID:PID", dev.vid_pid]);
    if (!dev.usb_location && dev.unique_id) rows.push(["ID", dev.unique_id]);
    if (dev.width)        rows.push(["NATIVE", dev.width + "×" + dev.height]);
  }
  el.innerHTML = rows.map(([k, v]) =>
    `<div><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join("")
    + (error ? `<div class="src-err">${esc(error)}</div>` : "")
    + (CAM_DEVICES.length > 1
      ? `<div class="ed-note cam-help">Names are matched to numbers by macOS order —
         check the camera image to confirm you picked the right one.</div>` : "");
}

// ── live views ────────────────────────────────────────────────────
async function camLoop(tok) {
  while (camActive && tok === camToken) {
    const t0 = Date.now();
    const d = await get("/api/camera/preview");
    if (!camActive || tok !== camToken) break;
    camShowStatus(d);
    if (d?.success) {
      camPreview.draw(d.bitmap);
    }
    const wait = d?.success ? 200 : 1500;
    await new Promise(r => setTimeout(r, Math.max(0, wait - (Date.now() - t0))));
  }
}

function camSnapLoop(tok) {
  const img = document.getElementById("cam-snapshot");
  const msg = document.getElementById("cam-snapshot-msg");
  if (!img) return;
  const next = (delay) => setTimeout(() => {
    if (!camActive || tok !== camToken) return;
    img.src = "/api/camera/snapshot?t=" + Date.now();
  }, delay);
  img.onload = () => { msg.style.display = "none"; img.style.visibility = "visible"; next(300); };
  img.onerror = () => { msg.style.display = "flex"; img.style.visibility = "hidden"; next(2000); };
  next(0);
}

function camShowStatus(d) {
  const el = document.getElementById("cam-status");
  const msg = document.getElementById("cam-snapshot-msg");
  const st = d?.status || {};
  if (!d) {
    el.innerHTML = `<span class="src-err">Server unreachable</span>`;
    return;
  }
  if (!d.success) {
    el.innerHTML = `<span class="src-err">✕ ${esc(d.error || "No camera")}</span>`;
    if (msg) msg.textContent = st.error ? "No camera — see below" : "Starting camera…";
    return;
  }
  el.innerHTML = `<span class="src-ok">● LIVE</span>
    &nbsp; camera ${st.device} · ${st.frame ? st.frame.join("×") : "?"} · ${st.fps} fps
    · ${d.present ? "<b>someone there</b>" : "nobody moving"}`;

  const fill = document.getElementById("cam-meter");
  const mark = document.getElementById("cam-meter-mark");
  const val  = document.getElementById("cam-presence-val");
  // The meter tops out at 4x the threshold, so the mark sits at a quarter.
  const thr = CAM.settings.presence || 1;
  const full = thr * 4;
  if (fill) fill.style.width = Math.min(100, d.presence / full * 100) + "%";
  if (fill) fill.classList.toggle("on", !!d.present);
  if (mark) mark.style.left = (thr / full * 100) + "%";
  if (val)  val.textContent = d.presence.toFixed(1) + "%";
}

// ── actions ───────────────────────────────────────────────────────
async function camStartPanel() {
  const r = await post("/api/camera/start");
  if (r?.success) toast("Mirror on panel — STOP to end it", "ok");
}

async function camAddStep() {
  const dur = parseFloat(document.getElementById("cam-step-dur")?.value || "60");
  const r = await post("/api/sequencer/steps", {
    content: {kind: "animation", animation: "mirror", params: {duration: dur}},
    duration: dur,
    label: "Mirror",
  });
  if (r?.success) {
    toast("Mirror added to playlist", "ok");
    refreshSeq?.();
  }
}
