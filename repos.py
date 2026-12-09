"""Repositories without running git: where the root is, whose copy (worktree) this is, whether it is inside the allowed roots.

Pure Python (we look for `.git` going up the folders): the path came from the journal, i.e. from an agent, and git must not be run
because of it until the folder is recognised as allowed. The diff is then computed by gitrun, only in recognised roots."""
import os

MAX_UP = 60


def realpath(p):
    try:
        return os.path.realpath(p)
    except (OSError, ValueError):
        return None


def root_of(path):
    """Root of the working copy (the folder holding `.git`, a directory or a file) for a file or folder; none — None.
    The file may be gone already (deleted): we go up to an existing folder."""
    p = realpath(path)
    if not p:
        return None
    for _ in range(MAX_UP):
        if os.path.lexists(os.path.join(p, ".git")) and os.path.isdir(p):
            return p
        up = os.path.dirname(p)
        if up == p:
            return None
        p = up
    return None


def is_root(path):
    p = realpath(path)
    return bool(p) and os.path.isdir(p) and os.path.lexists(os.path.join(p, ".git"))


def main_of(root):
    """Main copy of the project: for a linked copy (`.git` is a file `gitdir: …/worktrees/<name>`), the folder with its `.git`
    directory; for an ordinary one, itself. Anything that cannot be resolved gives root."""
    dot = os.path.join(root, ".git")
    if os.path.isdir(dot):
        return root
    try:
        with open(dot, encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
    except OSError:
        return root
    if not first.startswith("gitdir:"):
        return root
    gd = first[7:].strip()
    gd = gd if os.path.isabs(gd) else os.path.join(root, gd)
    try:
        with open(os.path.join(gd, "commondir"), encoding="utf-8") as f:
            common = f.read().strip()
    except OSError:
        return root
    common = realpath(common if os.path.isabs(common) else os.path.join(gd, common))
    if not (common and os.path.basename(common) == ".git" and os.path.isdir(common)):
        return root
    # a genuine linked copy: the main repository remembers its `.git` (worktrees/<name>/gitdir). A forged `.git` file pointing to
    # someone else's gitdir has no such back-reference, so that folder counts as a separate repository, not a copy of a trusted project
    try:
        with open(os.path.join(gd, "gitdir"), encoding="utf-8") as f:
            back = f.read().strip()
    except OSError:
        return root
    if realpath(back if os.path.isabs(back) else os.path.join(gd, back)) != realpath(dot):
        return root
    return os.path.dirname(common)


def inside(path, roots):
    """path (already a realpath) equals one of roots or lies inside it."""
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)
