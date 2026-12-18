"use strict";
/* mediapeek front end: plain JS, no build step.
 * Routes:  #/b/<folder>   browse a folder   (root = "")
 *          #/f/<file>     file details
 * Folder-scan results live only in this page's memory. */

const view = document.getElementById("view");
const crumbsEl = document.getElementById("crumbs");

const scans = new Map();      // folder path -> scan state
const filters = new Map();    // folder path -> filter text
const scrolls = new Map();    // hash -> scrollY
let renderToken = 0;

// ---------------------------------------------------------------- helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "checked" || k === "value" || k === "disabled") el[k] = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const enc = (p) => encodeURIComponent(p || "");
const browseHref = (p) => "#/b/" + enc(p);
const fileHref = (p) => "#/f/" + enc(p);

function fmtSize(n) {
  if (n == null) return "";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return i === 0 ? `${n} B` : `${n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)} ${u[i]}`;
}
function fmtRate(bps) {
  if (!bps) return "";
  return bps >= 1e6 ? `${(bps / 1e6).toFixed(1)} Mb/s` : `${Math.round(bps / 1e3)} kb/s`;
}
function fmtDur(s) {
  if (s == null) return "";
  s = Math.round(s);
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  const p = (x) => String(x).padStart(2, "0");
  return hh ? `${hh}:${p(mm)}:${p(ss)}` : `${mm}:${p(ss)}`;
}
function hdrChip(label) {
  if (!label) return null;
  const cls = label.includes("DV") ? "chip dv" : label === "SDR" ? "chip sdr" : "chip hdr";
  return h("span", { class: cls }, label);
}
async function api(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { const j = await r.json(); if (j.error) msg = j.error; } catch (_) { /* not json */ }
    throw new Error(msg);
  }
  return r;
}
function setCrumbs(list, currentLabel) {
  crumbsEl.replaceChildren();
  list.forEach((c, i) => {
    if (i) crumbsEl.append(h("span", { class: "sep", "aria-hidden": "true" }, "›"));
    crumbsEl.append(h("a", { href: browseHref(c.path) }, c.name));
  });
  if (currentLabel != null) {
    if (list.length) crumbsEl.append(h("span", { class: "sep", "aria-hidden": "true" }, "›"));
    crumbsEl.append(h("span", { class: "current", "aria-current": "page" }, currentLabel));
  }
  requestAnimationFrame(() => { crumbsEl.scrollLeft = crumbsEl.scrollWidth; });
}
const spinner = () => h("div", { class: "spinner", role: "status", "aria-label": "Loading" });

// ---------------------------------------------------------------- router
function route() {
  const hash = location.hash || "#/b/";
  const m = hash.match(/^#\/([bf])\/(.*)$/);
  const token = ++renderToken;
  if (!m) { location.replace("#/b/"); return; }
  let path;
  try { path = decodeURIComponent(m[2]); } catch (_) { path = ""; }
  const done = () => {
    if (token !== renderToken) return;
    const y = scrolls.get(hash);
    window.scrollTo(0, y || 0);
  };
  (m[1] === "b" ? renderBrowse(path, token) : renderFile(path, token)).then(done, done);
}
window.addEventListener("hashchange", route);
window.addEventListener("scroll", () => scrolls.set(location.hash || "#/b/", window.scrollY), { passive: true });

// ---------------------------------------------------------------- browse
async function renderBrowse(path, token) {
  view.replaceChildren(spinner());
  let data;
  try {
    data = await (await api("/api/browse?path=" + enc(path))).json();
  } catch (e) {
    if (token !== renderToken) return;
    setCrumbs([{ name: "Media", path: "" }]);
    view.replaceChildren(h("p", { class: "msg error" }, e.message),
      h("p", { class: "msg" }, h("a", { class: "btn", href: "#/b/" }, "Back to Media")));
    return;
  }
  if (token !== renderToken) return;
  const isRoot = data.path === "";
  setCrumbs(data.crumbs.slice(0, -1), data.crumbs[data.crumbs.length - 1].name);
  document.title = isRoot ? "mediapeek" : `${data.crumbs[data.crumbs.length - 1].name} · mediapeek`;

  const filterVal = filters.get(path) || "";
  const filter = h("input", {
    class: "filter", type: "search", placeholder: "Filter this folder…", value: filterVal,
    autocomplete: "off", autocapitalize: "off", spellcheck: "false", enterkeyhint: "search",
    "aria-label": "Filter this folder",
  });

  const dirList = h("ul", { class: "list" });
  const fileList = h("ul", { class: "list" });
  const dirTitle = h("div", { class: "section-title" }, isRoot ? "Libraries" : "Folders");
  const fileTitle = h("div", { class: "section-title" }, "Videos");
  const emptyMsg = h("p", { class: "empty" });
  const scanBox = h("section", { class: "scan" });

  const draw = () => {
    const q = filter.value.trim().toLowerCase();
    const match = (n) => !q || n.toLowerCase().includes(q);
    const dirs = data.dirs.filter((d) => match(d.name));
    const files = data.files.filter((f) => match(f.name));
    dirList.replaceChildren(...dirs.map((d) => h("li", null,
      h("a", { class: "row", href: browseHref(d.path) },
        h("span", { class: "ico", "aria-hidden": "true" }, isRoot ? "🗄️" : "📁"),
        h("span", { class: "main" }, h("div", { class: "name" }, d.name)),
        h("span", { class: "chev", "aria-hidden": "true" }, "›")))));
    fileList.replaceChildren(...files.map((f) => h("li", null,
      h("a", { class: "row", href: fileHref(f.path) },
        h("span", { class: "ico", "aria-hidden": "true" }, "🎬"),
        h("span", { class: "main" }, h("div", { class: "name" }, f.name)),
        h("span", { class: "end" }, fmtSize(f.size))))));
    dirTitle.hidden = dirList.hidden = dirs.length === 0;
    fileTitle.hidden = fileList.hidden = files.length === 0;
    const total = data.dirs.length + data.files.length;
    emptyMsg.textContent = total === 0
      ? (isRoot ? "No libraries found. Mount folders under /media." : "This folder has no subfolders or video files.")
      : (dirs.length + files.length === 0 ? "Nothing matches the filter." : "");
    emptyMsg.hidden = !emptyMsg.textContent;
    drawScan(scanBox, path, q);
  };
  filter.addEventListener("input", () => { filters.set(path, filter.value); draw(); });

  view.replaceChildren(
    h("div", { class: "toolbar" }, filter, isRoot ? null : scanControls(path, () => draw())),
    scanBox, emptyMsg, dirTitle, dirList, fileTitle, fileList);  // h() skips nulls
  const st = scans.get(path);
  if (st) st.redraw = () => { if (token === renderToken) drawScan(scanBox, path, filter.value.trim().toLowerCase()); };
  draw();
}

// ---------------------------------------------------------------- folder scan
function scanControls(path, redraw) {
  const st = scans.get(path);
  const running = st && st.status === "running";
  const rec = h("input", { type: "checkbox", checked: st ? st.recursive : false, disabled: running });
  const btn = running
    ? h("button", { class: "btn danger", type: "button", onclick: () => { st.controller.abort(); } }, "■ Stop scan")
    : h("button", { class: "btn primary", type: "button", onclick: () => startScan(path, rec.checked, redraw) },
        st ? "↻ Rescan this folder" : "🔍 Scan this folder");
  const bar = h("div", { class: "scanbar" }, btn, h("label", { class: "toggle" }, rec, "Subfolders"));
  if (st) st.controlsRedraw = () => bar.replaceWith(scanControls(path, redraw));
  return bar;
}

function startScan(path, recursive, redraw) {
  const old = scans.get(path);
  if (old && old.controller) old.controller.abort();
  const st = {
    path, recursive, status: "running", total: 0, done: 0, rows: [], truncated: false,
    controller: new AbortController(), sort: old ? old.sort : { key: "name", dir: 1 },
    redraw: null, controlsRedraw: null, error: null,
  };
  scans.set(path, st);
  route();  // re-render to swap controls and attach redraw hooks
  runScan(st).finally(() => {
    if (st.status === "running") st.status = "done";
    st.controlsRedraw && st.controlsRedraw();
    st.redraw && st.redraw();
  });
}

async function runScan(st) {
  let pending = false;
  const schedule = () => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; st.redraw && st.redraw(); });
  };
  try {
    const r = await api(`/api/scan?path=${enc(st.path)}&recursive=${st.recursive ? 1 : 0}`,
      { signal: st.controller.signal, cache: "no-store" });
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, i); buf = buf.slice(i + 1);
        if (!line.trim()) continue;
        const msg = JSON.parse(line);
        if (msg.type === "start") { st.total = msg.total; st.truncated = msg.truncated; st.limit = msg.limit; }
        else if (msg.type === "row" || msg.type === "error") { st.rows.push(msg); st.done++; }
        else if (msg.type === "done") st.status = "done";
        schedule();
      }
    }
  } catch (e) {
    if (e.name === "AbortError") st.status = "stopped";
    else { st.status = "error"; st.error = e.message; }
  }
}

const HDR_RANK = (s) => !s ? -1 : (s.includes("DV") ? 40 : 0) + (s.includes("HDR10+") ? 30 : s.includes("HDR10") ? 20 : s.includes("HLG") ? 10 : s === "SDR" ? 1 : 5);
const SORTS = [
  ["name", "Name", (r) => r.path.toLowerCase(), 1],
  ["res", "Resolution", (r) => r.pixels || 0, -1],
  ["codec", "Codec", (r) => (r.codec || "~").toLowerCase(), 1],
  ["hdr", "HDR", (r) => HDR_RANK(r.hdr), -1],
  ["audio", "Audio", (r) => (r.audio || "~").toLowerCase(), 1],
  ["size", "Size", (r) => r.size || 0, -1],
  ["bitrate", "Bitrate", (r) => r.bitrate || 0, -1],
];

function drawScan(box, path, q) {
  const st = scans.get(path);
  if (!st) { box.replaceChildren(); box.hidden = true; return; }
  box.hidden = false;
  const pct = st.total ? Math.round((st.done / st.total) * 100) : (st.status === "running" ? 0 : 100);
  const bar = h("div", { class: "progress" }, h("div"));
  bar.firstChild.style.width = pct + "%";
  const label = {
    running: st.total ? `Scanning ${st.done} / ${st.total}…` : "Listing files…",
    done: `Scanned ${st.done} file${st.done === 1 ? "" : "s"}${st.recursive ? " (incl. subfolders)" : ""}`,
    stopped: `Stopped at ${st.done} / ${st.total}`,
    error: `Scan failed: ${st.error}`,
  }[st.status];
  const errs = st.rows.filter((r) => r.type === "error").length;
  const head = [bar, h("div", { class: "progress-text" }, h("span", null, label),
    errs ? h("span", null, `${errs} error${errs === 1 ? "" : "s"}`) : null)];
  if (st.truncated) head.push(h("div", { class: "progress-text" }, `Only the first ${st.limit} files were scanned.`));
  if (st.status !== "running" && st.total === 0 && st.status !== "error") {
    box.replaceChildren(...head, h("p", { class: "empty" }, "No video files to scan here."));
    return;
  }

  const sorts = h("div", { class: "sorts", role: "toolbar", "aria-label": "Sort results" },
    SORTS.map(([key, name, , defDir]) => h("button", {
      type: "button", class: st.sort.key === key ? "on" : null, "aria-pressed": String(st.sort.key === key),
      onclick: () => {
        st.sort = st.sort.key === key ? { key, dir: -st.sort.dir } : { key, dir: defDir };
        drawScan(box, path, q);
      },
    }, name, st.sort.key === key ? (st.sort.dir > 0 ? " ↑" : " ↓") : "")));

  const [, , getter] = SORTS.find((s) => s[0] === st.sort.key);
  const rows = st.rows.filter((r) => !q || r.name.toLowerCase().includes(q)).slice().sort((a, b) => {
    const x = getter(a), y = getter(b);
    const c = x < y ? -1 : x > y ? 1 : 0;
    return c * st.sort.dir || a.path.localeCompare(b.path);
  });
  const prefix = path ? path + "/" : "";
  const list = h("ul", { class: "list results" }, rows.map((r) => {
    const rel = r.path.startsWith(prefix) ? r.path.slice(prefix.length) : r.path;
    const sub = rel.includes("/") ? rel.slice(0, rel.lastIndexOf("/")) : null;
    const chips = r.type === "error"
      ? [h("span", { class: "chip err" }, r.error)]
      : [
          r.res ? h("span", { class: "chip res" }, r.res) : null,
          r.codec ? h("span", { class: "chip" }, r.codec + (r.bit_depth && r.bit_depth > 8 ? ` ${r.bit_depth}-bit` : "")) : null,
          hdrChip(r.hdr),
          r.audio ? h("span", { class: "chip" }, r.audio + (r.audio_n > 1 ? ` +${r.audio_n - 1}` : "")) : h("span", { class: "chip dim" }, "no audio"),
          h("span", { class: "chip dim" }, fmtSize(r.size)),
          r.bitrate ? h("span", { class: "chip dim" }, fmtRate(r.bitrate)) : null,
          r.duration ? h("span", { class: "chip dim" }, fmtDur(r.duration)) : null,
        ];
    return h("li", null, h("a", { class: "row", href: fileHref(r.path) },
      h("span", { class: "main" },
        h("div", { class: "name" }, rel.slice(rel.lastIndexOf("/") + 1)),
        sub ? h("div", { class: "sub" }, sub) : null,
        h("div", { class: "chips" }, chips))));
  }));
  box.replaceChildren(...[...head, rows.length > 1 ? sorts : null, rows.length ? list : null,
    !rows.length && st.rows.length ? h("p", { class: "empty" }, "No scanned files match the filter.") : null]
    .filter(Boolean));
}

// ---------------------------------------------------------------- file view
function kv(fields) {
  const dl = h("dl", { class: "kv" });
  for (const [k, v] of Object.entries(fields)) dl.append(h("dt", null, k), h("dd", null, v));
  return dl;
}

async function renderFile(path, token) {
  const parts = path.split("/").filter(Boolean);
  const name = parts[parts.length - 1] || "";
  setCrumbs([{ name: "Media", path: "" },
    ...parts.slice(0, -1).map((p, i) => ({ name: p, path: parts.slice(0, i + 1).join("/") }))], name);
  document.title = `${name} · mediapeek`;
  view.replaceChildren(h("div", { class: "file-head" }, h("h1", null, name)), spinner());

  let data;
  try {
    data = await (await api("/api/info?path=" + enc(path))).json();
  } catch (e) {
    if (token !== renderToken) return;
    const folder = parts.slice(0, -1).join("/");
    view.replaceChildren(h("div", { class: "file-head" }, h("h1", null, name)),
      h("p", { class: "msg error" }, e.message),
      h("p", { class: "msg" }, h("a", { class: "btn", href: browseHref(folder) }, "‹ Back to folder")));
    return;
  }
  if (token !== renderToken) return;
  const s = data.summary;
  const v0 = s.video[0], a0 = s.audio.find((a) => a.default) || s.audio[0];

  const chips = h("div", { class: "chips" },
    v0 && v0.label ? h("span", { class: "chip res" }, v0.label) : null,
    v0 && v0.codec ? h("span", { class: "chip" }, v0.codec) : null,
    v0 ? hdrChip(v0.hdr) : null,
    a0 ? h("span", { class: "chip" }, [a0.codec, a0.channels].filter(Boolean).join(" ")) : null,
    s.audio.length > 1 ? h("span", { class: "chip dim" }, `${s.audio.length} audio`) : null,
    s.subtitles.length ? h("span", { class: "chip dim" }, `${s.subtitles.length} subs`) : null,
    s.general.Duration ? h("span", { class: "chip dim" }, s.general.Duration) : null,
    h("span", { class: "chip dim" }, fmtSize(data.size)));

  const cards = [];
  cards.push(h("section", { class: "card" }, h("h2", null, "General"),
    kv({ ...s.general, Chapters: s.chapters ? String(s.chapters) : "None" })));

  s.video.forEach((v, i) => cards.push(h("section", { class: "card" },
    h("h2", null, s.video.length > 1 ? `Video ${i + 1}` : "Video", v.label ? h("span", { class: "chip res" }, v.label) : null, hdrChip(v.hdr)),
    kv(v.fields))));

  s.audio.forEach((a, i) => cards.push(h("section", { class: "card" },
    h("h2", null, `Audio ${i + 1}`,
      a.language ? h("span", { class: "chip" }, a.language) : null,
      a.channels ? h("span", { class: "chip dim" }, a.channels) : null,
      a.default ? h("span", { class: "chip res" }, "Default") : null,
      a.forced ? h("span", { class: "chip hdr" }, "Forced") : null),
    kv(a.fields))));

  cards.push(h("section", { class: "card" },
    h("h2", null, "Subtitles", h("span", { class: "chip dim" }, String(s.subtitles.length))),
    s.subtitles.length
      ? h("ul", { class: "subs" }, s.subtitles.map((t, i) => h("li", null,
          h("span", { class: "lang" }, t.language || `Track ${i + 1}`),
          t.format ? h("span", { class: "chip" }, t.format) : null,
          t.default ? h("span", { class: "chip res" }, "Default") : null,
          t.forced ? h("span", { class: "chip hdr" }, "Forced") : null,
          t.title ? h("span", { class: "chip dim" }, t.title) : null)))
      : h("p", { class: "empty" }, "No subtitle tracks")));

  const pre = h("pre", { class: "text" });
  const copyBtn = h("button", { class: "btn", type: "button", hidden: true, onclick: async () => {
    try { await navigator.clipboard.writeText(pre.textContent); copyBtn.textContent = "Copied"; }
    catch (_) {
      const r = document.createRange(); r.selectNodeContents(pre);
      const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
      copyBtn.textContent = "Selected — copy it";
    }
  } }, "Copy");
  const report = h("details", { class: "report" }, h("summary", null, "Full report"),
    h("div", { class: "tools" }, copyBtn), pre);
  let loaded = false;
  report.addEventListener("toggle", async () => {
    if (!report.open || loaded) return;
    loaded = true;
    pre.textContent = "Loading…";
    try {
      pre.textContent = await (await api("/api/report?path=" + enc(path))).text();
      copyBtn.hidden = false;
    } catch (e) { pre.textContent = "Error: " + e.message; loaded = false; }
  });
  cards.push(report);

  view.replaceChildren(h("div", { class: "file-head" }, h("h1", null, data.name), chips), ...cards);
}

// ---------------------------------------------------------------- boot
if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
route();
