"""The addendum to sessions (prompt.parts): how to show the owner a diff. A pure function, no hubmod; the text is in the hub's language (msgs)."""
from msgs import t as _t

NAME = "diff_review"


def text():
    return _t("prompt.text")


def transform(parts):
    """parts — the list of {name, text} from the core: our part goes to the end, a repeated name is not added."""
    if any(p.get("name") == NAME for p in parts):
        return [dict(p) for p in parts]
    return [dict(p) for p in parts] + [{"name": NAME, "text": text()}]
