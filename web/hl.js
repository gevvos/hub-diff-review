// Parsing and highlighting of diff lines for the diff-review panel. Pure functions without DOM: highlight.js and marked are passed in
// as arguments (on the hub page they are globals: hljs from /vendor/highlight.min.js, marked from /vendor/marked.min.js), so the module
// can be tested without a page (hl.selftest.js).

const EXT = {
  js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "javascript", ts: "typescript", tsx: "typescript", mts: "typescript",
  py: "python", rb: "ruby", go: "go", rs: "rust", java: "java", kt: "kotlin", swift: "swift", c: "c", h: "c", cc: "cpp", cpp: "cpp",
  hpp: "cpp", cs: "csharp", php: "php", lua: "lua", r: "r", pl: "perl", sql: "sql", sh: "bash", bash: "bash", zsh: "bash",
  json: "json", jsonc: "json", jsonl: "json", webmanifest: "json", yml: "yaml", yaml: "yaml", toml: "ini", ini: "ini", cfg: "ini",
  env: "bash", css: "css", scss: "scss", less: "less", html: "xml", htm: "xml", xml: "xml", svg: "xml", vue: "xml", plist: "xml",
  md: "markdown", markdown: "markdown", mdx: "markdown", graphql: "graphql", diff: "diff", patch: "diff", mk: "makefile",
};
const NAMES = { Makefile: "makefile", Dockerfile: "bash", Gemfile: "ruby", Rakefile: "ruby", ".gitignore": "bash", ".env": "bash" };

/** The highlight.js language by file name; null means no highlighting. */
export function langOf(path) {
  const name = String(path || "").split("/").pop();
  if (NAMES[name]) return NAMES[name];
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? EXT[name.slice(dot + 1).toLowerCase()] || null : null;
}
export const isMarkdown = (path) => /\.(md|markdown)$/i.test(String(path || ""));
export const isJson = (path) => /\.(json|jsonc|webmanifest)$/i.test(String(path || ""));

/** HTML from hljs → an array of HTML per line: open spans are closed at the end of a line and reopened on the next
 * (a multi-line comment or string stays coloured on each of its lines). */
export function splitHtml(html) {
  const out = [], open = [];
  let cur = "";
  const re = /<span[^>]*>|<\/span>|\n|[^<\n]+/g;
  let m;
  while ((m = re.exec(html))) {
    const t = m[0];
    if (t === "\n") { out.push(cur + "</span>".repeat(open.length)); cur = open.join(""); }
    else if (t.startsWith("</")) { open.pop(); cur += t; }
    else if (t[0] === "<") { open.push(t); cur += t; }
    else cur += t;
  }
  out.push(cur + "</span>".repeat(open.length));
  return out;
}

const MAX_HL = 80000;   // characters in a hunk: more than that means no highlighting, the page must not hang

/** Highlighting of the lines of one hunk: rows are [type, old_number, new_number, text]. The old and new sides are each highlighted
 * as a whole text (context is taken from the new one), so a line inside a multi-line construct is coloured correctly.
 * Returns HTML per line or null (no highlighter/language, a hunk too large, something did not add up). */
export function highlightRows(hljs, rows, lang) {
  if (!hljs || !lang || !hljs.getLanguage?.(lang)) return null;
  const side = (keep) => rows.filter((r) => r[0] !== keep).map((r) => r[3]).join("\n");
  const news = side("-"), olds = side("+");
  if (news.length + olds.length > MAX_HL) return null;
  try {
    const one = (text) => splitHtml(hljs.highlight(text, { language: lang, ignoreIllegals: true }).value);
    const del = rows.some((r) => r[0] === "-");
    const hn = one(news), ho = del ? one(olds) : [];
    const n = rows.filter((r) => r[0] !== "-").length, o = rows.filter((r) => r[0] !== "+").length;
    if (hn.length !== n || (del && ho.length !== o)) return null;
    let i = 0, j = 0;   // counted for each side separately: context is present in both
    return rows.map((r) => {
      if (r[0] === "-") return ho[j++];
      if (r[0] === " ") j++;
      return hn[i++];
    });
  } catch {
    return null;
  }
}

/** Side-by-side layout of one hunk: rows are [type, old_number, new_number, text]; the result is a list of {l, r}, the indexes of
 * the rows shown on the left (old) and right (new) side of one line, null for an empty filler. Context is on both sides; a run of
 * deleted lines followed by a run of added ones is paired line by line (the longer run is padded with fillers); a lone deletion or
 * addition faces a filler. Every row index appears exactly once on the side it belongs to, in order. */
export function splitPairs(rows) {
  const out = [];
  let i = 0;
  while (i < rows.length) {
    if (rows[i][0] !== "-" && rows[i][0] !== "+") { out.push({ l: i, r: i }); i++; continue; }
    const dels = [], adds = [];
    while (i < rows.length && rows[i][0] === "-") dels.push(i++);
    while (i < rows.length && rows[i][0] === "+") adds.push(i++);
    for (let k = 0; k < Math.max(dels.length, adds.length); k++) out.push({ l: dels[k] ?? null, r: adds[k] ?? null });
  }
  return out;
}

/** The indent width of a line in "columns" (tab = 4), at most 40: a hanging indent for wrapped lines. */
export function indentOf(text) {
  let n = 0;
  for (const ch of String(text)) {
    if (ch === " ") n++;
    else if (ch === "\t") n += 4;
    else break;
  }
  return Math.min(n, 40);
}

/** A long json line (a value or "key: value") that can be shown with indentation: a text string or null.
 * The diff itself does not change; this is an additional view under the line. */
export function prettyLine(text) {
  const s = String(text).trim().replace(/,$/, "");
  if (s.length < 60 || !/[{[]|"\s*:\s*"/.test(s)) return null;
  const tries = [[s, "", ""]];
  const kv = s.match(/^("(?:[^"\\]|\\.)*"\s*:\s*)([\s\S]+)$/);
  if (kv) tries.push([kv[2], kv[1], ""]);
  if (/^"(?:[^"\\]|\\.)*"\s*:/.test(s)) tries.push(["{" + s + "}", "", "inner"]);   // several "key: value" pairs in one line
  for (const [t, head, mode] of tries) {
    try {
      const v = JSON.parse(t);
      if (!v || typeof v !== "object") continue;
      let out = JSON.stringify(v, null, 2);
      if (mode === "inner") out = out.split("\n").slice(1, -1).map((l) => l.slice(2)).join("\n");
      if (out.includes("\n")) return head + out;
    } catch { /* not json */ }
  }
  return null;
}

/** Markdown blocks with line numbers (as in the file): [{raw, start, end, type}], for colouring changed blocks in the
 * "as rendered" mode. defs are link definitions, added to every block so that [text][ref] does not break. */
export function mdBlocks(marked, text) {
  const src = String(text).replace(/\r\n?/g, "\n");
  const tokens = marked.lexer(src);
  // marked removes link definitions from the token list (they live in tokens.links), so the "sum of raw" does not equal the file:
  // we look up each block's place in the source in order, rather than counting lines one after another
  const defs = Object.entries(tokens.links || {}).map(([k, v]) => `[${k}]: ${v.href}${v.title ? ` "${v.title}"` : ""}`).join("\n");
  const out = [];
  let pos = 0, line = 1, seen = 0;   // seen: up to which character the line breaks are already counted
  for (const t of tokens) {
    const raw = t.raw || "";
    const at = src.indexOf(raw, pos);
    if (at < 0 || !raw) continue;
    line += (src.slice(seen, at).match(/\n/g) || []).length;
    seen = at;
    const body = raw.replace(/\n+$/, "");
    const end = line + (body.match(/\n/g) || []).length;
    if (t.type !== "space" && body) out.push({ raw, start: line, end, type: t.type, defs });
    pos = at + raw.length;
  }
  return out;
}
