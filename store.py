"""Drafts of remarks on the server: one JSON per session in the module's data_dir (<state>/moddata/diff-review/reviews/<session>.json).

The agent does not see them, and a closed tab does not lose them. All changes go under one lock and are applied to a fresh file
(read, change one record, write the whole file through a temporary file), so two tabs do not overwrite each other:
every remark has its own id, and editing one does not touch the others.

File: {"v": 1, "remarks": {id: remark}, "accepted": {"<file>\\n<hunk id>": ts}, "sent": [{batch, ts, ids, key}]}
Remark: {id, wt, file, text, anchor, outdated, state: draft|sent, created, updated, batch?}
"""
import json
import os
import threading
import time
import uuid

import sessdirs
from msgs import t as _t

MAX_TEXT = 2000
MAX_REMARKS = 200
MAX_ACCEPTED = 2000
MAX_PREFS = 60         # copies with a remembered basis per session
KEEP_SENT = 100        # sent remarks to keep for history

_lock = threading.RLock()


class StoreError(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code, self.text = code, text


class Store:
    def __init__(self, folder):
        self.folder = folder

    def path(self, session):
        if not (isinstance(session, str) and sessdirs.NAME.fullmatch(session)):
            raise StoreError(400, _t("store.bad_session"))
        return os.path.join(self.folder, session + ".json")

    def load(self, session):
        try:
            with open(self.path(session), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("remarks"), dict):
                data.setdefault("accepted", {})
                data.setdefault("sent", [])
                return data
        except (OSError, ValueError):
            pass
        return {"v": 1, "remarks": {}, "accepted": {}, "sent": []}

    def save(self, session, data):
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        path = self.path(session)
        tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)

    # --- remarks -----------------------------------------------------------------------------------------------------

    def drafts(self, session):
        """Unsent remarks in order of creation."""
        rows = [r for r in self.load(session)["remarks"].values() if r.get("state") == "draft"]
        return sorted(rows, key=lambda r: (r["created"], r["id"]))

    def view(self, session):
        """Everything for the panel: drafts, sent remarks (the latest) and accepted hunks."""
        data = self.load(session)
        rows = sorted(data["remarks"].values(), key=lambda r: (r["created"], r["id"]))
        return {"remarks": [r for r in rows if r.get("state") == "draft"],
                "sent": [r for r in rows if r.get("state") == "sent"][-KEEP_SENT:],
                "accepted": sorted(data["accepted"])}

    # --- choice of work and basis: per session and copy --------------------------------------------------------------

    def prefs(self, session):
        """{"work": path of the last chosen copy | None, "bases": {copy path: basis}, "last_base": the basis chosen last | None}."""
        p = self.load(session).get("prefs")
        p = p if isinstance(p, dict) else {}
        bases = p.get("bases") if isinstance(p.get("bases"), dict) else {}
        return {"work": p.get("work") if isinstance(p.get("work"), str) else None, "bases": bases,
                "last_base": p.get("last_base") if isinstance(p.get("last_base"), str) and p.get("last_base") else None}

    def set_prefs(self, session, work=None, base=None, path=None):
        """Remember the chosen copy work and/or the basis base for the copy path; written only if something changed."""
        with _lock:
            data = self.load(session)
            p = data.setdefault("prefs", {})
            bases = p.setdefault("bases", {})
            changed = False
            if work and p.get("work") != work:
                p["work"], changed = work, True
            if base and p.get("last_base") != base:
                p["last_base"], changed = base, True
            if base and path and bases.get(path) != base:
                bases.pop(path, None)
                bases[path] = base
                for old in list(bases)[:-MAX_PREFS]:
                    bases.pop(old)
                changed = True
            if changed:
                self.save(session, data)

    def add(self, session, worktree, file, anchor, text, general=False):
        """A remark on lines of a file; general=True — a remark on the whole diff (kind "general": no file, no anchor; wt is only
        the copy that was on screen)."""
        text = self._text(text)
        with _lock:
            data = self.load(session)
            if sum(1 for r in data["remarks"].values() if r.get("state") == "draft") >= MAX_REMARKS:
                raise StoreError(409, _t("store.too_many", count=MAX_REMARKS))
            now, rid = time.time(), uuid.uuid4().hex[:12]
            rem = {"id": rid, "wt": worktree, "file": file, "text": text, "anchor": anchor, "outdated": False,
                   "state": "draft", "created": now, "updated": now}
            if general:
                rem["kind"] = "general"
            data["remarks"][rid] = rem
            self.save(session, data)
            return rem

    def edit(self, session, rid, text):
        text = self._text(text)
        with _lock:
            data = self.load(session)
            rem = data["remarks"].get(rid)
            if not rem or rem.get("state") != "draft":
                raise StoreError(404, _t("store.gone_or_sent"))
            rem["text"], rem["updated"] = text, time.time()
            self.save(session, data)
            return rem

    def delete(self, session, rid):
        with _lock:
            data = self.load(session)
            if data["remarks"].pop(rid, None) is None:
                raise StoreError(404, _t("store.gone"))
            self.save(session, data)

    def reconcile(self, session, fn):
        """fn(remark) -> whether it changed; applied to all drafts, written only if something changed."""
        with _lock:
            data = self.load(session)
            changed = [r for r in data["remarks"].values() if r.get("state") == "draft" and fn(r)]
            if changed:
                self.save(session, data)
            return data

    def accept(self, session, file, hunk, on):
        key = f"{file}\n{hunk}"
        with _lock:
            data = self.load(session)
            if on:
                data["accepted"][key] = time.time()
                for old in sorted(data["accepted"], key=data["accepted"].get)[:-MAX_ACCEPTED]:
                    data["accepted"].pop(old)
            else:
                data["accepted"].pop(key, None)
            self.save(session, data)

    def mark_sent(self, session, ids, batch, key):
        with _lock:
            data = self.load(session)
            now = time.time()
            for rid in ids:
                rem = data["remarks"].get(rid)
                if rem and rem.get("state") == "draft":
                    rem.update(state="sent", batch=batch, sent=now)
            data["sent"] = (data["sent"] + [{"batch": batch, "ts": now, "ids": list(ids), "key": key}])[-50:]
            done = sorted((r for r in data["remarks"].values() if r.get("state") == "sent"), key=lambda r: r.get("sent", 0))
            for old in done[:-KEEP_SENT]:
                data["remarks"].pop(old["id"], None)
            self.save(session, data)

    @staticmethod
    def _text(text):
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            raise StoreError(400, _t("store.empty_text"))
        if len(text) > MAX_TEXT:
            raise StoreError(400, _t("store.text_long", count=MAX_TEXT))
        return text
