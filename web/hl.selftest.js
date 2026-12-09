// Self-test of hl.js. Without node (some machines do not have it) it can be run on the hub page: in the console
//   (await import("/mod/diff-review/web/hl.selftest.js")).selftest(window.hljs, window.marked)
// With node: `node hl.selftest.js` (there is no hljs or marked there, so only the pure part is tested). Returns a list of failures.
import { highlightRows, indentOf, isJson, isMarkdown, langOf, mdBlocks, prettyLine, splitHtml, splitPairs } from "./hl.js";

export function selftest(hljs, marked) {
  const bad = [];
  const eq = (name, got, want) => { if (JSON.stringify(got) !== JSON.stringify(want)) bad.push(`${name}: ${JSON.stringify(got)} ≠ ${JSON.stringify(want)}`); };

  eq("lang py", langOf("a/b/app.py"), "python");
  eq("lang md", langOf("README.MD"), "markdown");
  eq("lang json", langOf("package.json"), "json");
  eq("lang yaml", langOf("x/ci.yml"), "yaml");
  eq("lang html", langOf("i.html"), "xml");
  eq("lang ts", langOf("a.ts"), "typescript");
  eq("lang sh", langOf("run.sh"), "bash");
  eq("lang name", langOf("Dockerfile"), "bash");
  eq("lang unknown", langOf("a.xyz"), null);
  eq("lang bare", langOf("LICENSE"), null);
  eq("is md", [isMarkdown("a.md"), isMarkdown("a.markdown"), isMarkdown("a.mdx"), isMarkdown("md")], [true, true, false, false]);
  eq("is json", [isJson("a.json"), isJson("a.jsonl")], [true, false]);

  eq("indent", [indentOf("    x"), indentOf("\t\tx"), indentOf("x"), indentOf(" ".repeat(90) + "x")], [4, 8, 0, 40]);

  // a multi-line span is closed at the end of a line and reopened
  eq("split", splitHtml('a<span class="c">b\nc</span>d\ne'), ['a<span class="c">b</span>', '<span class="c">c</span>d', "e"]);
  eq("split nested", splitHtml('<span class="a"><span class="b">x\ny</span>z</span>'),
     ['<span class="a"><span class="b">x</span></span>', '<span class="a"><span class="b">y</span>z</span>']);
  eq("split entities", splitHtml("a &lt; b\n&amp;"), ["a &lt; b", "&amp;"]);
  eq("split empty", splitHtml(""), [""]);

  eq("pretty short", prettyLine('{"a": 1}'), null);
  eq("pretty text", prettyLine("just a long line of text without any json in it, " + "x".repeat(40)), null);
  const long = '{"name": "diff-review", "items": [1, 2, 3], "nested": {"deep": true, "more": "text goes here"}}';
  eq("pretty object", prettyLine(long)?.split("\n")[0], "{");
  eq("pretty keeps data", JSON.parse(prettyLine(long)), JSON.parse(long));
  const kv = '  "scripts": {"build": "vite build --mode production", "test": "vitest run --coverage"},';
  const pk = prettyLine(kv);
  eq("pretty key", pk?.split("\n")[0], '"scripts": {');
  eq("pretty key tail", pk?.split("\n").pop(), "}");
  const multi = '    "build": "vite build --mode production", "test": "vitest run --coverage --reporter=verbose", "lint": "eslint ."';
  eq("pretty pairs", prettyLine(multi)?.split("\n"), ['"build": "vite build --mode production",', '"test": "vitest run --coverage --reporter=verbose",', '"lint": "eslint ."']);

  // side by side: hunk lines aligned in pairs {l: old row, r: new row}, null is a filler
  const P = (rows) => splitPairs(rows);
  const C = (o, n) => [" ", o, n, "c"], D = (o) => ["-", o, null, "d"], A = (n) => ["+", null, n, "a"];
  eq("pairs context", P([C(1, 1), C(2, 2)]), [{ l: 0, r: 0 }, { l: 1, r: 1 }]);
  eq("pairs replace", P([C(1, 1), D(2), A(2), C(3, 3)]), [{ l: 0, r: 0 }, { l: 1, r: 2 }, { l: 3, r: 3 }]);
  eq("pairs more deletions", P([D(1), D(2), D(3), A(1)]), [{ l: 0, r: 3 }, { l: 1, r: null }, { l: 2, r: null }]);
  eq("pairs more additions", P([D(1), A(1), A(2), A(3)]), [{ l: 0, r: 1 }, { l: null, r: 2 }, { l: null, r: 3 }]);
  eq("pairs lone deletion", P([C(1, 1), D(2), C(3, 2)]), [{ l: 0, r: 0 }, { l: 1, r: null }, { l: 2, r: 2 }]);
  eq("pairs lone addition", P([C(1, 1), A(2), C(2, 3)]), [{ l: 0, r: 0 }, { l: null, r: 1 }, { l: 2, r: 2 }]);
  eq("pairs two changes", P([D(1), A(1), C(2, 2), D(3), D(4), A(3)]), [{ l: 0, r: 1 }, { l: 2, r: 2 }, { l: 3, r: 5 }, { l: 4, r: null }]);
  eq("pairs empty", P([]), []);
  {
    // every row is on its own side exactly once, in order, whatever the hunk
    const rows = [C(1, 1), D(2), D(3), A(2), A(3), A(4), C(4, 5), A(6), D(5), C(6, 7)];
    const pr = P(rows), left = pr.map((p) => p.l).filter((x) => x !== null), right = pr.map((p) => p.r).filter((x) => x !== null);
    eq("pairs old side", left, rows.map((r, i) => (r[0] !== "+" ? i : null)).filter((x) => x !== null));
    eq("pairs new side", right, rows.map((r, i) => (r[0] !== "-" ? i : null)).filter((x) => x !== null));
  }

  if (marked) {
    const text = "# T\n\npara one\nline two\n\n- a\n\n- b\n\n```js\nlet x;\n\nlet y;\n```\n\n[l][r]\n\n[r]: https://example.org\n";
    const bl = mdBlocks(marked, text);
    eq("md blocks", bl.map((b) => [b.type, b.start, b.end]), [["heading", 1, 1], ["paragraph", 3, 4], ["list", 6, 8], ["code", 10, 14], ["paragraph", 16, 16]]);
    eq("md defs", bl[4]?.defs, "[r]: https://example.org");
    eq("md blocks after a definition", mdBlocks(marked, "[r]: https://e.org\n\nfirst\n\nsecond\n").map((b) => [b.start, b.end]), [[3, 3], [5, 5]]);
    eq("md crlf", mdBlocks(marked, "a\r\n\r\nb\r\n").map((b) => [b.start, b.end]), [[1, 1], [3, 3]]);
  }

  if (hljs) {
    const rows = [[" ", 1, 1, "/* start"], ["-", 2, null, "old inside comment */"], ["+", null, 2, "new inside comment */"], [" ", 3, 3, "let x = 1;"]];
    const h = highlightRows(hljs, rows, "javascript");
    eq("hl rows", h?.length, 4);
    // a line inside a multi-line comment stays a comment on both the old and the new side
    eq("hl del in comment", /hljs-comment/.test(h?.[1] || ""), true);
    eq("hl add in comment", /hljs-comment/.test(h?.[2] || ""), true);
    eq("hl code", /hljs-keyword/.test(h?.[3] || ""), true);
    eq("hl only adds", highlightRows(hljs, [["+", null, 1, "def f():"], ["+", null, 2, "    return 1"]], "python")?.length, 2);
    eq("hl only context+del", highlightRows(hljs, [[" ", 1, 1, "a = 1"], ["-", 2, null, "b = 2"]], "python")?.length, 2);
    eq("hl unknown", highlightRows(hljs, rows, "nope"), null);
    eq("hl no lang", highlightRows(hljs, rows, null), null);
    eq("hl none", highlightRows(null, rows, "javascript"), null);
    eq("hl escapes", /<script/i.test(highlightRows(hljs, [["+", null, 1, "<script>alert(1)</script>"]], "xml")?.[0] || ""), false);
    for (const [lang, line] of [["json", '  "a": [1, 2],'], ["yaml", "key: value # c"], ["xml", '<a href="x">t</a>'], ["css", "a { color: red; }"],
                                 ["typescript", "const x: number = 1;"], ["bash", 'echo "$HOME"'], ["markdown", "# Head"], ["python", "def f(): pass"]]) {
      eq("hl lang " + lang, hljs.getLanguage(lang) ? typeof highlightRows(hljs, [["+", null, 1, line]], lang)?.[0] : "string", "string");
    }
  }
  return bad;
}

if (typeof process !== "undefined" && process.argv?.[1]?.endsWith("hl.selftest.js")) {
  const bad = selftest(globalThis.hljs, globalThis.marked);
  console.log(bad.length ? "FAIL\n" + bad.join("\n") : "ok");
  process.exit(bad.length ? 1 : 0);
}
