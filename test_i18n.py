"""Tests of the module's languages and of the general remark. Run: PYTHONPATH=<core folder> python3.13 -m unittest test_i18n
(from this folder), like test_diff_review. Catalog checks are static; the language and general-remark checks use the same
temporary git repositories as test_diff_review (its `Base`)."""
import json
import os
import re
import subprocess
import threading
import unittest

from core import i18n as core

import compose
import msgs
import prompt
from store import StoreError
from test_diff_review import Base, numbered, write

HERE = os.path.dirname(os.path.abspath(__file__))
PRIVATE = re.compile(r"/Users/|/Volumes/|/opt/homebrew|[A-Za-z]:\\Users|\b[\w.+-]+@[\w-]+\.[a-z]{2,}\b", re.I)   # a machine's paths, mail addresses
CYRILLIC = re.compile("[А-Яа-яЁё]")
USED = re.compile(r"""(?:\b_t|msgs\.t)\(\s*["']([a-z0-9_]+\.[a-z0-9_]+)["']""")


def tracked():
    out = subprocess.run(["git", "ls-files"], cwd=HERE, capture_output=True, text=True, check=True).stdout
    return [p for p in out.split("\n") if p]


def read(path):
    with open(os.path.join(HERE, path), encoding="utf-8") as f:
        return f.read()


def catalog(lang):
    return json.loads(read(f"i18n/{lang}.json"))


def page_catalogs():
    """{lang: {key: raw value text}} from web/strings.js (no node here: the two object literals are read by their shape)."""
    src = read("web/strings.js")
    out = {}
    for lang in ("en", "ru"):
        body = src.split(f"const {lang} = {{", 1)[1].split("\n};", 1)[0]
        out[lang] = {m.group(1): m.group(2) for m in re.finditer(
            r'"([a-zA-Z_.0-9]+)":\s*("(?:[^"\\]|\\.)*"|\{(?:[^{}]|\{\w+\})*\})', body)}
    return out


def names(text):
    return set(re.findall(r"\{(\w+)\}", text))


class Catalogs(unittest.TestCase):
    def test_both_catalogs_have_the_same_keys_and_substitutions(self):
        en, ru = catalog("en"), catalog("ru")
        self.assertEqual(sorted(en), sorted(ru))
        for key in en:
            self.assertEqual(core.placeholders(en[key]), core.placeholders(ru[key]), key)

    def test_keys_are_sorted_and_plural_forms_complete(self):
        for lang in ("en", "ru"):
            cat = catalog(lang)
            self.assertEqual(list(cat), sorted(cat), lang)
            need, _may = core.forms(lang)
            for key, value in cat.items():
                if isinstance(value, dict):
                    self.assertEqual(set(value), need, f"{lang} {key}")
                else:
                    self.assertIsInstance(value, str, key)

    def test_every_key_used_in_code_is_in_the_catalog_and_every_key_is_used(self):
        used = set()
        for path in tracked():
            if path.endswith(".py") and not path.startswith("test_"):
                used |= set(USED.findall(read(path)))
        have = set(catalog("en"))
        self.assertEqual(sorted(used - have), [], "used but missing")
        self.assertEqual(sorted(have - used), [], "in the catalog but never used")

    def test_page_catalogs_have_the_same_keys_and_substitutions(self):
        pages = page_catalogs()
        self.assertEqual(sorted(pages["en"]), sorted(pages["ru"]))
        self.assertGreater(len(pages["en"]), 100)
        for key in pages["en"]:
            self.assertEqual(names(pages["en"][key]), names(pages["ru"][key]), key)

    def test_page_uses_only_keys_the_page_catalog_has(self):
        keys = set(page_catalogs()["en"])
        src = read("web/main.js")
        found = set(re.findall(r'\bT\(\s*"([a-z0-9_]+(?:\.[a-z0-9_]+)?)"', src))   # T("key" …)
        for a, b in re.findall(r'\bT\(e\.id \? "([a-z_.]+)" : "([a-z_.]+)"', src):   # T(cond ? "key" : "other key", …)
            found |= {a, b}
        found |= {"status." + c for c in "UADMR"}   # statusName() builds these
        self.assertGreater(len(found), 60)
        self.assertEqual(sorted(found - keys), [])
        self.assertEqual(sorted(k for k in keys - found if not k.startswith("status.")), [], "page strings never used")

    def test_the_repository_is_english_apart_from_the_russian_catalogs(self):
        ru_ok = {"i18n/ru.json", "web/strings.js", "test_i18n.py"}
        for path in tracked():
            if path in ru_ok or path.endswith((".pyc",)):
                continue
            self.assertIsNone(CYRILLIC.search(read(path)), path)

    def test_no_private_names_in_user_texts_docs_and_code(self):
        for path in tracked():
            if path == "test_i18n.py":
                continue
            m = PRIVATE.search(read(path))
            self.assertIsNone(m, f"{path}: {m and m.group(0)}")
        for lang in ("en", "ru"):
            for key, value in catalog(lang).items():
                self.assertIsNone(PRIVATE.search(json.dumps(value)), f"{lang} {key}")

    def test_the_diff_command_example_is_generic(self):
        hint = page_catalogs()["en"]["cmd.hint"]
        self.assertIn("/diff <task or project words>", hint)
        self.assertIn("<task or project words>", read("web/main.js") + hint)


class Language(unittest.TestCase):
    def setUp(self):
        msgs.configure(lambda: "en")
        msgs.use(None)
        self.addCleanup(msgs.configure, lambda: "en")
        self.addCleanup(msgs.use, None)

    def test_pick_chooses_a_catalog_of_the_module_or_english(self):
        for given, want in (("ru", "ru"), ("RU", "ru"), ("ru-RU", "ru"), ("en", "en"), ("de", "en"), ("xx", "en"), ("", "en"), (None, "en"),
                            (5, "en")):
            self.assertEqual(msgs.pick(given), want, given)

    def test_request_language_beats_the_hubs_and_none_means_the_hubs(self):
        msgs.configure(lambda: "ru")
        msgs._hub["at"] = 0.0
        msgs.use(None)
        self.assertEqual(msgs.t("works.this_task"), "эта задача")
        msgs.use("en")
        self.assertEqual(msgs.t("works.this_task"), "this task")
        msgs.use("de")   # no German catalog: English, not the hub's language
        self.assertEqual(msgs.t("works.this_task"), "this task")

    def test_language_of_one_request_does_not_leak_into_another_thread(self):
        msgs.use("ru")
        seen = []
        th = threading.Thread(target=lambda: seen.append(msgs.t("works.this_task")))
        th.start()
        th.join()
        self.assertEqual(seen, ["this task"])
        self.assertEqual(msgs.t("works.this_task"), "эта задача")

    def test_a_missing_key_gives_english_then_the_key_itself(self):
        self.assertEqual(msgs.tr("ru", "no.such_key"), "no.such_key")
        self.assertEqual(msgs.tr("xx", "works.this_task"), "this task")

    def test_plural_forms_follow_the_language(self):
        ru = [msgs.tr("ru", "compose.head", count=n).split(":")[1].split(".")[0].strip() for n in (1, 2, 5, 11, 21, 22, 25)]
        self.assertEqual(ru, ["1 замечание", "2 замечания", "5 замечаний", "11 замечаний", "21 замечание", "22 замечания", "25 замечаний"])
        en = [msgs.tr("en", "compose.head", count=n).split(":")[1].split(".")[0].strip() for n in (1, 2)]
        self.assertEqual(en, ["1 remark", "2 remarks"])

    def test_the_prompt_part_and_the_cli_usage_come_in_the_hubs_language(self):
        msgs.configure(lambda: "ru")
        msgs._hub["at"] = 0.0
        self.assertIn("Владелец просит дифф", prompt.text())
        self.assertIn("показать владельцу дифф", msgs.t("cli.usage"))
        msgs.configure(lambda: "en")
        msgs._hub["at"] = 0.0
        self.assertIn("When the owner asks for a diff", prompt.text())
        self.assertIn("show the owner the diff", msgs.t("cli.usage"))
        got = prompt.transform([{"name": "core", "text": "x"}])
        self.assertEqual([p["name"] for p in got], ["core", "diff_review"])
        self.assertEqual(got[1]["text"], prompt.text())
        self.assertEqual(prompt.transform(got), got)

    def test_user_texts_name_no_project(self):
        for lang in ("en", "ru"):
            for text in (msgs.tr(lang, "prompt.text"), msgs.tr(lang, "cli.usage"), msgs.tr(lang, "service.empty_other_base"),
                         msgs.tr(lang, "service.empty_committed")):
                self.assertIsNone(PRIVATE.search(text), text)

    def test_the_hubs_language_is_read_through_the_cores_chain(self):
        # the module resolves it with core.i18n.human (hub.json "language" first), here with the same function
        self.assertEqual(core.human({"language": "ru"}, None), "ru")
        self.assertEqual(core.human({}, None, default=None), core.human({}, None))


class WithRepo(Base):
    def setUp(self):
        super().setUp()
        msgs.configure(lambda: "en")
        msgs.use(None)
        self.addCleanup(msgs.configure, lambda: "en")
        self.addCleanup(msgs.use, None)
        write(self.repo, "a.txt", numbered(20).replace("line 3\n", "THREE\n").replace("line 10\n", "TEN\n"))


class ServerTexts(WithRepo):
    def err(self, fn):
        with self.assertRaises(StoreError) as c:
            fn()
        return c.exception.text

    def test_errors_come_in_the_requests_language(self):
        s = self.svc()
        self.assertEqual(self.err(lambda: s.view("ghost")), "There is no such session in the hub")
        msgs.use("ru")
        self.assertEqual(self.err(lambda: s.view("ghost")), "Такой сессии нет в хабе")
        self.assertEqual(self.err(lambda: s.summary("ghost")), "Такой сессии нет в хабе")

    def test_basis_labels_notes_and_the_empty_text_follow_the_language(self):
        subprocess.run(["git", "checkout", "-q", "--", "."], cwd=self.repo, check=True)   # a clean copy: the diff is empty
        s = self.svc()
        en = s.view("s1")
        self.assertIn("no changes", en["empty"]["text"])
        self.assertEqual([b["label"] for b in en["bases"]][:2], ["HEAD (uncommitted)", "Last commit"])
        msgs.use("ru")
        ru = s.view("s1")
        self.assertIn("изменений нет", ru["empty"]["text"])
        self.assertEqual([b["label"] for b in ru["bases"]][:2], ["HEAD (незакоммиченное)", "Последний коммит"])
        self.assertEqual(ru["base"], "против HEAD + неотслеживаемые")

    def test_not_a_git_folder_has_a_code_and_a_text_in_each_language(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.set_sessions({"s1": {"cwd": plain}})
        s = self.svc()
        v = s.view("s1")
        self.assertEqual(v["error_code"], "no_git")
        self.assertIn("not a git repository", v["error"])
        msgs.use("ru")
        v = s.view("s1")
        self.assertEqual(v["error_code"], "no_git")
        self.assertIn("не git-репозиторий", v["error"])

    def test_the_message_to_the_agent_is_in_the_requests_language(self):
        s = self.svc()
        self.remark(s, text="first")
        s.send("s1")
        self.assertIn("Diff review: 1 remark", self.sent[0][1])
        self.assertIn("What to do:", self.sent[0][1])
        self.remark(s, text="second")
        msgs.use("ru")
        s.send("s1")
        text = self.sent[1][1]
        self.assertIn("Ревью диффа: 1 замечание", text)
        self.assertIn("Замечание: second", text)
        self.assertIn("Что сделать:", text)
        self.assertNotIn("What to do", text)


class GeneralRemark(WithRepo):
    def general(self, s, text="the whole change is too big", wt=None):
        return s.add_general("s1", wt, text)

    def test_it_is_a_draft_without_file_or_lines_and_is_counted(self):
        s = self.svc()
        r = self.general(s)
        self.assertEqual((r["kind"], r["file"], r["anchor"], r["state"], r["outdated"]), ("general", None, None, "draft", False))
        self.assertEqual(s.summary("s1"), {"session": "s1", "count": 1, "outdated": 0})
        v = s.view("s1")
        self.assertEqual([x["id"] for x in v["remarks"]], [r["id"]])
        self.remark(s)
        self.assertEqual(s.summary("s1")["count"], 2)   # next to the remarks on lines, one list and one counter

    def test_it_never_goes_outdated_when_the_diff_changes(self):
        s = self.svc()
        r = self.general(s)
        write(self.repo, "a.txt", numbered(20))   # the agent rewrote everything
        v = s.view("s1")
        got = next(x for x in v["remarks"] if x["id"] == r["id"])
        self.assertFalse(got["outdated"])
        write(self.repo, "a.txt", numbered(20).replace("line 4\n", "FOUR\n"))
        self.assertEqual(s.summary("s1")["outdated"], 0)

    def test_it_is_edited_and_deleted_like_the_others(self):
        s = self.svc()
        r = self.general(s, "first thought")
        s.edit_remark("s1", r["id"], "second thought")
        got = s.view("s1")["remarks"][0]
        self.assertEqual((got["text"], got["kind"], got["file"]), ("second thought", "general", None))
        s.delete_remark("s1", r["id"])
        self.assertEqual(s.view("s1")["remarks"], [])
        self.assertEqual(s.summary("s1")["count"], 0)

    def test_an_empty_or_too_long_text_is_refused(self):
        s = self.svc()
        self.assertEqual(self.err_code(lambda: self.general(s, "   ")), 400)
        self.assertEqual(self.err_code(lambda: self.general(s, "x" * 2001)), 400)
        self.assertEqual(s.summary("s1")["count"], 0)

    def err_code(self, fn):
        with self.assertRaises(StoreError) as c:
            fn()
        return c.exception.code

    def test_it_goes_in_the_same_message_as_a_section_at_the_start(self):
        s = self.svc()
        self.remark(s, start=3, end=3, text="line remark")
        self.general(s, "first general\nsecond line of it")
        self.general(s, "another general")
        out = s.send("s1")
        self.assertEqual((out["sent"], out["already"]), (3, False))
        self.assertEqual(len(self.sent), 1)
        text = self.sent[0][1]
        self.assertTrue(text.startswith("Diff review: 3 remarks."), text[:80])
        self.assertIn("The general remarks come first", text)
        top, lines = text.index("## General (about the whole diff)"), text.index("## On lines")
        self.assertLess(top, lines)
        self.assertLess(lines, text.index("### 1. a.txt:3"))
        self.assertIn("- first general\n  second line of it", text)
        self.assertIn("- another general", text)
        self.assertEqual(text.count("in one turn"), 1)
        self.assertEqual(s.summary("s1")["count"], 0)   # all the drafts, the general ones too, are sent
        self.assertEqual(len(s.view("s1")["sent"]), 3)

    def test_only_general_remarks_make_a_message_without_a_lines_section(self):
        s = self.svc()
        self.general(s, "just a general one")
        s.send("s1")
        text = self.sent[0][1]
        self.assertIn("Diff review: 1 general remark about the whole diff.", text)
        self.assertIn("## General (about the whole diff)\n- just a general one", text)
        self.assertNotIn("## On lines", text)
        self.assertNotIn("###", text)
        self.assertNotIn("```", text)

    def test_the_message_is_composed_in_the_requests_language(self):
        s = self.svc()
        self.general(s, "слишком много")
        msgs.use("ru")
        s.send("s1")
        text = self.sent[0][1]
        self.assertIn("Ревью диффа: 1 общее замечание про весь дифф.", text)
        self.assertIn("## Общее (про весь дифф)\n- слишком много", text)

    def test_the_copy_is_named_only_when_the_review_spans_several_copies(self):
        r = {"id": "1", "kind": "general", "wt": "/x/a", "text": "t", "file": None, "anchor": None}
        self.assertNotIn("[copy:", compose.build([r], {"/x/a": "main"}))
        r2 = dict(r, id="2", wt="/x/b", text="u")
        text = compose.build([r, r2], {"/x/a": "main", "/x/b": "side"})
        self.assertIn("- t [copy: main]", text)
        self.assertIn("- u [copy: side]", text)

    def test_a_general_remark_does_not_change_the_dedup_key_rules(self):
        s = self.svc()
        a = self.general(s, "one")
        key1 = compose.dedup_key("s1", [a])
        s.edit_remark("s1", a["id"], "two")
        key2 = compose.dedup_key("s1", s.store.drafts("s1"))
        self.assertNotEqual(key1, key2)   # a changed text is another set, as for the other remarks
        self.assertEqual(key2, compose.dedup_key("s1", s.store.drafts("s1")))

    def test_it_needs_a_known_session_and_a_copy_of_it(self):
        s = self.svc()
        self.assertEqual(self.err_code(lambda: s.add_general("ghost", None, "x")), 404)
        self.assertEqual(self.err_code(lambda: s.add_general("s1", os.path.join(self.tmp, "elsewhere"), "x")), 400)


if __name__ == "__main__":
    unittest.main()
