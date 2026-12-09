"""The session diff: computed through git (gitrun), parsed into a structure for the panel, with remarks bound to lines.

File: {path, status: M|A|D|U, kind: text|binary|large, add, del, hunks}; U is an untracked file (git does not have it yet).
Hunk: {id, header, rows}; a row of rows: [t, old, new, text], t is " " | "+" | "-", old/new are line numbers or None.
The hunk id is a hash of its lines without numbers: a hunk shifting within the file does not reset "accepted", while an edit of the lines does.
"""
import hashlib
import os
import re

import gitrun
from msgs import t as _t

MAX_FILE_LINES = 2500        # changed lines in one file; more than that gives a "binary/large changed" line
MAX_FILE_BYTES = 400_000
MAX_FILES = 300
MAX_UNTRACKED = 200
MAX_TOTAL_ROWS = 40_000      # diff rows in one page response
CONTEXT = 3                  # context lines around the selection in a remark
MAX_SELECTION = 80           # lines in one remark
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
LARGE = "binary/large changed"


def hunk_id(path, rows):
    h = hashlib.sha1(path.encode("utf-8", "replace"))
    for t, _o, _n, s in rows:
        h.update(b"\n" + t.encode() + s.encode("utf-8", "replace"))
    return h.hexdigest()[:16]


def unquote(s):
    """A path from a diff header: git writes "…" with C-escaping for tabs, quotes and newlines."""
    if not (s.startswith('"') and s.endswith('"')):
        return s
    raw, out, i = s[1:-1], bytearray(), 0
    esc = {"t": 9, "n": 10, "r": 13, '"': 34, "\\": 92, "a": 7, "b": 8, "f": 12, "v": 11}
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            n = raw[i + 1]
            if n in esc:
                out.append(esc[n])
                i += 2
                continue
            if n in "01234567":
                j = i + 1
                while j < len(raw) and j < i + 4 and raw[j] in "01234567":
                    j += 1
                out.append(int(raw[i + 1:j], 8) & 255)
                i = j
                continue
        out += c.encode("utf-8")
        i += 1
    return out.decode("utf-8", "replace")


def parse(text):
    """Output of `git diff --no-renames` → {path: file}. A file without @@ hunks (a mode change, a binary) comes with empty hunks."""
    files, cur, hunk, old, new = {}, None, None, 0, 0
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            rest = line[11:]
            if rest.startswith('"'):    # a/"…" in quotes: we take the b part from the ---/+++ lines below, none from the header for now
                path = None
            else:
                # "a/P b/P": without renames both parts are equal: len = 2 + |P| + 3 + |P|
                half = (len(rest) - 5) // 2
                path = rest[2:2 + half] if rest.startswith("a/") and half > 0 else None
            cur = {"path": path, "status": "M", "kind": "text", "add": 0, "del": 0, "hunks": []}
            hunk = None
            if path:
                files[path] = cur
            continue
        if cur is None:
            continue
        if hunk is None:
            if line.startswith("new file mode"):
                cur["status"] = "A"
            elif line.startswith("deleted file mode"):
                cur["status"] = "D"
            elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
                cur["kind"] = "binary"
            elif line.startswith("+++ ") or line.startswith("--- "):
                name = unquote(line[4:])
                if name != "/dev/null" and not cur["path"]:
                    cur["path"] = name[2:] if name[:2] in ("a/", "b/") else name
                    files[cur["path"]] = cur
        m = HUNK_RE.match(line)
        if m:
            old, new = int(m.group(1)), int(m.group(3))
            hunk = {"header": line, "rows": [], "_path": cur["path"]}
            cur["hunks"].append(hunk)
            continue
        if hunk is None or not line:
            continue
        c = line[0]
        if c == "+":
            hunk["rows"].append(["+", None, new, line[1:]])
            new += 1
            cur["add"] += 1
        elif c == "-":
            hunk["rows"].append(["-", old, None, line[1:]])
            old += 1
            cur["del"] += 1
        elif c == " ":
            hunk["rows"].append([" ", old, new, line[1:]])
            old += 1
            new += 1
        # "\ No newline at end of file" and the like: skipped
    for f in files.values():
        for h in f["hunks"]:
            h.pop("_path", None)
            h["id"] = hunk_id(f["path"], h["rows"])
    return files


def untracked_file(root, rel):
    """A synthetic "added" file for an untracked one: we read it ourselves, without git and without following links."""
    full = os.path.join(root, rel)
    f = {"path": rel, "status": "U", "kind": "text", "add": 0, "del": 0, "hunks": []}
    try:
        st = os.lstat(full)
        if not os.path.isfile(full) or os.path.islink(full):
            f["kind"] = "large"
            return f
        if st.st_size > MAX_FILE_BYTES:
            f["kind"] = "large"
            return f
        with open(full, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except OSError:
        f["kind"] = "large"
        return f
    if b"\0" in data[:8000]:
        f["kind"] = "binary"
        return f
    lines = data.decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > MAX_FILE_LINES:
        f["kind"] = "large"
        return f
    if lines:
        rows = [["+", None, i + 1, s.rstrip("\r")] for i, s in enumerate(lines)]
        f["hunks"] = [{"header": f"@@ -0,0 +1,{len(rows)} @@", "rows": rows, "id": hunk_id(rel, rows)}]
        f["add"] = len(rows)
    return f


def compute(root, target):
    """Diff of the folder root against target (the basis sha or HEAD): tracked changes + untracked files.
    Returns {files: [file…], notes: [string…]}; a git failure raises gitrun.GitError."""
    notes, files = [], {}
    base = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
    stat = gitrun.text(root, *base, "--numstat", "-z", target, "--")
    want = []
    for item in stat.split("\0"):
        if not item:
            continue
        a, _, rest = item.partition("\t")
        d, _, path = rest.partition("\t")
        if not path:
            continue
        if a == "-" or d == "-":
            files[path] = {"path": path, "status": "M", "kind": "binary", "add": 0, "del": 0, "hunks": []}
        elif int(a) + int(d) > MAX_FILE_LINES or len(want) >= MAX_FILES:
            files[path] = {"path": path, "status": "M", "kind": "large", "add": int(a), "del": int(d), "hunks": []}
        else:
            want.append(path)
    if want:
        out, cut = gitrun.run(root, *base, "-U3", target, "--", *want)
        got = parse(out.decode("utf-8", "replace"))
        if cut:
            notes.append(_t("diff.output_cut"))
            # the last hunk may have been cut in the middle: we show such a file as a single line
            last = list(got)[-1] if got else None
            if last:
                got[last] = {**got[last], "kind": "large", "hunks": []}
        for p in want:
            files[p] = got.get(p) or {"path": p, "status": "M", "kind": "large", "add": 0, "del": 0, "hunks": []}
    others = gitrun.text(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    others = [p for p in others if p and p not in files]
    for rel in others[:MAX_UNTRACKED]:
        files[rel] = untracked_file(root, rel)
    if len(others) > MAX_UNTRACKED:
        notes.append(_t("diff.untracked_cut", count=len(others), shown=MAX_UNTRACKED))
    rows = 0
    for f in sorted(files.values(), key=lambda x: x["path"]):
        n = sum(len(h["rows"]) for h in f["hunks"])
        if rows + n > MAX_TOTAL_ROWS and n:
            f["kind"], f["hunks"] = "large", []
        else:
            rows += n
    return {"files": sorted(files.values(), key=lambda x: x["path"]), "notes": notes}


# --- binding remarks to lines ----------------------------------------------------------------------------------------

def side_rows(hunk, side):
    """Hunk lines with their numbers on the given side: new is " " and "+", old is " " and "-". [(index in rows, row)]."""
    want = (" ", "+") if side == "new" else (" ", "-")
    return [(i, r) for i, r in enumerate(hunk["rows"]) if r[0] in want]


def num(row, side):
    return row[2] if side == "new" else row[1]


def make_anchor(file, side, start, end):
    """A remark on lines start..end of the given side of a file: {side, start, end, rows: [[t, text]…], hunk_id, header, frag, sel}.
    frag is a piece of the diff around the selection (with CONTEXT lines at the edges), sel is the selection's indexes within it. None means
    the lines are not in the diff, the selection spans hunks, or it is too long."""
    if side not in ("new", "old") or not (isinstance(start, int) and isinstance(end, int)) or end < start:
        return None
    for h in file["hunks"]:
        pos = side_rows(h, side)
        idx = {num(r, side): k for k, (_i, r) in enumerate(pos)}
        if start in idx and end in idx:
            i, j = pos[idx[start]][0], pos[idx[end]][0]
            sel = [r for _i, r in pos[idx[start]:idx[end] + 1]]
            if len(sel) > MAX_SELECTION:
                return None
            lo, hi = max(0, i - CONTEXT), min(len(h["rows"]), j + 1 + CONTEXT)
            return {"side": side, "start": start, "end": end, "rows": [[r[0], r[3]] for r in sel], "hunk_id": h["id"],
                    "header": h["header"], "frag": [[r[0], r[3]] for r in h["rows"][lo:hi]], "sel": [i - lo, j - lo]}
    return None


def locate(file, anchor):
    """Where in the file's current diff the same selection stands (the same lines with the same signs in a row). If there are several
    places, the one nearest the previous number. Returns the updated anchor, or None: the place was rewritten."""
    side, rows = anchor["side"], anchor["rows"]
    best = None
    for h in file["hunks"]:
        pos = side_rows(h, side)
        for k in range(len(pos) - len(rows) + 1):
            window = pos[k:k + len(rows)]
            if all(w[1][0] == a[0] and w[1][3] == a[1] for w, a in zip(window, rows)) and \
                    all(num(window[x][1], side) + 1 == num(window[x + 1][1], side) for x in range(len(window) - 1)):
                s = num(window[0][1], side)
                gap = abs(s - anchor["start"])
                if best is None or gap < best[0]:
                    best = (gap, side, s, num(window[-1][1], side))
    if best is None:
        return None
    return make_anchor(file, side, best[2], best[3])


def reconcile(remark, files_by_path):
    """Updates a remark against the current diff. Returns True if the record changed. A file shown as a "binary/large" line is left as is:
    from it we cannot tell whether the place was rewritten."""
    if remark.get("kind") == "general":   # a general remark has no place in the diff: nothing to bind
        return False
    f = files_by_path.get(remark["file"])
    if f is not None and f["kind"] != "text":
        return False
    fresh = locate(f, remark["anchor"]) if f is not None else None
    if fresh is None:
        if remark.get("outdated"):
            return False
        remark["outdated"] = True
        return True
    changed = bool(remark.get("outdated")) or fresh["start"] != remark["anchor"]["start"] or fresh["frag"] != remark["anchor"]["frag"]
    remark["outdated"] = False
    remark["anchor"] = fresh
    return changed
