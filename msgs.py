"""Texts the module hands out (errors, notes, basis labels, the message to the agent, the prompt part, `hub diff` output).

The hub has no catalog API for modules, so this is the hub's own mechanism applied to the module's folder: flat JSON
catalogs `i18n/<language>.json` (English is the source, Russian is complete), `{name}` substitutions, CLDR plural forms
chosen by `count`, and the language the hub itself picks (`core.i18n.human`: hub.json `language`, the owner's language,
...). Plural rules and substitution are the core's (`core.i18n.plural`, `core.i18n.format`).

The language of a request is the page's (the page sends `lang`: `hub.lang`); without it, and for the prompt part and the
CLI, it is the hub's language. A language the module has no catalog for gets English.
The page's own strings live in web/strings.js (the page keeps its strings by `hub.lang`, as the Plugin API says)."""
import json
import os
import threading
import time

from core import i18n as core

SOURCE = "en"
FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n")
HUB_TTL = 30   # seconds: the hub's language is read from hub.json and the state, no more often than this

_local = threading.local()
_cache = {}
_hub = {"resolve": lambda: SOURCE, "at": 0.0, "lang": SOURCE}


def languages():
    """Languages the module has a catalog for."""
    try:
        return sorted(n[:-5] for n in os.listdir(FOLDER) if n.endswith(".json"))
    except OSError:
        return [SOURCE]


def catalog(lang):
    """The strings of one language ({} — none); reread when the file changes."""
    path = os.path.join(FOLDER, lang + ".json")
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return {}
    hit = _cache.get(lang)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    _cache[lang] = (mtime, data)
    return data


def pick(lang):
    """The language the module speaks for a requested one: a catalog of its own, otherwise English."""
    if not isinstance(lang, str) or not lang:
        return SOURCE
    have = languages()
    for cand in (lang, core.known(lang) or "", lang.split("-")[0]):
        for x in have:
            if cand and x.lower() == cand.lower():
                return x
    return SOURCE


def configure(resolve):
    """resolve() -> the hub's language code (see main.py); the default is English."""
    _hub["resolve"], _hub["at"] = resolve, 0.0


def hub_lang():
    now = time.monotonic()
    if now - _hub["at"] >= HUB_TTL:
        try:
            _hub["lang"] = pick(_hub["resolve"]())
        except Exception:   # the settings are being replaced: keep the last language
            pass
        _hub["at"] = now
    return _hub["lang"]


def use(lang=None):
    """The language of the current request (thread); empty — the hub's."""
    _local.lang = pick(lang) if lang else None


def current():
    return getattr(_local, "lang", None) or hub_lang()


def tr(lang, key, **params):
    """The key's text in the language; none — English; none either — the key itself."""
    value = catalog(lang).get(key)
    if not isinstance(value, (str, dict)):
        lang, value = SOURCE, catalog(SOURCE).get(key)
        if not isinstance(value, (str, dict)):
            return key
    if isinstance(value, dict):
        value = value.get(core.plural(lang, params.get("count", 0))) or value.get("other") or key
    return core.format(value, params)


def t(key, **params):
    """The key's text in the current request's language."""
    return tr(current(), key, **params)
