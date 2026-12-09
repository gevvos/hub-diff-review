"""One message to the session from the drafts of remarks: first the general remarks (about the whole diff), then every remark on
lines with its file, line, diff fragment and text, and one tail at the end.
It fits into 20000 characters (the hub's message limit): the fragments are cut in steps, the remarks' text is not cut.
The text is in the request's language (msgs)."""
import hashlib
import re

from msgs import t as _t

MAX_TEXT = 20000


class TooLong(Exception):
    def __init__(self, size, n):
        super().__init__(_t("compose.too_long", max=MAX_TEXT, size=size, count=n))
        self.size, self.n = size, n


def fence(body):
    run = max((len(m) for m in re.findall(r"`+", body)), default=0)
    return "`" * max(3, run + 1)


def is_general(r):
    return r.get("kind") == "general"


def where(r):
    a = r["anchor"]
    span = f"{a['start']}" if a["start"] == a["end"] else f"{a['start']}–{a['end']}"
    return f"{r['file']}:{span}" + ("" if a["side"] == "new" else _t("compose.old_side"))


def quote(r, level):
    """The remark's diff fragment by step: 0 — the whole one with context, 1 — only the selection, 2 — the first 12 lines of the
    selection, 3 — the first 4, 4 — no fragment."""
    a = r["anchor"]
    if level >= 4:
        return ""
    rows, (i, j) = a["frag"], a["sel"]
    if level >= 1:
        rows = rows[i:j + 1]
    limit = {0: None, 1: None, 2: 12, 3: 4}[level]
    cut = max(0, len(rows) - limit) if limit else 0
    rows = rows[:len(rows) - cut]
    body = "\n".join([a["header"]] + [t + s for t, s in rows]) if level == 0 else "\n".join(t + s for t, s in rows)
    f = fence(body)
    tail = "\n" + _t("compose.cut", count=cut) if cut else ""
    return f"{f}diff\n{body}\n{f}{tail}\n"


def build(remarks, labels=None, level=0):
    labels = labels or {}
    multi = len({r["wt"] for r in remarks}) > 1

    def copy_tag(r):
        return _t("compose.copy", name=labels.get(r["wt"]) or r["wt"]) if multi else ""

    general = [r for r in remarks if is_general(r)]
    lines = [r for r in remarks if not is_general(r)]
    if lines:
        parts = [_t("compose.head", count=len(remarks))]
        if general:
            parts[0] += " " + _t("compose.head_general")
    else:
        parts = [_t("compose.head_only_general", count=len(remarks))]
    if general:
        # one section at the start: a remark about the whole diff has no file or line, so there is no fragment either
        sect = [_t("compose.general_title")]
        for r in general:
            first, *rest = r["text"].split("\n")
            sect.append("- " + first + (" " + copy_tag(r) if multi else "") + "".join("\n  " + x for x in rest))
        parts.append("\n".join(sect))
        if lines:
            parts.append(_t("compose.lines_title"))
    for k, r in enumerate(lines, 1):
        title = f"### {k}. {where(r)}" + (" " + copy_tag(r) if multi else "")
        if r.get("outdated"):
            title += " " + _t("compose.outdated")
        parts.append(title + "\n" + quote(r, level) + _t("compose.remark") + " " + r["text"])
    parts.append(_t("compose.tail"))
    return "\n\n".join(parts)


def compose(remarks, labels=None):
    """(text, step) or TooLong if it does not fit even without fragments."""
    if not remarks:
        raise ValueError("no remarks")
    for level in range(5):
        text = build(remarks, labels, level)
        if len(text) <= MAX_TEXT:
            return text, level
    raise TooLong(len(text), len(remarks))


def dedup_key(session, remarks):
    """One and the same set of remarks is one and the same key: a repeated click is accepted by the core as a repeat, not as a
    second message. The key comes from the ids and texts of the remarks, not from the composed message: between two clicks the
    agent could have rewritten a place, and the "outdated" tag or the cut step would change the message but not the set.
    Editing a remark's text is already another set."""
    body = "\0".join(f"{r['id']}\n{r['text']}" for r in remarks)
    h = hashlib.sha1(body.encode("utf-8")).hexdigest()[:40]
    return f"diff-review:{session}:{h}"
