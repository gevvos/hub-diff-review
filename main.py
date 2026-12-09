"""The diff-review module (Module API 2.6+): a session's diff with batched remarks — see README.md.

Server part: routes /api/mod/diff-review/…, the command `hub diff open`. The page part is web/main.js (the "web" field).
All the logic is in service.py; here is only the glue with hubmod and the language (msgs)."""
import os
import sys

sys.path.insert(0, os.environ.get("HUB_REPO") or os.getcwd())   # the core: hub-up gives HUB_REPO and PYTHONPATH
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import catalog, hubmod  # noqa: E402
from core import i18n as core_i18n  # noqa: E402
import msgs  # noqa: E402
import prompt  # noqa: E402
import service  # noqa: E402
from store import StoreError  # noqa: E402

_svc = None


def config():
    """The whole hub.json (projects and the "diff-review" section with roots); unreadable — empty."""
    try:
        return catalog.load_config(hubmod.state_dir())
    except (OSError, ValueError):
        return {}


def hub_language():
    """The language the hub itself speaks (hub.json "language" → the owner's → …): the default for everything the module says."""
    return core_i18n.human(config(), core_i18n.saved_state(hubmod.state_dir()))


msgs.configure(hub_language)


def svc():
    global _svc
    if _svc is None:
        _svc = service.Service(hubmod.state_dir(), hubmod.data_dir(), hints={"set": hubmod.state.set, "delete": hubmod.state.delete},
                               config=config)
    return _svc


def guard(fn):
    """StoreError → a response with the reason's text. The request's language is the page's (`lang` in the query, or in the body
    of a POST, see body()); without it, the hub's."""
    def run(req):
        msgs.use(req.query.get("lang"))
        try:
            return fn(req)
        except StoreError as e:
            raise hubmod.HTTPError(e.code, e.text)
        except ValueError as e:
            raise hubmod.HTTPError(400, str(e))
    run.__name__ = fn.__name__
    return run


def body(req):
    try:
        data = req.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise hubmod.HTTPError(400, msgs.t("main.need_object"))
    if data.get("lang"):
        msgs.use(data["lang"])
    return data


def session_of(req, data=None):
    name = (data or req.query).get("session")
    if not isinstance(name, str) or not name:
        raise hubmod.HTTPError(400, msgs.t("main.need_session"))
    return name


@hubmod.route("/diff")
@guard
def diff(req):
    return svc().view(session_of(req), req.query.get("worktree") or None, req.query.get("base") or None)


@hubmod.route("/find")
@guard
def find(req):
    return svc().find(session_of(req), req.query.get("q") or "")


@hubmod.route("/file")
@guard
def file(req):
    path = req.query.get("path")
    if not isinstance(path, str):
        raise hubmod.HTTPError(400, msgs.t("main.need_path"))
    return svc().file_text(session_of(req), req.query.get("worktree") or None, path)


@hubmod.route("/summary")
@guard
def summary(req):
    return svc().summary(session_of(req))


@hubmod.route("/remark", methods=["POST"])
@guard
def remark_add(req):
    d = body(req)
    if d.get("general"):   # a remark on the whole diff: no file, no lines
        return svc().add_general(session_of(req, d), d.get("worktree") or None, d.get("text"), d.get("base") or None)
    return svc().add_remark(session_of(req, d), d.get("worktree") or None, d.get("file"), d.get("side"), d.get("start"), d.get("end"),
                            d.get("text"), d.get("base") or None)


@hubmod.route("/remark/edit", methods=["POST"])
@guard
def remark_edit(req):
    d = body(req)
    return svc().edit_remark(session_of(req, d), str(d.get("id") or ""), d.get("text"))


@hubmod.route("/remark/delete", methods=["POST"])
@guard
def remark_delete(req):
    d = body(req)
    svc().delete_remark(session_of(req, d), str(d.get("id") or ""))
    return {"ok": True}


@hubmod.route("/accept", methods=["POST"])
@guard
def accept(req):
    d = body(req)
    svc().accept(session_of(req, d), d.get("worktree") or None, d.get("file"), d.get("hunk"), d.get("on", True))
    return {"ok": True}


@hubmod.route("/send", methods=["POST"])
@guard
def send(req):
    name = session_of(req, body(req))

    def deliver(session, text, key):
        # the owner's word from their own request; "action" — it is a button, not an answer to a session's open card
        return hubmod.owner(req, "message.received", None, {"to": session, "text": text, "attachments": [], "action": True},
                            dedup_key=key, wait=service.SEND_WAIT)
    return svc().send(name, deliver)


@hubmod.route("/hint/dismiss", methods=["POST"])
@guard
def hint_dismiss(req):
    svc().dismiss_hint(session_of(req, body(req)))
    return {"ok": True}


def _flag(args, name):
    """The value of the flag --name (and remove it from args); a flag without a value is ValueError."""
    if name not in args:
        return None
    i = args.index(name)
    if i + 1 >= len(args) or args[i + 1].startswith("--"):
        raise ValueError(msgs.t("cli.need_value", flag=name))
    val = args[i + 1]
    del args[i:i + 2]
    return val


@hubmod.hook("cli")
def cli(req):
    msgs.use(None)   # the CLI has no page: the hub's language
    usage = msgs.t("cli.usage")
    args, caller = list(req.get("args") or []), req.get("caller") or {}
    if args[:1] != ["open"]:
        return {"out": "", "err": usage, "code": 2}
    args, session = args[1:], caller.get("session")
    try:
        named = _flag(args, "--session")
        base, title = _flag(args, "--base"), _flag(args, "--title")
    except ValueError as e:
        return {"out": "", "err": str(e) + "\n" + usage, "code": 2}
    if named and caller.get("owner"):
        session = named
    if not session:
        return {"out": "", "err": msgs.t("cli.agent_only") + "\n" + usage, "code": 2}
    if len(args) > 1:
        return {"out": "", "err": msgs.t("cli.extra_args", args=" ".join(args[1:])) + "\n" + usage, "code": 2}
    try:
        where = svc().hint(session, args[0] if args else None, base, title)
    except StoreError as e:
        return {"out": "", "err": e.text + "\n", "code": 1}
    except ValueError as e:   # the module state's limits
        return {"out": "", "err": str(e) + "\n", "code": 1}
    return {"out": msgs.t("cli.shown", where=where) + "\n", "err": "", "code": 0}


@hubmod.hook("prompt.parts")
def parts(req):
    msgs.use(None)   # a session's addendum: the hub's language
    return {"parts": prompt.transform(req["parts"])}


if __name__ == "__main__":
    hubmod.run()
