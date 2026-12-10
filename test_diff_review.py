"""Tests of the diff-review module. Run: PYTHONPATH=<core folder> python3.13 -m unittest test_diff_review (from this folder).
Git works in temporary repositories; the hub is not touched. The last class is a real module process under the core
(like a local module); without PYTHONPATH pointing to the core it is skipped."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.request

import compose
import diffmodel
import gitrun
import msgs
import repos
import sessdirs
import service
import touched
import works
from store import StoreError

HERE = os.path.dirname(os.path.abspath(__file__))
GENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GENV, check=True, capture_output=True, text=True).stdout


def write(root, rel, body):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(body, bytes) else "w") as f:
        f.write(body)


def read(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read()


def numbered(n, tag="line"):
    return "".join(f"{tag} {i}\n" for i in range(1, n + 1))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="diff-review-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        write(self.repo, "a.txt", numbered(20))
        write(self.repo, "dir/b.py", "def f():\n    return 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        self.state, self.data = os.path.join(self.tmp, "state"), os.path.join(self.tmp, "data")
        os.makedirs(self.state)
        self.sent, self.hints = [], {}
        self.set_sessions({"s1": {"cwd": self.repo}})

    def set_sessions(self, sessions):
        with open(os.path.join(self.state, "state.json"), "w") as f:
            json.dump({"state": {"sessions": sessions}}, f)
        sessdirs._cache["key"] = None

    def svc(self, deliver=None):
        def ok(session, text, key):
            self.sent.append((session, text, key))
            return 100 + len(self.sent), None
        return service.Service(self.state, self.data, deliver=deliver or ok,
                               hints={"set": self.hints.__setitem__, "delete": lambda k: self.hints.pop(k, None)})

    def file(self, view, path):
        return next(f for f in view["files"] if f["path"] == path)

    def remark(self, s, path="a.txt", side="new", start=3, end=3, text="fix this", wt=None):
        return s.add_remark("s1", wt, path, side, start, end, text)


class Parsing(unittest.TestCase):
    def test_modified_added_deleted_and_names_with_spaces(self):
        d = ("diff --git a/x y.txt b/x y.txt\nindex 1..2 100644\n--- a/x y.txt\n+++ b/x y.txt\n@@ -1,2 +1,3 @@\n a\n-b\n+B\n+c\n"
             "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+hi\n"
             "diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n--- a/old.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-bye\n"
             "diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n")
        got = diffmodel.parse(d)
        self.assertEqual(sorted(got), ["img.png", "new.txt", "old.txt", "x y.txt"])
        self.assertEqual(got["x y.txt"]["add"], 2)
        self.assertEqual(got["x y.txt"]["del"], 1)
        self.assertEqual(got["x y.txt"]["hunks"][0]["rows"], [[" ", 1, 1, "a"], ["-", 2, None, "b"], ["+", None, 2, "B"], ["+", None, 3, "c"]])
        self.assertEqual((got["new.txt"]["status"], got["old.txt"]["status"]), ("A", "D"))
        self.assertEqual(got["img.png"]["kind"], "binary")

    def test_hunk_id_ignores_position_but_not_content(self):
        a = diffmodel.hunk_id("f", [["+", None, 5, "x"]])
        self.assertEqual(a, diffmodel.hunk_id("f", [["+", None, 90, "x"]]))
        self.assertNotEqual(a, diffmodel.hunk_id("f", [["+", None, 5, "y"]]))

    def test_quoted_path_is_unquoted(self):
        self.assertEqual(diffmodel.unquote('"a\\tb\\"c"'), 'a\tb"c')
        self.assertEqual(diffmodel.unquote('"\\303\\251.txt"'), "é.txt")   # a non-ASCII name arrives as octal UTF-8 bytes


class Diff(Base):
    def test_ordinary_session_head_plus_untracked(self):
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "THREE\n"))
        write(self.repo, "new.txt", "one\ntwo\n")
        git(self.repo, "add", "dir")   # the index does not get in the way
        v = self.svc().view("s1")
        self.assertIsNone(v["error"])
        self.assertEqual(sorted(f["path"] for f in v["files"]), ["a.txt", "new.txt"])
        self.assertEqual(self.file(v, "new.txt")["status"], "U")
        self.assertEqual(self.file(v, "new.txt")["hunks"][0]["rows"][0], ["+", None, 1, "one"])
        self.assertEqual(self.file(v, "a.txt")["hunks"][0]["rows"][2], ["-", 3, None, "line 3"])

    def test_binary_and_large_are_rows_without_hunks(self):
        old = diffmodel.MAX_FILE_LINES
        diffmodel.MAX_FILE_LINES = 30
        self.addCleanup(setattr, diffmodel, "MAX_FILE_LINES", old)
        write(self.repo, "blob.bin", b"\0\1\2" * 100)
        git(self.repo, "add", "blob.bin")
        git(self.repo, "commit", "-qm", "bin")
        write(self.repo, "blob.bin", b"\0\3\4" * 100)
        write(self.repo, "a.txt", numbered(100, "big"))
        write(self.repo, "u.bin", b"\0" * 50)
        write(self.repo, "huge.txt", numbered(200))
        v = self.svc().view("s1")
        kinds = {f["path"]: f["kind"] for f in v["files"]}
        self.assertEqual(kinds, {"blob.bin": "binary", "a.txt": "large", "u.bin": "binary", "huge.txt": "large"})
        self.assertTrue(all(f["hunks"] == [] for f in v["files"]))
        with self.assertRaises(StoreError) as c:   # no remark can be left on such a file
            self.remark(self.svc(), path="a.txt")
        self.assertEqual(c.exception.code, 409)

    def test_executor_is_diffed_against_its_base_not_main_head(self):
        wt = os.path.join(self.tmp, "wt")
        git(self.repo, "worktree", "add", "-q", "-b", "task/x", wt)
        write(wt, "a.txt", numbered(20).replace("line 5\n", "FIVE\n"))
        git(wt, "commit", "-qam", "agent")
        write(wt, "dir/b.py", "def f():\n    return 2\n")   # not committed
        write(self.repo, "main_only.txt", "later on main\n")   # the main branch moved ahead
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "main moved")
        self.set_sessions({"ex": {"cwd": wt, "worktree": {"path": wt, "branch": "task/x", "base": "main"}}})
        v = self.svc().view("ex")
        self.assertEqual(v["mode"], "base")
        self.assertEqual(sorted(f["path"] for f in v["files"]), ["a.txt", "dir/b.py"])   # main_only.txt did not get into the diff
        self.assertIn("main", v["base"])
        self.assertEqual(v["worktree"], wt)

    def test_executor_base_sha_comes_first(self):
        wt = os.path.join(self.tmp, "wt")
        sha = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "worktree", "add", "-q", "-b", "task/y", wt)
        write(wt, "n.txt", "x\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "c")
        self.set_sessions({"ex": {"cwd": wt, "worktree": {"path": wt, "base_sha": sha, "base": "no-such-ref"}}})
        v = self.svc().view("ex")
        self.assertEqual([f["path"] for f in v["files"]], ["n.txt"])
        self.assertIn(sha[:8], v["base"])

    def test_repo_without_commits(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        git(empty, "init", "-q", "-b", "main")
        write(empty, "x.txt", "hi\n")
        self.set_sessions({"e": {"cwd": empty}})
        v = self.svc().view("e")
        self.assertIsNone(v["error"])
        self.assertEqual([f["path"] for f in v["files"]], ["x.txt"])

    def test_not_a_git_folder(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.set_sessions({"p": {"cwd": plain}})
        v = self.svc().view("p")
        self.assertEqual(v["files"], [])
        self.assertEqual(v["error_code"], "no_git")   # the page tells this case by the code, not by the text
        self.assertIn("not a git repository", v["error"])

    def test_a_copy_nobody_worked_in_is_not_listed_but_can_be_named(self):
        # "show nothing else": a copy where the session changed nothing does not get into the panel; it can still be named by its path (a copy of the session's project)
        other = os.path.join(self.tmp, "other")
        git(self.repo, "worktree", "add", "-q", "-b", "side", other)
        write(other, "o.txt", "o\n")
        s = self.svc()
        v = s.view("s1")
        self.assertEqual([w["path"] for w in v["worktrees"]], [self.repo])
        self.assertEqual([f["path"] for f in s.view("s1", other)["files"]], ["o.txt"])
        self.assertEqual(s.view("s1", other)["worktree"], other)
        self.assertEqual([w["path"] for w in s.view("s1", other)["worktrees"]], [self.repo, other])   # the chosen one stays in view

    def test_a_folder_from_the_page_is_not_trusted(self):
        s = self.svc()
        for bad in (self.tmp, "/", os.path.join(self.repo, "..")):
            with self.assertRaises(StoreError) as c:
                s.view("s1", bad)
            self.assertEqual(c.exception.code, 400)
        with self.assertRaises(StoreError) as c:
            s.view("no-such")
        self.assertEqual(c.exception.code, 404)
        for name in ("../s1", "S1", "a/b"):
            with self.assertRaises(StoreError):
                s.view(name)


class Safety(Base):
    """The repository config must not run other people's programs: external diff, textconv, fsmonitor, hooks."""

    def test_repo_config_programs_are_not_run(self):
        marks = os.path.join(self.tmp, "marks")
        os.makedirs(marks)
        for n in ("ext", "conv", "fsm", "hook"):
            script = os.path.join(self.tmp, n + ".sh")
            write(self.tmp, n + ".sh", f"#!/bin/sh\ntouch {marks}/{n}\ncat\n")
            os.chmod(script, 0o755)
        git(self.repo, "config", "diff.external", os.path.join(self.tmp, "ext.sh"))
        git(self.repo, "config", "diff.up.textconv", os.path.join(self.tmp, "conv.sh"))
        git(self.repo, "config", "core.fsmonitor", os.path.join(self.tmp, "fsm.sh"))
        git(self.repo, "config", "core.hooksPath", os.path.join(self.tmp, "hooks"))
        write(self.repo, ".gitattributes", "*.txt diff=up\n")
        write(self.tmp, "hooks/post-index-change", f"#!/bin/sh\ntouch {marks}/hook\n")
        os.chmod(os.path.join(self.tmp, "hooks", "post-index-change"), 0o755)
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "THREE\n"))
        v = self.svc().view("s1")
        self.assertIn("THREE", json.dumps(v["files"]))
        self.assertEqual(os.listdir(marks), [])

    def test_clean_filters_from_config_and_info_attributes_are_not_run(self):
        mark = os.path.join(self.tmp, "clean_ran")
        script = os.path.join(self.tmp, "clean.sh")
        write(self.tmp, "clean.sh", f"#!/bin/sh\ntouch {mark}\ncat\n")
        os.chmod(script, 0o755)
        git(self.repo, "config", "filter.x.clean", script)
        write(self.repo, ".git/info/attributes", "* filter=x\n")   # the agent writes it, and git does not track it
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "THREE\n"))
        v = self.svc().view("s1")
        self.assertIn("THREE", json.dumps(v["files"]))
        self.assertFalse(os.path.exists(mark))
        git(self.repo, "diff", "HEAD")   # without our protection the filter really runs, so the test checks something
        self.assertTrue(os.path.exists(mark))

    def test_lfs_filters_are_left_alone(self):
        git(self.repo, "config", "filter.lfs.clean", "git-lfs clean -- %f")
        git(self.repo, "config", "filter.evil.clean", "/tmp/evil %f")
        args = gitrun.filters_off(self.repo)
        self.assertEqual(args, ["-c", "filter.evil.clean="])

    def test_truncated_text_output_is_an_error(self):
        with self.assertRaises(gitrun.GitError):
            gitrun.text(self.repo, "log", limit=10)

    def test_env_is_cleaned_and_locks_are_off(self):
        env = gitrun._env()
        self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
        os.environ["GIT_EXTERNAL_DIFF"] = "/bin/false"
        self.addCleanup(os.environ.pop, "GIT_EXTERNAL_DIFF", None)
        self.assertNotIn("GIT_EXTERNAL_DIFF", gitrun._env())

    def test_timeout_is_an_error_not_a_hang(self):
        with self.assertRaises(gitrun.GitError):
            gitrun.run(self.repo, "-c", "alias.slow=!sleep 5", "slow", timeout=0.3)


class Remarks(Base):
    def edit_a(self, old, new):
        write(self.repo, "a.txt", read(self.repo, "a.txt").replace(old, new))

    def test_add_edit_delete_and_survive_a_new_process(self):
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        r = self.remark(s, start=3, end=3, text="  not like this  ")
        self.assertEqual((r["text"], r["state"], r["outdated"]), ("not like this", "draft", False))
        self.assertEqual(r["anchor"]["rows"], [["+", "THREE"]])
        self.assertEqual(s.edit_remark("s1", r["id"], "otherwise")["text"], "otherwise")
        again = self.svc().view("s1")   # "closed the tab, restarted the module"
        self.assertEqual([x["text"] for x in again["remarks"]], ["otherwise"])
        self.assertEqual(self.svc().summary("s1")["count"], 1)
        s.delete_remark("s1", r["id"])
        self.assertEqual(self.svc().view("s1")["remarks"], [])
        with self.assertRaises(StoreError):
            s.delete_remark("s1", r["id"])

    def test_remark_on_the_old_side_of_a_split_row(self):
        """Side by side lets you pick a line on the left: a deleted line and an unchanged one, with old numbers."""
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        gone = self.remark(s, side="old", start=3, end=3, text="why remove this")
        self.assertEqual((gone["anchor"]["side"], gone["anchor"]["rows"]), ("old", [["-", "line 3"]]))
        kept = self.remark(s, side="old", start=2, end=3, text="the context and the deleted line")
        self.assertEqual(kept["anchor"]["rows"], [[" ", "line 2"], ["-", "line 3"]])
        v = s.view("s1")
        self.assertEqual([x["outdated"] for x in v["remarks"]], [False, False])
        self.assertEqual({x["id"] for x in v["remarks"]}, {gone["id"], kept["id"]})
        self.edit_a("THREE\n", "TRES\n")   # the new text changed, the old side is the same: the remark stays valid
        self.assertEqual([x["outdated"] for x in s.view("s1")["remarks"]], [False, False])
        with self.assertRaises(StoreError):   # there is no old line 100 in the diff
            self.remark(s, side="old", start=100, end=100)

    def test_two_tabs_do_not_overwrite_each_other(self):
        self.edit_a("line 3\n", "THREE\n")
        a, b = self.svc(), self.svc()
        r1, r2 = self.remark(a, text="first"), self.remark(b, start=4, end=4, text="second")
        a.edit_remark("s1", r1["id"], "first, edited")
        b.delete_remark("s1", r2["id"])
        c = self.remark(b, text="third")
        self.assertEqual(sorted(x["text"] for x in a.view("s1")["remarks"]), ["first, edited", "third"])
        self.assertNotEqual(r1["id"], c["id"])

    def test_text_and_selection_checks(self):
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        for text in ("", "   ", None, "x" * 2001):
            with self.assertRaises(StoreError):
                self.remark(s, text=text)
        with self.assertRaises(StoreError):   # there is no line 100 in the diff
            self.remark(s, start=100, end=100)
        with self.assertRaises(StoreError):   # the end is before the start
            self.remark(s, start=5, end=3)
        with self.assertRaises(StoreError):   # the file is not in the diff
            self.remark(s, path="dir/b.py")

    def test_outdated_when_the_agent_rewrites_the_place_and_back_again(self):
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        r = self.remark(s, start=3, end=3)
        self.edit_a("THREE\n", "TRES\n")   # the agent rewrote exactly this line
        v = s.view("s1")
        self.assertEqual([(x["id"], x["outdated"]) for x in v["remarks"]], [(r["id"], True)])   # not lost
        self.assertEqual(v["remarks"][0]["anchor"]["rows"], [["+", "THREE"]])   # the old context stayed
        self.edit_a("TRES\n", "THREE\n")   # changed it back
        self.assertFalse(s.view("s1")["remarks"][0]["outdated"])

    def test_not_outdated_when_only_the_line_number_moved(self):
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        r = self.remark(s, start=3, end=3)
        write(self.repo, "a.txt", "new first\nnew second\n" + read(self.repo, "a.txt"))
        v = s.view("s1")
        got = [x for x in v["remarks"] if x["id"] == r["id"]][0]
        self.assertFalse(got["outdated"])
        self.assertEqual(got["anchor"]["start"], 5)

    def test_outdated_when_the_change_is_reverted_and_a_git_error_does_not_mark(self):
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        self.remark(s)
        git(self.repo, "checkout", "--", "a.txt")   # the file's diff is gone
        self.assertTrue(s.view("s1")["remarks"][0]["outdated"])
        self.edit_a("line 3\n", "THREE\n")
        self.assertFalse(s.view("s1")["remarks"][0]["outdated"])
        shutil.rmtree(os.path.join(self.repo, ".git"))   # git does not answer: we do not mark "outdated"
        v = s.view("s1")
        self.assertTrue(v["error"] or v["files"] == [])
        self.assertFalse(self.svc().store.load("s1")["remarks"][s.store.drafts("s1")[0]["id"]]["outdated"])

    def test_remark_on_a_deleted_line_uses_the_old_side(self):
        self.edit_a("line 3\n", "THREE\n")
        r = self.remark(self.svc(), side="old", start=3, end=3)
        self.assertEqual(r["anchor"]["rows"], [["-", "line 3"]])

    def test_accepted_hunk_is_remembered_and_reset_by_a_change(self):
        self.edit_a("line 3\n", "THREE\n")
        s = self.svc()
        h = self.file(s.view("s1"), "a.txt")["hunks"][0]["id"]
        s.accept("s1", None, "a.txt", h, True)
        self.assertIn(f"a.txt\n{h}", s.view("s1")["accepted"])
        self.edit_a("THREE\n", "TRES\n")
        v = s.view("s1")
        self.assertNotEqual(self.file(v, "a.txt")["hunks"][0]["id"], h)
        self.assertNotIn(f"a.txt\n{self.file(v, 'a.txt')['hunks'][0]['id']}", v["accepted"])
        s.accept("s1", None, "a.txt", h, False)
        self.assertEqual(s.view("s1")["accepted"], [])
        with self.assertRaises(StoreError):
            s.accept("s1", None, "a.txt", "zz", True)


class Send(Base):
    def setUp(self):
        super().setUp()
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "THREE\n").replace("line 10\n", "TEN\n"))

    def test_one_message_with_file_line_hunk_text_and_one_tail(self):
        s = self.svc()
        self.remark(s, start=3, end=3, text="first")
        self.remark(s, start=10, end=10, text="second")
        out = s.send("s1")
        self.assertEqual((out["sent"], out["already"]), (2, False))
        self.assertEqual(len(self.sent), 1)
        session, text, key = self.sent[0]
        self.assertEqual(session, "s1")
        self.assertIn("Diff review: 2 remarks", text)
        for want in ("### 1. a.txt:3", "### 2. a.txt:10", "+THREE", "+TEN", "Remark: first", "Remark: second", "@@ "):
            self.assertIn(want, text)
        self.assertEqual(text.count("in one turn"), 1)
        self.assertLessEqual(len(key), 128)
        self.assertEqual(s.summary("s1")["count"], 0)   # they left the drafts
        self.assertEqual(len(s.view("s1")["sent"]), 2)

    def test_double_click_sends_one_message(self):
        s = self.svc()
        self.remark(s)
        s.send("s1")
        with self.assertRaises(StoreError) as c:
            s.send("s1")
        self.assertEqual(c.exception.code, 409)
        self.assertEqual(len(self.sent), 1)

    def test_core_duplicate_counts_as_sent_and_a_failed_send_keeps_drafts_with_the_same_key(self):
        class Dup(str):
            code = "duplicate"
        keys, mode = [], ["silent"]

        def deliver(session, text, key):
            keys.append(key)
            return {"silent": (None, None), "refuse": (5, "not allowed"), "dup": (7, Dup("event 7"))}[mode[0]]
        s = self.svc(deliver)
        self.remark(s)
        for m, code in (("silent", 504), ("refuse", 409)):
            mode[0] = m
            with self.assertRaises(StoreError) as c:
                s.send("s1")
            self.assertEqual(c.exception.code, code)
            self.assertEqual(s.summary("s1")["count"], 1)   # the draft is in place
        mode[0] = "dup"
        out = s.send("s1")
        self.assertTrue(out["already"])
        self.assertEqual(len(set(keys)), 1)   # the retry after the failure went with the same key: the core will not make a duplicate
        self.assertEqual(s.summary("s1")["count"], 0)

    def test_retry_after_no_answer_keeps_the_key_even_if_the_agent_changed_files(self):
        keys, mode = [], ["silent"]

        def deliver(session, text, key):
            keys.append(key)
            return (None, None) if mode[0] == "silent" else (9, None)
        s = self.svc(deliver)
        self.remark(s, start=3, end=3)
        with self.assertRaises(StoreError):
            s.send("s1")
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "TRES\n"))   # the place became "outdated" → a different message text
        mode[0] = "ok"
        s.send("s1")
        self.assertEqual(len(keys), 2)
        self.assertEqual(keys[0], keys[1])

    def test_a_half_written_state_file_keeps_the_last_good_snapshot(self):
        s = self.svc()
        self.assertIsNone(s.view("s1")["error"])
        with open(os.path.join(self.state, "state.json"), "w") as f:
            f.write('{"state": {"sessions": {"s1": ')   # the hub is writing the file
        self.assertIsNone(s.view("s1")["error"])

    def test_new_remark_with_the_same_text_is_a_new_batch(self):
        s = self.svc()
        self.remark(s)
        s.send("s1")
        self.remark(s)
        s.send("s1")
        self.assertEqual(len({k for _, _, k in self.sent}), 2)

    def test_outdated_remark_is_sent_marked_with_its_old_context(self):
        s = self.svc()
        self.remark(s, start=3, end=3, text="debatable")
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "TRES\n"))
        s.send("s1")
        text = self.sent[0][1]
        self.assertIn("[outdated", text)
        self.assertIn("+THREE", text)

    def test_limit_cuts_hunks_but_never_the_remark_text(self):
        write(self.repo, "wide.txt", "".join(f"{'x' * 180}{i}\n" for i in range(60)))
        s = self.svc()
        for k in range(20):
            s.add_remark("s1", None, "wide.txt", "new", 1 + k, 40 + k if k < 8 else 1 + k, f"remark number {k}")
        out = s.send("s1")
        text = self.sent[0][1]
        self.assertLessEqual(len(text), compose.MAX_TEXT)
        self.assertTrue(out["trimmed"])
        for k in range(20):
            self.assertIn(f"remark number {k}", text)

    def test_too_many_remarks_refused_with_a_count(self):
        s = self.svc()
        for k in range(15):
            self.remark(s, start=3, end=3, text=("a long remark " * 100)[:1900] + str(k))
        with self.assertRaises(StoreError) as c:
            s.send("s1")
        self.assertEqual(c.exception.code, 413)
        self.assertIn("15", c.exception.text)
        self.assertEqual(self.sent, [])
        self.assertEqual(s.summary("s1")["count"], 15)

    def test_fence_survives_backticks_in_the_code(self):
        write(self.repo, "md.txt", "```py\nx\n```\n")
        s = self.svc()
        s.add_remark("s1", None, "md.txt", "new", 1, 3, "about the code")
        s.send("s1")
        self.assertIn("````diff", self.sent[0][1])

    def test_several_worktrees_are_labelled(self):
        other = os.path.join(self.tmp, "other")
        git(self.repo, "worktree", "add", "-q", "-b", "side", other)
        write(other, "o.txt", "o\n")
        s = self.svc()
        self.remark(s)
        s.add_remark("s1", other, "o.txt", "new", 1, 1, "in another copy")
        s.send("s1")
        self.assertIn("[copy: side]", self.sent[0][1])

    def test_words(self):
        """The number of remarks gets the plural form of the language: Russian has three (one / few / many), English two."""
        ru = msgs.catalog("ru")["compose.head"]
        for n, form in ((1, "one"), (2, "few"), (5, "many"), (11, "many"), (21, "one"), (22, "few"), (25, "many")):
            self.assertEqual(msgs.tr("ru", "compose.head", count=n), ru[form].replace("{count}", str(n)), n)
        self.assertEqual(len({ru["one"], ru["few"], ru["many"]}), 3)
        for n in (1, 2, 5, 11, 21):
            text = msgs.tr("en", "compose.head", count=n)
            self.assertTrue(text.startswith(f"Diff review: {n} remark"), text)
            self.assertEqual(text.startswith(f"Diff review: {n} remarks"), n != 1, text)


def journal_line(session, name, ts, **inp):
    return json.dumps({"seq": 1, "ts": ts, "type": "turn.tool", "entity": session,
                       "data": {"id": "t", "name": name, "input": inp}}, ensure_ascii=False) + "\n"


class Journal(Base):
    """What the session changed — from the hub's journal (a synthetic journal); the diff itself is still computed by git."""

    def put(self, *lines, name="journal.jsonl", mode="a"):
        with open(os.path.join(self.state, name), mode) as f:
            f.writelines(lines)

    def test_extract_edit_tools_bash_cd_and_session_info(self):
        ex = touched.extract
        ev = lambda name, **inp: {"type": "turn.tool", "entity": "s", "ts": 1, "data": {"name": name, "input": inp}}   # noqa: E731
        self.assertEqual(ex(ev("Edit", file_path="/a/b.py")), [("file", "/a/b.py")])
        self.assertEqual(ex(ev("MultiEdit", file_path="/a/b.py", edits=[])), [("file", "/a/b.py")])
        self.assertEqual(ex(ev("Write", file_path="/a/../a/c.py")), [("file", "/a/c.py")])
        self.assertEqual(ex(ev("NotebookEdit", notebook_path="/a/n.ipynb")), [("file", "/a/n.ipynb")])
        self.assertEqual(ex(ev("Read", file_path="/a/b.py")), [])   # read, did not change
        self.assertEqual(ex(ev("Edit", file_path="rel/b.py")), [])   # a relative path cannot be resolved without cwd
        self.assertEqual(ex(ev("Edit", file_path="$HOME/x")), [])
        self.assertEqual(ex(ev("Edit", file_path="~/x.py"), home="/home/u"), [("file", "/home/u/x.py")])
        self.assertEqual(ex(ev("Bash", command="cd /p/webapp && npm i && git -C '/p/other repo' status; cd ../rel")),
                         [("dir", "/p/webapp"), ("dir", "/p/other repo")])
        self.assertEqual(ex(ev("Bash", command="echo cd /nope")), [])
        self.assertEqual(ex({"type": "session.info", "entity": "s", "ts": 1, "data": {"cwd": "/p/q"}}), [("dir", "/p/q")])
        self.assertEqual(ex({"type": "turn.result", "entity": "s", "ts": 1, "data": {}}), [])

    def test_journal_reads_incrementally_and_survives_garbage_and_rotation(self):
        j = touched.Journal(self.state, archives=0)
        self.assertEqual(j.touched("s1")["files"], {})   # there is no journal
        self.put(journal_line("s1", "Edit", 100, file_path="/p/a.py"), "not json\n", journal_line("s2", "Write", 101, file_path="/p/z.py"),
                 journal_line("s1", "Edit", 150, file_path="/p/a.py"), '{"type": "turn.tool", "entity": "s1", "ts": 160, "da')   # an unfinished line
        self.assertEqual(j.touched("s1")["files"], {"/p/a.py": [100, 150]})
        self.assertEqual(list(j.touched("s2")["files"]), ["/p/z.py"])
        self.put('ta": {"name": "Edit", "input": {"file_path": "/p/late.py"}}}\n')   # the line was finished — take it whole
        self.assertIn("/p/late.py", j.touched("s1")["files"])
        os.replace(os.path.join(self.state, "journal.jsonl"), os.path.join(self.tmp, "old"))   # rotation: a new file from the start
        self.put(journal_line("s1", "Edit", 200, file_path="/p/new.py"), mode="w")
        got = j.touched("s1")["files"]
        self.assertEqual(got["/p/new.py"], [200, 200])
        self.assertIn("/p/a.py", got)   # what was gathered is not lost

    def test_archives_are_read_in_the_background_newest_first_and_only_fresh(self):
        arch = os.path.join(self.state, "journal-archive")
        os.makedirs(arch)
        for n, (name, age) in enumerate((("journal-1-1.jsonl", 40), ("journal-2-9.jsonl", 3), ("journal-3-9.jsonl", 1))):
            path = os.path.join(arch, name)
            with open(path, "w") as f:
                f.write(journal_line("s1", "Edit", 100 + n, file_path=f"/p/arch{n}.py"))
            os.utime(path, (time.time() - age * 86400,) * 2)
        j = touched.Journal(self.state, archives=1)
        j.touched("s1")
        for _ in range(100):
            if j.history == "ready":
                break
            time.sleep(0.05)
        self.assertEqual(list(j.touched("s1")["files"]), ["/p/arch2.py"])   # one, the newest; the forty-day-old one is not read at all

    def test_journal_is_never_written(self):
        self.put(journal_line("s1", "Edit", 100, file_path=os.path.join(self.repo, "a.txt")))
        path = os.path.join(self.state, "journal.jsonl")
        before = (os.stat(path).st_mtime_ns, open(path, "rb").read())
        self.svc().view("s1")
        self.assertEqual((os.stat(path).st_mtime_ns, open(path, "rb").read()), before)


class WorksBase(Base):
    """Common setup: the session's shared folder (the hub's repository) and the projects in repos/*."""

    def setUp(self):
        super().setUp()
        # the session's folder is shared (the hub's repository), the projects live in repos/*
        self.hub = os.path.join(self.tmp, "hub")
        os.makedirs(self.hub)
        git(self.hub, "init", "-q", "-b", "main")
        write(self.hub, "notes.md", "n\n")
        write(self.hub, ".gitignore", "repos/\n")
        git(self.hub, "add", "-A")
        git(self.hub, "commit", "-qm", "hub")
        self.projects = {}
        for name in ("webapp", "backend"):
            root = os.path.join(self.hub, "repos", name)
            os.makedirs(root)
            git(root, "init", "-q", "-b", "main")
            write(root, "pkg.json", '{"v": 1}\n')
            git(root, "add", "-A")
            git(root, "commit", "-qm", "init " + name)
            self.projects[name] = root
        self.set_sessions({"lead": {"cwd": self.hub}})

    def edits(self, *rows, session="lead"):
        now = time.time()
        with open(os.path.join(self.state, "journal.jsonl"), "w") as f:
            for name, path, ago in rows:
                f.write(journal_line(session, name, now - ago, file_path=path))


class Works(WorksBase):
    """The panel shows the session's works — where the agent recently changed files and the copies of its executors; nothing else."""

    def test_default_is_the_repo_the_session_changed_most_recently_not_the_session_folder(self):
        # item 5 of the brief: the panel used to show the repository of the session's folder (the shared hub) while the work went on in a project
        write(self.projects["webapp"], "pkg.json", '{"v": 2}\n')
        write(self.projects["backend"], "pkg.json", '{"v": 9}\n')
        self.edits(("Edit", os.path.join(self.projects["backend"], "pkg.json"), 3000), ("Write", os.path.join(self.projects["webapp"], "pkg.json"), 60))
        v = self.svc().view("lead")
        self.assertEqual(v["worktree"], self.projects["webapp"])
        self.assertEqual([w["path"] for w in v["worktrees"]], [self.projects["webapp"], self.projects["backend"]])   # the fresher first
        self.assertEqual([w["files"] for w in v["worktrees"]], [1, 1])
        self.assertNotIn(self.hub, [w["path"] for w in v["worktrees"]])
        self.assertEqual([f["path"] for f in v["files"]], ["pkg.json"])
        self.assertEqual(self.file(v, "pkg.json")["hunks"][0]["rows"][-1], ["+", None, 1, '{"v": 2}'])
        self.assertEqual(self.svc().view("lead", self.projects["backend"])["worktree"], self.projects["backend"])

    def test_default_does_not_depend_on_the_modules_own_process_folder(self):
        write(self.projects["webapp"], "pkg.json", '{"v": 2}\n')
        self.edits(("Edit", os.path.join(self.projects["webapp"], "pkg.json"), 5))
        old = os.getcwd()
        os.chdir(HERE)   # the module's process lives in the module's folder — it is a git repository too; it must not leak in
        self.addCleanup(os.chdir, old)
        v = self.svc().view("lead")
        self.assertEqual(v["worktree"], self.projects["webapp"])
        self.assertFalse(any(HERE in w["path"] for w in v["worktrees"]))

    def test_old_work_is_not_shown_but_the_last_one_is_when_nothing_is_fresh(self):
        self.edits(("Edit", os.path.join(self.projects["backend"], "pkg.json"), 10 * 86400), ("Edit", os.path.join(self.projects["webapp"], "pkg.json"), 20 * 86400))
        v = self.svc().view("lead")
        self.assertEqual([w["path"] for w in v["worktrees"]], [self.projects["backend"]])   # "the last work", not everything in a row

    def test_fresh_and_old_work_only_the_fresh_one_is_listed(self):
        self.edits(("Edit", os.path.join(self.projects["backend"], "pkg.json"), 5 * 86400), ("Edit", os.path.join(self.projects["webapp"], "pkg.json"), 100))
        self.assertEqual([w["path"] for w in self.svc().view("lead")["worktrees"]], [self.projects["webapp"]])

    def test_no_edits_falls_back_to_the_session_folder(self):
        v = self.svc().view("lead")
        self.assertEqual(v["worktree"], self.hub)

    def test_files_outside_allowed_roots_are_not_diffed_and_are_counted(self):
        outside = os.path.join(self.tmp, "stranger")
        os.makedirs(outside)
        git(outside, "init", "-q", "-b", "main")
        write(outside, "x.txt", "x\n")
        self.edits(("Edit", os.path.join(outside, "x.txt"), 10), ("Edit", os.path.join(self.projects["webapp"], "pkg.json"), 20))
        v = self.svc().view("lead")
        self.assertEqual([w["path"] for w in v["worktrees"]], [self.projects["webapp"]])
        self.assertTrue(any("1 agent edit is outside the allowed folders" in n for n in v["notes"]))
        with self.assertRaises(StoreError) as c:
            self.svc().view("lead", outside)
        self.assertEqual(c.exception.code, 400)
        with self.assertRaises(StoreError):
            self.svc().hint("lead", outside)
        # the root can be allowed by the setting hub.json → "diff-review": {"roots": […]}
        s = service.Service(self.state, self.data, config=lambda: {"diff-review": {"roots": [outside]}})
        self.assertIn(outside, [w["path"] for w in s.view("lead")["worktrees"]])

    def test_hub_json_projects_are_allowed_roots(self):
        outside = os.path.join(self.tmp, "listed")
        os.makedirs(outside)
        git(outside, "init", "-q", "-b", "main")
        self.edits(("Write", os.path.join(outside, "n.txt"), 10))
        s = service.Service(self.state, self.data, config=lambda: {"projects": {"listed": {"path": outside}}})
        self.assertEqual(s.view("lead")["worktree"], outside)

    def test_a_forged_git_file_does_not_make_a_folder_a_copy_of_a_trusted_project(self):
        # a `.git` file with someone else's gitdir: the main repository does not remember such a copy (worktrees/<name>/gitdir) — no trust
        real = os.path.join(self.tmp, "real-copy")
        git(self.projects["webapp"], "worktree", "add", "-q", "-b", "task/real", real)
        self.assertEqual(repos.main_of(real), self.projects["webapp"])
        fake = os.path.join(self.tmp, "fake-copy")
        os.makedirs(fake)
        gd = open(os.path.join(real, ".git")).read().strip()
        write(fake, ".git", gd + "\n")   # the same gitdir, but the back reference points to real/.git
        self.assertEqual(repos.main_of(fake), fake)
        self.edits(("Write", os.path.join(fake, "x.txt"), 10))
        self.assertNotIn(fake, [w["path"] for w in self.svc().view("lead")["worktrees"]])
        with self.assertRaises(StoreError):
            self.svc().hint("lead", fake)

    def test_a_deleted_file_still_points_at_its_repo(self):
        self.edits(("Edit", os.path.join(self.projects["webapp"], "gone", "deep", "f.py"), 10))
        self.assertEqual(self.svc().view("lead")["worktree"], self.projects["webapp"])

    def test_executors_of_the_session_are_works_while_active_and_for_a_few_days(self):
        wt = os.path.join(self.tmp, "wt-ex")
        git(self.projects["webapp"], "worktree", "add", "-q", "-b", "task/up", wt)
        write(wt, "pkg.json", '{"v": 3}\n')
        gone = os.path.join(self.tmp, "wt-old")
        git(self.projects["backend"], "worktree", "add", "-q", "-b", "task/old", gone)
        now = time.time()
        self.set_sessions({"lead": {"cwd": self.hub},
                           "up": {"raised_by": "lead", "state": "busy", "worktree": {"path": wt, "branch": "task/up", "base": "main"}},
                           "old": {"raised_by": "lead", "state": "retired", "worktree": {"path": gone, "branch": "task/old"}},
                           "alien": {"raised_by": "someone", "state": "busy", "worktree": {"path": self.projects["backend"]}}})
        with open(os.path.join(self.state, "state.json")) as f:
            sessions = json.load(f)["state"]["sessions"]
        with open(os.path.join(self.state, "state.json"), "w") as f:
            json.dump({"state": {"sessions": sessions,
                                 "delegations": [["d1", {"id": "d1", "session": "up", "by": "lead", "for_session": "lead", "state": "working", "created": now - 60,
                                                         "context": "Update the @acme/ui package in webapp\n\nYou are the executor of this task, lead raised you"}],
                                                 ["d2", {"id": "d2", "session": "old", "by": "lead", "state": "done", "created": now - 9 * 86400,
                                                         "context": "Old task"}]]}}, f)
        sessdirs._cache["key"] = None
        v = self.svc().view("lead")
        self.assertEqual([w["path"] for w in v["worktrees"]], [wt])   # an active executor is there; one handed in long ago and someone else's are not
        w = v["worktrees"][0]
        self.assertEqual((w["task"], w["executor"], w["title"]), ("d1", "up", "Update the @acme/ui package in webapp"))
        self.assertEqual(v["worktree"], wt)
        self.assertEqual(v["mode"], "base")   # the executor's diff is against its base
        self.assertEqual([f["path"] for f in v["files"]], ["pkg.json"])


class ExecutorWorks(WorksBase):
    """The edits of the session's executors (also in a repository outside their copy), trust in the home folder, a brief from a file."""

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, "home")
        self.mod = os.path.join(self.home, "hub-modules", "mod")   # its own repository in the modules folder, not a copy of the session's project
        os.makedirs(self.mod)
        git(self.mod, "init", "-q", "-b", "main")
        write(self.mod, "a.py", "one\n")
        git(self.mod, "add", "-A")
        git(self.mod, "commit", "-qm", "first")
        self.wt = os.path.join(self.tmp, "wt-ex")
        git(self.projects["webapp"], "worktree", "add", "-q", "-b", "task/ex", self.wt)
        self.brief = os.path.join(self.tmp, "brief.md")
        write(self.tmp, "brief.md", "Refine the mod module: extract the journal parsing.\n\nDetails below.\n")
        self.set_sessions({"lead": {"cwd": self.hub},
                           "ex": {"raised_by": "lead", "state": "idle", "worktree": {"path": self.wt, "branch": "task/ex", "base": "main"}}})
        self.deleg("--file " + self.brief)

    def deleg(self, context, state="done"):
        with open(os.path.join(self.state, "state.json")) as f:
            sessions = json.load(f)["state"]["sessions"]
        with open(os.path.join(self.state, "state.json"), "w") as f:
            json.dump({"state": {"sessions": sessions, "delegations": [["d7", {
                "id": "d7", "session": "ex", "by": "lead", "for_session": "lead", "state": state, "created": time.time() - 3000,
                "context": context + "\n\nYou are the executor of this task, lead raised you"}]]}}, f)
        sessdirs._cache["key"] = None

    def log(self, *rows):
        now = time.time()
        with open(os.path.join(self.state, "journal.jsonl"), "w") as f:
            for session, name, path, ago in rows:
                f.write(journal_line(session, name, now - ago, file_path=path))

    def svc2(self, config=None):
        return service.Service(self.state, self.data, hints={"set": self.hints.__setitem__, "delete": lambda k: self.hints.pop(k, None)},
                               config=config, home=self.home)

    def test_executor_edits_outside_its_worktree_are_a_work_of_the_session(self):
        write(self.mod, "a.py", "two\n")
        self.log(("ex", "Edit", os.path.join(self.mod, "a.py"), 120))   # the executor edited, not the session itself
        v = self.svc2().view("lead")
        self.assertEqual(v["worktree"], self.mod)   # a fresh edit goes first, the executor's copy without edits is below
        w = v["worktrees"][0]
        self.assertEqual((w["task"], w["executor"], w["files"], w["source"]), ("d7", "ex", 1, "edits"))
        self.assertEqual(w["title"], "Refine the mod module: extract the journal parsing.")   # the title is from the brief file, not "--file …"
        self.assertEqual([f["path"] for f in v["files"]], ["a.py"])
        self.assertIn(self.wt, [x["path"] for x in v["worktrees"]])

    def test_edits_of_someone_elses_session_do_not_count(self):
        write(self.mod, "a.py", "two\n")
        self.log(("stranger", "Edit", os.path.join(self.mod, "a.py"), 120))
        v = self.svc2().view("lead")
        self.assertNotIn(self.mod, [w["path"] for w in v["worktrees"]])

    def test_committed_executor_work_shows_since_the_task_start_not_an_empty_head(self):
        write(self.mod, "a.py", "two\n")
        git(self.mod, "commit", "-qam", "second")   # the executor has already committed: HEAD is clean
        self.log(("ex", "Edit", os.path.join(self.mod, "a.py"), 100))
        v = self.svc2().view("lead")
        self.assertEqual((v["worktree"], v["base_spec"]), (self.mod, "session"))
        self.assertEqual([f["path"] for f in v["files"]], ["a.py"])
        self.assertNotIn("empty", v)
        self.assertEqual(self.svc2().view("lead", self.mod, "head")["files"], [])   # HEAD can still be chosen

    def test_session_base_when_the_repo_was_created_during_the_work(self):
        write(self.mod, "a.py", "two\n")
        git(self.mod, "commit", "-qam", "second")
        self.log(("ex", "Write", os.path.join(self.mod, "a.py"), 10 * 86400 // 4))   # the first edit is earlier than the first commit
        v = self.svc2().view("lead", self.mod, "session")
        self.assertIn("the repository was created during the work", v["base"])
        self.assertEqual(self.file(v, "a.py")["add"], 1)   # the whole history is the work: the file as a whole

    def test_home_rule_trusts_repos_in_home_but_not_the_system_places_and_home_itself(self):
        lib = os.path.join(self.home, "Library", "x")
        ssh = os.path.join(self.home, ".ssh", "k")
        for p in (lib, ssh, self.home):
            os.makedirs(p, exist_ok=True)
            git(p, "init", "-q", "-b", "main")
            write(p, "f.txt", "f\n")
        self.log(("ex", "Write", os.path.join(lib, "f.txt"), 50), ("ex", "Write", os.path.join(ssh, "f.txt"), 40),
                 ("ex", "Write", os.path.join(self.home, "f.txt"), 30), ("ex", "Write", os.path.join(self.mod, "a.py"), 20))
        v = self.svc2().view("lead")
        paths = [w["path"] for w in v["worktrees"]]
        self.assertIn(self.mod, paths)
        self.assertFalse({lib, ssh, self.home} & set(paths))
        self.assertTrue(any("3 agent edits are outside the allowed folders" in n for n in v["notes"]))
        for bad in (lib, self.home):
            with self.assertRaises(StoreError):
                self.svc2().hint("lead", bad)
        self.assertEqual(self.svc2().hint("lead", self.mod), self.mod)   # a trusted root is accepted by `hub diff open` too

    def test_a_repo_outside_home_stays_skipped(self):
        out = os.path.join(self.tmp, "elsewhere")
        os.makedirs(out)
        git(out, "init", "-q", "-b", "main")
        write(out, "f.txt", "f\n")
        self.log(("ex", "Write", os.path.join(out, "f.txt"), 20))
        v = self.svc2().view("lead")
        self.assertNotIn(out, [w["path"] for w in v["worktrees"]])
        self.assertTrue(any("outside the allowed folders" in n for n in v["notes"]))

    def test_modules_paths_and_parents_of_projects_are_roots(self):
        other = os.path.join(self.tmp, "elsewhere")
        sib = os.path.join(other, "sibling")
        os.makedirs(sib)
        git(sib, "init", "-q", "-b", "main")
        write(sib, "f.txt", "f\n")
        proj = os.path.join(other, "proj")
        os.makedirs(proj)
        self.log(("ex", "Write", os.path.join(sib, "f.txt"), 20))
        cfg = {"projects": {"p": {"path": proj}}}
        self.assertIn(sib, [w["path"] for w in self.svc2(lambda: cfg).view("lead")["worktrees"]])   # a repository next to the project
        cfg = {"modules": {"paths": [other]}}
        self.assertIn(sib, [w["path"] for w in self.svc2(lambda: cfg).view("lead")["worktrees"]])
        cfg = {"projects": {"p": {"path": os.path.join(self.home, "p")}}}   # a parent that is the home folder is not a root
        self.assertNotIn(sib, [w["path"] for w in self.svc2(lambda: cfg).view("lead")["worktrees"]])

    def test_brief_file_is_read_only_from_temp_or_trusted_places(self):
        out = "/etc/hosts"
        self.deleg("--file " + out)
        self.assertEqual(works.brief_of("--file " + out, self.home), ("", ""))   # someone else's place: neither a title nor a text
        self.assertEqual(works.brief_of("--file " + os.path.join(self.tmp, "no-such.md"), self.home), ("", ""))
        self.assertEqual(works.brief_of("--file " + self.brief, self.home)[0], "Refine the mod module: extract the journal parsing.")
        self.assertEqual(works.brief_of("Update the package in webapp\n\nYou are the executor of this task, x", self.home)[0], "Update the package in webapp")
        v = self.svc2().view("lead")   # the "--file …" title does not leak even without the file: the executor's name
        self.assertNotIn("--file", " ".join(w["title"] for w in v["worktrees"]))
        self.assertEqual(v["worktrees"][0]["title"], "ex")

    def test_title_is_the_first_phrase(self):
        self.assertEqual(works._title("# Update the @acme/ui package in the webapp project. Then the rest, details are in the task"),
                         "Update the @acme/ui package in the webapp project.")
        long = "word " * 30
        t = works._title(long)
        self.assertTrue(t.endswith("…") and len(t) <= 91)


class Bases(WorksBase):
    """The comparison basis: HEAD, the last commit, since the session start, main, a branch/tag/commit; the choice is remembered per session and copy."""

    def setUp(self):
        super().setUp()
        self.webapp = self.projects["webapp"]
        write(self.webapp, "pkg.json", '{"v": 2}\n')
        git(self.webapp, "commit", "-qam", "bump the package")   # "the package update" is already committed
        git(self.webapp, "tag", "v-bump")
        self.edits(("Edit", os.path.join(self.webapp, "pkg.json"), 60))

    def test_committed_work_with_a_clean_copy_defaults_to_since_session_start(self):
        v = self.svc().view("lead")   # the agent has already committed, nothing uncommitted: the default is since the session start, not an empty HEAD
        self.assertEqual(v["base_spec"], "session")
        self.assertEqual([f["path"] for f in v["files"]], ["pkg.json"])
        self.assertNotIn("empty", v)
        write(self.webapp, "extra.txt", "x\n")   # something uncommitted appeared — the default is HEAD again: only that
        v = self.svc().view("lead")
        self.assertEqual((v["base_spec"], [f["path"] for f in v["files"]]), ("head", ["extra.txt"]))

    def test_head_shows_only_uncommitted_and_an_empty_diff_explains_what_to_try(self):
        v = self.svc().view("lead", None, "head")
        self.assertEqual(v["files"], [])
        self.assertEqual(v["base_spec"], "head")
        self.assertIn("no changes", v["empty"]["text"])
        self.assertIn("Last commit", v["empty"]["text"])
        self.assertEqual([b["id"] for b in v["empty"]["bases"]], ["last", "session", "main"])   # we do not offer the current one or someone else's (task)
        self.assertNotIn("empty", self.svc().view("lead", None, "last"))

    def test_last_commit_shows_the_package_bump(self):
        v = self.svc().view("lead", self.webapp, "last")
        self.assertEqual([f["path"] for f in v["files"]], ["pkg.json"])
        self.assertIn("last commit", v["base"])
        self.assertIn("bump the package", v["base"])
        self.assertEqual(self.file(v, "pkg.json")["hunks"][0]["rows"][-1], ["+", None, 1, '{"v": 2}'])

    def test_last_commit_of_a_single_commit_repo_is_everything(self):
        v = self.svc().view("lead", self.projects["backend"], "last")
        self.assertEqual([f["path"] for f in v["files"]], ["pkg.json"])

    def test_ref_tag_commit_and_branch(self):
        write(self.webapp, "pkg.json", '{"v": 5}\n')
        git(self.webapp, "commit", "-qam", "later")
        first = git(self.webapp, "rev-list", "--max-parents=0", "HEAD").strip()
        s = self.svc()
        v = s.view("lead", self.webapp, "ref:v-bump")   # a tag: exactly it
        self.assertEqual([self.file(v, "pkg.json")["add"], self.file(v, "pkg.json")["del"]], [1, 1])
        self.assertIn("v-bump", v["base"])
        v = s.view("lead", self.webapp, first[:8])   # a commit without the ref: prefix
        self.assertEqual(v["base_spec"], "ref:" + first[:8])
        self.assertEqual([f["path"] for f in v["files"]], ["pkg.json"])
        git(self.webapp, "branch", "side", first)
        v = s.view("lead", self.webapp, "ref:side")   # a branch: since the fork from it
        self.assertIn("since the fork from side", v["base"])

    def test_bad_refs_are_refused_with_a_reason(self):
        for bad in ("ref:no-such-thing", "ref:--output=/tmp/x", "ref:a b", "ref:" + "x" * 300, "task"):
            with self.assertRaises(StoreError) as c:
                self.svc().view("lead", self.webapp, bad)
            self.assertEqual(c.exception.code, 400, bad)
        self.assertIn("No such branch", self._err(lambda: self.svc().view("lead", self.webapp, "ref:nope")))

    def _err(self, fn):
        with self.assertRaises(StoreError) as c:
            fn()
        return c.exception.text

    def test_since_session_start_uses_the_first_edit_time_from_the_journal(self):
        # the session's first edit is between two commits: "since the session start" takes the commit before it (its own repository with commit dates)
        repo = os.path.join(self.hub, "repos", "dated")
        os.makedirs(repo)
        git(repo, "init", "-q", "-b", "main")
        t0 = int(time.time()) - 5000

        def commit(msg, at):
            env = {**GENV, "GIT_COMMITTER_DATE": f"@{at} +0000", "GIT_AUTHOR_DATE": f"@{at} +0000"}
            subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
            subprocess.run(["git", "commit", "-qm", msg], cwd=repo, env=env, check=True)
            return git(repo, "rev-parse", "HEAD").strip()

        write(repo, "old.txt", "o\n")
        commit("old", t0 - 2000)
        write(repo, "mid.txt", "m\n")
        before = commit("before the session", t0 - 1000)
        write(repo, "agent.txt", "a\n")
        commit("agent work", t0 + 1000)
        self.edits(("Edit", os.path.join(repo, "agent.txt"), 5000 - 100 - 0))   # the first edit at t0 + 100... later than the commit before the session
        v = self.svc().view("lead", repo, "session")
        self.assertIn(before[:8], v["base"])
        self.assertEqual([f["path"] for f in v["files"]], ["agent.txt"])   # old.txt and mid.txt were there before the start — not in the diff

    def test_since_session_start_without_a_journal_falls_back_to_the_fork_from_main(self):
        os.remove(os.path.join(self.state, "journal.jsonl"))
        git(self.webapp, "checkout", "-q", "-b", "feature")
        write(self.webapp, "f.txt", "f\n")
        git(self.webapp, "add", "-A")
        git(self.webapp, "commit", "-qm", "f")
        v = self.svc().view("lead", self.webapp, "session")
        self.assertEqual([f["path"] for f in v["files"]], ["f.txt"])
        self.assertTrue(any("journal" in n for n in v["notes"]))

    def test_main_is_the_fork_point(self):
        git(self.webapp, "checkout", "-q", "-b", "feature")
        write(self.webapp, "f.txt", "f\n")
        git(self.webapp, "add", "-A")
        git(self.webapp, "commit", "-qm", "f")
        v = self.svc().view("lead", self.webapp, "main")
        self.assertEqual([f["path"] for f in v["files"]], ["f.txt"])

    def test_choice_is_remembered_per_session_and_copy(self):
        s = self.svc()
        s.view("lead", self.webapp, "last")
        self.assertEqual(s.view("lead")["base_spec"], "last")   # without parameters — as chosen
        self.assertEqual(s.view("lead")["worktree"], self.webapp)
        self.set_sessions({"lead": {"cwd": self.hub}, "other": {"cwd": self.hub}})
        self.assertEqual(self.svc().view("other", self.webapp)["base_spec"], "head")   # another session — its own
        self.assertEqual(self.svc().view("lead")["base_spec"], "last")
        s.view("lead", self.webapp, "ref:v-bump")
        self.assertEqual(self.svc().view("lead")["base_spec"], "ref:v-bump")

    def test_the_basis_chosen_last_follows_the_session_to_another_work(self):
        """A work the owner has not chosen a basis for takes the one chosen last in the session (also after the service is built again,
        as after a reload); where it does not fit, the default comes with a note."""
        backend = self.projects["backend"]
        self.svc().view("lead", self.webapp, "last")
        v = self.svc().view("lead", backend)   # another work: the basis chosen last, not its own default
        self.assertEqual((v["base_spec"], v["worktree"]), ("last", backend))
        self.assertFalse(any("does not fit" in n for n in v["notes"]))
        self.svc().view("lead", self.webapp, "ref:v-bump")   # a tag that exists only in the first repository
        v = self.svc().view("lead", backend)
        self.assertIsNone(v["error"])
        self.assertTrue(any("v-bump" in n and "default" in n for n in v["notes"]), v["notes"])
        self.assertEqual(v["base_spec"], "head")   # the drop-down shows what is really on screen, not the basis that did not fit
        self.svc().store.set_prefs("lead", base="task")   # "the executor's base" fits only a copy that has one
        v = self.svc().view("lead", self.webapp)
        self.assertEqual(v["base_spec"], "session")   # this copy's default (clean, everything committed)
        self.assertTrue(any("does not fit this work" in n and "task" in n for n in v["notes"]), v["notes"])
        self.assertEqual(self.svc().view("lead", self.webapp, "head")["base_spec"], "head")   # an explicit choice clears the note
        self.assertFalse(any("does not fit" in n for n in self.svc().view("lead", self.webapp)["notes"]))

    def test_a_remembered_branch_that_was_deleted_does_not_break_the_panel(self):
        git(self.webapp, "branch", "tmp")
        self.svc().view("lead", self.webapp, "ref:tmp")
        git(self.webapp, "branch", "-D", "tmp")
        v = self.svc().view("lead")
        self.assertIsNone(v["error"])
        self.assertTrue(any("tmp" in n for n in v["notes"]))
        self.assertNotEqual(v["base_spec"], "ref:tmp")

    def test_a_remark_uses_the_chosen_base(self):
        s = self.svc()
        s.view("lead", self.webapp, "last")
        r = s.add_remark("lead", self.webapp, "pkg.json", "new", 1, 1, "leave the version alone", "last")   # the diff of the "last commit" has the line
        self.assertEqual(r["file"], "pkg.json")
        with self.assertRaises(StoreError):   # while the diff against HEAD has no such file
            s.add_remark("lead", self.webapp, "pkg.json", "new", 1, 1, "x", "head")


class Find(WorksBase):
    """`/diff <text>`: the best match among the session's tasks and works."""

    def setUp(self):
        super().setUp()
        self.wts = {}
        now = time.time()
        sessions, deleg = {"lead": {"cwd": self.hub}}, []
        for i, (name, proj, brief) in enumerate((("ex-webapp-pkg", "webapp", "Update the icons package to the new version"),
                                                  ("ex-webapp-test", "webapp", "Fix the search tests"),
                                                  ("ex-backend", "backend", "Update the icons package"))):
            wt = os.path.join(self.tmp, "wt-" + name)
            git(self.projects[proj], "worktree", "add", "-q", "-b", "task/" + name, wt)
            self.wts[name] = wt
            sessions[name] = {"raised_by": "lead", "state": "idle", "worktree": {"path": wt, "branch": "task/" + name}}
            deleg.append([f"d{i}", {"id": f"d{i}", "session": name, "by": "lead", "state": "done", "created": now - 100 * (i + 1), "context": brief}])
        with open(os.path.join(self.state, "state.json"), "w") as f:
            json.dump({"state": {"sessions": sessions, "delegations": deleg}}, f)
        sessdirs._cache["key"] = None

    def test_the_best_match_opens_at_once(self):
        r = self.svc().find("lead", "webapp package update")
        self.assertEqual(r["chosen"]["path"], self.wts["ex-webapp-pkg"])
        self.assertEqual(r["choices"], [])

    def test_equal_matches_give_a_short_choice_of_only_those(self):
        r = self.svc().find("lead", "icons package")
        self.assertIsNone(r["chosen"])
        self.assertEqual(sorted(c["path"] for c in r["choices"]), sorted([self.wts["ex-webapp-pkg"], self.wts["ex-backend"]]))

    def test_match_by_task_id_branch_and_repository_edits(self):
        self.assertEqual(self.svc().find("lead", "d2")["chosen"]["path"], self.wts["ex-backend"])
        self.assertEqual(self.svc().find("lead", "task/ex-webapp-test")["chosen"]["path"], self.wts["ex-webapp-test"])
        write(self.projects["backend"], "unique-name.md", "x\n")
        self.edits(("Edit", os.path.join(self.projects["backend"], "unique-name.md"), 10))
        self.assertEqual(self.svc().find("lead", "unique-name")["chosen"]["path"], self.projects["backend"])

    def test_old_works_are_searchable_and_nothing_found_says_so(self):
        gone = self.svc().find("lead", "search tests")   # handed in long ago, but it can be searched
        self.assertEqual(gone["chosen"]["path"], self.wts["ex-webapp-test"])
        r = self.svc().find("lead", "completely-different-word")
        self.assertEqual((r["chosen"], r["choices"]), (None, []))
        self.assertIn("Nothing found", r["note"])
        self.assertIn("Empty query", self.svc().find("lead", "  ")["note"])
        with self.assertRaises(StoreError):
            self.svc().find("nobody", "x")


class AgentOpen(Base):
    """`hub diff open` from an agent: a path, a basis, a title; the errors go to the agent."""

    def test_base_and_title_go_into_the_hint(self):
        git(self.repo, "tag", "v1")
        s = self.svc()
        self.assertEqual(s.hint("s1", self.repo, "v1", "  Package   update "), self.repo)
        (_k, value), = self.hints.items()
        self.assertEqual((value["base"], value["title"], value["worktree"]), ("ref:v1", "Package update", self.repo))
        s.hint("s1", None, "last", None)
        self.assertEqual(list(self.hints.values())[0]["base"], "last")
        self.assertNotIn("title", list(self.hints.values())[0])

    def test_a_bad_base_is_refused_to_the_agent_and_nothing_is_published(self):
        for bad in ("no-such-ref", "--upload-pack=x", "task"):
            with self.assertRaises(StoreError) as c:
                self.svc().hint("s1", self.repo, bad, None)
            self.assertEqual(c.exception.code, 400, bad)
        self.assertEqual(self.hints, {})

    def test_the_page_can_open_what_the_hint_named(self):
        git(self.repo, "tag", "v1")
        write(self.repo, "a.txt", "changed\n")
        git(self.repo, "commit", "-qam", "c")
        self.svc().hint("s1", self.repo, "v1", None)
        value = list(self.hints.values())[0]
        v = self.svc().view("s1", value["worktree"], value["base"])
        self.assertEqual([f["path"] for f in v["files"]], ["a.txt"])


class Prompt(unittest.TestCase):
    def test_a_short_addendum_is_appended_once(self):
        import prompt
        parts = [{"name": "language", "text": "ru"}]
        out = prompt.transform(parts)
        self.assertEqual([p["name"] for p in out], ["language", "diff_review"])
        self.assertEqual(parts, [{"name": "language", "text": "ru"}])   # the input is not changed
        self.assertEqual(prompt.transform(out), out)   # a repeat is not added
        text = out[-1]["text"]
        self.assertIn("hub diff open", text)
        self.assertIn("--base", text)
        self.assertIn("--title", text)
        self.assertLessEqual(len(text.splitlines()), 3)
        self.assertLess(len(text), 600)


class Web(unittest.TestCase):
    """The page part: styles only on the page's variables (the Clean theme and any other), the highlighting helpers pass their self-check."""

    def css(self):
        with open(os.path.join(HERE, "web", "diff-review.css"), encoding="utf-8") as f:
            return re.sub(r"/\*.*?\*/", "", f.read(), flags=re.S)

    def test_css_has_no_hardcoded_colors(self):
        css = self.css()
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", css), [])
        self.assertEqual(re.findall(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklch)\(", css), [])
        self.assertEqual(re.findall(r":[^;{}]*\b(?:white|black|red|green|blue|gray|grey|orange|yellow)\b", css), [])

    def test_clean_variables_always_have_a_token_fallback(self):
        """--c-* exists only in the Clean theme: without a fallback value a color or a size disappears in other themes."""
        bare = re.findall(r"var\(--c-[a-z0-9-]+\)", self.css())
        self.assertEqual(bare, [])

    def test_dropdowns_have_a_visible_arrow(self):
        """The header drop-downs (work, basis) sit in a box with a chevron icon that lets clicks through to the select."""
        with open(os.path.join(HERE, "web", "main.js"), encoding="utf-8") as f:
            source = f.read()
        self.assertEqual(len(re.findall(r'el\("select"', source)), len(re.findall(r"selectBox\(sel,", source)))
        self.assertIn("chevron:", source)
        css = self.css()
        icon_rule = re.search(r"\.dr-selbox\s*>\s*\.dr-icon\s*\{([^}]*)\}", css)
        self.assertIsNotNone(icon_rule)
        self.assertIn("pointer-events: none", icon_rule.group(1))

    def main_js(self):
        with open(os.path.join(HERE, "web", "main.js"), encoding="utf-8") as f:
            return f.read()

    def test_split_is_the_owners_choice_unified_by_default(self):
        """Side by side is on only when the owner switched it on (remembered in the browser), also at full width; never by the width alone."""
        source = self.main_js()
        self.assertIn('let split = store.get("split") === "1";', source)   # nothing saved → unified
        self.assertIn('store.set("split", on ? "1" : null)', source)
        self.assertIn("const splitOn = (s) => split && !s.narrow;", source)
        self.assertNotRegex(source, r"setFull\([^)]*\)\s*\{[^}]*split")   # full width does not switch the layout by itself
        self.assertGreaterEqual(len(re.findall(r"splitOn\(s\)", source)), 4)

    def test_view_settings_are_one_value_for_all_sessions_and_survive_a_reload(self):
        """Layout (unified / side by side), line wrapping and full width are kept in the browser once, not per session: a session opened
        later or after a reload gets them as they were left."""
        source = self.main_js()
        for k in ("split", "nowrap", "full"):
            self.assertIn(f'let {k} = store.get("{k}") === "1";', source)
        for call in ('store.set("split", on ? "1" : null)', 'store.set("nowrap", on ? "1" : null)', 'store.set("full", on ? "1" : null)'):
            self.assertIn(call, source)
        self.assertNotIn("s.full", source)   # not a per-session field any more; closing the panel does not reset it
        self.assertIn("const staleOthers = (s) =>", source)   # the panels of other open sessions are drawn again with the new value
        self.assertEqual(source.count("staleOthers(s);"), 3)

    def test_split_needs_a_wide_panel_and_never_on_a_phone(self):
        source = self.main_js()
        self.assertIn("const SPLIT_MIN = 700;", source)
        self.assertIn("w < SPLIT_MIN || window.matchMedia(\"(max-width: 760px)\").matches", source)
        self.assertIn("new ResizeObserver(fit)", source)   # dragging the divider or the window changes the layout by itself
        self.assertIn('T("view.split_narrow", { px: SPLIT_MIN })', source)   # a hint instead of a silent switch-off
        self.assertRegex(self.css(), r"@media \(max-width: 760px\)\s*\{[^}]*\.dr-viewseg \{ display: none; \}")

    def test_panel_never_outgrows_the_window(self):
        """The width kept in the browser is capped by CSS against the live window (a narrower window or an open sidebar used to push the page
        grid out of the screen: horizontal scroll, the right half of a split cut); the slot and the strips have shrinkable columns."""
        css = self.css()
        rule = re.search(r"html\.dr-on \.app\.with-side \{ --right-w: ([^;]*) !important; \}", css)
        self.assertIsNotNone(rule)
        width = rule.group(1)
        self.assertIn("var(--dr-w", width)
        self.assertRegex(width, r"^min\(")   # the stored width is the upper bound
        for part in ("100vw", "var(--left-w)", "var(--gap)", "240px"):   # the window, the list, the gaps, what the feed keeps
            self.assertIn(part, width)
        self.assertRegex(css, r"html\.dr-on \.side > \.slot \{ grid-template-columns: minmax\(0, 1fr\); \}")
        self.assertRegex(css, r"\.dr-pick \{[^}]*grid-template-columns: minmax\(0, 1fr\)")
        self.assertRegex(css, r"\.dr-selbox \{[^}]*grid-template-columns: minmax\(0, 1fr\)")

    def test_split_markup_and_the_two_sides_of_a_line(self):
        """A row is two halves in one grid row; each half is a normal line with its own side and only its own number."""
        source, css = self.main_js(), self.css()
        self.assertIn('el("div", "dr-srow")', source)
        self.assertIn("splitPairs(h.rows)", source)
        self.assertIn('el("div", "dr-half dr-fill")', source)   # a filler faces an added or a deleted line
        self.assertIn('if (o !== null && side !== "new") r.dataset.old = o;', source)
        self.assertIn('if (n !== null && side !== "old") r.dataset.new = n;', source)
        self.assertIn("row.dataset.side || (", source)   # a tap on a left half is a remark on the old side
        self.assertRegex(css, r"\.dr-srow \{ display: grid; grid-template-columns: minmax\(0, 1fr\) minmax\(0, 1fr\); \}")
        self.assertIn('.dr-body[data-selside="old"] .dr-half[data-side="new"]', css)   # a selection does not run across the halves
        self.assertIn("mode === \"doc\"", source)   # the rendered markdown never goes through the split branch: it returns before the hunks

    def test_big_diffs_are_built_lazily_and_files_are_reused(self):
        """Tens of thousands of lines must not be built at once: a hunk's lines come in chunks built near the screen (IntersectionObserver),
        torn down far from it with their height kept, and a file whose signature did not change is the same element on the next paint."""
        source, css = self.main_js(), self.css()
        self.assertIn("new IntersectionObserver(", source)
        self.assertIn("function lazyChunk(s, n, build)", source)
        self.assertRegex(source, r"const CHUNK = \d+;")
        self.assertIn("lazyChunk(s,", source)
        self.assertEqual(source.count("sec._chunks.push(ch)"), 2)   # unified and side by side both go through chunks
        self.assertIn("function fileCached(", source)
        self.assertIn("s.fcache.set(f.path", source)
        self.assertIn("s.fcache.delete(k)", source)   # a file that left the diff does not stay in the cache
        for part in ("f.hunks || []).map((h) => [h.id", "accepted.has(key(h))", "splitOn(s)", "own, pretty"):
            self.assertIn(part, source)   # what the drawing depends on: hunk ids, accepted hunks, the layout, the file's remarks
        self.assertIn("hl()", source)   # the highlighting is asked for when the first chunk of a hunk is built, not for the whole diff
        self.assertIn("s.skel.body.scrollTop += box.getBoundingClientRect().height - was;", source)   # a chunk above the screen does not move what is read
        self.assertIn("overflow-anchor: none", css)   # the page's own anchoring would count that shift twice

    def test_a_new_remark_glides_to_the_middle_of_the_panel(self):
        """The form and the saved card come to the middle of the diff area by a smooth scroll of the area (not the window); the focus does
        not scroll by itself, a redrawn file keeps the heights of its pieces, and a chunk built on the way re-aims the glide."""
        source = self.main_js()
        self.assertIn("function glide(s, rectOf)", source)
        self.assertIn('body.scrollTo({ top: to, behavior: "smooth" })', source)
        self.assertIn("prefers-reduced-motion: reduce", source)   # no animation then: the scroll position is set at once
        self.assertIn("glide(s, cardRect(s, e.id || saved?.id))", source)   # after saving, the new (or edited) card
        self.assertIn("glide(s, pickedRect(s))", source)   # after the form opens, the picked lines
        self.assertIn("s.skel.ta.focus({ preventScroll: true })", source)
        self.assertIn("s.glide?.kick()", source)   # a chunk built on the way moves the place: aim again
        self.assertIn("card.dataset.id = r.id", source)
        self.assertIn("hit.heights.length === el0._chunks.length", source)   # the redrawn file starts from the old measured heights
        for ev in ("wheel", "touchstart", "pointerdown", "keydown"):
            self.assertIn(f'"{ev}"', source)   # the reader's own scrolling stops the glide

    def test_the_layout_switch_is_the_pages_segment_and_its_strings_exist_in_both_languages(self):
        source = self.main_js()
        self.assertIn('el("div", "seg dr-viewseg")', source)
        with open(os.path.join(HERE, "web", "strings.js"), encoding="utf-8") as f:
            strings = f.read()
        for key in ("view.label", "view.unified", "view.split", "view.split_narrow"):
            self.assertEqual(strings.count(f'"{key}"'), 2, key)   # en and ru

    def test_panel_header_takes_the_page_header_height(self):
        """The line under the panel header continues the line under the session header: the height is measured from the page, not fixed."""
        with open(os.path.join(HERE, "web", "main.js"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn('document.querySelector("main > .head")', source)
        self.assertIn('setProperty("--dr-head-h"', source)
        head_rule = re.search(r"\.dr-head\s*\{([^}]*)\}", self.css())
        self.assertIsNotNone(head_rule)
        self.assertIn("height: var(--dr-head-h, auto)", head_rule.group(1))
        self.assertIn("box-sizing: border-box", head_rule.group(1))

    def test_plugin_files_are_in_place_and_wired(self):
        with open(os.path.join(HERE, "module.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        main = os.path.join(HERE, "web", os.path.basename(manifest["web"]))
        for name in (os.path.basename(manifest["web"]), "diff-review.css", "hl.js", "hl.selftest.js"):
            self.assertTrue(os.path.isfile(os.path.join(HERE, "web", name)), name)
        with open(main, encoding="utf-8") as f:
            source = f.read()
        self.assertIn('from "./hl.js"', source)
        self.assertIn('hub.addStyle("diff-review.css")', source)

    def test_highlight_helpers_selftest_under_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("no node: the hl.js self-check runs on the hub page (see web/hl.selftest.js)")
        done = subprocess.run([node, os.path.join(HERE, "web", "hl.selftest.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class FileText(Base):
    """The "as rendered" mode reads a markdown file of the copy: only .md inside the copy, no links outside and no .git."""

    def test_markdown_text_of_the_worktree(self):
        write(self.repo, "docs/x.md", "# Heading\n\n- one\n")
        got = self.svc().file_text("s1", None, "docs/x.md")
        self.assertEqual(got, {"path": "docs/x.md", "text": "# Heading\n\n- one\n"})
        write(self.repo, "R.MARKDOWN", "ok\n")
        self.assertEqual(self.svc().file_text("s1", self.repo, "R.MARKDOWN")["text"], "ok\n")

    def test_only_markdown_only_inside_the_copy(self):
        s = self.svc()
        write(self.repo, "a.json", "{}")
        write(self.tmp, "outside.md", "secret\n")
        os.symlink(os.path.join(self.tmp, "outside.md"), os.path.join(self.repo, "link.md"))
        write(self.repo, ".git/notes.md", "x")
        for bad, code in (("a.json", 400), ("../outside.md", 400), ("/etc/hosts.md", 400), ("link.md", 400), (".git/notes.md", 400),
                          ("a/../a.md", 400), ("", 400), (None, 400), ("nope.md", 404), ("dir", 400)):
            with self.assertRaises(StoreError, msg=repr(bad)) as e:
                s.file_text("s1", None, bad)
            self.assertEqual(e.exception.code, code, repr(bad))
        with self.assertRaises(StoreError):
            s.file_text("nobody", None, "a.md")
        with self.assertRaises(StoreError):
            s.file_text("s1", self.tmp, "outside.md")   # someone else's folder is not accepted

    def test_symlinks_on_the_way_are_not_followed(self):
        """The agent writes into its copy and can put a link there: it is let through neither as a file nor as a directory on the path."""
        s = self.svc()
        outside = os.path.join(self.tmp, "outside")
        write(outside, "x.md", "secret\n")
        write(self.repo, "inside/ok.md", "ok\n")
        os.symlink(outside, os.path.join(self.repo, "dirlink"))
        os.symlink(os.path.join(self.repo, "inside"), os.path.join(self.repo, "innerlink"))
        os.symlink(os.path.join(self.repo, "inside", "ok.md"), os.path.join(self.repo, "samecopy.md"))
        os.makedirs(os.path.join(self.repo, "folder.md"))
        self.assertEqual(s.file_text("s1", None, "inside/ok.md")["text"], "ok\n")
        for bad in ("dirlink/x.md", "innerlink/ok.md", "samecopy.md", "folder.md"):
            with self.assertRaises(StoreError, msg=bad) as e:
                s.file_text("s1", None, bad)
            self.assertEqual(e.exception.code, 400, bad)

    def test_big_and_not_utf8_files_are_refused(self):
        s = self.svc()
        write(self.repo, "big.md", "x" * (service.FILE_MAX + 1))
        write(self.repo, "bin.md", b"\xff\xfe\x00bad")
        for name, code in (("big.md", 413), ("bin.md", 415)):
            with self.assertRaises(StoreError) as e:
                s.file_text("s1", None, name)
            self.assertEqual(e.exception.code, code)


class Hint(Base):
    def test_hint_for_a_known_folder_only(self):
        s = self.svc()
        self.assertEqual(s.hint("s1"), self.repo)
        (key, value), = self.hints.items()
        self.assertEqual((value["session"], value["worktree"]), ("s1", self.repo))
        self.assertTrue(key.startswith("h-"))
        self.assertEqual(s.hint("s1", os.path.join(self.repo, "dir")), self.repo)   # a folder inside a copy → the copy itself
        for bad in (self.tmp, "/etc"):
            with self.assertRaises(StoreError):
                s.hint("s1", bad)
        with self.assertRaises(StoreError):
            s.hint("nobody")
        s.dismiss_hint("s1")
        self.assertEqual(self.hints, {})

    def test_hint_names_the_worktree_the_agent_pointed_at(self):
        other = os.path.join(self.tmp, "other")
        git(self.repo, "worktree", "add", "-q", "-b", "side", other)
        self.assertEqual(self.svc().hint("s1", other), other)


class Process(unittest.TestCase):
    def test_the_module_becomes_ready_serves_a_diff_and_answers_cli(self):
        core = os.environ.get("HUB_REPO") or os.environ.get("PYTHONPATH", "").split(os.pathsep)[0]
        if not os.path.isdir(os.path.join(core, "core")):
            self.skipTest("needs PYTHONPATH pointing to the core folder")
        sys.path.insert(0, core)
        from core import modrun
        from core.daemon import Hub
        from tests.fakes.procs import kill
        state = os.path.realpath(tempfile.mkdtemp(prefix="diff-review-proc-"))
        self.addCleanup(shutil.rmtree, state, True)
        repo = os.path.join(state, "repo")
        os.makedirs(repo)
        git(repo, "init", "-q", "-b", "main")
        write(repo, "a.txt", "one\ntwo\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "i")
        write(repo, "a.txt", "one\nTWO\n")
        with open(os.path.join(state, "state.json"), "w") as f:
            json.dump({"state": {"sessions": {"agent": {"cwd": repo}}}}, f)
        os.environ["HUB_CONFIG"] = os.path.join(state, "hub.json")
        with open(os.environ["HUB_CONFIG"], "w") as f:
            f.write("{}")
        hub = Hub(state, types.SimpleNamespace(), registry_dir=state)
        hub.modules.reload({"modules": {"paths": [HERE], "enabled": ["diff-review"]}}, {})
        want = hub.modules.sync()["diff-review"]
        env_extra = {"HUB_REPO": core, "PYTHONPATH": core, "HUB_CONFIG": os.environ["HUB_CONFIG"]}

        def spawn(cmd, cwd, env, **out):
            p = subprocess.Popen([sys.executable, *cmd[1:]], cwd=cwd, env={**env, **env_extra}, stdin=subprocess.DEVNULL)
            self.addCleanup(kill, p.pid)
            return p
        modrun.launch(state, "diff-review", want, spawn)
        end = time.time() + 20
        while time.time() < end and not (hub.state.get("modules") or {}).get("diff-review", {}).get("ready"):
            hub.modules.tick()
            time.sleep(0.05)
        self.assertTrue(hub.state["modules"]["diff-review"].get("ready"))
        run = modrun.run_of(state, "diff-review")

        def get(path):
            rq = urllib.request.Request(f"http://127.0.0.1:{run['port']}/api/mod/diff-review{path}",
                                        headers={"X-Hub-Secret": run["secret"], "X-Hub-Owner": "1", "X-Hub": "1"})
            try:
                with urllib.request.urlopen(rq, timeout=10) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        code, view = get("/diff?session=agent&lang=en")   # the page's language is sent with the request
        self.assertEqual(code, 200, view)
        self.assertEqual([f["path"] for f in view["files"]], ["a.txt"])
        self.assertEqual(get("/diff?session=ghost&lang=en")[0], 404)
        fail, got = modrun.post(run["port"], run["secret"], "/hook/cli",
                                {"command": "diff", "args": ["open"], "caller": {"session": "agent"}, "cwd": "/"}, 5)
        self.assertIsNone(fail, got)
        self.assertEqual(got["code"], 0, got)
        fail, got = modrun.post(run["port"], run["secret"], "/hook/cli",
                                {"command": "diff", "args": ["open", "/etc"], "caller": {"session": "agent"}, "cwd": "/"}, 5)
        self.assertEqual(got["code"], 1)
        fail, got = modrun.post(run["port"], run["secret"], "/hook/cli",
                                {"command": "diff", "args": ["open"], "caller": {"owner": True}, "cwd": "/"}, 5)
        self.assertEqual(got["code"], 2)
        # the agent names a repository, a basis and a task; a bad basis is an error to the agent
        git(repo, "tag", "v1")
        cli = lambda *args: modrun.post(run["port"], run["secret"], "/hook/cli", {"command": "diff", "args": ["open", *args],   # noqa: E731
                                                                                  "caller": {"session": "agent"}, "cwd": "/"}, 5)[1]
        ok = cli(repo, "--base", "v1", "--title", "Package update")
        self.assertEqual(ok["code"], 0, ok)
        bad = cli(repo, "--base", "no-such-ref")
        self.assertEqual(bad["code"], 1)
        # the CLI has no page, so it speaks the hub's language: accept the text of any catalog the module has
        self.assertTrue(any(msgs.tr(lang, "base.err_unknown_ref", ref="no-such-ref") in bad["err"] for lang in msgs.languages()), bad["err"])
        self.assertEqual(cli(repo, "--base")["code"], 2)
        self.assertEqual(get("/find?session=agent&q=repo&lang=en")[0], 200)
        code, view = get("/diff?session=agent&lang=en&worktree=" + repo + "&base=last")
        self.assertEqual(code, 200, view)
        self.assertEqual(view["base_spec"], "last")
        self.assertEqual(get("/diff?session=agent&lang=en&base=ref:no-such-ref")[0], 400)
        fail, got = modrun.post(run["port"], run["secret"], "/hook/prompt.parts",
                                {"session": "agent", "cwd": repo, "resume": False, "parts": [{"name": "language", "text": "ru"}]}, 5)
        self.assertIsNone(fail, got)
        self.assertEqual([p["name"] for p in got["parts"]], ["language", "diff_review"])


if __name__ == "__main__":
    unittest.main()
