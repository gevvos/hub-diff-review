"""Running git for the diff-review module. Read-only, no side effects:

- no external diff or textconv (--no-ext-diff --no-textconv), no hooks (core.hooksPath), no fsmonitor (it runs a program
  from the repository config), no pager, no password prompts, GIT_OPTIONAL_LOCKS=0 (git status/diff does not take index.lock);
- a timeout and a cap on output size: output goes to a temporary file, at most LIMIT bytes are read;
- clean/smudge/process filters from the config (run by `git diff` on the working folder) are disabled with an empty command, except git-lfs;
- called only from folders named by sessdirs (known hub sessions): a folder that came from the page never reaches git.
"""
import os
import subprocess
import tempfile
import threading

from msgs import t as _t

TIMEOUT = 15            # seconds per git call
LIMIT = 12 * 1024 * 1024   # bytes of output we read
EMPTY_TREE_ARGS = ("hash-object", "-t", "tree", os.devnull)

SAFE = (
    "-c", "core.hooksPath=" + os.devnull,
    "-c", "core.fsmonitor=false",
    "-c", "core.pager=cat",
    "-c", "core.quotePath=false",
    "-c", "diff.external=",
    "-c", "protocol.allow=never",
    "--no-pager", "--literal-pathspecs",
)


class GitError(Exception):
    """git did not start, hung or returned an error: the text is the reason for the owner."""


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", GIT_EDITOR="true", LC_ALL="C")
    return env


def filters_off(cwd):
    """Arguments `-c filter.<name>.clean=` for all filters in the repository config (and the global one), except git-lfs.
    The repository config is written by the agent itself, and `git diff` on the working folder runs the clean filters from
    .gitattributes and .git/info/attributes, i.e. a program from the config. An empty command disables the filter; reading the
    config runs nothing."""
    try:
        out = run(cwd, "config", "--get-regexp", r"^filter\.", ok=(0, 1), filters=False)[0].decode("utf-8", "replace")
    except GitError:
        return []
    args = []
    for line in out.splitlines():
        key, _, val = line.partition(" ")
        if key.rsplit(".", 1)[-1] in ("clean", "smudge", "process") and not val.startswith("git-lfs "):
            args += ["-c", key + "="]
    return args


def run(cwd, *args, timeout=TIMEOUT, limit=LIMIT, ok=(0,), filters=True):
    """(stdout bytes, whether the output was cut). An exit code not in ok raises GitError with the stderr text."""
    if not os.path.isdir(cwd):
        raise GitError(_t("git.no_folder", path=cwd))
    pre = filters_off(cwd) if filters else []
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            p = subprocess.Popen(["git", *SAFE, *pre, *args], cwd=cwd, env=_env(), stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        except OSError as e:
            raise GitError(_t("git.no_start", error=e))
        # the timeout is a timer that kills git and the wait itself is a plain blocking one: `subprocess.run(timeout=…)` polls with
        # sleeps of up to 50 ms, which added tens of milliseconds to each of the several git calls behind every request
        expired = threading.Event()

        def stop():
            expired.set()
            p.kill()

        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        try:
            p.wait()
        finally:
            timer.cancel()
            if p.poll() is None:   # an interrupt while waiting: do not leave git running
                p.kill()
                p.wait()
        if expired.is_set():
            raise GitError(_t("git.timeout", cmd=args[0], seconds=timeout))
        size = out.seek(0, os.SEEK_END)
        out.seek(0)
        data = out.read(limit)
        if p.returncode not in ok:
            err.seek(0)
            raise GitError((err.read(500).decode("utf-8", "replace").strip() or _t("git.exit_code", cmd=args[0], code=p.returncode)))
        return data, size > limit


def text(cwd, *args, **kw):
    """Output as a string; cut output is an error (a list of copies or files with a silently lost tail is worse than a refusal)."""
    data, cut = run(cwd, *args, **kw)
    if cut:
        raise GitError(_t("git.output_long", cmd=args[0], mb=LIMIT // 1024 // 1024))
    return data.decode("utf-8", "replace")


def toplevel(cwd):
    """Repository root for a folder, or None if it is not git."""
    try:
        got = text(cwd, "rev-parse", "--show-toplevel").strip()
    except GitError:
        return None
    return os.path.realpath(got) if got else None


def worktrees(cwd):
    """[{path, branch|None, head, main}] from `git worktree list --porcelain` run in the session folder; main is the first entry (the main copy)."""
    out, rows, cur = text(cwd, "worktree", "list", "--porcelain"), [], {}
    for line in out.splitlines() + [""]:
        if not line:
            if cur.get("path"):
                rows.append({"path": os.path.realpath(cur["path"]), "branch": cur.get("branch"), "head": cur.get("head"),
                             "main": not rows, "bare": "bare" in cur})
            cur = {}
        elif line.startswith("worktree "):
            cur["path"] = line[9:]
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            ref = line[7:]
            cur["branch"] = ref[11:] if ref.startswith("refs/heads/") else ref
        elif line == "bare":
            cur["bare"] = True
    return [r for r in rows if not r["bare"]]


def ref_ok(ref):
    return isinstance(ref, str) and 0 < len(ref) <= 200 and not ref.startswith("-") and not any(c in ref for c in " \t\n\0:?*[\\")


def merge_base(root, *candidates):
    """The first candidate (sha or ref) that shares a common ancestor with HEAD, and that ancestor; otherwise (None, None)."""
    for ref in candidates:
        if not ref_ok(ref):
            continue
        try:
            got = text(root, "merge-base", "HEAD", ref + "^{commit}").strip()
        except GitError:
            continue
        if got:
            return ref, got
    return None, None


def head_or_empty(root):
    """sha of HEAD, or the empty tree in a repository with no commits."""
    try:
        got = text(root, "rev-parse", "--verify", "-q", "HEAD").strip()
        if got:
            return got
    except GitError:
        pass
    return text(root, *EMPTY_TREE_ARGS).strip()
