"""Known hub session folders and the choice of a copy (worktree) for the diff.

The module's session slice (hubmod.session) gives no paths, and the page sends only the session name: it cannot name a folder.
Until the core gives the module the right to cwd and worktree.path, we read them from the hub state snapshot, <state>/state.json
(sessions.<name>.cwd and .worktree {path, branch, repo, base?, base_sha?}), read-only, cached by mtime.
When that right appears, only `load()` changes.
"""
import json
import os
import re
import threading

import gitrun

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_cache = {"key": None, "sessions": {}, "deleg": []}
_lock = threading.Lock()


def load(state_dir):
    """{name: {cwd, worktree|None}} from the hub snapshot; no file or it does not parse — empty."""
    path = os.path.join(state_dir, "state.json")
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
        with _lock:
            if _cache["key"] == key:
                return _cache["sessions"]
        with open(path, encoding="utf-8") as f:
            st_ = json.load(f).get("state") or {}
            raw = st_.get("sessions") or {}
            deleg = st_.get("delegations") or []
    except (OSError, ValueError, AttributeError):
        return _cache["sessions"]   # the file is unreadable or half-written: keep the last whole snapshot
    out = {}
    for name, r in raw.items():
        if not (isinstance(name, str) and NAME.fullmatch(name) and isinstance(r, dict)):
            continue
        w = r.get("worktree") if isinstance(r.get("worktree"), dict) else None
        gist = r.get("gist") if isinstance(r.get("gist"), dict) else {}
        out[name] = {"cwd": r.get("cwd") if isinstance(r.get("cwd"), str) else None,
                     "raised_by": r.get("raised_by") if isinstance(r.get("raised_by"), str) else None,
                     "role": r.get("role") if isinstance(r.get("role"), str) else None,
                     "state": r.get("state") if isinstance(r.get("state"), str) else None,
                     "about": r.get("about") if isinstance(r.get("about"), str) else None,
                     "gist": gist.get("text") if isinstance(gist.get("text"), str) else None,
                     "worktree": {k: w.get(k) for k in ("path", "branch", "repo", "base", "base_sha") if isinstance(w.get(k), str)}
                     if w else None}
    # tasks: in the snapshot these are [id, record] pairs or an id → record dict; only the plain fields are needed
    pairs = deleg.items() if isinstance(deleg, dict) else [(d[0], d[1]) for d in deleg if isinstance(d, list) and len(d) == 2]
    drows = []
    for _id, d in pairs:
        if isinstance(d, dict) and isinstance(d.get("session"), str):
            drows.append({k: d.get(k) for k in ("id", "session", "by", "for_session", "context", "state", "created", "since")})
    with _lock:
        _cache.update(key=key, sessions=out, deleg=drows)
    return out


def delegations(state_dir):
    """Hub tasks (id dN, session is the executor, by/for_session is who assigned it, context is the brief, state, created)."""
    load(state_dir)
    return _cache["deleg"]


def known(state_dir, name):
    return load(state_dir).get(name) if isinstance(name, str) else None


def targets(rec):
    """Copies of a session: [{path, branch, main, own, mode, base_specs}]. An executor: its worktree first, diff against the basis;
    an ordinary session: its repository and the other copies, diff of HEAD + untracked. Not git — an empty list."""
    cwd, w = rec.get("cwd"), rec.get("worktree")
    start = (w or {}).get("path") or cwd
    if not start or not os.path.isdir(start):
        return []
    root = gitrun.toplevel(start)
    if not root:
        return []
    try:
        rows = gitrun.worktrees(root)
    except gitrun.GitError:
        rows = [{"path": root, "branch": None, "head": None, "main": True}]
    if not any(r["path"] == root for r in rows):
        rows.insert(0, {"path": root, "branch": None, "head": None, "main": True})
    out = []
    for r in rows:
        own = r["path"] == root
        item = {"path": r["path"], "branch": r["branch"], "main": r["main"], "own": own, "mode": "head"}
        if own and w and w.get("path") and os.path.realpath(w["path"]) == r["path"]:
            item["mode"] = "base"
            item["base_specs"] = [w.get("base_sha"), w.get("base"), "origin/HEAD", "main", "master", "origin/main", "origin/master"]
        out.append(item)
    out.sort(key=lambda t: (not t["own"], t["path"]))   # the session's own copy first
    return out


def pick(rec, wanted):
    """The chosen copy: wanted is a path from the targets list (any other path gives None); empty means its own."""
    items = targets(rec)
    if not wanted:
        return items[0] if items else None
    real = os.path.realpath(wanted) if isinstance(wanted, str) else None
    return next((t for t in items if t["path"] == real), None)
