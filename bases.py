"""Comparison basis of the diff: what the working copy is compared against. Git (gitrun) computes everything; the journal only
hints at the time.

A basis spec is a string:
  "task"     — the executor's base (merge-base with worktree.base_sha / worktree.base / main…), only for executors' copies;
  "head"     — HEAD: uncommitted and untracked;
  "last"     — the last commit and the uncommitted (comparison with HEAD~1);
  "session"  — since the session's work began: the commit HEAD stood on at the session's first edit in this copy (by the journal);
  "main"     — since the fork from main/master (like a pull request);
  "ref:<x>"  — a branch (since the fork from it), a tag or a commit (exactly it), as typed.
resolve() returns (what to compare for git diff, label, note|None); a git failure is gitrun.GitError, a bad input is BaseError.
"""
import time

import gitrun
from msgs import t as _t

MAIN_REFS = ("origin/HEAD", "main", "master", "origin/main", "origin/master")
KEYWORDS = ("task", "head", "last", "session", "main")


class BaseError(ValueError):
    pass


def parse(spec):
    """The normal form of a basis or BaseError: one of KEYWORDS, or "ref:<ref>"."""
    if not isinstance(spec, str) or not spec:
        raise BaseError(_t("base.err_none"))
    spec = spec.strip()
    if spec in KEYWORDS:
        return spec
    ref = spec[4:].strip() if spec.startswith("ref:") else spec
    if not gitrun.ref_ok(ref):
        raise BaseError(_t("base.err_chars"))
    return "ref:" + ref


def _subject(root, sha):
    try:
        return gitrun.text(root, "log", "-1", "--format=%s", sha).strip()[:60]
    except gitrun.GitError:
        return ""


def _ts(ts):
    return time.strftime("%d.%m %H:%M", time.localtime(ts))


def resolve(root, spec, base_specs=None, first_ts=None):
    spec = parse(spec)
    head = lambda: gitrun.head_or_empty(root)   # noqa: E731
    if spec == "head":
        return head(), _t("base.vs_head_untracked"), None
    if spec == "task":
        ref, sha = gitrun.merge_base(root, *(base_specs or MAIN_REFS))
        if sha:
            return sha, _t("base.vs_ref", ref=ref, sha=sha[:8]), None
        return head(), _t("base.vs_head"), _t("base.task_missing")
    if spec == "main":
        ref, sha = gitrun.merge_base(root, *MAIN_REFS)
        if sha:
            return sha, _t("base.fork_ref", ref=ref, sha=sha[:8]), None
        return head(), _t("base.vs_head"), _t("base.main_missing")
    if spec == "last":
        got = gitrun.text(root, "rev-parse", "--verify", "-q", "HEAD~1^{commit}", ok=(0, 1)).strip()
        if got:
            return got, _t("base.last", sha=got[:8], subject=_subject(root, "HEAD")), None
        empty = gitrun.text(root, *gitrun.EMPTY_TREE_ARGS).strip()   # one commit or none: "last" is everything from the empty tree
        return empty, _t("base.only_commit"), None
    if spec == "session":
        if first_ts:
            got = gitrun.text(root, "rev-list", "-1", f"--before={int(first_ts)}", "HEAD", ok=(0, 1)).strip()
            if got:
                return got, _t("base.session", time=_ts(first_ts), sha=got[:8]), None
            if gitrun.text(root, "rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip():
                # the repository has no commits older than the first edit: it was created during the work — its whole history is the work
                empty = gitrun.text(root, *gitrun.EMPTY_TREE_ARGS).strip()
                return empty, _t("base.session_created", time=_ts(first_ts)), None
        ref, sha = gitrun.merge_base(root, *MAIN_REFS)
        why = _t("base.no_first_edit") if not first_ts else _t("base.no_older_commits")
        if sha:
            return sha, _t("base.fork_ref", ref=ref, sha=sha[:8]), _t("base.shown_fork", why=why)
        return head(), _t("base.vs_head"), _t("base.shown_head", why=why)
    ref = spec[4:]
    full = gitrun.text(root, "rev-parse", "--verify", "-q", "--symbolic-full-name", ref, ok=(0, 1)).strip()
    sha = gitrun.text(root, "rev-parse", "--verify", "-q", ref + "^{commit}", ok=(0, 1)).strip()
    if not sha:
        raise BaseError(_t("base.err_unknown_ref", ref=ref))
    if full.startswith(("refs/heads/", "refs/remotes/")):
        mb = gitrun.text(root, "merge-base", "HEAD", sha, ok=(0, 1)).strip()
        if mb:
            return mb, _t("base.fork_ref", ref=ref, sha=mb[:8]), None
    return sha, _t("base.vs_ref", ref=ref, sha=sha[:8]), None
