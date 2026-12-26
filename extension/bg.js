const api = globalThis.browser || chrome;
const post = data => fetch("http://127.0.0.1:9614/", {method: "POST", body: JSON.stringify(data)})
  .then(r => !r.ok ? {error: "GrabDM refused the request"} : r.status === 200 ? r.json() : {ok: true})
  .catch(() => ({error: "Open the GrabDM app first"}));

// ---- what counts as media -------------------------------------------------
const FILE_EXT = /\.(mp4|m4v|webm|mkv|mov|flv|avi|mp3|m4a|ogg|opus|wav|flac)$/;
const CT_EXT = {"video/mp4": "mp4", "video/webm": "webm", "video/x-matroska": "mkv", "video/quicktime": "mov",
  "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/ogg": "ogg", "audio/wav": "wav", "audio/flac": "flac"};
function classify(url, ct, size) {
  let u; try { u = new URL(url); } catch { return null; }
  if (!/^https?:$/.test(u.protocol) || /(^|\.)googlevideo\.com$/.test(u.hostname)) return null; // YouTube: handled by the quality list
  ct = (ct || "").split(";")[0].trim().toLowerCase();
  const path = u.pathname.toLowerCase();
  if (/mpegurl/.test(ct) || path.endsWith(".m3u8")) return {kind: "hls", ext: "mp4"};
  if (ct === "video/mp2t" || /\.(ts|m4s|aac|cmfv|cmfa)$/.test(path)) return null; // stream pieces
  const octet = ct === "application/octet-stream" || ct === "binary/octet-stream";
  if (!(/^(video|audio)\//.test(ct) || (octet && FILE_EXT.test(path)))) return null;
  if (size && size < 300 * 1024) return null; // tiny clips, ads, sound effects
  const ext = CT_EXT[ct] || (FILE_EXT.exec(path) || [])[0]?.slice(1) || (ct.startsWith("audio/") ? "mp3" : "mp4");
  return {kind: "file", ext};
}

// ---- remember what each tab played ---------------------------------------
const key = id => "t" + id;
const getItems = async tab => (await api.storage.session.get(key(tab)))[key(tab)] || [];
let chain = Promise.resolve();
const queued = fn => (chain = chain.then(fn).catch(() => {}));
function remember(tabId, item) {
  queued(async () => {
    const list = await getItems(tabId);
    if (list.some(x => x.url === item.url)) return;
    try { const t = await api.tabs.get(tabId); item.title = t.title || ""; item.page = t.url || ""; } catch {}
    list.push(item);
    await api.storage.session.set({[key(tabId)]: list.slice(-30)});
    api.action.setBadgeBackgroundColor({tabId, color: "#1a73e8"});
    api.action.setBadgeText({tabId, text: String(Math.min(list.length, 30))});
  });
}
api.tabs.onUpdated.addListener((id, ch) => {
  if (ch.status === "loading" && ch.url) queued(async () => { await api.storage.session.remove(key(id)); api.action.setBadgeText({tabId: id, text: ""}); });
});
api.tabs.onRemoved.addListener(id => queued(() => api.storage.session.remove(key(id))));

// ---- watch network requests ---------------------------------------------
const sent = new Map(), filter = {urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other"]};
const WANT = new Set(["referer", "origin", "user-agent"]);
const onSend = d => {
  const h = {};
  for (const x of d.requestHeaders || []) if (WANT.has(x.name.toLowerCase())) h[x.name] = x.value;
  sent.set(d.requestId, h);
  if (sent.size > 500) sent.delete(sent.keys().next().value);
};
try { api.webRequest.onSendHeaders.addListener(onSend, filter, ["requestHeaders", "extraHeaders"]); }
catch { api.webRequest.onSendHeaders.addListener(onSend, filter, ["requestHeaders"]); }
api.webRequest.onHeadersReceived.addListener(d => {
  if (d.tabId < 0 || (d.statusCode !== 200 && d.statusCode !== 206)) return;
  const h = {};
  for (const x of d.responseHeaders || []) h[x.name.toLowerCase()] = x.value;
  const total = /\/(\d+)$/.exec(h["content-range"] || "");
  const size = total ? +total[1] : +(h["content-length"] || 0);
  const c = classify(d.url, h["content-type"], size);
  if (c) remember(d.tabId, {id: crypto.randomUUID(), url: d.url, kind: c.kind, ext: c.ext, size, headers: sent.get(d.requestId) || {}});
}, filter, ["responseHeaders"]);

// ---- send to the app ------------------------------------------------------
async function cookieHeader(url) {
  try { return (await api.cookies.getAll({url})).map(c => c.name + "=" + c.value).join("; "); } catch { return ""; }
}
async function grab(tabId, id) {
  const it = (await getItems(tabId)).find(x => x.id === id);
  if (!it) return {error: "Expired. Play the video again."};
  const headers = {...it.headers};
  headers["User-Agent"] = headers["User-Agent"] || navigator.userAgent;
  if (!headers.Referer && it.page) headers.Referer = it.page;
  const ck = await cookieHeader(it.url);
  if (ck) headers.Cookie = ck;
  return post({action: "media", url: it.url, kind: it.kind, ext: it.ext, title: it.title, headers});
}
api.downloads.onCreated.addListener(async item => {
  const url = item.finalUrl || item.url;
  if (!/^https?:/.test(url)) return;
  const cfg = await post({action: "settings"});
  if (!cfg.capture) return; // app closed or capture switched off: browser keeps the download
  const headers = {"User-Agent": navigator.userAgent};
  if (item.referrer) headers.Referer = item.referrer;
  const ck = await cookieHeader(url);
  if (ck) headers.Cookie = ck;
  const r = await post({action: "capture", url, headers, filename: (item.filename || "").split(/[\\/]/).pop()});
  if (!r.error) api.downloads.cancel(item.id).then(() => api.downloads.erase({id: item.id})).catch(() => {});
});
api.runtime.onInstalled.addListener(() =>
  api.contextMenus.create({id: "g", title: "Download with GrabDM", contexts: ["page", "link", "video", "audio"]}));
api.contextMenus.onClicked.addListener(i => {
  const media = i.srcUrl && !i.srcUrl.startsWith("blob:") ? i.srcUrl : null;
  post({url: i.linkUrl || media || i.pageUrl});
});
api.runtime.onMessage.addListener((m, sender, reply) => {
  const tab = m.tabId ?? sender.tab?.id;
  (async () => {
    if (m.action === "detected") return (await getItems(tab)).map(({id, kind, ext, size}) => ({id, kind, ext, size}));
    if (m.action === "grab") return grab(tab, m.id);
    if (["formats", "download", "settings"].includes(m.action) || (!m.action && m.url)) return post(m);
    return {error: "Unknown request"};
  })().then(reply);
  return true;
});
if (typeof module !== "undefined") module.exports = {classify};
