const items = new Map(); // video element -> its button
let cfg = {show: true, opacity: 80, hide: 30, prefetch: true};
const send = m => new Promise(done => {
  try { chrome.runtime.sendMessage(m, r => done(r || {error: "No reply. Refresh the page."})); }
  catch { done({error: "Extension reloaded. Refresh the page."}); }
});
const cache = new Map();
function formats(url) {
  const hit = cache.get(url);
  if (hit && Date.now() - hit.at < 600000) return hit.p;
  const entry = {at: Date.now()};
  entry.p = send({action: "formats", url}).then(r => {
    if (!r.qualities) entry.at = Date.now() - 570000; // retry failures after 30 s
    return r;
  });
  cache.set(url, entry);
  return entry.p;
}
const web = u => /^https?:/.test(u || "");
function urlFor(v, count) {
  const a = v.closest("a[href]");
  if (a && web(a.href)) return a.href;
  if (count > 1) {
    if (web(v.currentSrc)) return v.currentSrc;
    const link = v.closest("article")?.querySelector('a[href*="/status/"],a[href*="/p/"],a[href*="/video"],a[href*="/watch"]');
    if (link) return link.href;
  }
  return location.href;
}
function button(text, css, onClick) {
  const b = document.createElement("button");
  b.textContent = text;
  b.style.cssText = "display:block;margin:0 0 0 auto;border:0;color:#fff;cursor:pointer;font:600 12px system-ui,sans-serif;padding:7px 12px;" + css;
  b.onclick = e => { e.preventDefault(); e.stopPropagation(); if (e.isTrusted) onClick(); };
  return b;
}
const label = t => { const d = document.createElement("div"); d.textContent = t;
  d.style.cssText = "background:#202124;color:#9aa0a6;font:600 11px system-ui,sans-serif;padding:6px 12px 2px;width:150px;text-align:left"; return d; };
const mb = n => n ? (n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB") : "";
const ROW = "background:#202124;width:174px;text-align:left;border-bottom:1px solid #3c4043";
function create(v) {
  const it = {root: document.createElement("div"), menu: document.createElement("div"), seen: Date.now(), ticket: 0, hover: false};
  const close = () => { it.ticket++; it.menu.replaceChildren(); it.seen = Date.now(); paint(v, it); };
  const note = t => it.menu.replaceChildren(button(t, "background:#222;border-radius:6px;max-width:260px", close));
  const started = r => {
    note(r.error || "✓ Download started");
    const shown = it.ticket;
    setTimeout(() => { if (shown === it.ticket) close(); }, 2000);
  };
  function draw(url, r, det) {
    const rows = [];
    if (r === null) rows.push(button("Loading qualities…", "background:#222;width:174px;text-align:left", close));
    else if (r.qualities) {
      rows.push(label("Quality"));
      for (const q of r.qualities)
        rows.push(button(q, ROW, async () => started(await send({action: "download", url, quality: q, title: r.title}))));
    }
    if (det.length) {
      rows.push(label("Found on this page"));
      for (const d of det)
        rows.push(button((d.kind === "hls" ? "Stream (HLS)" : d.ext.toUpperCase() + " file") + (d.size ? "  " + mb(d.size) : ""),
          ROW, async () => started(await send({action: "grab", id: d.id}))));
    }
    if (!rows.length) rows.push(button("No video found. Play it, then click again.", "background:#222;border-radius:6px;max-width:260px", close));
    it.menu.replaceChildren(...rows);
  }
  it.close = close;
  it.main = button("⬇ Download", "background:#1a73e8;border-radius:16px;box-shadow:0 2px 8px #0006", async () => {
    if (it.menu.childElementCount) return close();
    const url = urlFor(v, items.size), mine = ++it.ticket;
    it.url = url;
    const found = await send({action: "detected"}), det = Array.isArray(found) ? found : [];
    if (mine !== it.ticket) return;
    draw(url, null, det);
    paint(v, it);
    const r = await formats(url);
    if (mine !== it.ticket) return;
    draw(url, r.qualities ? r : {}, det);
  });
  it.root.className = "grabdm";
  it.root.style.cssText = "position:fixed;z-index:2147483647;text-align:right;transition:opacity .25s";
  it.menu.style.cssText = "margin-top:4px;max-height:50vh;overflow:auto;border-radius:8px";
  it.root.onmouseenter = () => { it.hover = true; paint(v, it); };
  it.root.onmouseleave = () => { it.hover = false; it.seen = Date.now(); paint(v, it); };
  for (const type of ["pointerdown", "mousedown", "mouseup", "dblclick"]) it.root.addEventListener(type, e => e.stopPropagation());
  it.root.append(it.main, it.menu);
  document.documentElement.appendChild(it.root);
  return it;
}
function paint(v, it) {
  const r = v.getBoundingClientRect(), open = it.menu.childElementCount > 0;
  const visible = cfg.show && !document.fullscreenElement && r.width >= 200 && r.height >= 110 &&
    r.bottom > 40 && r.top < innerHeight - 40 && r.right > 0 && r.left < innerWidth &&
    getComputedStyle(v).visibility !== "hidden";
  const awake = open || it.hover || !cfg.hide || Date.now() - it.seen < cfg.hide * 1000;
  it.root.style.display = visible ? "block" : "none";
  it.root.style.opacity = !awake ? "0" : open || it.hover ? "1" : String(cfg.opacity / 100);
  it.root.style.pointerEvents = awake ? "auto" : "none";
  it.root.style.top = Math.max(r.top + 8, 8) + "px";
  it.root.style.right = Math.max(document.documentElement.clientWidth - r.right + 8, 8) + "px";
  return visible;
}
function scan() {
  const videos = new Set([...document.querySelectorAll("video")].filter(v => {
    const r = v.getBoundingClientRect();
    return r.width >= 200 && r.height >= 110;
  }));
  for (const [v, it] of items) if (!videos.has(v)) { it.root.remove(); items.delete(v); }
  for (const v of videos) if (!items.has(v)) items.set(v, create(v));
  let loading = 0;
  for (const [v, it] of items) {
    const url = urlFor(v, items.size);
    if (it.url && it.url !== url) { it.close(); it.url = url; }
    // preload qualities for visible videos, at most 3 per page
    if (paint(v, it) && cfg.prefetch && !document.hidden && loading++ < 3) { it.url = url; formats(url); }
  }
}
addEventListener("mousemove", e => {
  for (const [v, it] of items) {
    const r = v.getBoundingClientRect();
    if (e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom) {
      it.seen = Date.now();
      paint(v, it);
    }
  }
}, {capture: true, passive: true});
const repaint = () => { for (const [v, it] of items) paint(v, it); };
addEventListener("scroll", repaint, {capture: true, passive: true});
addEventListener("resize", repaint);
async function settings() {
  if (!items.size || document.hidden) return;
  const r = await send({action: "settings"});
  if (typeof r.opacity === "number") cfg = r;
}
setInterval(scan, 700);
setInterval(settings, 3000);
scan();
settings();
