// The page plugin of the diff-review module (Plugin API 1.44+): the session's diff panel on the right, a button in the header,
// the /diff command, the agent's hint above the input. The server part of the module computes the diff and keeps the remarks
// (/api/mod/diff-review/…). Syntax highlighting is the page's highlight.js (hl.js), markdown "as rendered" is the page's renderer
// (markdown.js). The panel's strings are in strings.js, by the page language (hub.lang); the server gets the same language
// in `lang` with every request, so its errors and notes come in it too.
import { highlightRows, indentOf, isJson, isMarkdown, langOf, mdBlocks, prettyLine, splitPairs } from "./hl.js";
import { tr } from "./strings.js";

const BASE = "/api/mod/diff-review";
let LANG = "en";   // the page language: set from hub.lang in register()
const T = (key, params) => tr(LANG, key, params);

async function get(path) {
  let r;
  try { r = await fetch(BASE + path + (path.includes("?") ? "&" : "?") + "lang=" + encodeURIComponent(LANG), { headers: { "X-Hub": "1" } }); } catch { throw new Error(T("conn.none")); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || T("conn.status", { status: r.status }));
  return data;
}

// hub.post gives {data} or {error, status}
async function post(hub, path, body) {
  const r = await hub.post(BASE + path, { ...body, lang: LANG });
  if (!r || r.error) throw new Error(r?.error || T("conn.noanswer"));
  return r.data;
}

const word = (n) => T("remarks", { count: n });
const place = (a, file) => `${file}:${a.start === a.end ? a.start : `${a.start}–${a.end}`}`;
const BUSY = /^(busy|starting)$/;
const statusName = (code) => T("status." + (["U", "A", "D", "M", "R"].includes(code) ? code : "M"));
const CHUNK = 40;       // lines (or side-by-side rows) in one lazily built piece of a hunk
const NEAR = "1500px 0px", FAR = "5000px 0px";   // a chunk is built this close to the screen and torn down this far from it
const BIG_FILE = 800;   // lines in a file above which it is folded by default: the page does not draw thousands of lines at once

// icons: 16 px, stroke in the text colour (currentColor), like the page's icons
const ICONS = {
  refresh: '<path d="M13 8a5 5 0 1 1-1.6-3.7M13 2.5V5h-2.5"/>',
  close: '<path d="M4 4l8 8M12 4l-8 8"/>',
  expand: '<path d="M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5 9 7M2.5 13.5 7 9"/>',
  shrink: '<path d="M13.5 6.5h-4v-4M2.5 9.5h4v4M9.5 6.5 14 2M6.5 9.5 2 14"/>',
  wrap: '<path d="M2.5 4h11M2.5 8h8.5a2.5 2.5 0 0 1 0 5H8M2.5 12h2.5M9.5 11.2 8 13l1.5 1.8"/>',
  caret: '<path d="M6 4l4 4-4 4"/>',
  chevron: '<path d="M4 6l4 4 4-4"/>',
  check: '<path d="M3.5 8.5 6.5 11.5 12.5 4.5"/>',
  plus: '<path d="M8 3.5v9M3.5 8h9"/>',
  comment: '<path d="M3 3.5h10v7H8l-3 2.5v-2.5H3z"/>',
  fmt: '<path d="M6 3H4.5A1 1 0 0 0 3.5 4v2.5a1 1 0 0 1-1 1 1 1 0 0 1 1 1V11a1 1 0 0 0 1 1H6M10 3h1.5a1 1 0 0 1 1 1v2.5a1 1 0 0 0 1 1 1 1 0 0 0-1 1V11a1 1 0 0 1-1 1H10"/>',
  diff: '<path d="M8 3v6M5 6h6M5 12.5h6"/>',
  unified: '<rect x="2.5" y="2.5" width="11" height="4.5" rx="1"/><rect x="2.5" y="9" width="11" height="4.5" rx="1"/>',
  split: '<rect x="2.5" y="2.5" width="4.5" height="11" rx="1"/><rect x="9" y="2.5" width="4.5" height="11" rx="1"/>',
};
function icon(name, size = 16) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 16 16");
  s.setAttribute("width", size);
  s.setAttribute("height", size);
  s.setAttribute("fill", "none");
  s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "1.5");
  s.setAttribute("stroke-linecap", "round");
  s.setAttribute("stroke-linejoin", "round");
  s.setAttribute("aria-hidden", "true");
  s.classList.add("dr-icon");
  s.innerHTML = ICONS[name] || "";   // static strings above
  return s;
}

// panel settings live in the browser: width and wrapping are shared by all sessions
const store = {
  get(k) { try { return localStorage.getItem("diff-review." + k); } catch { return null; } },
  set(k, v) { try { v == null ? localStorage.removeItem("diff-review." + k) : localStorage.setItem("diff-review." + k, v); } catch { /* private mode */ } },
};
const MIN_W = 320;
let rowKnown = false, rowH = 19;   // px of one line: measured on the first built chunk, it sizes the placeholders of the chunks that are not built
const chunkOf = new WeakMap();   // chunk element → its controls (the observers find the chunk by its element)
const SPLIT_MIN = 700;   // px of panel width from which side by side fits: two columns of ~45 characters; below it the panel is unified

export default function register(hub) {
  LANG = hub.lang || "en";
  hub.addStyle("diff-review.css");
  const el = (tag, cls, text) => hub.el(tag, cls, text);
  const button = (cls, text, on, title) => {
    const b = el("button", cls, text);
    b.type = "button";
    if (title) { b.title = title; b.setAttribute("aria-label", title); }
    b.addEventListener("click", on);
    return b;
  };
  // a drop-down with a visible arrow: the page's own select arrow is lost under the panel's background, so the arrow is an icon over
  // the select (it lets clicks through: the click lands on the select and opens the list)
  const selectBox = (sel, cls) => {
    const box = el("span", "dr-selbox " + cls);
    box.append(sel, icon("chevron", 14));
    return box;
  };
  const iconBtn = (name, title, on, cls = "") => {
    const b = button("dr-ico " + cls, null, on, title);
    b.append(icon(name));
    return b;
  };
  const states = new Map();   // session name → panel state
  let width = Number(store.get("width")) || 0;   // px; 0 — the CSS default
  let nowrap = store.get("nowrap") === "1";
  let full = store.get("full") === "1";   // full width: one value for all sessions, kept across reloads; the panel opens like it was left
  let split = store.get("split") === "1";   // the owner's choice, unified by default (also at full width); it works only where the panel is wide enough
  let mdFn = null;   // the page's markdown renderer: loaded lazily; without it, a fallback on marked
  import("/static/js/markdown.js").then((m) => { mdFn = m.md; for (const s of states.values()) if (s.open && s.skel) bump(s); }).catch(() => {});
  const hlCache = new Map();   // diff hunk → highlighted lines

  function st(name) {
    let s = states.get(name);
    if (!s) {
      s = { name, open: false, data: null, loading: false, error: null, wt: null, count: 0, outdated: 0, rev: 0, drawn: -1, ctx: null,
            busy: null, editor: null, sel: null, msg: "", bad: false, sending: false, opened: new Set(), folded: new Set(), shown: new Set(),
            doc: new Map(), pretty: new Set(), fcache: new Map(), indexOpen: false, summaryAt: 0, hintGone: null, skel: null, msgTimer: 0 };
      states.set(name, s);
    }
    return s;
  }
  const splitOn = (s) => split && !s.narrow;   // side by side is drawn only if chosen and the panel is at least SPLIT_MIN wide
  const showing = (s) => s.open && (!s.ctx?.isOpen || s.ctx.isOpen());

  function bump(s) {
    s.rev++;
    if (s.ctx?.redraw) s.ctx.redraw(); else hub.redraw();   // the core before API 1.44 does not redraw the panel selectively
  }
  function setCount(s, count, outdated) {
    if (s.count === count && s.outdated === outdated) return;
    s.count = count;
    s.outdated = outdated;
    paintHeader(s);   // the counter in the session header
  }
  function say(s, text, bad) {
    s.msg = text;
    s.bad = !!bad;
    clearTimeout(s.msgTimer);
    if (text && !bad) s.msgTimer = setTimeout(() => { s.msg = ""; bump(s); }, 9000);
    bump(s);
  }

  // --- layout: width and "full width" -----------------------------------------------------------------------------
  // Classes on <html>: dr-on — the panel is on screen (width --dr-w instead of the standard one), dr-full — the diff takes the feed's place
  // (rules in diff-review.css; without them, on an old core, the standard panel with the core's own divider remains).
  function layout(s) {
    const R = document.documentElement, on = !!s && showing(s);
    R.classList.toggle("dr-on", on);
    R.classList.toggle("dr-full", on && full);
    if (width) R.style.setProperty("--dr-w", width + "px"); else R.style.removeProperty("--dr-w");
  }
  const roomFor = () => {
    const aside = document.querySelector(".app > aside");
    const left = aside && getComputedStyle(aside).display !== "none" ? aside.getBoundingClientRect().right : 0;
    return Math.max(MIN_W, innerWidth - left - 240);   // the feed keeps at least 240 px
  };
  const clampW = (w) => Math.round(Math.max(MIN_W, Math.min(w, roomFor())));
  function setWidth(s, w, keep) {
    width = w ? clampW(w) : 0;
    if (!keep) store.set("width", width || null);
    layout(s);
  }
  // the view settings are shared by all sessions: the other sessions' panels (open, not on screen now) are drawn again when they come back
  const staleOthers = (s) => { for (const o of states.values()) if (o !== s && o.open) o.rev++; };
  function setFull(s, on) {
    full = on;
    staleOthers(s);
    store.set("full", on ? "1" : null);
    layout(s);
    bump(s);
  }
  function setSplit(s, on) {
    split = on;
    store.set("split", on ? "1" : null);
    staleOthers(s);
    bump(s);
  }
  function setNowrap(s, on) {
    nowrap = on;
    store.set("nowrap", on ? "1" : null);
    staleOthers(s);
    bump(s);
  }

  function gripEl(s) {
    const g = el("div", "dr-grip");
    g.setAttribute("role", "separator");
    g.setAttribute("aria-orientation", "vertical");
    g.setAttribute("aria-label", T("grip.label"));
    g.title = T("grip.title");
    g.tabIndex = 0;
    const side = () => g.closest(".side");
    const sync = () => {
      const w = Math.round(side()?.getBoundingClientRect().width || 0);
      g.setAttribute("aria-valuenow", String(w));
      g.setAttribute("aria-valuemin", String(MIN_W));
      g.setAttribute("aria-valuemax", String(Math.round(roomFor())));
    };
    let drag = null;
    const move = (e) => { if (drag) setWidth(s, drag.right - e.clientX, true); };   // like the core's divider: listeners on the document, no pointer capture
    const end = () => {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", end);
      document.removeEventListener("pointercancel", end);
      if (!drag) return;
      drag = null;
      g.classList.remove("dr-dragging");
      document.body.classList.remove("resizing");
      store.set("width", width || null);
      sync();
    };
    g.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      e.preventDefault();
      drag = { right: side().getBoundingClientRect().right };
      g.classList.add("dr-dragging");
      document.body.classList.add("resizing");
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", end);
      document.addEventListener("pointercancel", end);
    });
    g.addEventListener("dblclick", () => { setWidth(s, 0); sync(); });
    g.addEventListener("focus", sync);
    g.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 64 : 16, dir = { ArrowLeft: 1, ArrowRight: -1 }[e.key];
      if (dir) { e.preventDefault(); setWidth(s, (side()?.getBoundingClientRect().width || MIN_W) + dir * step); sync(); }
      else if (e.key === "Home") { e.preventDefault(); setWidth(s, MIN_W); sync(); }
      else if (e.key === "End") { e.preventDefault(); setFull(s, true); }
      else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setWidth(s, 0); sync(); }
    });
    return g;
  }

  // --- loading and actions ------------------------------------------------------------------------------------------

  async function load(s, opts) {
    s.loading = true;
    s.error = null;
    bump(s);
    try {
      const q = new URLSearchParams({ session: s.name });
      if (s.wt) q.set("worktree", s.wt);
      if (opts?.base) q.set("base", opts.base);   // the server remembers the chosen comparison basis per session and copy
      const d = await get("/diff?" + q);
      s.data = d;
      s.wt = d.worktree || s.wt;
      if (opts?.base) s.refOpen = false;
      s.doc.forEach((v) => { v.text = null; v.error = null; });   // files may have changed: the rendered markdown is read again
      setCount(s, d.remarks.length, d.remarks.filter((r) => r.outdated).length);
    } catch (e) {
      s.error = e.message;
    } finally {
      s.loading = false;
      bump(s);
    }
  }
  async function summary(s) {
    s.summaryAt = Date.now();
    try {
      const d = await get("/summary?session=" + encodeURIComponent(s.name));
      setCount(s, d.count, d.outdated);
    } catch { /* the counter is not critical */ }
  }
  function open(s, wt, focus, opts) {
    s.open = true;
    if (wt) s.wt = wt;
    s.title = opts?.title || null;   // the task title from the agent (--title) or from the chosen work
    if (!opts?.keepChoices) s.choices = null;
    layout(s);
    bump(s);
    s.ctx?.open?.();
    layout(s);
    paintHeader(s);
    load(s, opts);
    if (focus) setTimeout(() => s.skel?.wrap.focus({ preventScroll: true }), 80);
  }
  function close(s) {
    s.open = false;
    s.glide = null;
    s.editor = null;
    s.ctx?.close?.();
    layout(s);
    bump(s);
    paintHeader(s);
  }
  // the agent finished a turn — the diff is different: refresh the panel, and for a closed panel the counter
  function watch(s, row) {
    const busy = BUSY.test(row?.state || "");
    if (s.busy && !busy) { if (s.open) load(s); else summary(s); }
    s.busy = busy;
  }

  async function saveRemark(s) {
    const e = s.editor;
    const text = (e.text || "").trim();
    if (!text) { e.error = T("editor.empty"); paintDock(s); return; }
    e.saving = true;
    e.error = "";
    paintDock(s);
    try {
      let saved;
      if (e.id) saved = await post(hub, "/remark/edit", { session: s.name, id: e.id, text });
      else if (e.general) saved = await post(hub, "/remark", { session: s.name, worktree: s.wt, base: s.data?.base_spec, general: true, text });
      else saved = await post(hub, "/remark", { session: s.name, worktree: s.wt, base: s.data?.base_spec, file: e.file, side: e.side, start: e.start, end: e.end, text });
      s.editor = null;
      s.msg = "";
      await load(s);
      glide(s, cardRect(s, e.id || saved?.id));   // the saved card comes to the middle of the panel
    } catch (err) {
      e.saving = false;
      e.error = err.message;
      paintDock(s);
    }
  }
  async function dropRemark(s, r) {
    try { await post(hub, "/remark/delete", { session: s.name, id: r.id }); await load(s); } catch (err) { say(s, err.message, true); }
  }
  async function accept(s, f, h, on) {
    try { await post(hub, "/accept", { session: s.name, worktree: s.wt, file: f.path, hunk: h.id, on }); await load(s); } catch (err) { say(s, err.message, true); }
  }
  async function send(s) {
    if (s.sending || !s.count) return;
    s.sending = true;
    s.msg = "";
    bump(s);
    try {
      const r = await post(hub, "/send", { session: s.name });
      s.sending = false;
      await load(s);
      say(s, T("sent.ok", { count: r.sent, trimmed: r.trimmed ? T("sent.trimmed") : "" }), false);
    } catch (err) {
      s.sending = false;
      say(s, T("sent.fail", { error: err.message }), true);
    }
  }
  // the file's markdown for the "as rendered" mode
  async function fetchDoc(s, path) {
    const d = s.doc.get(path) || { mode: "doc" };
    s.doc.set(path, d);
    if (d.loading || d.text != null) return;
    d.loading = true;
    d.error = null;
    try {
      const q = new URLSearchParams({ session: s.name, path });
      if (s.wt) q.set("worktree", s.wt);
      d.text = (await get("/file?" + q)).text;
    } catch (e) {
      d.error = e.message;
    } finally {
      d.loading = false;
      bump(s);
    }
  }
  function setView(s, f, mode) {
    s.doc.set(f.path, { ...(s.doc.get(f.path) || {}), mode, text: s.doc.get(f.path)?.text ?? null });
    if (mode === "doc") fetchDoc(s, f.path); else bump(s);
  }

  // --- line selection -----------------------------------------------------------------------------------------------

  // lines of one hunk → the remark's place; null if the lines come from different hunks
  function pick(rows) {
    if (!rows.length) return null;
    const { file, hunk } = rows[0].dataset;
    if (rows.some((r) => r.dataset.file !== file || r.dataset.hunk !== hunk)) return null;
    const news = rows.filter((r) => r.dataset.new !== undefined).map((r) => Number(r.dataset.new));
    const olds = rows.filter((r) => r.dataset.old !== undefined).map((r) => Number(r.dataset.old));
    const side = news.length ? "new" : "old";
    const nums = side === "new" ? news : olds;
    return { file, hunk, side, start: Math.min(...nums), end: Math.max(...nums) };
  }
  function startEditor(s, p, id, text) {
    s.editor = { ...p, id: id || null, text: text || "", error: "", saving: false };
    s.sel = null;
    bump(s);
    paintDock(s, true);
    // the form is in the bottom bar: bring what the remark is about (the picked lines, or the card being edited) to the middle of the diff area
    if (id) glide(s, cardRect(s, id)); else if (!p.general) glide(s, pickedRect(s));
  }

  // --- smooth scroll to a place -------------------------------------------------------------------------------------

  const cardRect = (s, id) => () => {
    const n = id && s.skel?.body.querySelector(`.dr-remark[data-id="${id}"]`);
    return n ? n.getBoundingClientRect() : null;
  };
  function pickedRect(s) {
    return () => {
      const rows = s.skel?.body.querySelectorAll(".dr-row.dr-picked");
      if (!rows?.length) return null;
      const a = rows[0].getBoundingClientRect(), z = rows[rows.length - 1].getBoundingClientRect();
      return { top: a.top, height: z.bottom - a.top };
    };
  }
  // Scrolls the diff area (not the window) smoothly so that the place rectOf() names ends up in the middle of what is visible. The place
  // may not be drawn yet (the chunk of lines is built a moment later), and every chunk built on the way changes the heights — the
  // target is recomputed then (kick), or the animation would end next to the place. The reader's own scrolling stops it (see skeleton).
  function glide(s, rectOf) {
    const body = s.skel?.body;
    if (!body) return;
    const g = s.glide = { tries: 0, pending: false, end: 0, kick: null, aim: null };
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    g.aim = () => {
      if (s.glide !== g || s.skel?.body !== body) return;
      const r = rectOf();
      if (!r) { if (g.tries++ < 20) setTimeout(g.aim, 50); else s.glide = null; return; }
      const box = body.getBoundingClientRect(), ch = body.clientHeight;
      const dy = r.height >= ch ? r.top - box.top - 8 : r.top + r.height / 2 - (box.top + ch / 2);   // a place taller than the area: its top
      const to = Math.max(0, Math.min(body.scrollHeight - ch, body.scrollTop + dy));
      if (calm) body.scrollTop = to;
      else {
        if (Math.abs(dy) > 2.5 * ch) body.scrollTop = Math.max(0, to - Math.sign(dy) * 1.5 * ch);   // far away: come close at once, glide the rest
        body.scrollTo({ top: to, behavior: "smooth" });
      }
      clearTimeout(g.end);
      g.end = setTimeout(() => { if (s.glide === g) s.glide = null; }, 1200);
    };
    g.kick = () => { if (!g.pending) { g.pending = true; setTimeout(() => { g.pending = false; g.aim(); }, 0); } };
    g.aim();
  }
  // the side of a line: a half of a side-by-side row names it (data-side); in the unified layout deleted lines are old, the rest new
  const sideOf = (row) => row.dataset.side || (row.dataset.t === "-" ? "old" : "new");
  function tap(s, row) {
    const side = sideOf(row);
    const n = Number(side === "new" ? row.dataset.new : row.dataset.old);
    const e = s.editor;
    if (e && !e.id && e.file === row.dataset.file && e.hunk === row.dataset.hunk && e.side === side) {   // the second touch extends the range
      e.start = Math.min(e.start, n);
      e.end = Math.max(e.end, n);
      markPicked(s);
      paintDock(s);
      return;
    }
    startEditor(s, { file: row.dataset.file, hunk: row.dataset.hunk, side, start: n, end: n });
  }
  document.addEventListener("selectionchange", () => {
    for (const s of states.values()) {
      if (!s.skel || !showing(s) || s.editor) continue;
      const g = getSelection();
      let sel = null;
      if (g && g.rangeCount && !g.isCollapsed && s.skel.body.contains(g.getRangeAt(0).commonAncestorContainer)) {
        const range = g.getRangeAt(0);
        const rows = [...s.skel.body.querySelectorAll(".dr-row")].filter((r) => range.intersectsNode(r));
        sel = rows.length ? pick(rows) || false : null;   // false — the selection spans several hunks
      }
      if (JSON.stringify(sel) !== JSON.stringify(s.sel)) { s.sel = sel; paintDock(s); }
    }
  });
  function markPicked(s) {
    const e = s.editor;
    for (const r of s.skel.body.querySelectorAll(".dr-row")) {
      const side = sideOf(r);
      const n = Number(side === "new" ? r.dataset.new : r.dataset.old);
      r.classList.toggle("dr-picked", !!e && !e.id && r.dataset.file === e.file && r.dataset.hunk === e.hunk && side === e.side && n >= e.start && n <= e.end);
    }
  }

  // --- panel --------------------------------------------------------------------------------------------------------

  function skeleton(s, root) {
    const wrap = el("div", "dr");
    wrap.tabIndex = -1;
    const head = el("div", "dr-head"), pick = el("div", "dr-pick"), bar = el("div", "dr-bar"), body = el("div", "dr-body"), dock = el("div", "dr-dock");
    body.setAttribute("tabindex", "-1");
    pick.hidden = true;
    wrap.append(gripEl(s), head, pick, bar, body, dock);
    wrap.addEventListener("keydown", (ev) => keys(s, ev));
    // side by side only fits a wide panel: the width is watched (dragging the divider, full width, the window), and the layout follows it
    body.addEventListener("pointerdown", (ev) => { body.dataset.selside = ev.target.closest?.(".dr-half")?.dataset.side || ""; });   // a text selection stays on the side where it started
    for (const ev of ["wheel", "touchstart", "pointerdown", "keydown"]) body.addEventListener(ev, () => { s.glide = null; }, { passive: true });   // the reader scrolls themselves: stop gliding
    root.replaceChildren(wrap);
    alignHead(wrap);
    const tight = (w) => w < SPLIT_MIN || window.matchMedia("(max-width: 760px)").matches;   // a phone's full-screen panel is unified whatever its width
    const fit = () => {
      const w = wrap.clientWidth;
      if (!w || !wrap.isConnected) return;
      const narrow = tight(w);
      if (narrow !== s.narrow) { s.narrow = narrow; bump(s); }
    };
    s.narrow = wrap.clientWidth > 0 && tight(wrap.clientWidth);
    if (window.ResizeObserver) { wrap._drFit?.disconnect(); wrap._drFit = new ResizeObserver(fit); wrap._drFit.observe(wrap); }
    return { wrap, head, pick, bar, body, dock, ta: null };
  }

  // The panel header is as high as the session header on the left, so the line under them is one line (themes set that height their own way,
  // so it is measured: from the top of the panel to the bottom of the page header). On a narrow screen the panel covers the feed: no alignment.
  function alignHead(wrap) {
    wrap._drObs?.disconnect();
    const page = document.querySelector("main > .head");
    const sync = () => {
      const h = page && wrap.isConnected && page.offsetParent ? page.getBoundingClientRect().bottom - wrap.getBoundingClientRect().top : 0;
      if (h >= 40 && h <= 160 && !window.matchMedia("(max-width: 760px)").matches) wrap.style.setProperty("--dr-head-h", h.toFixed(2) + "px");
      else wrap.style.removeProperty("--dr-head-h");
    };
    sync();
    if (!page || !window.ResizeObserver) return;
    const obs = new ResizeObserver(sync);   // the page header changes its height (a theme, a wrapped row), the panel moves (a banner above)
    obs.observe(page);
    obs.observe(wrap);
    wrap._drObs = obs;
  }

  // panel keys: j/k — next/previous file, f — full width, Esc — leave full width
  function keys(s, ev) {
    const tag = ev.target?.tagName;
    if (tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT" || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.key === "Escape" && full) { ev.preventDefault(); setFull(s, false); return; }
    if (ev.target?.classList?.contains("dr-grip")) return;
    const files = [...s.skel.body.querySelectorAll(".dr-file")];
    if ((ev.key === "j" || ev.key === "k") && files.length) {
      ev.preventDefault();
      const top = s.skel.body.getBoundingClientRect().top;
      const above = files.filter((f) => f.getBoundingClientRect().top < top - 4), below = files.filter((f) => f.getBoundingClientRect().top > top + 4);
      const to = ev.key === "j" ? below[0] : above[above.length - 1];
      to?.scrollIntoView({ block: "start" });
      to?.querySelector(".dr-fold")?.focus({ preventScroll: true });
    } else if (ev.key === "f") { ev.preventDefault(); setFull(s, !full); }
  }

  function stats(d) {
    let add = 0, del = 0;
    for (const f of d?.files || []) if (f.kind === "text") { add += f.add; del += f.del; }
    return { add, del };
  }

  function paintHead(s) {
    const { head, bar } = s.skel, d = s.data;
    head.replaceChildren();
    const title = el("div", "dr-heading");
    const name = s.title || d?.work?.title || d?.work?.name || T("head.diff");
    const strong = el("strong", "dr-title", name);
    strong.title = [name, d?.base].filter(Boolean).join("\n");   // one line in the panel; the whole title and what it is compared against on hover
    title.append(strong);
    const sub = [];
    if (d?.work) sub.push(((s.title || d.work.title) ? d.work.name + " · " : "") + (d.work.branch || ""));
    if (d?.files) {
      const { add, del } = stats(d);
      sub.push(T("files", { count: d.files.length }));
      if (add || del) sub.push(`+${add} −${del}`);
    }
    const subEl = el("div", "dr-sub");
    if (sub.length) subEl.append(el("span", "dr-base", sub.join(" · ")));
    if (s.busy) subEl.append(el("span", "dr-live", T("head.live")));
    title.append(subEl);
    head.append(title);
    const acts = el("div", "dr-acts");
    const wrapBtn = iconBtn("wrap", nowrap ? T("btn.wrap_on") : T("btn.wrap_off"), () => setNowrap(s, !nowrap), "dr-wrapbtn");
    wrapBtn.setAttribute("aria-pressed", String(!nowrap));
    const fullBtn = iconBtn(full ? "shrink" : "expand", full ? T("btn.full_off") : T("btn.full_on"), () => setFull(s, !full), "dr-fullbtn");
    fullBtn.setAttribute("aria-pressed", String(full));
    const refresh = iconBtn("refresh", T("btn.recalc"), () => load(s), s.loading ? "dr-spin" : "");
    if (d && !d.error) {   // a remark on the whole diff: an icon in the header, always at hand; the "how to remark" hint is its tooltip
      acts.prepend(iconBtn("comment", `${T("bar.general")}: ${T("bar.general_title")}. ${T("bar.hint")}`, () => startEditor(s, { general: true }), "dr-general-btn"));
    }
    if (d && !d.error && d.files?.length) {   // Unified | Side by side: two icons in the page's switch; where the panel is too narrow, the second is off with a hint
      const seg = el("div", "seg dr-viewseg");
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", T("view.label"));
      const on = splitOn(s);
      for (const [mode, tip] of [["unified", T("view.unified")], ["split", s.narrow ? T("view.split_narrow", { px: SPLIT_MIN }) : T("view.split")]]) {
        const b = button("dr-view-" + mode, null, () => { if (!(mode === "split" && s.narrow)) setSplit(s, mode === "split"); }, tip);
        b.append(icon(mode, 14));
        b.setAttribute("aria-pressed", String(mode === "split" ? on : !on));
        if (mode === "split" && s.narrow) { b.setAttribute("aria-disabled", "true"); b.classList.add("dr-off"); if (split) b.setAttribute("aria-pressed", "false"); }
        seg.append(b);
      }
      acts.append(seg);
    }
    if (!splitOn(s)) acts.append(wrapBtn);   // side by side always wraps long lines (the two halves stay aligned)
    acts.append(refresh, fullBtn, iconBtn("close", T("btn.close"), () => close(s)));
    head.append(acts);
    paintPick(s);
    bar.replaceChildren();
    bar.hidden = !(s.count || s.msg);   // no row at all while there is nothing to send and nothing to say
    if (s.count) {
      const count = el("span", "dr-count-line", word(s.count));
      if (s.outdated) count.append(el("span", "dr-stale-n", T("bar.stale", { count: s.outdated })));
      const go = button("btn primary small dr-send", s.sending ? T("bar.sending") : T("bar.send"), () => send(s), T("bar.send_title"));
      go.disabled = s.sending;
      bar.append(count, go);
    }
    if (s.msg) {
      const m = el("div", s.bad ? "dr-msg dr-bad" : "dr-msg", s.msg);
      m.setAttribute("role", s.bad ? "alert" : "status");
      bar.append(m);
    }
  }

  // the session's works (only what the agent worked on recently) and the comparison basis — as a compact strip under the header
  function chooseWork(s, path) {
    s.choices = null;
    s.title = null;
    s.wt = path;
    s.editor = null;
    s.refOpen = false;
    load(s);
  }
  function paintPick(s) {
    const { pick } = s.skel, d = s.data;
    pick.replaceChildren();
    const chooser = s.choices?.length ? s.choices : null;
    const ws = chooser || d?.worktrees || [];
    const showWorks = chooser || ws.length > 1;
    pick.hidden = !(showWorks || d?.bases);
    if (pick.hidden) return;
    if (chooser) pick.append(el("div", "dr-pick-note", s.findNote || T("pick.many")));
    const line = el("div", "dr-pickrow");   // one row: the work and the basis are two drop-downs side by side
    if (showWorks && !chooser) {
      const sel = el("select", "dr-wt");
      sel.setAttribute("aria-label", T("pick.works"));
      for (const w of ws) {
        const label = (w.title || w.name) + (w.branch ? " · " + w.branch : "") + (w.files ? " · " + T("files", { count: w.files }) : "");
        const op = el("option", null, label);
        op.value = w.path;
        op.selected = !!d && w.path === d.worktree;
        sel.append(op);
      }
      sel.title = sel.selectedOptions[0]?.textContent || "";
      sel.addEventListener("change", () => chooseWork(s, sel.value));
      line.append(selectBox(sel, "dr-worksel"));
    }
    if (showWorks && chooser) {
      const row = el("div", "dr-works");
      row.setAttribute("role", "group");
      row.setAttribute("aria-label", T("pick.works"));
      for (const w of ws) {
        const on = !chooser && d && w.path === d.worktree;
        const b = button("dr-work" + (on ? " dr-on" : ""), null, () => chooseWork(s, w.path), `${w.name}${w.branch ? " · " + w.branch : ""}${w.task ? " · " + w.task : ""}`);
        b.setAttribute("aria-pressed", String(!!on));
        b.append(el("span", "dr-work-t", w.title || w.name),
                 el("span", "dr-work-s", [w.title ? w.name : "", w.branch, w.files ? T("files", { count: w.files }) : ""].filter(Boolean).join(" · ")));
        row.append(b);
      }
      pick.append(row);
    }
    if (d?.bases && !chooser) {
      const row = line;
      const sel = el("select", "dr-wt");
      sel.setAttribute("aria-label", T("pick.compare_label"));
      sel.title = `${T("pick.compare")}: ${d.base || ""}`;
      const isRef = (d.base_spec || "").startsWith("ref:");
      for (const o of d.bases) { const op = el("option", null, o.label); op.value = o.id; op.selected = o.id === d.base_spec; sel.append(op); }
      const ro = el("option", null, isRef ? `${d.base_spec.slice(4)}` : T("pick.ref_option"));
      ro.value = "__ref";
      ro.selected = isRef || s.refOpen;
      sel.append(ro);
      sel.addEventListener("change", () => {
        if (sel.value === "__ref") { s.refOpen = true; paintPick(s); pick.querySelector(".dr-ref")?.focus(); return; }
        s.refOpen = false;
        load(s, { base: sel.value });
      });
      row.append(selectBox(sel, "dr-basesel"));
      if (isRef || s.refOpen) {
        const inp = el("input", "dr-ref");
        inp.type = "text";
        inp.placeholder = T("pick.ref_placeholder");
        inp.value = isRef ? d.base_spec.slice(4) : "";
        inp.setAttribute("aria-label", T("pick.ref_label"));
        inp.addEventListener("keydown", (e) => { if (e.key === "Enter" && inp.value.trim()) load(s, { base: "ref:" + inp.value.trim() }); });
        row.append(inp, button("btn small", T("pick.show"), () => { if (inp.value.trim()) load(s, { base: "ref:" + inp.value.trim() }); }));
      }
    }
    if (line.childElementCount) pick.append(line);
  }

  function remarkCard(s, r, old) {
    const card = el("div", "dr-remark" + (r.outdated ? " dr-outdated" : ""));
    card.dataset.id = r.id;   // glide() finds a freshly saved or edited card by it
    const top = el("div", "dr-remark-top");
    top.append(icon("comment", 14), el("span", "dr-where", r.kind === "general" ? T("dock.general") : place(r.anchor, r.file)));
    if (r.outdated) top.append(el("span", "dr-tag", T("remark.outdated")));
    card.append(top);
    if (old) {   // the place has been rewritten: show the hunk as it was
      const pre = el("pre", "dr-old");
      pre.textContent = r.anchor.frag.map(([t, x]) => t + x).join("\n");
      card.append(pre);
    }
    card.append(el("div", "dr-remark-text", r.text));
    const acts = el("div", "dr-remark-acts");
    let sure = false;
    const del = button("dr-link dr-danger", T("remark.delete"), () => {
      if (!sure) { sure = true; del.textContent = T("remark.sure"); setTimeout(() => { sure = false; del.textContent = T("remark.delete"); }, 3000); return; }
      dropRemark(s, r);
    });
    const place0 = r.kind === "general" ? { general: true } : { file: r.file, hunk: "", side: r.anchor.side, start: r.anchor.start, end: r.anchor.end };
    acts.append(button("dr-link", T("remark.edit"), () => startEditor(s, place0, r.id, r.text)), del);
    card.append(acts);
    return card;
  }

  // highlighting of a hunk's lines (cache by language, hunk id and line count)
  function lines(f, h) {
    const lang = langOf(f.path);
    const key = `${lang}|${h.id}|${h.rows.length}`;
    if (hlCache.has(key)) return hlCache.get(key);
    const got = highlightRows(window.hljs, h.rows, lang);
    if (hlCache.size > 600) hlCache.delete(hlCache.keys().next().value);
    hlCache.set(key, got);
    return got;
  }

  function pathEl(path) {
    const i = path.lastIndexOf("/"), box = el("span", "dr-path");
    if (i >= 0) box.append(el("span", "dr-dir", path.slice(0, i + 1)));
    box.append(el("span", "dr-name", path.slice(i + 1)));
    box.title = path;
    return box;
  }

  // A piece of a hunk's lines. It is an empty box of the right height until it comes near the screen (IntersectionObserver), then it is
  // built; far from the screen it is emptied again with its measured height kept, so the page holds a few hundred lines, not tens of thousands.
  function lazyChunk(s, n, build) {
    const box = el("div", "dr-chunk dr-chunk-empty");
    box.style.height = Math.round(n * rowH) + "px";
    const ch = {
      el: box, on: false,
      height() { return ch.on ? box.getBoundingClientRect().height : parseFloat(box.style.height) || 0; },
      mat(above) {
        if (ch.on) return;
        const was = above ? box.getBoundingClientRect().height : 0;
        ch.on = true;
        box.classList.remove("dr-chunk-empty");
        box.style.height = "";
        box.replaceChildren(...build());
        // a chunk above the screen is taller or shorter than its placeholder: the scroll position moves by the difference, so what the
        // reader sees (and the place a jump landed on) stays where it is
        if (above && s.skel) s.skel.body.scrollTop += box.getBoundingClientRect().height - was;
        s.glide?.kick();   // a smooth scroll to a place is on its way: the place has moved, aim again
        if (!rowKnown) {   // the real line height sizes the next placeholders; measured once (a measurement forces a layout)
          const first = box.querySelector(".dr-row");
          if (first && first.offsetHeight) { rowH = first.offsetHeight; rowKnown = true; }
        }
        if (s.editor) markPicked(s);
      },
      rel() {
        if (!ch.on) return;
        const h = box.getBoundingClientRect().height;
        ch.on = false;
        box.replaceChildren();
        box.classList.add("dr-chunk-empty");
        box.style.height = Math.round(h) + "px";
      },
    };
    chunkOf.set(box, ch);
    return ch;
  }
  // what a file's drawing depends on: while it is the same, the finished element is reused (a click in one file does not redraw the others)
  function fileSig(s, f, remarks, accepted) {
    const key = (h) => `${f.path}\n${h.id}`;
    const doc = s.doc.get(f.path);
    const own = remarks.filter((r) => r.file === f.path).map((r) => [r.id, r.text, r.outdated, r.anchor?.hunk_id, r.anchor?.side, r.anchor?.start, r.anchor?.end]);
    const pretty = [...s.pretty].filter((k) => k.startsWith(f.path + "\n"));
    return JSON.stringify([f.path, f.status, f.kind, f.add, f.del, (f.hunks || []).map((h) => [h.id, h.rows.length, accepted.has(key(h)), s.opened.has(key(h))]),
      s.folded.has(f.path), s.shown.has(f.path), doc ? [doc.mode, doc.text != null, doc.error, doc.loading] : 0, !!mdFn, splitOn(s), own, pretty, LANG]);
  }
  function fileCached(s, f, remarks, accepted) {
    const sig = fileSig(s, f, remarks, accepted), hit = s.fcache.get(f.path);
    if (hit && hit.sig === sig) return hit.el;
    for (const c of hit?.el._chunks || []) { s.skel?.io?.near.unobserve(c.el); s.skel?.io?.far.unobserve(c.el); chunkOf.delete(c.el); }
    const el0 = fileEl(s, f, remarks, accepted);
    // the file is drawn again (a remark was added): its pieces are empty boxes, and boxes of estimated heights would put the lines the reader
    // looks at somewhere else — the heights the old pieces had (measured before the repaint, see paintBody) are carried over
    const split = splitOn(s);
    if (hit?.heights && hit.split === split && hit.heights.length === el0._chunks.length) el0._chunks.forEach((c, i) => { c.el.style.height = Math.round(hit.heights[i]) + "px"; });
    s.fcache.set(f.path, { sig, el: el0, split });
    return el0;
  }

  function fileEl(s, f, remarks, accepted) {
    const sec = el("section", "dr-file");
    sec._chunks = [];
    sec.dataset.path = f.path;
    const rowsN = (f.hunks || []).reduce((n, h) => n + h.rows.length, 0);
    const big = rowsN > BIG_FILE;
    const fold = s.folded.has(f.path) || (big && !s.shown.has(f.path));
    const mode = isMarkdown(f.path) && f.kind === "text" && f.status !== "D" ? s.doc.get(f.path)?.mode || "src" : "src";
    const head = el("div", "dr-file-head");
    const caret = button("dr-ico dr-fold" + (fold ? "" : " dr-open"), null, () => {
      if (big) { s.shown.has(f.path) ? s.shown.delete(f.path) : s.shown.add(f.path); s.folded.delete(f.path); }
      else fold ? s.folded.delete(f.path) : s.folded.add(f.path);
      bump(s);
    }, fold ? T("file.expand") : T("file.collapse"));
    caret.append(icon("caret", 14));
    caret.setAttribute("aria-expanded", String(!fold));
    head.append(caret, pathEl(f.path));
    if (f.status !== "M") head.append(el("span", "dr-st dr-st-" + f.status, statusName(f.status)));
    const mine = remarks.filter((r) => r.file === f.path).length;
    if (mine) head.append(el("span", "dr-pill", String(mine)));
    if (f.kind === "text") {
      const st2 = el("span", "dr-stat");
      st2.append(el("span", "dr-plus", `+${f.add}`), " ", el("span", "dr-minus", `−${f.del}`));
      head.append(st2);
    }
    if (isMarkdown(f.path) && f.kind === "text" && f.status !== "D") {
      const seg = el("div", "seg dr-seg");
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", T("md.view"));
      for (const [m, label, tip] of [["src", T("md.source"), T("md.source_tip")], ["doc", T("md.doc"), T("md.doc_tip")]]) {
        const b = button("", label, () => setView(s, f, m), tip);
        b.setAttribute("aria-pressed", String(mode === m));
        seg.append(b);
      }
      head.append(seg);
    }
    sec.append(head);
    if (fold) {
      if (big && !s.folded.has(f.path)) sec.append(el("div", "dr-nolines", T("file.big", { count: rowsN })));
      return sec;
    }
    if (f.kind !== "text") { sec.append(el("div", "dr-nolines", T("file.binary"))); return sec; }
    if (mode === "doc") { sec.append(docView(s, f)); return sec; }
    const json = isJson(f.path);
    for (const h of f.hunks) {
      const key = `${f.path}\n${h.id}`, ok = accepted.has(key), open = s.opened.has(key);
      const hh = el("div", "dr-hunk-head" + (ok ? " dr-ok" : ""));
      const hc = button("dr-ico dr-fold" + (ok && !open ? "" : " dr-open"), null, () => { open ? s.opened.delete(key) : s.opened.add(key); bump(s); }, ok && !open ? T("hunk.show") : T("hunk.hide"));
      hc.append(icon("caret", 14));
      const [, range, ctx] = /^(@@.*?@@)\s?(.*)$/.exec(h.header) || [null, h.header, ""];
      const hdr = el("span", "dr-hdr");
      hdr.append(el("span", "dr-range", range));
      if (ctx) hdr.append(" ", el("span", "dr-ctx", ctx));
      hdr.title = h.header;
      const acc = button("dr-accept" + (ok ? " dr-on" : ""), null, () => accept(s, f, h, !ok), ok ? T("accept.undo") : T("accept.do"));
      if (ok) acc.append(icon("check", 14));
      acc.append(ok ? T("accept.done") : T("accept.act"));
      hh.append(hc, hdr, acc);
      sec.append(hh);
      if (ok && !open) continue;
      const here = remarks.filter((r) => !r.outdated && r.file === f.path && r.anchor.hunk_id === h.id);
      let html;   // the highlighting of the hunk is made when its first lines come on screen, not for the whole diff at once
      const hl = () => (html === undefined ? (html = lines(f, h)) : html);
      const scroller = el("div", "dr-lines");   // without wrapping, the lines of one hunk scroll sideways on their own, the headers stay in place
      const box = el("div", "dr-lines-in");
      scroller.append(box);
      sec.append(scroller);
      // one line of the diff: the whole line in the unified layout (side = null) or one half of a side-by-side row ("old" | "new")
      const lineEl = (row, i, side) => {
        const [t, o, n, text] = row;
        const r = el("div", "dr-row dr-" + (t === "+" ? "add" : t === "-" ? "del" : "ctx") + (side ? " dr-half" : ""));
        r.dataset.file = f.path;
        r.dataset.hunk = h.id;
        r.dataset.t = t;
        if (side) r.dataset.side = side;
        if (o !== null && side !== "new") r.dataset.old = o;
        if (n !== null && side !== "old") r.dataset.new = n;
        const num = button("dr-num", String(side ? (side === "old" ? o : n) : t === "-" ? o : n), () => tap(s, r), T("line.remark"));
        num.append(el("span", "dr-plusmark", "+"));
        const code = el("span", "dr-text");
        const marked = hl();
        if (marked && marked[i] != null) code.innerHTML = marked[i]; else code.textContent = text;   // hljs escapes the text
        code.style.setProperty("--ind", indentOf(text) + "ch");
        r.append(num, el("span", "dr-sign", t === " " ? "" : t === "-" ? "−" : "+"), code);
        let pre = null;
        if (json && t !== "-" && side !== "old") {
          const pretty = prettyLine(text);
          if (pretty) {
            const k = `${f.path}\n${h.id}\n${i}`, on = s.pretty.has(k);
            const fb = button("dr-fmt" + (on ? " dr-on" : ""), null, () => { on ? s.pretty.delete(k) : s.pretty.add(k); bump(s); }, on ? T("fmt.hide") : T("fmt.show"));
            fb.append(icon("fmt", 14));
            fb.setAttribute("aria-pressed", String(on));
            r.append(fb);
            if (on) {
              pre = el("pre", "dr-pretty");
              const ph = highlightRows(window.hljs, pretty.split("\n").map((x) => [" ", 0, 0, x]), "json");
              if (ph) pre.innerHTML = ph.join("\n"); else pre.textContent = pretty;
            }
          }
        }
        return { r, pre };
      };
      const cards = (mine, out) => {   // remarks sitting under a line: those whose last selected line it is, on that side
        for (const rem of here) {
          const a = rem.anchor, row = mine[a.side];
          if (row && (a.side === "new" ? row[2] : row[1]) === a.end) {
            const card = remarkCard(s, rem, false);
            if (splitOn(s) && a.side === "new") card.classList.add("dr-remark-r");   // under its own half
            out.push(card);
          }
        }
      };
      // the hunk's lines go in chunks that are built when they come near the screen and torn down when they are far away (lazyChunk)
      if (splitOn(s)) {
        // side by side: the old version on the left, the new one on the right, aligned by hunk; a filler faces an added or a deleted line
        const pairs = splitPairs(h.rows);
        for (let a = 0; a < pairs.length; a += CHUNK) {
          const part = pairs.slice(a, a + CHUNK);
          const ch = lazyChunk(s, part.length, () => {
            const out = [];
            for (const { l, r } of part) {
              const pair = el("div", "dr-srow");
              const pres = [];
              for (const [side, i] of [["old", l], ["new", r]]) {
                if (i === null) {
                  const fill = el("div", "dr-half dr-fill");
                  fill.dataset.side = side;
                  fill.setAttribute("aria-hidden", "true");
                  pair.append(fill);
                } else {
                  const { r: half, pre } = lineEl(h.rows[i], i, side);
                  pair.append(half);
                  if (pre) pres.push(pre);
                }
              }
              out.push(pair, ...pres);
              cards({ old: l === null ? null : h.rows[l], new: r === null ? null : h.rows[r] }, out);
            }
            return out;
          });
          box.append(ch.el);
          sec._chunks.push(ch);
        }
      } else {
        for (let a = 0; a < h.rows.length; a += CHUNK) {
          const end = Math.min(h.rows.length, a + CHUNK);
          const ch = lazyChunk(s, end - a, () => {
            const out = [];
            for (let i = a; i < end; i++) {
              const row = h.rows[i];
              const { r, pre } = lineEl(row, i, null);
              out.push(r);
              if (pre) out.push(pre);
              cards({ old: row[1] === null ? null : row, new: row[2] === null ? null : row }, out);
            }
            return out;
          });
          box.append(ch.el);
          sec._chunks.push(ch);
        }
      }
    }
    return sec;
  }

  // markdown "as rendered": the whole file, blocks with added lines are marked
  function docView(s, f) {
    const box = el("div", "dr-doc");
    const d = s.doc.get(f.path);
    if (!d || d.text == null) {
      if (!d || (!d.loading && !d.error)) fetchDoc(s, f.path);
      if (d?.error) {
        box.append(el("div", "dr-note dr-bad", T("doc.fail", { error: d.error })));
        box.append(button("dr-link", T("doc.source"), () => setView(s, f, "src")));
      } else box.append(el("div", "dr-note", T("doc.reading")));
      return box;
    }
    const added = new Set(), cur = f;
    let removed = 0;
    for (const h of cur.hunks) for (const r of h.rows) { if (r[0] === "+") added.add(r[2]); else if (r[0] === "-") removed++; }
    const info = el("div", "dr-doc-info");
    const infoText = T("doc.info", { added: added.size, removed: removed ? T("doc.removed", { count: removed }) : "" });
    info.append(el("span", null, infoText));
    info.title = infoText;   // one line in the panel, the whole sentence on hover
    box.append(info);
    let blocks = null;
    if (window.marked) { try { blocks = mdBlocks(window.marked, d.text); } catch { blocks = null; } }
    const doc = el("div", "dr-md");
    if (!blocks) {
      doc.append(renderMd(d.text));
    } else {
      for (const b of blocks) {
        const piece = el("div", "dr-md-block");
        let hit = false;
        for (let n = b.start; n <= b.end && !hit; n++) hit = added.has(n);
        if (hit) { piece.classList.add("dr-md-new"); piece.title = T("doc.changed"); }
        piece.append(renderMd(b.defs ? b.raw + "\n\n" + b.defs : b.raw));
        doc.append(piece);
      }
    }
    for (const a of doc.querySelectorAll("a[href]")) {   // the document's links do not navigate the hub page away
      if (/^https?:/i.test(a.getAttribute("href"))) { a.target = "_blank"; a.rel = "noopener noreferrer"; } else a.removeAttribute("href");
    }
    box.append(doc);
    return box;
  }
  function renderMd(text) {
    if (mdFn) return mdFn(text, { breaks: false });
    const d = el("div", "md");   // fallback: the page's marked + DOMPurify, without images and attachments
    if (window.marked && window.DOMPurify) d.innerHTML = window.DOMPurify.sanitize(window.marked.parse(text, { breaks: false }), { FORBID_TAGS: ["img", "video", "audio", "source", "iframe", "style", "form", "input", "button", "svg", "math"] });
    else { d.style.whiteSpace = "pre-wrap"; d.textContent = text; }
    return d;
  }

  function fileIndex(s, d, here) {
    const box = el("section", "dr-index");
    const head = el("div", "dr-index-head");
    const t = button("dr-index-toggle", null, () => { s.indexOpen = !s.indexOpen; bump(s); }, s.indexOpen ? T("index.hide") : T("index.show"));
    t.append(icon("caret", 14), T("index.title", { count: d.files.length }));
    t.classList.toggle("dr-open", s.indexOpen);
    t.setAttribute("aria-expanded", String(s.indexOpen));
    head.append(t);
    const allFolded = d.files.every((f) => s.folded.has(f.path));
    head.append(button("dr-link", allFolded ? T("index.expand_all") : T("index.collapse_all"), () => {
      for (const f of d.files) allFolded ? s.folded.delete(f.path) : s.folded.add(f.path);
      bump(s);
    }));
    box.append(head);
    if (!s.indexOpen) return box;
    const list = el("div", "dr-index-list");
    for (const f of d.files) {
      const n = here.filter((r) => r.file === f.path).length;
      const row = button("dr-index-row", null, () => {
        s.folded.delete(f.path);
        const jump = () => { const t2 = [...s.skel.body.querySelectorAll(".dr-file")].find((x) => x.dataset.path === f.path); t2?.scrollIntoView({ block: "start" }); };
        if (s.folded.has(f.path)) { bump(s); setTimeout(jump, 50); } else jump();
      }, f.path);
      const dot = el("span", "dr-dotst dr-dotst-" + f.status);
      dot.title = statusName(f.status);
      row.append(dot, pathEl(f.path));
      if (n) row.append(el("span", "dr-pill", String(n)));
      row.append(f.kind === "text" ? el("span", "dr-stat", `+${f.add} −${f.del}`) : el("span", "dr-stat", "binary"));
      list.append(row);
    }
    box.append(list);
    return box;
  }

  function emptyState(title, text, action) {
    const box = el("div", "dr-empty");
    const ic = el("div", "dr-empty-icon");
    ic.append(icon("diff", 20));
    box.append(ic, el("div", "dr-empty-title", title), el("div", "dr-empty-text", text));
    if (action) box.append(action);
    return box;
  }

  function paintBody(s) {
    const { body } = s.skel, d = s.data, top = body.scrollTop;
    for (const hit of s.fcache.values()) hit.heights = (hit.el._chunks || []).map((c) => c.height());   // while the pieces are still on the page
    body.replaceChildren();
    if (s.error) {
      body.append(emptyState(T("err.title"), s.error, button("btn", T("err.retry"), () => load(s))));
      return;
    }
    if (!d) {
      const sk = el("div", "dr-skel");
      sk.setAttribute("aria-busy", "true");
      sk.setAttribute("aria-label", T("skel.label"));
      for (let i = 0; i < 9; i++) sk.append(el("div", "dr-skel-line"));
      body.append(sk);
      return;
    }
    if (d.error) {
      const nogit = d.error_code === "no_git";   // the server names this case by a code, not by its text
      body.append(emptyState(nogit ? T("nogit.title") : T("git.title"), nogit ? T("nogit.text") : d.error, nogit ? null : button("btn", T("err.retry"), () => load(s))));
      return;
    }
    for (const n of d.notes || []) body.append(el("div", "dr-note", n));
    const accepted = new Set(d.accepted || []);
    const general = d.remarks.filter((r) => r.kind === "general");   // about the whole diff: no file, no lines, never outdated
    const lined = d.remarks.filter((r) => r.kind !== "general");
    const here = lined.filter((r) => r.wt === d.worktree);
    const away = lined.filter((r) => r.wt !== d.worktree);
    const old = here.filter((r) => r.outdated);
    if (general.length) {
      const g = el("section", "dr-group dr-group-general");
      g.append(el("h4", null, T("group.general", { count: general.length })));
      for (const r of general) g.append(remarkCard(s, r, false));
      body.append(g);
    }
    if (old.length) {
      const g = el("section", "dr-group dr-group-old");
      g.append(el("h4", null, T("group.outdated", { count: old.length })), el("p", "dr-group-lead", T("group.outdated_lead")));
      for (const r of old) g.append(remarkCard(s, r, true));
      body.append(g);
    }
    if (away.length) {
      const g = el("section", "dr-group");
      g.append(el("h4", null, T("group.away", { count: away.length })));
      for (const r of away) {
        const card = remarkCard(s, r, r.outdated);
        card.prepend(button("dr-link", T("group.go"), () => { s.wt = r.wt; load(s); }));
        g.append(card);
      }
      body.append(g);
    }
    if (!d.files.length) {
      const em = d.empty;
      const act = el("div", "dr-empty-acts");
      if (!s.loading) {
        for (const w of em?.works || []) act.append(button("btn small", T("empty.other_work", { name: w.title || w.name }), () => chooseWork(s, w.path)));
        for (const b of em?.bases || []) act.append(button("btn small", b.label, () => load(s, { base: b.id })));
        act.append(button("btn small", T("empty.recalc"), () => load(s)));
      }
      body.append(emptyState(T("empty.title"), s.loading ? T("empty.computing") : em?.text || T("empty.default", { base: d.base || T("empty.last") }), s.loading ? null : act));
    } else {
      if (d.files.length > 1) body.append(fileIndex(s, d, here));
      const live = new Set();
      for (const f of d.files) { body.append(fileCached(s, f, here, accepted)); live.add(f.path); }
      for (const k of s.fcache.keys()) if (!live.has(k)) s.fcache.delete(k);
    }
    body.scrollTop = top;
    watchChunks(s);
    markPicked(s);
  }

  // the chunks of the files on the page are watched by two observers (the scroll area is the root): near the screen — build, far — tear down
  function watchChunks(s) {
    const sk = s.skel;
    if (!sk.io && window.IntersectionObserver) {
      const make = (margin, on) => new IntersectionObserver((list) => {
        const top = sk.body.getBoundingClientRect().top;   // the real top of the scroll area (the entry's rootBounds includes the margin)
        for (const e of list) { const ch = chunkOf.get(e.target); if (ch) on(ch, e.isIntersecting, e.boundingClientRect.top < top); }
      }, { root: sk.body, rootMargin: margin });
      sk.io = { near: make(NEAR, (ch, yes, above) => { if (yes) ch.mat(above); }), far: make(FAR, (ch, yes) => { if (!yes) ch.rel(); }) };
    }
    for (const { el: sec } of s.fcache.values()) {
      for (const ch of sec._chunks || []) {
        if (!sk.io) ch.mat();   // no IntersectionObserver: everything is built at once, as before
        else { sk.io.near.observe(ch.el); sk.io.far.observe(ch.el); }
      }
    }
  }

  // bottom bar: the remark editor or an offer to leave a remark on the selection
  function paintDock(s, focus) {
    const { dock } = s.skel, e = s.editor;
    if (!e && s.sel === null) { dock.replaceChildren(); dock.hidden = true; s.skel.ta = null; return; }
    dock.hidden = false;
    if (!e) {
      dock.replaceChildren();
      if (s.sel === false) { dock.append(el("span", "dr-hint", T("dock.multi"))); return; }
      const b = button("btn primary dr-pri", T("dock.for_selection", { place: place(s.sel, s.sel.file) }), () => startEditor(s, s.sel));
      b.addEventListener("mousedown", (ev) => ev.preventDefault());   // the selection must not vanish before the click
      dock.append(b);
      return;
    }
    if (!s.skel.ta || s.skel.taFor !== e) {
      const ta = el("textarea", "dr-ta");
      ta.rows = 3;
      ta.placeholder = e.general ? T("dock.general_placeholder") : T("dock.placeholder");
      ta.setAttribute("aria-label", e.general ? T("dock.general_label") : T("dock.ta_label"));
      ta.addEventListener("input", () => { if (s.editor) s.editor.text = ta.value; });
      ta.addEventListener("keydown", (ev) => {
        if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") { ev.preventDefault(); saveRemark(s); }
        if (ev.key === "Escape") { ev.stopPropagation(); s.editor = null; bump(s); paintDock(s); }
      });
      ta.value = e.text;
      s.skel.ta = ta;
      s.skel.taFor = e;
    }
    const row = el("div", "dr-dock-row");
    const save = button("btn primary", e.saving ? T("dock.saving") : T("dock.save"), () => saveRemark(s), T("dock.save_title"));
    save.disabled = !!e.saving;
    const heading = e.general ? T(e.id ? "dock.general_edit" : "dock.general")
      : T(e.id ? "dock.edit" : "dock.remark", { place: place(e, e.file) });
    row.append(icon("comment", 14), el("span", "dr-where", heading), el("span", "dr-grow"),
               button("btn quiet", T("dock.cancel"), () => { s.editor = null; bump(s); paintDock(s); }, T("dock.cancel_title")), save);
    const keysHint = el("div", "dr-keys");
    keysHint.append(el("span", "dr-keys-kb", T("dock.keys")), T("dock.keys_tail"));
    const had = document.activeElement === s.skel.ta;   // a redraw must not take focus from someone who is typing
    dock.replaceChildren(row, s.skel.ta, keysHint);
    if (e.error) { const m = el("div", "dr-msg dr-bad", e.error); m.setAttribute("role", "alert"); dock.append(m); }
    if (focus || had) s.skel.ta.focus({ preventScroll: true });   // the diff scrolls by glide(), not by the browser
    markPicked(s);
  }

  function renderPanel(root, snap, ctx) {
    const s = st(ctx.session.name);
    s.ctx = ctx;
    watch(s, ctx.session);
    layout(s);
    if (!s.open) { root.classList.remove("dr-nowrap", "dr-split"); if (s.skel) { s.skel.io?.near.disconnect(); s.skel.io?.far.disconnect(); root.replaceChildren(); s.skel = null; } return; }
    if (!s.skel || !root.firstChild) {
      s.skel?.io?.near.disconnect(); s.skel?.io?.far.disconnect();
      s.skel = skeleton(s, root); s.drawn = -1; paintDock(s);
    }
    root.classList.toggle("dr-split", splitOn(s));
    root.classList.toggle("dr-nowrap", nowrap && !splitOn(s));
    if (s.drawn !== s.rev) {
      s.drawn = s.rev;
      const had = s.skel.wrap.contains(document.activeElement) && !s.skel.dock.contains(document.activeElement);
      paintHead(s); paintBody(s); paintDock(s);
      if (had && !s.skel.wrap.contains(document.activeElement)) s.skel.wrap.focus({ preventScroll: true });   // a redraw must not drop the keyboard from the page
    }
  }

  // --- places on the page -------------------------------------------------------------------------------------------

  const hintOf = (snap, name) => {
    const mods = snap?.mods?.["diff-review"] || {};
    for (const [k, v] of Object.entries(mods)) if (k.startsWith("h-") && v?.value?.session === name) return { ...v.value, rev: v.rev };
    return null;
  };

  hub.addSlot("session.aside", { id: "diff", opener: false, title: T("slot.title"), render: renderPanel });

  // the header and the hint are drawn from their own roots, both on a snapshot and right after their own actions: hub.redraw() does not guarantee them
  function paintHeader(s) {
    const root = s.hroot;
    if (!root) return;
    const hint = hintOf(hub.snapshot(), s.name);
    const sig = `${s.count}|${s.outdated}|${showing(s)}|${hint ? hint.rev : ""}`;
    if (root.dataset.sig === sig) return;
    root.dataset.sig = sig;
    const b = button("btn quiet dr-hbtn" + (showing(s) ? " dr-active" : ""), null, () => (showing(s) ? close(s) : open(s, null, true)),
                     T("header.title"));
    b.append(icon("diff", 14), el("span", "dr-hlabel", T("slot.title")));
    b.setAttribute("aria-pressed", String(!!showing(s)));
    if (s.count) b.append(el("span", "dr-badge", String(s.count)));
    if (hint) b.append(el("span", "dr-dot"));
    b.setAttribute("aria-label", [T("slot.title"), s.count ? word(s.count) : "", hint ? T("header.hint") : ""].filter(Boolean).join(", "));
    root.replaceChildren(b);
  }
  function paintHint(s) {
    const root = s.proot;
    if (!root) return;
    const hint = hintOf(hub.snapshot(), s.name);
    if (s.hintSeen === undefined) { s.hintSeen = true; s.autoSeen = hint ? hint.rev : null; }   // a hint that was already up when the page opened is a button; a new one opens by itself (the page clock is not compared with the server clock)
    const sig = hint && s.hintGone !== hint.rev ? String(hint.rev) : "";
    if (root.dataset.sig === sig) return;
    root.dataset.sig = sig;
    root.hidden = !sig;   // an empty slot root would be drawn as an empty plate
    if (!sig) { root.replaceChildren(); return; }
    const gone = () => { s.hintGone = hint.rev; post(hub, "/hint/dismiss", { session: s.name }).catch(() => {}); paintHint(s); paintHeader(s); };
    const opts = { base: hint.base, title: hint.title };
    // the owner asked for the diff themselves, the agent ran `hub diff open` — the panel opens at once on these changes; an old hint
    // (the page was opened later) remains a button
    if (s.autoSeen !== hint.rev) {
      s.autoSeen = hint.rev;
      s.hintGone = hint.rev;
      post(hub, "/hint/dismiss", { session: s.name }).catch(() => {});
      setTimeout(() => { open(s, hint.worktree, true, opts); paintHeader(s); }, 0);
      root.hidden = true;
      return;
    }
    const row = el("div", "dr-suggest");
    row.setAttribute("role", "status");
    row.append(icon("diff", 16), el("span", "dr-suggest-text", hint.title ? T("hint.shows", { title: hint.title }) : T("hint.suggests")),
               button("btn primary small", T("hint.open"), () => { gone(); open(s, hint.worktree, true, opts); }),
               iconBtn("close", T("hint.dismiss"), gone));
    root.replaceChildren(row);
  }

  hub.addSlot("session.header", { id: "diff-btn", render(root, snap, { session }) {
    const s = st(session.name);
    s.hroot = root;
    watch(s, session);
    if (!s.summaryAt || Date.now() - s.summaryAt > 60000) summary(s);
    paintHeader(s);
  } });

  hub.addSlot("session.composer", { id: "diff-hint", render(root, snap, { session }) {
    const s = st(session.name);
    s.proot = root;
    paintHint(s);
  } });

  // `/diff` — the agent's current or last work; `/diff <text>` — the best match among its tasks and works (name, brief, branch,
  // copy, repository); several equal ones — a short choice among only those
  hub.addCommand({ name: "diff", args: T("cmd.args"), hint: T("cmd.hint"),
    async run(args, ctx) {
      const s = st(ctx.name || ctx.session?.name);
      const text = (Array.isArray(args) ? args.join(" ") : String(args ?? "")).trim();
      if (!text) { open(s); return; }
      const r = await get("/find?" + new URLSearchParams({ session: s.name, q: text }));
      if (r.chosen) { open(s, r.chosen.path, true); return; }
      if (r.choices?.length) { s.findNote = r.note; s.choices = r.choices; open(s, null, true, { keepChoices: true }); return; }
      open(s);
      return r.note;
    } });
}
