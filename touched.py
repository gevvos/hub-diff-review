"""What a session actually changed, from the hub journal (read-only, nothing is written to the journal).

The journal does not give the diff itself (a clip, Bash is invisible): it only hints at which folders to look in, and the diff is always computed by git.
We take:
- turn.tool Edit / MultiEdit / Write / NotebookEdit: file_path (notebook_path), the file the agent changed;
- turn.tool Bash: folders from `cd <abs. path>` and `git -C <path>` in the command, a hint of "where it worked" (no files in them);
- session.info with cwd: where the session was moved.
We read `<state>/journal.jsonl` line by line, bytewise, with a mark of "how far we have read" (new data is read on top, re-parsing
is harmless: the result is a "path → time" dict), and archives `<state>/journal-archive/journal-*.jsonl` newer than two weeks, in a background thread,
newest first, at most ARCHIVES of them. The core takes events from the same file (core.journal), the format is per EXTENDING.md:
{seq, ts, type, entity, data}; data of turn.tool is {id, name, input}.
"""
import json
import os
import re
import threading
import time

EDIT_TOOLS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}
ARCHIVES = 4                     # how many journal archives to scan in the background
ARCHIVE_DAYS = 14                # and none older than this many days
MAX_PATHS = 5000                 # paths per session (memory cap)
MAX_CMD = 20000                  # bytes of a Bash command in which we look for cd
_CD = re.compile(r"""(?:^|[;&|(\n]\s*)cd\s+(?:--\s+)?("(?:[^"\\]|\\.)*"|'[^']*'|[^\s;&|)]+)""")
_GIT_C = re.compile(r"""\bgit\s+(?:-[^\sC]\S*\s+)*-C\s+("(?:[^"\\]|\\.)*"|'[^']*'|[^\s;&|)]+)""")


def _unq(s):
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
    return s


def _abs(p, home):
    """An absolute path without variables and substitutions, or None."""
    p = _unq(p)
    if p == "~" or p.startswith("~/"):
        p = home + p[1:]
    if not p.startswith("/") or any(c in p for c in "$`*?\0\n"):
        return None
    return os.path.normpath(p)


def extract(ev, home=None):
    """[(kind, path)] from one journal event: kind "file" is a file the agent changed; "dir" is a folder where it worked
    (Bash cd, git -C, session.info cwd). An empty list means the event is not about that."""
    home = home or os.path.expanduser("~")
    typ, d = ev.get("type"), ev.get("data")
    if not isinstance(d, dict):
        return []
    if typ == "session.info":
        p = _abs(d["cwd"], home) if isinstance(d.get("cwd"), str) else None
        return [("dir", p)] if p else []
    if typ != "turn.tool":
        return []
    name, inp = d.get("name"), d.get("input")
    if not isinstance(inp, dict):
        return []
    key = EDIT_TOOLS.get(name)
    if key:
        p = _abs(inp[key], home) if isinstance(inp.get(key), str) else None
        return [("file", p)] if p else []
    if name in ("Bash", "bash") and isinstance(inp.get("command"), str):
        cmd = inp["command"][:MAX_CMD]
        out = []
        for rx in (_CD, _GIT_C):
            for m in rx.finditer(cmd):
                p = _abs(m.group(1), home)
                if p:
                    out.append(("dir", p))
        return out
    return []


class Acc:
    """Parsing journal lines into "what was changed": shared by the current journal and the archives."""

    def __init__(self, home=None):
        self.home = home or os.path.expanduser("~")
        self._data = {}            # session → {"files": {}, "dirs": {}}

    def _put(self, session, kind, path, ts):
        s = self._data.setdefault(session, {"files": {}, "dirs": {}})
        if kind == "file":
            cur = s["files"].get(path)
            if cur is None:
                if len(s["files"]) < MAX_PATHS:
                    s["files"][path] = [ts, ts]
            else:
                cur[0], cur[1] = min(cur[0], ts), max(cur[1], ts)
        else:
            if path in s["dirs"] or len(s["dirs"]) < MAX_PATHS:
                s["dirs"][path] = max(ts, s["dirs"].get(path, 0))

    def feed(self, line):
        """One journal line (bytes); one that is not ours or is broken is silently skipped."""
        if b'"turn.tool"' not in line and b'"session.info"' not in line:
            return
        try:
            ev = json.loads(line)
        except ValueError:
            return
        ent, ts = ev.get("entity"), ev.get("ts")
        if not (isinstance(ent, str) and isinstance(ts, (int, float))):
            return
        for kind, path in extract(ev, self.home):
            self._put(ent, kind, path, float(ts))

    def merge(self, other):
        for session, s in other._data.items():
            for path, (a, b) in s["files"].items():
                self._put(session, "file", path, a)
                self._put(session, "file", path, b)
            for path, ts in s["dirs"].items():
                self._put(session, "dir", path, ts)


class Journal(Acc):
    """Accumulator of "what the session changed": touched(session) → {"files": {path: [first_ts, last_ts]}, "dirs": {folder: last_ts}}.
    A cap of MAX_PATHS paths per session: beyond it new paths are silently not accumulated (old ones are updated)."""

    def __init__(self, state_dir, home=None, archives=ARCHIVES):
        super().__init__(home)
        self.path = os.path.join(state_dir, "journal.jsonl")
        self.archive_dir = os.path.join(state_dir, "journal-archive")
        self.archives = archives
        self._lock = threading.RLock()
        self._cur = None           # (inode, offset) of the current journal
        self._arch_state = "idle"  # idle | building | ready
        self._done = set()         # parsed archives: (name, size)

    # --- parsing ---------------------------------------------------------------------------------------------------

    def _scan(self, path, start=0):
        """Read path on from position start to the last complete line; return (inode, new position)."""
        try:
            f = open(path, "rb")
        except OSError:
            return None, start
        with f:
            ino = os.fstat(f.fileno()).st_ino
            f.seek(start)
            pos = start
            for line in f:
                if not line.endswith(b"\n"):
                    break   # an unfinished line: we take it next time
                pos += len(line)
                self.feed(line)
            return ino, pos

    def refresh(self):
        """Read the current journal on (after a rotation, from the start). The first call reads the whole file: about a second per 60 MB."""
        with self._lock:
            try:
                st = os.stat(self.path)
            except OSError:
                st = None
            if st is not None:
                start = 0
                if self._cur and self._cur[0] == st.st_ino and self._cur[1] <= st.st_size:
                    start = self._cur[1]
                ino, pos = self._scan(self.path, start)
                if ino is not None:
                    self._cur = (ino, pos)
            if self._arch_state == "idle":
                self._arch_state = "building"
                threading.Thread(target=self._archives, name="diff-review-journal", daemon=True).start()

    def _archives(self):
        try:
            now, rows = time.time(), []
            for name in os.listdir(self.archive_dir):
                if name.startswith("journal-") and name.endswith(".jsonl"):
                    p = os.path.join(self.archive_dir, name)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if now - st.st_mtime <= ARCHIVE_DAYS * 86400:
                        rows.append((st.st_mtime, p, st.st_size))
            for _mt, p, size in sorted(rows, reverse=True)[:self.archives]:
                if (p, size) in self._done:
                    continue
                part = Acc(self.home)   # the archive is parsed on its own without the lock: we merge the result as a whole
                with open(p, "rb") as f:
                    for line in f:
                        part.feed(line)
                with self._lock:
                    self.merge(part)
                    self._done.add((p, size))
        except OSError:
            pass
        finally:
            with self._lock:
                self._arch_state = "ready"

    # --- reading ---------------------------------------------------------------------------------------------------

    @property
    def history(self):
        """"ready" means the archives are parsed; "building" means they are still being read (the first seconds after start)."""
        with self._lock:
            return "ready" if self._arch_state == "ready" else "building"

    def touched(self, session):
        self.refresh()
        with self._lock:
            s = self._data.get(session) or {"files": {}, "dirs": {}}
            return {"files": {p: list(v) for p, v in s["files"].items()}, "dirs": dict(s["dirs"])}
