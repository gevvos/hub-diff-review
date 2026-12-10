"""The module's logic with no tie to hubmod (so that it can be tested without the core): the diff, remarks, sending, the agent's hint.
Everything that touches the hub (message delivery and writing the hint) comes from outside as functions."""
import hashlib
import os
import stat
import threading
import time

import bases
import compose
import diffmodel
import gitrun
import repos
import sessdirs
import touched
import works
from msgs import t as _t
from store import Store, StoreError

SEND_WAIT = 10   # seconds we wait for the core's decision on a message
FILE_MAX = 1024 * 1024   # a markdown file for rendering: at most a megabyte
FILE_EXT = (".md", ".markdown")
BASE_IDS = ("task", "head", "last", "session", "main")


def base_options():
    """[(id, label in the request's language)] of the bases the panel offers."""
    labels = {"task": _t("base.label_task"), "head": _t("base.label_head"), "last": _t("base.label_last"),
              "session": _t("base.label_session"), "main": _t("base.label_main")}
    return [(i, labels[i]) for i in BASE_IDS]


def _open_inside(root, parts):
    """Open a regular file root/parts with no symbolic link anywhere on the path: directory by directory from the copy root
    (`O_NOFOLLOW`, `dir_fd`), so swapping a directory for a link between the check and the read gains nothing. Where `dir_fd` is absent (Windows),
    a `realpath` check is used. An error raises StoreError."""
    try:
        if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            cur = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                for name in parts[:-1]:
                    nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
                    os.close(cur)
                    cur = nxt
                return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=cur)
            finally:
                os.close(cur)
        real = os.path.realpath(os.path.join(root, *parts))
        if not real.startswith(root + os.sep):
            raise StoreError(400, _t("service.file_outside"))
        return os.open(real, os.O_RDONLY)
    except FileNotFoundError:
        raise StoreError(404, _t("service.file_missing"))
    except OSError:   # a link on the path (ELOOP), not a directory, no access
        raise StoreError(400, _t("service.file_unreadable"))


def hint_key(session):
    """A module state key ([a-z0-9_.-]{1,64} is allowed): the session name does not show in it."""
    return "h-" + hashlib.sha1(session.encode()).hexdigest()[:16]


class Service:
    def __init__(self, state_dir, data_dir, deliver=None, hints=None, config=None, journal=None, home=None):
        """deliver(session, text, key) -> (seq, why): why None means accepted; for a refusal as a repeat why.code == "duplicate"; (None, None)
        means the core did not answer. hints is {set(key, value), delete(key)} for the hint "the agent suggests looking at the diff"."""
        self.state_dir = state_dir
        self.store = Store(os.path.join(data_dir, "reviews"))
        self.deliver, self.hints = deliver, hints
        self.config = config or (lambda: {})   # the whole hub.json: projects and the "diff-review" section are needed
        self.home = os.path.realpath(home or os.path.expanduser("~"))   # edits inside it are trusted (works.home_ok)
        self.journal = journal or touched.Journal(state_dir, home=self.home)
        self._locks, self._locks_guard = {}, threading.Lock()

    def send_lock(self, session):
        """A per-session lock: a long send for one session (git up to 15 s, waiting for the hub up to 10 s) does not hold the others."""
        with self._locks_guard:
            return self._locks.setdefault(session, threading.Lock())

    # --- the session, its works and the basis --------------------------------------------------------------------------

    def known(self, session):
        rec = sessdirs.known(self.state_dir, session)
        if rec is None:
            raise StoreError(404, _t("service.no_session"))
        return rec

    def _col(self, session, rec):
        """The session's works: what the agent changed recently (the journal), the copies of its executors, the session folder; see works.collect."""
        cfg = self.config() or {}
        projects = [os.path.expanduser(v["path"]) for v in (cfg.get("projects") or {}).values()
                    if isinstance(v, dict) and isinstance(v.get("path"), str)]
        # roots: projects and their parent folders (neighbouring repositories), module folders, own roots from the module settings
        home = self.home
        parents = [os.path.dirname(p.rstrip(os.sep)) for p in projects]
        extra = projects + [p for p in parents if not repos.inside(home, [os.path.realpath(p)])]   # the home folder and above are not a root
        extra += [p for p in ((cfg.get("modules") or {}).get("paths") or []) if isinstance(p, str)]
        extra += [p for p in ((cfg.get("diff-review") or {}).get("roots") or []) if isinstance(p, str)]
        extra = [p for p in (os.path.expanduser(p) for p in extra) if os.path.isabs(p) and p != os.sep]
        sessions = sessdirs.load(self.state_dir)
        ex = {n: self.journal.touched(n) for n, r in sessions.items() if r.get("raised_by") == session}
        return works.collect(session, rec, sessions, sessdirs.delegations(self.state_dir), self.journal.touched(session), extra,
                             time.time(), ex, home)

    @staticmethod
    def locate(col, wanted):
        """A work by copy path or id. A copy outside the works list only if it is a git root inside the session's allowed roots or a copy
        of its project (git worktree): a folder from the page never reaches git without this check. Otherwise None."""
        if not isinstance(wanted, str) or not wanted:
            return None
        for w in col["works"]:
            if wanted in (w["id"], w["path"]):
                return w
        real = repos.realpath(wanted)
        if not (real and repos.is_root(real) and (repos.inside(real, col["roots"]) or repos.main_of(real) in col["mains"])):
            return None
        return works._work(real, "picked")

    def _pick(self, session, rec, worktree, base, remember):
        """(col, work, basis, note). worktree is the copy path from the page (empty: the remembered or the freshest work);
        base is the basis from the page (empty: the one remembered for this copy or the copy's default). The choice is remembered if remember."""
        col = self._col(session, rec)
        prefs = self.store.prefs(session)
        shown = [w for w in col["works"] if w["id"] in col["shown"]]
        if worktree:
            w = self.locate(col, worktree)
            if w is None:
                raise StoreError(400, _t("service.not_session_folder"))
        else:
            w = next((x for x in shown if x["path"] == prefs["work"]), None) or (shown[0] if shown else None)
            if w is None:
                return col, None, None, None
        default = self._default(w)
        note = None
        if base:
            try:
                spec = bases.parse(base)
            except bases.BaseError as e:
                raise StoreError(400, str(e))
            if spec == "task" and not w["base_specs"]:
                raise StoreError(400, _t("service.task_base_only"))
        elif prefs["last_base"]:
            # the basis chosen last, in any work of this session, is the one that comes up on a work the owner has not chosen for yet
            # (and after a reload); where it does not fit this work, the default is shown with a note
            try:
                spec = bases.parse(prefs["last_base"])
            except bases.BaseError:
                spec = None
            if spec == "task" and not w["base_specs"]:
                spec = None
            if spec is None:
                spec, note = default, _t("service.last_base_na", base=prefs["last_base"])
        else:
            spec = prefs["bases"].get(w["path"]) or default
            try:
                spec = bases.parse(spec)
            except bases.BaseError:
                spec = default
        if remember:
            self.store.set_prefs(session, work=w["path"] if worktree else None, base=spec if base else None, path=w["path"])
        return col, w, spec, note

    @staticmethod
    def _default(w):
        """The default basis: for an executor's copy, its base; otherwise HEAD (the uncommitted), and if everything is already committed and
        the copy is clean, "since the session start" (HEAD at the first edit), so the panel is not empty after the agent commits."""
        if w["base_specs"]:
            return "task"
        if w["first_ts"]:
            try:
                if not gitrun.text(w["path"], "status", "--porcelain", "-z").strip("\0"):
                    return "session"
            except gitrun.GitError:
                pass
        return "head"

    def _target(self, w, spec, prefs_fallback=True):
        """(what to compare, label, note). A failure of the remembered basis (the branch was deleted) does not break the panel: we take the copy's default."""
        return self._shown(w, spec, prefs_fallback)[:3]

    def _shown(self, w, spec, prefs_fallback=True):
        """(what to compare, label, note, the basis that is really shown): the same, and the basis the panel falls back to."""
        try:
            return (*bases.resolve(w["path"], spec, w["base_specs"], w["first_ts"]), spec)
        except bases.BaseError as e:
            if not prefs_fallback:
                raise StoreError(400, str(e))
            default = self._default(w)
            got = bases.resolve(w["path"], default, w["base_specs"], w["first_ts"])
            return got[0], got[1], _t("service.default_shown", error=e), default

    # --- the panel ----------------------------------------------------------------------------------------------------

    def view(self, session, worktree=None, base=None):
        rec = self.known(session)
        col, w, spec, pick_note = self._pick(session, rec, worktree, base, remember=False)
        saved = self.store.view(session)
        out = {"session": session, "worktrees": [], "files": [], "notes": [], "error": None, "ts": time.time(),
               "journal": self.journal.history, **saved}
        if w is None:
            out["error"], out["error_code"] = _t("service.no_git"), "no_git"   # the page tells this case by the code, not by the text
            if col["skipped"]:
                out["notes"].append(self._skipped_note(col))
            return out
        shown = [works.public(x) for x in col["works"] if x["id"] in col["shown"]]
        if not any(x["id"] == w["id"] for x in shown):
            shown.append(works.public(w))   # one chosen outside the list (search, the agent's hint) stays in view
        out["worktrees"] = shown
        out["worktree"] = w["path"]
        out["work"] = works.public(w)
        out["bases"] = [{"id": i, "label": l} for i, l in base_options() if i != "task" or w["base_specs"]]
        out["base_spec"] = spec
        try:
            target, label, note, spec = self._shown(w, spec, prefs_fallback=not base)   # a choice from the page with a wrong basis is a refusal, a remembered one falls back to the default
            out["base_spec"] = spec   # the drop-down shows the basis that is really on screen
            diff = diffmodel.compute(w["path"], target)
        except gitrun.GitError as e:
            out["error"] = _t("service.git_error", error=e)
            return out
        if worktree or base:   # we remember only a choice that could be shown
            self.store.set_prefs(session, work=w["path"] if worktree else None, base=spec if base else None, path=w["path"])
        out.update(base=label, mode="base" if spec == "task" else "head", files=diff["files"],
                   notes=diff["notes"] + [n for n in (pick_note, note) if n])
        if col["skipped"]:
            out["notes"].append(self._skipped_note(col))
        if not diff["files"]:
            out["empty"] = self._empty(w, spec, label, [x for x in col["works"] if x["id"] in col["shown"] and x["id"] != w["id"]])
        self.reconcile(session, w["path"], diff)
        out.update(self.store.view(session))
        return out

    @staticmethod
    def _skipped_note(col):
        return _t("service.skipped", count=col["skipped"])

    @staticmethod
    def _empty(w, spec, label, others):
        """An empty diff is not an empty panel: what was compared and what to try (another work, another basis)."""
        tips = [_t("service.empty_other_work")] if others else []
        tips.append(_t("service.empty_committed") if spec == "head" else _t("service.empty_other_base"))
        alts = [{"id": i, "label": l} for i, l in base_options() if i not in (spec, "task")]
        return {"text": " ".join([_t("service.empty", name=w["name"], base=label)] + tips), "bases": alts,
                "works": [{"id": x["id"], "path": x["path"], "name": x["name"], "title": x["title"], "files": x["files"]} for x in others]}

    def find(self, session, query):
        """`/diff <text>`: the best of the session's works and tasks for the text. {chosen: work | None, choices: [works], note}."""
        rec = self.known(session)
        col = self._col(session, rec)
        if not isinstance(query, str) or not query.strip():
            return {"chosen": None, "choices": [], "note": _t("service.find_empty")}
        one, many = works.find(col["works"], query)
        if one:
            return {"chosen": works.public(one), "choices": [], "note": None}
        if many:
            return {"chosen": None, "choices": [works.public(w) for w in many], "note": _t("service.find_many")}
        return {"chosen": None, "choices": [], "note": _t("service.find_none")}

    def reconcile(self, session, wt, diff):
        """Bind the drafts of copy wt to the current diff: line shifts, "outdated"."""
        by = {f["path"]: f for f in diff["files"]}
        self.store.reconcile(session, lambda r: r["wt"] == wt and diffmodel.reconcile(r, by))

    def add_remark(self, session, worktree, file, side, start, end, text, base=None):
        rec = self.known(session)
        _col, t, spec, _ = self._pick(session, rec, worktree, base, remember=False)
        if t is None:
            raise StoreError(400, _t("service.not_session_folder"))
        try:
            target = self._target(t, spec)[0]
            diff = diffmodel.compute(t["path"], target)
        except gitrun.GitError as e:
            raise StoreError(502, _t("service.git_error", error=e))
        f = next((x for x in diff["files"] if x["path"] == file), None)
        if f is None or f["kind"] != "text":
            raise StoreError(409, _t("service.no_lines"))
        anchor = diffmodel.make_anchor(f, side, start, end)
        if anchor is None:
            raise StoreError(409, _t("service.lines_missing", max=diffmodel.MAX_SELECTION))
        return self.store.add(session, t["path"], file, anchor, text)

    def add_general(self, session, worktree, text, base=None):
        """A remark on the whole diff: no file, no lines. The copy that was on screen is kept only to name it in the message
        when the review spans several copies."""
        rec = self.known(session)
        _col, t, _spec, _ = self._pick(session, rec, worktree, base, remember=False)
        if t is None:
            raise StoreError(400, _t("service.not_session_folder"))
        return self.store.add(session, t["path"], None, None, text, general=True)

    def edit_remark(self, session, rid, text):
        self.known(session)
        return self.store.edit(session, rid, text)

    def delete_remark(self, session, rid):
        self.known(session)
        self.store.delete(session, rid)

    def accept(self, session, worktree, file, hunk, on):
        self.known(session)
        if not (isinstance(file, str) and file and isinstance(hunk, str) and len(hunk) == 16 and all(c in "0123456789abcdef" for c in hunk)):
            raise StoreError(400, _t("service.need_hunk"))
        self.store.accept(session, file, hunk, bool(on))

    def summary(self, session):
        self.known(session)
        v = self.store.view(session)
        return {"session": session, "count": len(v["remarks"]), "outdated": sum(1 for r in v["remarks"] if r.get("outdated"))}

    # --- sending ------------------------------------------------------------------------------------------------------

    def send(self, session, deliver=None):
        """All of the session's drafts in one message. A double click does not send a duplicate: messages go under a lock, and the repeat key
        depends on the set of remarks, so the core accepts the same set as a repeat. A refusal by the core leaves the drafts untouched."""
        rec = self.known(session)
        with self.send_lock(session):
            drafts = self.store.drafts(session)
            if not drafts:
                raise StoreError(409, _t("service.no_drafts"))
            col = self._col(session, rec)
            prefs = self.store.prefs(session)
            labels = {}
            for wt in sorted({r["wt"] for r in drafts}):   # the agent may have rewritten the places since the last show: "outdated" is computed before sending
                t = self.locate(col, wt)
                labels[wt] = (t and t["branch"]) or os.path.basename(wt)
                if t is None:
                    continue
                try:
                    spec = bases.parse(prefs["bases"].get(wt) or self._default(t))
                    self.reconcile(session, wt, diffmodel.compute(wt, self._target(t, spec)[0]))
                except (gitrun.GitError, bases.BaseError, StoreError):
                    pass   # git did not answer: mark nothing, send as is
            drafts = self.store.drafts(session)
            try:
                text, level = compose.compose(drafts, labels)
            except compose.TooLong as e:
                raise StoreError(413, _t("service.too_long", detail=e))
            ids = [r["id"] for r in drafts]
            key = compose.dedup_key(session, drafts)
            seq, why = (deliver or self.deliver)(session, text, key)
            if seq is None and why is None:
                raise StoreError(504, _t("service.no_ack"))
            dup = why is not None and getattr(why, "code", None) == "duplicate"
            if why is not None and not dup:
                raise StoreError(409, _t("service.refused", why=why))
            self.store.mark_sent(session, ids, key, key)
            return {"ok": True, "sent": len(ids), "chars": len(text), "trimmed": level > 0, "already": dup, "seq": seq}

    # --- the whole file (markdown "as rendered") -------------------------------------------------------------------------

    def file_text(self, session, worktree, path):
        """Text of a markdown file of a copy: for the "as rendered" mode. Only .md/.markdown, only inside the copy (links pointing out and
        .git are refused), at most FILE_MAX and only utf-8: the page names the session and a path inside it, not an absolute path."""
        rec = self.known(session)
        t = self.locate(self._col(session, rec), worktree) if worktree else None
        if t is None:
            _c, t, _s, _n = self._pick(session, rec, None, None, remember=False)
        if t is None:
            raise StoreError(400, _t("service.not_session_folder"))
        parts = path.split("/") if isinstance(path, str) else []
        if not parts or "\0" in path or path.startswith("/") or any(p in ("", ".", "..", ".git") for p in parts):
            raise StoreError(400, _t("service.need_relative"))
        if not path.lower().endswith(FILE_EXT):
            raise StoreError(400, _t("service.only_markdown"))
        fd = _open_inside(t["path"], parts)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise StoreError(400, _t("service.not_file"))
        with os.fdopen(fd, "rb") as f:
            data = f.read(FILE_MAX + 1)
        if len(data) > FILE_MAX:
            raise StoreError(413, _t("service.file_big", kb=FILE_MAX // 1024))
        try:
            return {"path": path, "text": data.decode("utf-8")}
        except UnicodeDecodeError:
            raise StoreError(415, _t("service.not_utf8"))

    # --- the agent's hint ---------------------------------------------------------------------------------------------

    def hint(self, session, path=None, base=None, title=None):
        """`hub diff open [<copy or folder>] [--base <basis>] [--title "<task>"]`: the agent shows the owner its changes. The path is
        only inside this session's allowed folders (work roots, copies of its project); if not named, the freshest work. The basis
        (a git ref or head|last|session|main) is checked at once, so that the agent gets the error, not the owner."""
        rec = self.known(session)
        col = self._col(session, rec)
        if path:
            real = repos.realpath(os.path.expanduser(path))
            root = repos.root_of(real) if real else None
            if not (root and (repos.inside(real, col["roots"]) or repos.main_of(root) in col["mains"])):
                raise StoreError(400, _t("service.path_not_session", path=path))
            want = self.locate(col, root) or works._work(root, "picked")
        else:
            want = next((w for w in col["works"] if w["id"] in col["shown"]), None)
            if want is None:
                raise StoreError(409, _t("service.session_not_git"))
        spec = None
        if base:
            try:
                spec = bases.parse(base)
                if spec == "task" and not want["base_specs"]:
                    raise bases.BaseError(_t("service.task_base_only"))
                bases.resolve(want["path"], spec, want["base_specs"], want["first_ts"])
            except bases.BaseError as e:
                raise StoreError(400, str(e))
            except gitrun.GitError as e:
                raise StoreError(502, _t("service.git_error", error=e))
        title = " ".join(title.split())[:120] if isinstance(title, str) else ""
        value = {"session": session, "worktree": want["path"], "ts": time.time()}
        if spec:
            value["base"] = spec
        if title:
            value["title"] = title
        self.hints["set"](hint_key(session), value)
        return want["path"]

    def dismiss_hint(self, session):
        self.known(session)
        self.hints["delete"](hint_key(session))
