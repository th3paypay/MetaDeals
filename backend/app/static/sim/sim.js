// Card Scout glasses simulator. Talks to the real backend; only the glasses hardware is simulated.
"use strict";

const $ = (id) => document.getElementById(id);
const store = {
  get(k, d = "") { try { return localStorage.getItem("cs." + k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem("cs." + k, v); } catch {} },
};

// ---------- pairing via URL fragment ----------
(function pairFromFragment() {
  const m = location.hash.match(/token=([^&]+)/);
  if (m) {
    store.set("token", decodeURIComponent(m[1]));
    history.replaceState(null, "", location.pathname);
  }
})();

const state = {
  pages: [], page: 0, scan: null, lastImage: null, busy: false, draft: null,
  mode: store.get("mode", "life"), life: null, pendingAsk: "",
  sessionId: store.get("session"), sessionLabel: store.get("sessionLabel"),
  device: { conn: "connected", battery: 82, fault: "", latency: 0 },
};

function base() { return (store.get("base") || "").replace(/\/$/, ""); }
function headers(extra = {}) {
  const t = store.get("token");
  return t ? { Authorization: "Bearer " + t, ...extra } : extra;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(path, opts = {}) {
  if (state.device.fault === "spark_unreachable") throw new HwError("DGX Spark unreachable", ["Check Wi-Fi / Tailscale", "Retrying won't help yet"]);
  if (state.device.latency) await sleep(state.device.latency);
  let res;
  try {
    res = await fetch(base() + path, { ...opts, headers: headers(opts.headers || {}) });
  } catch (e) {
    throw new HwError("Spark offline", ["Network request failed", String(e.message || e).slice(0, 34)]);
  }
  if (res.status === 401) throw new HwError("Not paired", ["Open Admin → Devices", "scan the pairing QR"]);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new HwError("Server error " + res.status, [String(detail).slice(0, 60)]);
  }
  return res.json();
}

class HwError extends Error {
  constructor(headline, lines = []) { super(headline); this.headline = headline; this.lines = lines; }
}

// ---------- HUD rendering ----------
// Glyphs for the HUD kicker (the real glasses map these names to Meta's system icons).
const ICONS = {
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/>',
  text: '<path d="M5 6h14M5 10h14M5 14h10M5 18h7"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.6 2.6 3.8 5.6 3.8 9s-1.2 6.4-3.8 9c-2.6-2.6-3.8-5.6-3.8-9S9.4 5.6 12 3z"/>',
  spark: '<path d="M12 3l1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="18" r="1"/>',
  calc: '<rect x="5" y="3" width="14" height="18" rx="2.5"/><path d="M8.5 7.5h7M8.5 12h.01M12 12h.01M15.5 12h.01M8.5 16h.01M12 16h.01M15.5 16h.01"/>',
  leaf: '<path d="M5 19c0-8 5.5-13.5 14-14-.5 8.5-6 14-14 14z"/><path d="M5 19 13 11"/>',
  bookmark: '<path d="M7 3.5h10a1 1 0 0 1 1 1V21l-6-4-6 4V4.5a1 1 0 0 1 1-1z"/>',
  shield: '<path d="M12 3l7.5 3v5.5c0 4.6-3.2 8.2-7.5 9.5-4.3-1.3-7.5-4.9-7.5-9.5V6z"/><path d="M9 12l2 2 4-4"/>',
  tag: '<path d="M3.5 12.6V4.5a1 1 0 0 1 1-1h8.1l8 8a1 1 0 0 1 0 1.4l-7.1 7.1a1 1 0 0 1-1.4 0z"/><circle cx="8" cy="8" r="1.4"/>',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/>',
  captions: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 11h4M7 15h7M14 11h3"/>',
};
const svg = (name) => ICONS[name] ? `<svg viewBox="0 0 24 24">${ICONS[name]}</svg>` : "";

function render(display, { busy = false } = {}) {
  const hud = $("hud");
  const off = state.device.fault === "display_thermal" || state.device.conn !== "connected";
  hud.hidden = off;
  $("hud-off").hidden = !off;
  $("hud-off").textContent = state.device.conn !== "connected" ? "glasses " + state.device.conn : "display off — thermal protection";
  if (!display) return;
  hud.dataset.accent = display.accent || (state.mode === "life" ? "violet" : "blue");
  hud.dataset.layout = display.layout || "message";
  hud.classList.toggle("busy", busy);  // loading is shown as text ("Thinking…"), not animation
  // replay the entrance animation on every new card
  const inner = hud.querySelector(".hud-inner");
  inner.style.animation = "none"; void inner.offsetWidth; inner.style.animation = "";
  const icon = display.icon || (display.layout === "error" ? "alert" : display.layout === "scan_result" ? "tag" : null);
  $("hud-icon").innerHTML = svg(icon);
  $("hud-icon").hidden = !icon;
  $("hud-kicker").textContent = display.kicker || (display.layout === "scan_result" ? "Deal check" : "");
  const v = $("hud-verdict");
  v.hidden = !display.verdict;
  v.textContent = display.verdict || "";
  $("hud-headline").textContent = display.headline || "";
  $("hud-subhead").textContent = display.subhead || "";
  const ul = $("hud-lines");
  ul.replaceChildren(...(display.lines || []).slice(0, 7).map((l) => {
    const li = document.createElement("li"); li.textContent = l;
    if (display.layout === "captions" && l.endsWith(" …")) li.className = "partial";
    return li;
  }));
  // footer "2/4 · text" becomes page dots + text
  const f = $("hud-footer");
  let text = display.footer || "";
  const dots = document.createElement("span"); dots.className = "dots";
  const m = text.match(/^(\d+)\/(\d+)(?:\s*·\s*)?/);
  if (m) {
    text = text.slice(m[0].length);
    for (let i = 1; i <= +m[2]; i++) { const d = document.createElement("i"); if (i === +m[1]) d.className = "on"; dots.append(d); }
  }
  const t = document.createElement("span"); t.className = "foot-text"; t.textContent = text;
  const sess = document.createElement("span"); sess.textContent = state.sessionLabel && state.mode === "deals" ? "● " + state.sessionLabel : "";
  f.replaceChildren(dots, t, sess);
}
const msg = (headline, lines = [], accent = "blue") => ({ layout: "message", headline, lines, accent });

function showPages(pages, scan) {
  state.pages = pages && pages.length ? pages : [scan.display];
  state.page = 0;
  state.scan = scan;
  $("btn-draft").disabled = !scan?.card;
  render(state.pages[0]);
}
function flip(delta) {
  if (!state.pages.length) {  // on a home card, a swipe moves between the two modes
    const next = delta > 0 ? "deals" : "life";
    if (next !== state.mode) setMode(next);
    return;
  }
  state.page = (state.page + delta + state.pages.length) % state.pages.length;
  render(state.pages[state.page]);
}

// ---------- device simulation ----------
function syncDevice() {
  const d = state.device;
  const p = $("pill-glasses");
  p.textContent = "Glasses: " + (d.conn === "connected" ? "connected (sim)" : d.conn);
  p.className = "pill " + (d.conn === "connected" ? "ok" : d.conn === "connecting" ? "warn" : "bad");
  $("battery").textContent = (d.battery < 15 ? "🪫 " : "🔋 ") + d.battery + "%";
  render(state.pages[state.page] || null);
}
function hardwareCheck(action) {
  const d = state.device;
  if (d.conn !== "connected") throw new HwError("Glasses " + d.conn, ["Reconnect in Meta AI app", "using phone camera instead?"]);
  if (action === "capture") {
    if (d.fault === "camera_busy") throw new HwError("Camera busy", ["Another app holds the camera", "close it and pinch again"]);
    if (d.fault === "camera_permission") throw new HwError("Camera blocked", ["Grant camera permission", "in the companion app"]);
    if (d.battery < 5) throw new HwError("Battery too low", ["Camera disabled under 5%"]);
  }
  if (action === "mic" && d.fault === "mic_denied") throw new HwError("Mic blocked", ["Grant microphone permission"]);
}

// ---------- scanning ----------
async function compress(file, maxSide = 1600) {
  // Downscale on the phone so uploads over Wi-Fi stay fast. Falls back to the original file.
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, maxSide / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * scale); c.height = Math.round(bmp.height * scale);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    return await new Promise((r) => c.toBlob((b) => r(b || file), "image/jpeg", 0.88));
  } catch { return file; }
}

async function scan(imageBlob, { voiceCommand } = {}) {
  if (state.busy) return;
  state.busy = true;
  const t0 = performance.now();
  const tick = setInterval(() => { $("elapsed").textContent = ((performance.now() - t0) / 1000).toFixed(1) + "s"; }, 100);
  try {
    hardwareCheck("capture");
    if (imageBlob) {
      state.lastImage = imageBlob;
      $("btn-rescan").disabled = false;
      $("world").style.backgroundImage = `url(${URL.createObjectURL(imageBlob)})`;
    }
    render(msg("Capturing", ["Hold the card steady"]), { busy: true });
    if (state.device.fault === "bt_drop") {
      await sleep(900);
      throw new HwError("Connection lost", ["Bluetooth dropped mid-capture", "photo not received"]);
    }
    const fd = new FormData();
    if (imageBlob) fd.append("image", imageBlob, "card.jpg");
    const hint = $("in-hint").value.trim();
    if (hint) fd.append("hint", hint);
    const asking = $("in-asking").value;
    if (asking) fd.append("asking_price", asking);
    if ($("in-condition").value) fd.append("condition", $("in-condition").value);
    if ($("in-variant").value) fd.append("variant", $("in-variant").value);
    if (state.sessionId) fd.append("session_id", state.sessionId);
    if (voiceCommand) fd.append("voice_command", voiceCommand);
    fd.append("source", "simulator");
    render(msg("Analyzing", ["Identifying card", "Pulling live prices", "Asking Claude"]), { busy: true });
    const result = await api("/api/v1/scans", { method: "POST", body: fd });
    showPages(result.display_pages, result);
    renderDetails(result);
    loadHistory();
    if (result.pending?.length) refineLater(result.id);
  } catch (e) {
    render({ layout: "error", headline: e.headline || "Error", lines: e.lines || [String(e.message || e)], accent: "red" });
  } finally {
    clearInterval(tick);
    state.busy = false;
  }
}

// Progressive results: the server answers as soon as ID + price + offers are ready, then refines in the background
// (Claude high-value review, talking points). Re-fetch and update the HUD in place, keeping the current page.
async function refineLater(scanId, tries = 6) {
  for (let i = 0; i < tries; i++) {
    await sleep(2000);
    if (state.scan?.id !== scanId) return;
    try {
      const r = await api("/api/v1/scans/" + scanId);
      if (!r.pending?.length) {
        const page = Math.min(state.page, (r.display_pages || []).length - 1);
        state.pages = r.display_pages; state.scan = r; state.page = Math.max(0, page);
        render(state.pages[state.page]);
        renderDetails(r);
        return;
      }
    } catch { return; }
  }
}

// ---------- many cards at once (binder page / table) ----------
async function scanMulti(blob) {
  if (state.busy) return;
  state.busy = true;
  const t0 = performance.now();
  const tick = setInterval(() => { $("elapsed").textContent = ((performance.now() - t0) / 1000).toFixed(1) + "s"; }, 100);
  try {
    hardwareCheck("capture");
    $("world").style.backgroundImage = `url(${URL.createObjectURL(blob)})`;
    render(msg("Scanning page", ["Finding every card", "Matching artwork", "Pricing"]), { busy: true });
    const fd = new FormData();
    fd.append("image", blob, "page.jpg");
    if (state.sessionId) fd.append("session_id", state.sessionId);
    const r = await api("/api/v1/scans/multi", { method: "POST", body: fd });
    state.pages = r.display_pages; state.page = 0; state.scan = r;
    render(state.pages[0]);
    renderMulti(r);
    loadHistory();
  } catch (e) {
    render({ layout: "error", headline: e.headline || "Error", lines: e.lines || [String(e.message || e)], accent: "red" });
  } finally { clearInterval(tick); state.busy = false; }
}
function renderMulti(r) {
  const d = $("details");
  d.classList.remove("muted");
  d.replaceChildren(el("strong", { text: `${r.count} cards · ${money(r.total_value_usd)} total (catalog prices)` }));
  const t = el("table", {}, el("tr", {}, el("th", { text: "Pos" }), el("th", { text: "Card" }), el("th", { class: "num", text: "Price" }), el("th", { text: "Sure" })));
  for (const c of r.cards) {
    t.append(el("tr", {}, el("td", { text: c.position.label }),
      el("td", { text: c.card ? `${c.card.name} ${c.card.set_name || ""} #${c.card.number}${c.card.set_total ? "/" + c.card.set_total : ""}` : "?" }),
      el("td", { class: "num", text: money(c.reference_price_usd) }),
      el("td", { text: c.confidence >= 0.8 ? "✓" : "? look closer" })));
  }
  d.append(t, el("div", { class: "muted small", text: `R = row, C = column from the top left · ${Object.entries(r.timings_ms).map(([k, v]) => k + " " + v + "ms").join(" · ")}` }));
}

// ---------- any item / whole aisle (thrift mode) ----------
async function scanGeneric(blob, path, label, after) {
  if (state.busy) return;
  state.busy = true;
  const t0 = performance.now();
  const tick = setInterval(() => { $("elapsed").textContent = ((performance.now() - t0) / 1000).toFixed(1) + "s"; }, 100);
  try {
    hardwareCheck("capture");
    $("world").style.backgroundImage = `url(${URL.createObjectURL(blob)})`;
    render(msg(label, ["Identifying", "Searching eBay (text + image)", "Doing the flip math"]), { busy: true });
    const fd = new FormData();
    fd.append("image", blob, "photo.jpg");
    if (path.endsWith("/scan") && $("in-asking").value) fd.append("buy_price", $("in-asking").value);
    if (state.sessionId) fd.append("session_id", state.sessionId);
    const r = await api(path, { method: "POST", body: fd });
    state.pages = r.display_pages; state.page = 0; state.scan = r;
    $("btn-draft").disabled = r.kind !== "item";
    render(state.pages[0]);
    after(r);
    loadHistory();
  } catch (e) {
    render({ layout: "error", headline: e.headline || "Error", lines: e.lines || [String(e.message || e)], accent: "red" });
  } finally { clearInterval(tick); state.busy = false; }
}
function renderItem(r) {
  const d = $("details"); d.classList.remove("muted"); d.replaceChildren();
  const it = r.item, deal = r.deal, c = r.comps;
  d.append(el("div", {}, el("strong", { class: "v-" + (deal.verdict === "MAYBE" ? "NEGOTIATE" : deal.verdict === "CHECK" ? "UNSURE" : deal.verdict), text: deal.verdict + " " }),
    document.createTextNode(`${[it.brand, it.model].filter(Boolean).join(" ")} ${it.what} · ${deal.reason || ""}`),
    el("div", { class: "muted small", text: `confidence ${Math.round((it.confidence || 0) * 100)}% · models: ${(r.route || []).join(" → ")} · ${Object.entries(r.timings_ms || {}).map(([k, v]) => k + " " + v + "ms").join(" · ")}` })));
  if (deal.est_resale) d.append(el("table", {},
    el("tr", {}, el("th", { text: "Resale est" }), el("th", { text: "Fees" }), el("th", { text: "Ship" }), el("th", { text: "Net" }), el("th", { text: "Tag" }), el("th", { text: "Profit" })),
    el("tr", {}, el("td", { class: "num", text: money(deal.est_resale) }), el("td", { class: "num", text: money(deal.fees) }),
      el("td", { class: "num", text: `${money(deal.shipping_est)} (${deal.shipping_paid_by})` }), el("td", { class: "num", text: money(deal.net_after_fees) }),
      el("td", { class: "num", text: money(deal.buy_price) }), el("td", { class: "num", text: money(deal.profit) }))),
    el("div", { class: "muted small", text: deal.basis + (deal.max_buy ? ` · pay at most ${money(deal.max_buy)}` : "") }));
  for (const f of it.flags || []) d.append(el("div", { class: "err small", text: "⚠ " + f }));
  d.append(el("div", {}, el("a", { href: c.sold_research_url, target: "_blank", rel: "noopener", text: "Check SOLD prices in eBay Product Research ↗" }),
    el("div", { class: "muted small", text: c.note + (c.category ? ` · category: ${c.category.name}` : "") + ` · image-search agreement ${Math.round(c.image_search_agreement * 100)}%` })));
  const t = el("table", {});
  for (const x of c.items || []) t.append(el("tr", {}, el("td", {}, el("a", { href: x.url, target: "_blank", rel: "noopener", text: x.title })),
    el("td", {}, el("span", { class: "tag", text: x.via })), el("td", { class: "num", text: money(x.price) })));
  d.append(t);
  if (it.key_text?.length || it.attributes?.length) d.append(el("div", { class: "muted small", text: [...(it.key_text || []), ...(it.attributes || [])].join(" · ") }));
}
function renderAisle(r) {
  const d = $("details"); d.classList.remove("muted"); d.replaceChildren(el("strong", { text: `${r.count} items · best first` }));
  const t = el("table", {}, el("tr", {}, el("th", { text: "Where" }), el("th", { text: "Item" }), el("th", { text: "Verdict" }), el("th", { class: "num", text: "Resale" }), el("th", { class: "num", text: "Profit" })));
  for (const f of r.items) {
    const it = f.item, dl = f.deal;
    t.append(el("tr", {}, el("td", { text: f.where }), el("td", { text: `${[it.brand, it.model].filter(Boolean).join(" ")} ${it.what}`.trim() }),
      el("td", { class: "v-" + (dl.verdict === "MAYBE" ? "NEGOTIATE" : dl.verdict === "CHECK" ? "UNSURE" : dl.verdict), text: dl.verdict }),
      el("td", { class: "num", text: money(dl.est_resale) }), el("td", { class: "num", text: money(dl.profit) })));
  }
  d.append(t, el("div", { class: "muted small", text: "Resale = eBay asks × 0.85 (no sold data in the public API). Scan a find up close to list it." }));
}

// ---------- details (phone only) ----------
function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v);
  }
  for (const k of kids) if (k != null) n.append(k);
  return n;
}
const money = (v, c = "USD") => v == null ? "—" : (c === "USD" ? "$" : c + " ") + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function renderDetails(r) {
  const d = $("details");
  d.classList.remove("muted");
  d.replaceChildren();
  const card = r.card;
  if (card) {
    if (card.image_url) d.append(el("img", { class: "cardimg", src: card.image_url, alt: card.name, loading: "lazy" }));
    d.append(el("div", {}, el("strong", { text: `${card.name} — ${card.set_name || "?"} #${card.number}${card.set_total ? "/" + card.set_total : ""}` }),
      el("div", { class: "muted small", text: `${card.catalog_id} · ${card.rarity || ""} · ${card.variant || ""} · ID ${Math.round((r.identification.confidence || 0) * 100)}% via ${r.identification.method}`
        + (r.identification.route?.length ? ` · models: ${r.identification.route.join(" → ")}` : "") })));
  }
  const rec = r.recommendation || {};
  d.append(el("div", {}, el("strong", { class: "v-" + rec.verdict, text: rec.verdict + " " }), document.createTextNode(rec.summary || ""),
    el("div", { class: "muted small", text: "by " + (rec.generated_by || "") })));
  if (rec.talking_points?.length) d.append(el("ul", {}, ...rec.talking_points.map((t) => el("li", { text: t }))));
  if (r.offer) {
    d.append(el("table", {}, el("tr", {}, el("th", { text: "Opening" }), el("th", { text: "Target" }), el("th", { text: "Maximum" }), el("th", { text: "Asking" })),
      el("tr", {}, el("td", { class: "num", text: money(r.offer.opening) }), el("td", { class: "num", text: money(r.offer.target) }),
        el("td", { class: "num", text: money(r.offer.maximum) }), el("td", { class: "num", text: money(r.asking_price) }))));
    d.append(el("div", { class: "muted small", text: r.offer.basis }));
  }
  const m = r.market || {};
  if (m.sources?.length) {
    const t = el("table", {}, el("tr", {}, el("th", { text: "Source" }), el("th", { text: "Type" }), el("th", { text: "Variant" }), el("th", { class: "num", text: "Price" })));
    for (const p of m.sources) {
      t.append(el("tr", {}, el("td", {}, p.url ? el("a", { href: p.url, target: "_blank", rel: "noopener", text: p.source }) : p.source,
        p.is_fixture ? el("span", { class: "tag fixture", text: "TEST FIXTURE" }) : null),
        el("td", { text: p.price_type }), el("td", { text: p.variant || "" }),
        el("td", { class: "num", text: money(p.price, p.currency) + (p.currency !== "USD" && p.price_usd ? ` (${money(p.price_usd)})` : "") })));
    }
    d.append(el("div", {}, el("strong", { text: "Market prices " }), el("span", { class: "muted small", text: m.reference_basis || "" })), t);
  }
  for (const u of m.unavailable || []) d.append(el("div", { class: "muted small", text: `${u.source}: ${u.reason}` }));
  const c = r.comps || {};
  d.append(el("strong", { text: "Comparable sales" }));
  if (c.reason) d.append(el("div", { class: "muted small", text: c.reason }));
  if (c.items?.length) {
    const t = el("table", {});
    for (const i of c.items) t.append(el("tr", {}, el("td", {}, i.url ? el("a", { href: i.url, target: "_blank", rel: "noopener", text: i.title }) : i.title),
      el("td", {}, el("span", { class: "tag", text: i.kind.replaceAll("_", " ") })), el("td", { class: "num", text: money(i.price, i.currency) })));
    d.append(t);
  }
  const cond = r.condition || {};
  d.append(el("div", {}, el("strong", { text: `Condition: ${cond.grade_estimate} (${Math.round((cond.confidence || 0) * 100)}%)` }),
    cond.issues?.length ? el("ul", {}, ...cond.issues.map((x) => el("li", { text: x }))) : null,
    cond.notes ? el("div", { class: "muted small", text: cond.notes }) : null));
  for (const e of r.errors || []) d.append(el("div", { class: "err small", text: "⚠ " + e }));
  d.append(el("div", { class: "muted small", text: `scan ${r.id} · ${Object.entries(r.timings_ms || {}).map(([k, v]) => k + " " + v + "ms").join(" · ")}` }));
}

// ---------- history ----------
async function loadHistory() {
  try {
    const q = state.sessionId ? `?session_id=${encodeURIComponent(state.sessionId)}&limit=20` : "?limit=20";
    const rows = await api("/api/v1/scans" + q);
    $("history").replaceChildren(...rows.map((s) => {
      const li = el("li", {}, el("span", { text: s.card ? `${s.card.name} #${s.card.number}` : (s.display?.headline || "unidentified") }),
        el("span", { class: "v-" + s.verdict, text: `${s.verdict || ""} ${money(s.reference_price_usd)}` }));
      li.onclick = async () => {
        const full = await api("/api/v1/scans/" + s.id);
        if (["multi", "item", "aisle"].includes(full.kind)) {
          state.pages = full.display_pages; state.page = 0; state.scan = full; render(state.pages[0]);
          ({ multi: renderMulti, item: renderItem, aisle: renderAisle })[full.kind](full);
          $("btn-draft").disabled = full.kind !== "item";
        }
        else { showPages(full.display_pages, full); renderDetails(full); }
        window.scrollTo({ top: 0, behavior: "smooth" });
      };
      return li;
    }));
  } catch { /* history is optional */ }
}

// ---------- everyday mode (Scout) ----------
// Home cards. The two modes sit side by side like Meta's own home tabs: on a home card, swipe to switch.
// (Same cards as the backend's life.mode_card.)
const IDLE = {
  life: { layout: "message", kicker: "Everyday", icon: "spark", accent: "violet", headline: "Everyday", subhead: "Pinch to look, or just ask",
          lines: ["“What's this?” · “Read this”", "“Remember …” · “How do I …”"], footer: "1/2 · swipe to switch" },
  deals: { layout: "message", kicker: "Deals", icon: "tag", accent: "blue", headline: "Deals", subhead: "Pinch to scan a card or item",
           lines: ["“Scan the binder” · “Scan the aisle”", "“List it” · “Any offers”"], footer: "2/2 · swipe to switch" },
};
function setMode(mode) {
  state.mode = mode === "deals" ? "deals" : "life";
  store.set("mode", state.mode);
  document.body.dataset.mode = state.mode;
  for (const b of document.querySelectorAll(".mode")) b.setAttribute("aria-selected", String(b.dataset.target === state.mode));
  if (!state.busy) { state.pages = []; render(IDLE[state.mode]); }
}

function speak(text) {
  if (!text || !$("opt-speak").checked || !window.speechSynthesis) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.rate = 1.05; u.pitch = 1;
  speechSynthesis.speak(u);
}

async function authImage(url) {
  try {
    const r = await fetch(base() + url, { headers: headers() });
    return r.ok ? URL.createObjectURL(await r.blob()) : null;
  } catch { return null; }
}

async function askLife(blob, text) {
  if (state.busy) return;
  text = (text ?? $("in-ask").value).trim();
  if (!blob && !text) { $("in-ask").focus(); return; }
  state.busy = true;
  const t0 = performance.now();
  const tick = setInterval(() => { $("elapsed").textContent = ((performance.now() - t0) / 1000).toFixed(1) + "s"; }, 100);
  try {
    hardwareCheck(blob ? "capture" : "mic");
    if (blob) { $("world").style.backgroundImage = `url(${URL.createObjectURL(blob)})`; state.lastImage = blob; }
    render({ layout: "message", kicker: blob ? "Looking" : "Thinking", icon: blob ? "eye" : "spark", accent: "violet",
             headline: blob ? "Looking" : "Thinking", lines: [text ? `“${text.slice(0, 30)}”` : "What's this?"] }, { busy: true });
    const fd = new FormData();
    fd.append("text", text);
    if (blob) fd.append("image", blob, "look.jpg");
    if (state.sessionId) fd.append("session_id", state.sessionId);
    fd.append("claude", $("opt-spark").checked ? "false" : "true");
    const r = await api("/api/v1/life", { method: "POST", body: fd });
    $("in-ask").value = "";
    handleLife(r, text);
  } catch (e) {
    render({ layout: "error", headline: e.headline || "Error", lines: e.lines || [String(e.message || e)], accent: "red" });
  } finally { clearInterval(tick); state.busy = false; }
}

function handleLife(r, question) {
  if (["item", "single", "multi"].includes(r.kind)) {  // "price it" went to the deal scanner
    state.pages = r.display_pages?.length ? r.display_pages : [r.display]; state.page = 0; state.scan = r; render(state.pages[0]);
    ({ item: renderItem, multi: renderMulti, single: renderDetails })[r.kind](r);
    return;
  }
  state.life = { ...r, question: question ?? state.life?.question };
  state.pages = r.display_pages?.length ? r.display_pages : [r.display];
  state.page = 0;
  render(state.pages[0], { busy: r.pending && r.display?.headline === "Thinking…" });
  renderLifeDetail(state.life);
  speak(r.spoken);
  if (r.skill === "remember" || r.skill === "recall") loadMemories();
  if (r.pending) pollLife(r.id);
}

async function pollLife(id, tries = 45) {
  for (let i = 0; i < tries; i++) {
    await sleep(1000);
    if (state.life?.id !== id) return;  // a newer answer is on the HUD
    let r;
    try { r = await api("/api/v1/life/" + id); } catch { continue; }
    if (!r.pending) { handleLife(r); return; }
  }
}

async function renderLifeDetail(r) {
  const box = $("life-detail");
  if (!r) { box.hidden = true; return; }
  const pages = r.display_pages || [r.display];
  const bullets = pages.flatMap((p, i) => (i === 0 ? [] : [p.headline !== "More" ? p.headline : null]).concat(p.lines || [])).filter(Boolean);
  const src = r.source || "";
  const srcLabel = { spark: "SPARK", memory: "SPARK · MEMORY", math: "SPARK · MATH", claude: "CLAUDE", "claude+web": "CLAUDE · WEB" }[src] || "";
  const kids = [];
  if (r.question) kids.push(el("div", { class: "q", text: "“" + r.question + "”" }));
  kids.push(el("div", { class: "a", text: pages[0].headline || "" }));
  if (r.spoken) kids.push(el("div", { class: "said", text: r.spoken }));
  const first = (pages[0].lines || []).concat(bullets);
  if (first.length) kids.push(el("ul", {}, ...first.map((l) => el("li", { text: l }))));
  const meta = el("div", { class: "meta" });
  if (srcLabel) meta.append(el("span", { class: "src " + (src.startsWith("claude") ? "claude" : "spark"), text: srcLabel }));
  if (r.secs != null) meta.append(el("span", { text: r.secs + " s" }));
  if (r.pending) meta.append(el("span", { text: "Claude is still thinking…" }));
  kids.push(meta);
  box.replaceChildren(...kids);
  box.hidden = false;
  if (r.image_url) {
    const url = await authImage(r.image_url);
    if (url && state.life?.id === r.id) box.prepend(el("img", { src: url, alt: "" }));
  }
}

function when(iso) {
  const d = (Date.now() - new Date(iso)) / 1000;
  if (d < 60) return "just now";
  if (d < 3600) return Math.floor(d / 60) + " min ago";
  if (d < 86400) return Math.floor(d / 3600) + " h ago";
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

async function loadMemories() {
  try {
    const rows = await api("/api/v1/memories");
    const ul = $("memories");
    if (!rows.length) { ul.replaceChildren(el("li", { class: "muted small", text: "Say “remember …” to save something." })); return; }
    ul.replaceChildren(...rows.slice(0, 50).map((m) => {
      const thumb = el("div", { class: "thumb" });
      thumb.innerHTML = svg("bookmark");
      if (m.image_url) authImage(m.image_url).then((u) => { if (u) thumb.replaceWith(el("img", { class: "thumb", src: u, alt: "" })); });
      const del = el("button", { class: "del", title: "Forget this", text: "×" });
      del.onclick = async () => { try { await api("/api/v1/memories/" + m.id, { method: "DELETE" }); loadMemories(); } catch {} };
      return el("li", { class: "mem" }, thumb, el("div", {}, el("div", { class: "txt", text: m.text }),
        el("div", { class: "when", text: when(m.created_at) + (m.caption ? " · " + m.caption : "") })), del);
    }));
  } catch { /* optional */ }
}

function setupAsk() {
  $("btn-ask").onclick = () => askLife(null);
  $("in-ask").onkeydown = (e) => { if (e.key === "Enter") askLife(null); };
  $("in-look").onchange = async (e) => {
    const f = e.target.files[0]; e.target.value = "";
    const text = state.pendingAsk || $("in-ask").value; state.pendingAsk = "";
    if (f) askLife(await compress(f), text);
  };
  for (const c of document.querySelectorAll("#chips .chip")) {
    c.onclick = async () => {
      if (c.dataset.prefix) { const i = $("in-ask"); i.value = c.dataset.prefix; i.focus(); i.setSelectionRange(i.value.length, i.value.length); return; }
      const q = c.dataset.q;
      if (c.dataset.photo) {
        if (liveStream) return askLife(await grabLiveFrame(), q);
        state.pendingAsk = q; $("in-look").click(); return;
      }
      askLife(null, q);
    };
  }
  for (const id of ["opt-speak", "opt-spark"]) {
    $(id).checked = store.get(id) === "1";
    $(id).onchange = () => store.set(id, $(id).checked ? "1" : "0");
  }
  $("btn-mem").onclick = loadMemories;
  $("btn-captions").onclick = () => (cap.on ? captionsStop() : captionsStart());
  for (const b of document.querySelectorAll(".mode")) b.onclick = () => setMode(b.dataset.target);
  const setView = (v) => {
    $("lens").classList.toggle("inview", v === "inview");
    $("view-display").setAttribute("aria-pressed", String(v !== "inview"));
    $("view-inview").setAttribute("aria-pressed", String(v === "inview"));
    store.set("view", v);
  };
  $("view-display").onclick = () => setView("display");
  $("view-inview").onclick = () => setView("inview");
  setView(store.get("view", "display"));
}

// ---------- live captions ----------
// The mic is captured here (on the glasses it's their 5-mic array via the phone), downsampled to 16 kHz PCM and sent
// to the Spark once a second; Whisper transcribes, the local model translates, and the HUD shows rolling lines.
const cap = { on: false, ctx: null, src: null, node: null, stream: null, buf: [], id: null, timer: null, sending: false };
function setCapStatus(t) { $("cap-status").textContent = t || ""; }
async function captionsStart(lang) {
  if (cap.on) return;
  if (lang != null) $("cap-lang").value = lang;
  try {
    hardwareCheck("mic");
    cap.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  } catch (e) {
    render({ layout: "error", headline: "Mic blocked", lines: [e.lines?.[0] || "Allow the microphone (needs HTTPS or localhost)"], accent: "red" });
    return;
  }
  cap.on = true; cap.id = null; cap.buf = [];
  cap.ctx = new AudioContext();
  cap.src = cap.ctx.createMediaStreamSource(cap.stream);
  cap.node = cap.ctx.createScriptProcessor(4096, 1, 1);
  const ratio = cap.ctx.sampleRate / 16000;
  cap.node.onaudioprocess = (e) => {
    const x = e.inputBuffer.getChannelData(0);
    for (let i = 0; i < x.length / ratio; i++) cap.buf.push(Math.max(-1, Math.min(1, x[Math.floor(i * ratio)])));
  };
  cap.src.connect(cap.node); cap.node.connect(cap.ctx.destination);
  $("btn-captions").setAttribute("aria-pressed", "true");
  state.pages = [];
  render({ layout: "captions", kicker: "Captions", icon: "captions", accent: "teal", headline: "", lines: ["Listening…"], footer: "double pinch to stop" });
  cap.timer = setInterval(captionsSend, 1000);
}
async function captionsSend(final = false) {
  if ((!cap.on && !final) || cap.sending) return;
  const samples = cap.buf.splice(0, cap.buf.length);
  const pcm = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i++) pcm[i] = samples[i] * 32767;
  let bin = ""; const bytes = new Uint8Array(pcm.buffer);
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  cap.sending = true;
  try {
    const r = await api("/api/v1/captions", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stream_id: cap.id, pcm16: btoa(bin), translate_to: $("cap-lang").value || null, final }) });
    cap.id = r.stream_id;
    if (cap.on) render(r.display);
    setCapStatus(r.error ? r.error : r.language ? "hearing " + r.language.toUpperCase() : "listening");
  } catch (e) { setCapStatus(e.headline || "error"); }
  finally { cap.sending = false; }
}
async function captionsStop() {
  if (!cap.on) return;
  cap.on = false;
  clearInterval(cap.timer);
  try { cap.node.disconnect(); cap.src.disconnect(); cap.stream.getTracks().forEach((t) => t.stop()); await cap.ctx.close(); } catch {}
  $("btn-captions").setAttribute("aria-pressed", "false");
  setCapStatus("");
  if (cap.id) { try { await api(`/api/v1/captions/${cap.id}/stop`, { method: "POST" }); } catch {} }
  render(IDLE[state.mode]);
}

// ---------- voice ----------
async function sendVoice(text) {
  text = text.trim();
  if (!text) return;
  $("voice-status").textContent = `heard: “${text}”`;
  try {
    hardwareCheck("mic");
    const r = await api("/api/v1/voice", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, mode: state.mode, session_id: state.sessionId || null, scan_id: state.scan?.id || null,
        draft_id: state.draft?.status === "draft" ? state.draft.id : null, preview_hash: state.draft?.status === "draft" ? state.draft.preview_hash : null }) });
    if (r.intent === "set_mode" && r.mode) { setMode(r.mode); speak(r.reply); return; }
    if (r.intent === "captions_start") return captionsStart(r.life?.translate_to ?? "en");
    if (r.intent === "captions_stop") return captionsStop();
    if (r.life) return handleLife(r.life, text);
    if (r.draft) showDraft(r.draft);
    if (r.listing) listingDone(r.listing);
    if (r.intent === "scan") {
      render(r.display);
      if (state.lastImage) return scan(state.lastImage, { voiceCommand: text });
      $("in-camera").click();
      return;
    }
    if (r.intent === "next_page") return flip(1);
    if (r.intent === "scan_multi") { render(r.display); $("in-multi").click(); return; }
    if (r.intent === "scan_item") { render(r.display); $("in-item").click(); return; }
    if (r.intent === "scan_aisle") { render(r.display); $("in-aisle").click(); return; }
    if (r.scan) { showPages(r.scan.display_pages, r.scan); renderDetails(r.scan); }
    else if (r.draft && r.draft.status === "draft" && !r.listing) { state.pages = [r.display]; state.page = 0; render(r.display); }
    else render(r.display);
    if (r.asking_price != null) $("in-asking").value = r.asking_price;
  } catch (e) {
    render({ layout: "error", headline: e.headline || "Error", lines: e.lines || [String(e.message || e)], accent: "red" });
  }
}

function setupMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = $("btn-mic");
  if (!SR) {
    btn.disabled = true;
    btn.textContent = "🎤 n/a";
    $("voice-status").textContent = window.isSecureContext ? "Speech recognition not supported in this browser; type instead."
      : "Speech recognition needs HTTPS (see README: Tailscale HTTPS). Type commands instead.";
    return;
  }
  const rec = new SR();
  rec.lang = "en-US"; rec.interimResults = false; rec.maxAlternatives = 1;
  rec.onresult = (e) => { const t = e.results[0][0].transcript; $("in-voice").value = t; sendVoice(t); };
  rec.onerror = (e) => { $("voice-status").textContent = "mic error: " + e.error; };
  rec.onend = () => btn.classList.remove("listening");
  const start = () => { try { hardwareCheck("mic"); btn.classList.add("listening"); rec.start(); } catch (e) { render({ headline: e.headline, lines: e.lines, accent: "red" }); } };
  btn.addEventListener("pointerdown", start);
  btn.addEventListener("pointerup", () => rec.stop());
}

// ---------- eBay listing ----------
const jsonOpts = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function showDraft(d) {
  state.draft = d;
  const box = $("draft");
  box.hidden = d.status !== "draft";
  if (d.status !== "draft") return;
  const p = d.preview;
  $("draft-title").textContent = p.title;
  $("d-price").value = p.price; $("d-floor").value = p.floor; $("d-cond").value = p.condition; $("d-ship").value = p.shipping;
  $("draft-net").textContent = `eBay fee ≈ $${p.fees.fee.toFixed(2)}${p.fees.postage ? ` + postage $${p.fees.postage.toFixed(2)}` : ""} → net ≈ $${p.fees.net.toFixed(2)}`
    + (p.promote ? " · promoted 5%" : "") + (p.notes?.length ? " · " + p.notes.join(" · ") : "");
  $("draft-status").textContent = `Draft ${d.id.slice(0, 8)} · expires in ${Math.round(d.expires_in_s / 60)} min · nothing sent to eBay yet`;
  state.pages = [p.display]; state.page = 0; render(p.display);
}
function listingDone(res) {
  $("draft").hidden = true;
  render(res.display);
  $("draft-status").textContent = res.status === "listed" ? `Listed: ${res.url}` : `Not listed: ${res.error}`;
  const d = $("details");
  if (res.status === "listed") d.prepend(el("div", {}, el("strong", { class: "v-BUY", text: "Listed on eBay: " }), el("a", { href: res.url, target: "_blank", rel: "noopener", text: res.item_id })));
}
async function ebayCall(fn) {
  try { return await fn(); }
  catch (e) { render({ layout: "error", headline: e.headline || "Error", lines: e.lines || [String(e.message || e)], accent: "red" }); }
}
function setupEbay() {
  $("btn-draft").onclick = () => ebayCall(async () => showDraft(await api("/api/v1/listings/draft", jsonOpts("POST", { scan_id: state.scan.id }))));
  $("btn-dupdate").onclick = () => ebayCall(async () => showDraft(await api(`/api/v1/listings/${state.draft.id}`, jsonOpts("PATCH",
    { price: +$("d-price").value, floor: +$("d-floor").value, condition: $("d-cond").value, shipping: $("d-ship").value }))));
  $("btn-dverify").onclick = () => ebayCall(async () => {
    $("draft-status").textContent = "Asking eBay to validate (dry run, nothing listed)…";
    const r = await api(`/api/v1/listings/${state.draft.id}/verify`, { method: "POST" });
    const v = r.verify;
    const msgs = (v.errors || v.warnings || []).map((e) => `${e.code} ${e.short}`).join("; ");
    $("draft-status").textContent = `eBay dry run: ${v.ack}${msgs ? " — " + msgs : ""}${v.fees && Object.keys(v.fees).length ? " · fees " + JSON.stringify(v.fees) : ""}`;
  });
  $("btn-dcancel").onclick = () => ebayCall(async () => { await api(`/api/v1/listings/${state.draft.id}/cancel`, { method: "POST" }); $("draft").hidden = true; render(msg("Listing cancelled", ["Nothing sent to eBay"])); });
  $("btn-approve").onclick = () => ebayCall(async () => {
    const p = state.draft.preview;
    if (!confirm(`Create a LIVE eBay listing?\n\n${p.title}\n$${p.price} · floor $${p.floor} · ${p.condition} · ${p.shipping} shipping\nNet ≈ $${p.fees.net}`)) return;
    render(msg("Listing", ["Upload photo → verify → list → confirm"]), { busy: true });
    const res = await api(`/api/v1/listings/${state.draft.id}/approve`, jsonOpts("POST", { confirmation: "APPROVE", preview_hash: state.draft.preview_hash }));
    listingDone(res);
  });
  $("btn-store").onclick = () => sendVoice("my listings");
  $("btn-offers").onclick = () => sendVoice("any offers");
}

// ---------- live camera (secure contexts only) ----------
let liveStream = null;
function setupLive() {
  if (!(navigator.mediaDevices?.getUserMedia && window.isSecureContext)) return;
  const b = $("btn-live");
  b.hidden = false;
  b.onclick = async () => {
    const v = $("live");
    if (liveStream) { liveStream.getTracks().forEach((t) => t.stop()); liveStream = null; v.hidden = true; b.textContent = "🎥 Live camera"; return; }
    liveStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment", width: { ideal: 1920 } }, audio: false });
    v.srcObject = liveStream; v.hidden = false; await v.play();
    b.textContent = "⏹ Stop live";
  };
}
async function grabLiveFrame() {
  const v = $("live");
  const c = document.createElement("canvas");
  c.width = v.videoWidth; c.height = v.videoHeight;
  c.getContext("2d").drawImage(v, 0, 0);
  return new Promise((r) => c.toBlob(r, "image/jpeg", 0.9));
}

// ---------- gestures ----------
async function pinch() {
  if (state.busy) return;
  if (state.mode === "life") {
    if (liveStream) return askLife(await grabLiveFrame(), $("in-ask").value);
    try { hardwareCheck("capture"); state.pendingAsk = $("in-ask").value; $("in-look").click(); }
    catch (e) { render({ headline: e.headline, lines: e.lines, accent: "red" }); }
    return;
  }
  if (liveStream) return scan(await grabLiveFrame());
  try { hardwareCheck("capture"); $("in-camera").click(); }
  catch (e) { render({ headline: e.headline, lines: e.lines, accent: "red" }); }
}
function dismiss() {
  if (cap.on) { captionsStop(); return; }
  state.pages = []; state.life = null;
  if (window.speechSynthesis) speechSynthesis.cancel();
  render(IDLE[state.mode]);
}

// ---------- health ----------
async function health() {
  const p = $("pill-spark");
  try {
    const h = await fetch(base() + "/api/v1/health").then((r) => r.json());
    p.textContent = "Spark: online" + (String(h.claude).startsWith("configured") ? " · Claude ✓" : " · Claude ✗");
    p.className = "pill " + (String(h.claude).startsWith("configured") ? "ok" : "warn");
    p.title = JSON.stringify(h);
  } catch { p.textContent = "Spark: offline"; p.className = "pill bad"; }
}

// ---------- wiring ----------
function init() {
  $("set-base").value = store.get("base");
  $("set-token").value = store.get("token");
  $("set-session-label").value = state.sessionLabel;
  $("session-label").textContent = state.sessionId ? "(" + state.sessionId.slice(0, 8) + ")" : "(none)";

  $("in-camera").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) scan(await compress(f)); };
  $("in-upload").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) scan(await compress(f)); };
  $("in-item").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) scanGeneric(await compress(f), "/api/v1/items/scan", "Scanning item", renderItem); };
  $("in-aisle").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) scanGeneric(await compress(f, 2048), "/api/v1/items/aisle", "Scanning aisle", renderAisle); };
  $("in-multi").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) scanMulti(await compress(f, 2048)); };
  $("btn-scan-hint").onclick = () => { if (!$("in-hint").value.trim()) { $("in-hint").focus(); return; } scan(null); };
  $("btn-rescan").onclick = () => state.lastImage && scan(state.lastImage);
  $("g-pinch").onclick = pinch;
  $("g-swipe-left").onclick = () => flip(-1);
  $("g-swipe-right").onclick = () => flip(1);
  $("g-double").onclick = dismiss;
  $("btn-voice").onclick = () => sendVoice($("in-voice").value);
  $("in-voice").onkeydown = (e) => { if (e.key === "Enter") sendVoice($("in-voice").value); };
  $("btn-history").onclick = loadHistory;
  $("btn-save").onclick = () => { store.set("base", $("set-base").value.trim()); store.set("token", $("set-token").value.trim()); health(); loadHistory(); render(msg("Saved", ["Settings stored on this phone"], "green")); };
  $("btn-session").onclick = async () => {
    try {
      const s = await api("/api/v1/sessions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ label: $("set-session-label").value.trim() || null }) });
      state.sessionId = s.id; state.sessionLabel = s.label || "session";
      store.set("session", s.id); store.set("sessionLabel", state.sessionLabel);
      $("session-label").textContent = "(" + s.id.slice(0, 8) + ")";
      render(msg("New session", [state.sessionLabel], "green"));
      loadHistory();
    } catch (e) { render({ headline: e.headline, lines: e.lines, accent: "red" }); }
  };
  $("sim-conn").onchange = async (e) => {
    state.device.conn = e.target.value;
    syncDevice();
    if (e.target.value === "connecting") { await sleep(1800); state.device.conn = "connected"; $("sim-conn").value = "connected"; syncDevice(); }
  };
  $("sim-battery").oninput = (e) => { state.device.battery = +e.target.value; syncDevice(); };
  $("sim-latency").onchange = (e) => { state.device.latency = Math.max(0, +e.target.value || 0); };
  $("sim-fault").onchange = (e) => { state.device.fault = e.target.value; syncDevice(); };
  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, select, textarea")) return;
    if (e.key === " ") { e.preventDefault(); pinch(); }
    else if (e.key === "ArrowRight") flip(1);
    else if (e.key === "ArrowLeft") flip(-1);
    else if (e.key === "Escape") dismiss();
  });
  setupMic();
  setupLive();
  setupEbay();
  setupAsk();
  setMode(state.mode);
  syncDevice();
  if (!store.get("token")) render(msg("Not paired", ["Admin → Devices → QR code", "or paste a token in Settings"], "amber"));
  loadMemories();
  health();
  setInterval(health, 20000);
  loadHistory();
}
init();
