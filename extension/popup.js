const api = globalThis.browser || chrome;
const list = document.getElementById("list"), msg = document.getElementById("msg");
const send = m => new Promise(r => api.runtime.sendMessage(m, x => r(x || {error: "No reply"})));
const mb = n => n ? (n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB") : "";
function row(text, sub, fn) {
  const b = document.createElement("button");
  b.textContent = text + " ";
  const s = document.createElement("small"); s.textContent = sub; b.append(s);
  b.onclick = async () => { const r = await fn(); msg.textContent = r.error || "✓ Sent to GrabDM"; };
  list.append(b);
}
(async () => {
  const [tab] = await api.tabs.query({active: true, currentWindow: true});
  const det = await send({action: "detected", tabId: tab.id});
  for (const d of Array.isArray(det) ? det : [])
    row(d.kind === "hls" ? "Stream (HLS)" : d.ext.toUpperCase() + " file", mb(d.size), () => send({action: "grab", tabId: tab.id, id: d.id}));
  row("Send this page's link", "quality list", () => send({url: tab.url}));
  if (!list.children.length) msg.textContent = "Play a video first.";
})();
