"""The "works" of a session: what the agent is working on now or worked on in its last work. The panel shows only these.

A work is one working copy (a git folder) with its own diff:
- the copy of an executor of this session (task dN: name, brief, branch, worktree), while it works or handed in recently;
- a copy where the session itself changed files recently (from the journal: Edit/Write…, see touched.py);
- the session's own copy when it is an executor (the worktree from state.json);
- fallbacks, only if there is nothing fresh: folders the agent went to (`cd`, cwd), and the session folder.
Whatever does not fit is not shown at all; but `/diff <text>` searches among past works too (find).
The roots the module will go to at all: the session folder, its worktree, the copies of its executors, `projects` from hub.json and `roots`
from the module settings (hub.json → "diff-review": {"roots": [...]}). Agent edits outside these roots do not become works (their count is in `skipped`).
"""
import hashlib
import os
import re
import stat
import tempfile

import repos
from msgs import t as _t

SYSTEM_DIRS = {"Library", ".ssh", ".gnupg", ".aws", ".kube", ".docker", ".azure", ".config", ".cache", ".npm", ".Trash"}
RECENT = 3 * 86400          # "recently": edits and executors that handed in
MAX_SHOWN = 6               # works in the panel
MAX_CHOICES = 5             # choices offered when several matches are equal
BOILER = "\n\nYou are the executor of this task"   # the tail of rules the core appends to the brief
ACTIVE = ("busy", "idle", "starting", "waiting", "blocked")


def work_id(path):
    return hashlib.sha1(path.encode("utf-8", "replace")).hexdigest()[:10]


def home_ok(path, home):
    """An edit inside the owner's home folder but not in system places: the home folder itself, Library, keys and cloud
    settings do not count. path and home are realpaths."""
    if not (path and home) or path == home or not repos.inside(path, [home]):
        return False
    return os.path.relpath(path, home).split(os.sep)[0] not in SYSTEM_DIRS


def _file_text(path, home):
    """Text of a brief file (`hub task run --file …`) or "". Only a regular file up to 64 KB in a temporary folder or where edits
    are trusted (home_ok): the file name came from the task text, so reading anything by it is not allowed."""
    p = repos.realpath(os.path.expanduser(path))
    temps = [t for t in (repos.realpath("/tmp"), repos.realpath(tempfile.gettempdir())) if t]   # on macOS /tmp → /private/tmp
    if not p or not (repos.inside(p, temps) or home_ok(p, repos.realpath(home))):
        return ""
    try:
        if not stat.S_ISREG(os.stat(p).st_mode):
            return ""
        with open(p, "rb") as f:
            return f.read(65536).decode("utf-8", "replace")
    except OSError:
        return ""


def _title(line):
    """The first sentence, up to 90 characters, cut at a word boundary."""
    line = re.sub(r"\s+", " ", re.sub(r"^[#>*\-\s]+", "", line)).strip()
    for m in re.finditer(r"[.!?](?:\s|$)", line):
        if 20 <= m.start() < 90:   # a short "v1." or "e.g." is not counted as the end of a sentence
            return line[:m.start() + 1]
    return line if len(line) <= 90 else line[:90].rsplit(" ", 1)[0] + "…"


_FILE_ARG = re.compile(r"^--files?[ =]+(\S+)\s*$")


def brief_of(context, home=None):
    """The brief without the core's tail: (title is the first sentence, the whole text up to 4000). A task of the form `--file <path>` is an
    argument of the command, not text: we take the brief from the file itself (if it is still readable), otherwise there is no title ("")."""
    text = (context or "").split(BOILER, 1)[0].strip()
    lines = text.splitlines()
    first = lines[0].strip() if lines else ""
    m = _FILE_ARG.match(first)
    if m:
        text = _file_text(m.group(1), home or os.path.expanduser("~")).strip()
    head = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return _title(head), text[:4000]


def branch_of(root):
    """Branch of a copy from HEAD without running git (None: detached or unreadable)."""
    dot = os.path.join(root, ".git")
    try:
        gd = dot
        if os.path.isfile(dot):
            with open(dot, encoding="utf-8", errors="replace") as f:
                line = f.readline().strip()
            if not line.startswith("gitdir:"):
                return None
            gd = line[7:].strip()
            gd = gd if os.path.isabs(gd) else os.path.join(root, gd)
        with open(os.path.join(gd, "HEAD"), encoding="utf-8") as f:
            head = f.readline().strip()
    except OSError:
        return None
    return head[16:] if head.startswith("ref: refs/heads/") else None


def _work(path, source, **kw):
    main = repos.main_of(path)
    return {"id": work_id(path), "path": path, "project": main, "name": os.path.basename(main) or main, "branch": branch_of(path),
            "title": "", "brief": "", "task": None, "executor": None, "active": False, "ts": 0.0, "files": 0, "first_ts": None,
            "base_specs": None, "source": source, "names": [], **kw}


def _specs(w):
    return [w.get("base_sha"), w.get("base"), "origin/HEAD", "main", "master", "origin/main", "origin/master"]


def collect(session, rec, sessions, deleg, touched, extra_roots=(), now=0.0, ex_touched=None, home=None):
    """All works of a session (both shown and past): {"works": [...], "shown": [id…], "skipped": n, "roots": [...]}.
    sessions is {name: record} from sessdirs.load, deleg are the tasks, touched is {"files", "dirs"} from the journal about the session itself,
    ex_touched is the same for its executors {name: {"files", "dirs"}}: their edits outside their own copy (their own repository in another
    folder) are also the session's work. home is the owner's home folder: edits inside it (except system places) are trusted."""
    home = repos.realpath(home or os.path.expanduser("~"))
    ex_touched = ex_touched or {}
    found, roots = {}, []

    def add(root_path, source, **kw):
        p = repos.realpath(root_path)
        if not (p and repos.is_root(p)):
            return None
        w = found.get(p)
        if w is None:
            w = found[p] = _work(p, source, **kw)
        else:
            for k, v in kw.items():
                if v and not w.get(k):
                    w[k] = v
            if kw.get("active"):
                w["active"] = True
        return w

    def trust(p):
        p = repos.realpath(p) if p else None
        if p:
            roots.append(p)
        return p

    cwd = trust(rec.get("cwd"))
    if cwd:
        trust(repos.root_of(cwd))
    wt = rec.get("worktree") or {}
    mine = []
    if wt.get("path"):
        trust(wt["path"])
        trust(wt.get("repo"))
    # the executor's own copy: its diff is against the task basis
    if wt.get("path"):
        w = add(wt["path"], "own", active=True, ts=now, base_specs=_specs(wt), title=brief_of(rec.get("about"), home)[0] or _t("works.this_task"))
        if w:
            mine.append(w)
    # copies of the executors this session raised
    last = {}
    for d in deleg:
        if d.get("by") == session or d.get("for_session") == session:
            cur = last.get(d["session"])
            if cur is None or (d.get("created") or 0) >= (cur.get("created") or 0):
                last[d["session"]] = d
    info = {}   # executor → (title, brief, dN): also for edits outside its copy
    for name, r in sessions.items():
        if r.get("raised_by") != session:
            continue
        d = last.get(name) or {}
        title, brief = brief_of(d.get("context") or r.get("about"), home)
        info[name] = (title or name, brief, d.get("id"))
        ewt = r.get("worktree") or {}
        if not ewt.get("path"):
            continue
        trust(ewt["path"])
        trust(ewt.get("repo"))
        active = (r.get("state") or "") in ACTIVE
        ts = float(d.get("since") or d.get("created") or 0)   # edits in the copy and outside it will raise the time; without edits the work ranks below those that have them
        w = add(ewt["path"], "executor", title=title or name, brief=brief, task=d.get("id"), executor=name,
                active=active, ts=ts, base_specs=_specs(ewt))
        if w:
            mine.append(w)
    for p in extra_roots:
        trust(p)
    mains = {repos.main_of(r) for r in map(repos.root_of, roots) if r}   # the session's projects: their copies are trusted too

    def ok(r):
        return repos.inside(r, roots) or repos.main_of(r) in mains

    skipped = 0
    # edits from the journal, the session's own and its executors': file → copy root. A trusted root is one from the list above or inside
    # the owner's home folder (except system places); a root trusted via the home folder immediately extends roots, so the page and `hub diff open` accept it
    cache, counted = {}, {}
    sources = [(None, touched)] + [(n, t) for n, t in ex_touched.items() if n in info]
    for who, t in sources:
        for path, (first, lastts) in (t or {}).get("files", {}).items():
            d = os.path.dirname(path)
            if d not in cache:
                r = repos.root_of(d)
                if r and not ok(r) and home_ok(r, home):
                    roots.append(r)
                cache[d] = r if r and (ok(r) or home_ok(r, home)) else (None if r is None else False)
            r = cache[d]
            if r is False:
                skipped += 1
                continue
            if r:
                rows = counted.setdefault(r, {})
                old = rows.get(path)   # one file was edited by both the session and an executor: the time bounds are shared, the author is whoever edited later
                if old is None:
                    rows[path] = (first, lastts, who)
                else:
                    rows[path] = (min(first, old[0]), max(lastts, old[1]), old[2] if old[1] > lastts else who)
    for r, rows in counted.items():
        end = max(x[1] for x in rows.values())
        near = {p: x for p, x in rows.items() if x[1] >= end - RECENT}
        who = max(((x[1], x[2]) for x in near.values() if x[2]), default=(0, None))[1]   # the executor with the freshest edit here
        kw = {}
        if who:
            title, brief, did = info[who]
            kw = {"title": title, "brief": brief, "task": did, "executor": who}
        w = add(r, "edits", **kw)
        if w:
            w["files"] = len(near)
            w["first_ts"] = min(x[0] for x in near.values())
            w["names"] = sorted({os.path.basename(p) for p in near})[:50]
            w["ts"] = max(w["ts"], end)
    # fallbacks: folders the agent went to, and the session folder
    for d, ts in touched.get("dirs", {}).items():
        r = repos.root_of(d)
        if r and ok(r):
            w = add(r, "dirs")
            if w:
                w["dir_ts"] = max(w.get("dir_ts", 0), ts)
    if cwd:
        r = repos.root_of(cwd)
        if r:
            add(r, "cwd")
    works = list(found.values())
    for w in works:
        w.setdefault("dir_ts", 0)
    works.sort(key=lambda w: (-(w["ts"] or w["dir_ts"]), w["path"]))
    firm = [w for w in works if w["source"] in ("own", "executor", "edits") and (w["active"] or w["ts"] >= now - RECENT)]
    if not firm:   # nothing fresh: the last work is the most recent of any
        firm = [w for w in works if w["source"] != "cwd"] or works
        firm = [w for w in sorted(firm, key=lambda w: (-(w["ts"] or w.get("dir_ts", 0)), w["path"]))][:1]
    shown = [w["id"] for w in firm[:MAX_SHOWN]]
    return {"works": works, "shown": shown, "skipped": skipped, "roots": roots, "mains": mains}


def public(w):
    """Fields of a work for the page (without the whole brief and without file paths)."""
    return {k: w[k] for k in ("id", "path", "name", "branch", "title", "task", "executor", "active", "ts", "files", "source")}


# --- text search -------------------------------------------------------------------------------------------------------

def _stems(q):
    out = []
    for word in re.findall(r"\w+", (q or "").lower()):
        out.append(word if len(word) <= 5 else word[:max(5, len(word) - 2)])   # a rough stem so inflected forms match (Russian "obnovlenie" ≈ "obnovlyat", "paketa" ≈ "paket")
    return out


def score(w, words):
    """Sum of the weights of the query words: name, path, branch, executor, dN count 3; title 2; brief and file names 1."""
    strong = " ".join([w["name"], w["path"], w["branch"] or "", w["executor"] or "", w["task"] or ""]).lower()
    title = (w["title"] or "").lower()
    weak = ((w["brief"] or "") + " " + " ".join(w["names"])).lower()
    total = 0
    for s in words:
        total += 3 if s in strong else 2 if s in title else 1 if s in weak else 0
    return total


def find(all_works, query):
    """(chosen work | None, [equal matches]): a single one with the highest score is the answer; several equal ones give a choice among them
    (at most MAX_CHOICES); no matches — (None, [])."""
    words = _stems(query)
    if not words:
        return None, []
    scored = sorted(((score(w, words), w) for w in all_works), key=lambda x: (-x[0], -x[1]["ts"], x[1]["path"]))
    scored = [(s, w) for s, w in scored if s > 0]
    if not scored:
        return None, []
    top = [w for s, w in scored if s == scored[0][0]]
    return (top[0], []) if len(top) == 1 else (None, top[:MAX_CHOICES])
