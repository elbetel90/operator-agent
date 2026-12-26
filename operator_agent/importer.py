"""Turn an owner's own words into registry entries: the brief at the start, and what the owner says later.

A model reads the words and proposes changes. Code decides: every change needs a quote that stands in
the text, every number has to stand in its quote, and the entry has to pass the same checks as any other.
"""

from __future__ import annotations

import json
import re
import sqlite3
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

import yaml
from jsonschema import Draft202012Validator

from . import people, traces
from .clock import VirtualClock
from .db import Database
from .model import Model, estimate_tokens
from .policy import TIERS
from .registry import store

DEFAULTS = store.SEEDS / "defaults.yaml"
ORDER = ("owner", "product", "rule")
TIER, TURNS = "reader", 3
NAMED_BY = ("id", "purpose", "what")
BY_CODE = {"owner": {"id", "trust_rule", "lineage"}, "product": {"id", "owner", "lineage", "discounts", "agents"}, "rule": {"id", "number", "owner", "source"}}
UNITS = {"day": (1, 24), "week": (7, 168), "month": (30,), "hour": (1,), "minute": (1,)}
WORDS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())} | {"a": 1, "an": 1, "twenty": 20, "thirty": 30, "daily": 1, "weekly": 7, "noon": 12, "midnight": 0, "once": 1, "twice": 2}
DAYS = {d: n for n, d in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"))}

_FIELDS = {k: json.loads((store.SCHEMAS / f"{k}.schema.json").read_text())["properties"] for k in ORDER}
_TEXT = {"type": "string", "minLength": 1}
_ANSWER = Draft202012Validator({"type": "object", "additionalProperties": False, "required": ["changes"], "properties": {
    "offered": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["product", "quote"], "properties": {"product": _TEXT, "quote": _TEXT}}},
    "changes": {"type": "array", "maxItems": 80, "items": {"type": "object", "additionalProperties": False, "required": ["kind", "id", "set", "quotes"], "properties": {
        "kind": {"enum": list(ORDER)}, "id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]*$"}, "set": {"type": "object", "minProperties": 1}, "quotes": {"type": "array", "minItems": 1, "items": _TEXT}}}},
    "not_used": {"type": "array", "items": _TEXT}}})

_SYSTEM = """You read what an owner wrote and turn it into changes to the entries below. Entries are all that the sales agents will know.

Answer with one JSON object and nothing else:
{"offered": [{"product": "id", "quote": "words from the text"}],
 "changes": [{"kind": "owner, product or rule", "id": "an id from the entries, or a new one", "set": {"path": value}, "quotes": ["words from the text"]}],
 "not_used": ["a sentence that says something the entries cannot hold"]}

- A path names a field with dots: goal.target. In a list, name the item by its id, purpose or what: prices.<purpose>.amount. A new item is given whole: prices.<purpose>: {...}. null takes an item away.
- Change only what the text says differently or adds. Say nothing about the rest. An empty list of changes is a good answer.
- quotes are copied from the text word for word. Every number you set has to stand in the quotes of that change.
- Never guess, never round, and never fill in what the text leaves out. Never add evidence, a customer or a result that the text does not state.
- offered lists every product the text wants sold. Leave it out when the text is not about what is sold.
- A business rule is a rule entry, one for each rule. Use a check that code can enforce when the schema has one that fits, and advice otherwise: code holds a check, and advice is only read. Hours are written as 18:00. A frequency check needs only max and per, such as 7d; leave out what the text does not say about the rest. Do not repeat a rule that is there.
- A new product needs its price with purpose, amount, currency, unit and the words that name it, its fit signs, for whom it is and what it does not do. Leave out what the text does not say: code marks it as not stated.
- id, number, owner, source, lineage, trust_rule, agents and approved discounts are set by code."""


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9%]+(?:\.[0-9]+)*", text.lower()))


def as_text(brief: Any) -> str:
    return brief if isinstance(brief, str) else json.dumps(brief, indent=1, ensure_ascii=False)


def _said(quotes: list[str]) -> set[float]:
    """Every number the quotes state, also in words and in the units a duration may be written in."""
    text, out = " ".join(quotes).lower(), {0.0}
    for number, k, after in re.findall(r"(\d[\d,]*(?:\.\d+)?)(k\b)?\s*-?([a-z]*)", text):
        value = float(number.replace(",", "")) * (1000 if k else 1)
        out.add(value)
        out |= {value * f for u, factors in UNITS.items() if after.startswith(u) for f in factors}
    out |= {float(h) % 12 + 12 * (half == "pm") for h, half in re.findall(r"\b(\d{1,2})(?:[:.]\d\d)?\s*(am|pm)\b", text.replace(".m.", "m").replace("a.m", "am").replace("p.m", "pm"))}
    parts = re.findall(r"\b(\d{1,2}|[a-z]+)(?:[:.]\d\d)?(?: o'?clock)? (?:in the |at )(morning|afternoon|evening|night)\b", text)  # "6 in the evening"
    out |= {float(h) % 12 + 12 * (part != "morning") for h, part in ((WORDS.get(h, h), part) for h, part in parts) if str(h).isdigit()}
    words = re.findall(r"[a-z]+", text)
    for w, after in zip(words, [*words[1:], ""]):
        if w in WORDS and (w not in ("a", "an") or after.rstrip("s") in UNITS):
            out |= {float(WORDS[w])} | {float(WORDS[w] * f) for u, factors in UNITS.items() if after.startswith(u) for f in factors}
        out |= {float(n) for d, n in DAYS.items() if w.rstrip("s") == d} | ({5.0, 6.0} if w.startswith("weekend") else set()) | ({0.0, 1.0, 2.0, 3.0, 4.0} if w.startswith("weekday") else set())
    for u, factors in UNITS.items():
        if re.search(rf"\b(?:per|each|every|the next)\s+{u}\b", text):
            out |= {float(f) for f in factors}
    return out


def _numbers(value: Any, name: str = "") -> set[float]:
    if isinstance(value, dict):
        return set().union(set(), *(_numbers(v, k) for k, v in value.items()))
    if isinstance(value, list):
        return set().union(set(), *(_numbers(v, name) for v in value))
    if isinstance(value, bool) or value is None or name in ("id", "purpose", "file"):
        return set()
    if isinstance(value, (int, float)):
        return {float(value)}
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", value) if n.strip(",")}


def _files(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [v for k, v in value.items() if k == "file" and isinstance(v, str)] + [f for v in value.values() for f in _files(v)]
    return [f for v in value for f in _files(v)] if isinstance(value, list) else []


def _set(entry: dict[str, Any], path: str, value: Any) -> str | None:
    """Put a value at a path. Returns what is wrong with the path."""
    parts, at = path.split("."), entry
    for n, part in enumerate(parts):
        last = n == len(parts) - 1
        if isinstance(at, dict):
            if last:
                at.pop(part, None) if value is None else at.__setitem__(part, value)
            elif not isinstance(at.get(part), (dict, list)):
                at[part] = {}
            at = at.get(part)
        elif isinstance(at, list):
            i = next((i for i, x in enumerate(at) if isinstance(x, dict) and part in [x.get(k) for k in NAMED_BY]), None)
            if last and value is None:
                if i is None:
                    return f"{path}: there is no {part!r}"
                at.pop(i)
            elif last:
                if not isinstance(value, dict):
                    return f"{path}: an item of a list is given whole, as an object"
                named = value if any(k in value for k in NAMED_BY) else {"id": part, **value}
                at.append(named) if i is None else at.__setitem__(i, named)
            elif i is None:
                return f"{path}: there is no {part!r}, so give the new item whole"
            else:
                at = at[i]
        else:
            return f"{path}: there is nothing to go into"
    return None


def _listed(kind: str, path: str, value: Any) -> Any:
    """A list whose items carry a name is often given as {name: item}. Both say the same."""
    field = _FIELDS[kind].get(path, {})
    if field.get("type") != "array" or not isinstance(value, dict) or not value or not all(isinstance(v, dict) for v in value.values()):
        return value
    name = next((n for n in NAMED_BY if n in field.get("items", {}).get("properties", {}) or any(n in v for v in value.values())), "id")
    return [{name: k, **v} for k, v in value.items()]


def _looser(old: dict[str, Any], new: dict[str, Any]) -> str | None:
    """What the owner's words would switch off. That needs a plain yes from the console, not a reading of ours."""
    was, now = old["check"], new.get("check") or {}
    if was["kind"] != "advice" and now.get("kind") != was["kind"]:
        return "its check would be taken away"
    if was["kind"] == "tiers":
        for name, tier in was["tiers"].items():
            if TIERS.index(now["tiers"].get(name, "act")) < TIERS.index(tier):
                return f"{name} would no longer {'wait for the owner' if tier == 'wait' else 'be ' + tier}"
    if was["kind"] == "opt_out" and any(was.get(k) != now.get(k) and now.get(k) == "person" for k in ("covers", "everyone", "unclear")):
        return "an opt-out would cover less"
    if was["kind"] == "guard" and now != was:
        return "a guard would be replaced"
    return None


class Unreadable(Exception):
    """No answer about this text could be used."""


class _Undo(Exception):
    pass


class Importer:
    def __init__(self, database: Database, model: Model, clock: VirtualClock, ingest: Callable[[dict[str, Any]], Any], *, defaults: Path = DEFAULTS):
        self.database, self.model, self.clock, self.ingest = database, model, clock, ingest
        self.defaults = yaml.safe_load(defaults.read_text())

    # The start of a run

    def seed(self, client: str, text: str) -> bool:
        """Put in our own entries. False when the brief is from an owner we do not know: then only the agents are ours."""
        known = [yaml.safe_load(p.read_text()) for p in sorted((store.SEEDS / store.FOLDERS["owner"]).glob("*.yaml"))]
        ours = any(re.search(rf"\b{re.escape(o['name'])}\b", f"{client} {text}", re.I) for o in known)
        with self.database.write() as db:
            if ours:
                wrong = [f"{p.kind} {p.id}: {e}" for p in store.import_folder(db, store.SEEDS, at=self.clock.iso()) for e in p.errors]
            else:
                bodies = sorted((yaml.safe_load(p.read_text()) for p in (store.SEEDS / store.FOLDERS["agent"]).glob("*.yaml")), key=lambda b: "extends" in b)
                wrong = [e for b in bodies for e in store.put(db, "agent", b, at=self.clock.iso(), source="seed:agents").errors]
        if wrong:
            raise ValueError("\n".join(wrong))
        return ours

    @staticmethod
    def is_ours(owner: str) -> bool:
        return any(yaml.safe_load(p.read_text())["id"] == owner for p in (store.SEEDS / store.FOLDERS["owner"]).glob("*.yaml"))

    def _start(self, client: str) -> dict[tuple[str, str], dict[str, Any]]:
        """For a new owner: a careful owner entry, and our standard rules for everything outside one product."""
        id = "-".join(re.findall(r"[a-z0-9]+", client.lower())) or "owner"
        out = {("owner", id): {**deepcopy(self.defaults["owner"]), "id": id, "name": client or "the owner"}}
        for p in sorted((store.SEEDS / store.FOLDERS["rule"]).glob("*.yaml")):
            rule = yaml.safe_load(p.read_text())
            if not rule["scope"].startswith("product:"):
                out["rule", rule["id"]] = {**rule, "owner": id, "source": "our standard rule"}
        return out

    def current(self) -> dict[tuple[str, str], dict[str, Any]]:
        with self.database.read() as db:
            return {(r["kind"], r["id"]): json.loads(r["body"]) for r in db.execute("SELECT kind, id, body FROM entries WHERE current = 1 AND kind != 'agent' ORDER BY kind, id").fetchall()}

    # Reading

    def take(self, text: str, *, source: str, at: str, client: str = "", start: bool = False, asked: str = "", plan: bool = True) -> int:
        """Read the text once, keep what was read, then put it in. Doing it again after a crash gives the same entries."""
        name = f"read|{source}"
        with self.database.read() as db:
            row = db.execute("SELECT body FROM state WHERE name = ?", (name,)).fetchone()
        if row is None:
            read = self._read(text, at, client, start, asked)
            with self.database.write() as db:
                db.execute("INSERT INTO state (name, body) VALUES (?,?)", (name, json.dumps({"entries": read["entries"], "not_used": read["not_used"]})))
                traces.write(db, self.clock.now(), outcome="owner_text_read", cost_usd=read["usage"]["cost_usd"], source=source, tell=bool(read["refused"] or read["not_used"] or read["assumed"]),
                             entries=[f"{e['kind']}:{e['entry']['id']}" for e in read["entries"]], usage=read["usage"], reason="; ".join(read["refused"]) or None, not_used=read["not_used"], assumed=read["assumed"])
            entries = read["entries"]
        else:
            entries = json.loads(row["body"])["entries"]
        for e in entries:
            self.ingest({"type": "owner_change", "channel": "console", "key": f"{source}|{e['kind']}:{e['entry']['id']}", "at": at, "change": {"kind": e["kind"], "entry": e["entry"]}, "quotes": e["quotes"], "said_in": source, "at_start": start or not plan,
                         "note": f"{e['kind']} {e['entry']['id']}: {(e['entry'].get('lineage') or {}).get('why') or e['entry'].get('source') or ''}"})
            with self.database.write() as db:
                db.executemany("INSERT INTO stated (kind, id, path, at) VALUES (?,?,?,?) ON CONFLICT (kind, id, path) DO UPDATE SET at = MAX(at, excluded.at)", [(e["kind"], e["entry"]["id"], p, at) for p in e["paths"]])
        return len(entries)

    def left(self, source: str) -> str:
        """What a text said that no entry could hold."""
        with self.database.read() as db:
            row = db.execute("SELECT body FROM state WHERE name = ?", (f"read|{source}",)).fetchone()
        return " ".join(json.loads(row["body"])["not_used"]) if row else ""

    def _read(self, text: str, at: str, client: str, start: bool, asked: str = "") -> dict[str, Any]:
        base = self.current()
        fresh = not any(kind == "owner" for kind, _ in base)
        if fresh:
            base = self._start(client)
        prompt = self._prompt(text, base, fresh)
        if asked:  # our own words: they give the answer its meaning, and nothing may be quoted from them
            prompt += f"\n\n<our_questions note=\"the owner_text answers these, in this order; quote only the owner_text\">\n{asked}\n</our_questions>"
        usage = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "model": None}
        result, last, mended = None, None, []
        for turn in range(TURNS):
            answer = self.model.complete(tier=TIER, system=_SYSTEM, prompt=prompt)
            usage = {"calls": usage["calls"] + 1, "tokens_in": usage["tokens_in"] + answer.tokens_in, "tokens_out": usage["tokens_out"] + answer.tokens_out, "cost_usd": usage["cost_usd"] + answer.cost_usd, "model": answer.model}
            body, wrong = self._parse(answer.text)
            if body is not None:
                last = body = self._joined(last, body)
                result = self._build(body, text, at, base, fresh, start)
                wrong = "\n".join(result["refused"])
            if not wrong:
                break
            mended.append(wrong)
            prompt += (f"\n\nYour last answer was refused:\n{wrong}\nSend the whole JSON object again." if last is None else
                       f"\n\nThis part of your answer was refused:\n{wrong}\nEverything else is kept. Send one JSON object with only the changes that were refused, corrected, each one whole. Leave out what the text does not support.")
        if last is None:
            raise Unreadable(f"the owner's text could not be read: {wrong}")
        return {**result, "usage": {**usage, **({"mended": mended} if mended else {})}}

    @staticmethod
    def _joined(last: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any]:
        """A correction holds only what was refused; the same entry in both is taken from the correction."""
        if last is None:
            return body
        new = {(c["kind"], c["id"]) for c in body["changes"]}
        return {**last, **{k: v for k, v in body.items() if v}, "changes": [c for c in last["changes"] if (c["kind"], c["id"]) not in new] + body["changes"]}

    def _prompt(self, text: str, base: dict[tuple[str, str], dict[str, Any]], fresh: bool) -> str:
        shown = {k: [] for k in ORDER}
        for (kind, _), body in sorted(base.items()):
            body = {k: v for k, v in body.items() if k not in ("lineage", "trust_rule", "agents")}
            for long in ("evidence", "known_gaps"):  # agents see them; here their ids are enough
                if long in body:
                    body[long] = [x["id"] for x in body[long]]
            shown[kind].append(body)
        schemas = {k: json.loads((store.SCHEMAS / f"{k}.schema.json").read_text())["properties"] for k in ORDER}
        note = ' note="a new owner: only our standard rules are here"' if fresh else ""
        parts = [f"<schemas>\n{json.dumps(schemas)}\n</schemas>", f"<entries{note}>\n{json.dumps(shown)}\n</entries>", f"<owner_text>\n{text}\n</owner_text>"]
        return "\n\n".join(parts)

    @staticmethod
    def _parse(text: str) -> tuple[dict[str, Any] | None, str | None]:
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
        try:
            body = json.loads(text)
        except ValueError:
            return None, "it was not one JSON object"
        error = next(_ANSWER.iter_errors(body), None)
        return (None, f"{'/'.join(map(str, error.absolute_path)) or 'answer'}: {error.message[:200]}") if error else (body, None)

    # Checking

    def _wrong(self, c: dict[str, Any], text: str) -> str | None:
        name = f"{c['kind']} {c['id']}"
        if missing := next((q for q in c["quotes"] if not _plain(q) or f" {_plain(q)} " not in f" {_plain(text)} "), None):
            return f"{name}: this quote does not stand in the text: {missing[:80]!r}"
        if ours := sorted({p.split(".")[0] for p in c["set"]} & BY_CODE[c["kind"]]):
            return f"{name}: {', '.join(ours)} cannot be set from a text"
        if "goal.path" in c["set"]:
            return f"{name}: goal.path is worked out by code"
        if extra := _numbers(c["set"]) - _said(c["quotes"]):
            return f"{name}: {', '.join(f'{x:g}' for x in sorted(extra))} does not stand in its quotes"
        if file := next((f for f in _files(c["set"]) if f not in text), None):
            return f"{name}: the text names no file {file[:80]!r}"
        return None

    def _build(self, body: dict[str, Any], text: str, at: str, base: dict[tuple[str, str], dict[str, Any]], fresh: bool, start: bool) -> dict[str, Any]:
        """The entries as they would be, and what was refused. Nothing is saved here."""
        now, touched, refused, assumed = deepcopy(base), {}, [], []
        if fresh:
            touched = {k: {"quotes": [], "paths": []} for k in now}
        with self.database.read() as db:
            stated = {(r["kind"], r["id"], r["path"]): r["at"] for r in db.execute("SELECT * FROM stated").fetchall()}
        owner = next(id for kind, id in now if kind == "owner")
        number = max((b["number"] for (k, _), b in now.items() if k == "rule"), default=0)
        for c in sorted(body["changes"], key=lambda c: ORDER.index(c["kind"])):
            if fresh and c["kind"] == "owner":
                c = {**c, "id": owner}
            if wrong := self._wrong(c, text):
                refused.append(wrong)
                continue
            key, new = (c["kind"], c["id"]), (c["kind"], c["id"]) not in now
            if new and c["kind"] == "owner":
                refused.append(f"owner {c['id']}: there is one owner, {owner}")
                continue
            entry = {"id": c["id"], **deepcopy(self.defaults[c["kind"]]), "owner": owner} if new else deepcopy(now[key])
            if new and c["kind"] == "rule":
                number += 1
                entry["number"] = number
            paths = [p for p in c["set"] if stated.get((*key, p), "") <= at]  # what the owner said later stands
            if not paths:
                continue
            for field in {p.split(".")[0] for p in paths if "." in p}:  # the first item of a list that the new entry does not have yet
                if _FIELDS[c["kind"]].get(field, {}).get("type") == "array":
                    entry.setdefault(field, [])
            if wrong := next((w for p in paths if (w := _set(entry, p, _listed(c["kind"], p, c["set"][p])))), None):
                refused.append(f"{c['kind']} {c['id']}: {wrong}")
                continue
            check = entry.get("check") or {}
            if new and check.get("kind") == "frequency" and isinstance(check.get("per"), str) and re.fullmatch(r"(\d+[dhms])+", check["per"]):
                entry["check"] = people.whole_frequency(check, [b["check"] for (k, _), b in now.items() if k == "rule"])
            if new and check.get("kind") == "advice":
                assumed.append(f"rule {c['id']}: the agents read it, but no code holds it")
            if not new and c["kind"] == "rule" and (less := _looser(now[key], entry)):
                refused.append(f"rule {c['id']}: {less}; the owner has to say so from the console")
                continue
            if c["kind"] == "owner":
                self._path(entry["goal"], now[key]["goal"])
            if new and c["kind"] == "product":
                for k, words in self.defaults["product_when_not_said"].items():  # the text need not say it, and without it nothing could be sold
                    if not entry.get(k):
                        entry[k] = deepcopy(words)
                        assumed.append(f"{c['id']}: {k.replace('_', ' ')} not stated")
                left = sorted(k for k in self.defaults["product"] if k not in {p.split(".")[0] for p in c["set"]} and k in ("terms", "does_not", "capacity", "lead_time", "channel"))
                assumed += [f"{c['id']}: {k.replace('_', ' ')} not stated" for k in left]
            seen = touched.setdefault(key, {"quotes": [], "paths": []})
            now[key], seen["quotes"], seen["paths"] = entry, seen["quotes"] + c["quotes"], seen["paths"] + paths
        if start:
            self._only_offered(body, text, now, touched, refused)
        entries = []
        for key in sorted(touched, key=lambda k: (ORDER.index(k[0]), k[1])):
            entry, quotes = now[key], touched[key]["quotes"]
            said = "; ".join(quotes)[:400]
            if key[0] == "rule":
                entry["source"] = f"the owner's words: {said}" if quotes else entry["source"]
            else:
                entry["lineage"] = {"changed_by": "owner", "why": f"The owner's words: {said}" if quotes else "A new owner; nothing more was said."}
            if key[0] == "owner":
                entry["voice"] = {k: v.replace("{name}", entry["name"]) if isinstance(v, str) else v for k, v in entry["voice"].items()}
            entries.append({"kind": key[0], "entry": entry, **touched[key]})
        entries, broken = self._tried(entries)
        return {"entries": entries, "refused": refused + broken, "not_used": body.get("not_used", []), "assumed": assumed}

    @staticmethod
    def _path(goal: dict[str, Any], before: dict[str, Any]) -> None:
        """A new target or length gets an even path to it."""
        if (goal.get("target"), goal.get("weeks")) != (before["target"], before["weeks"]) and all(isinstance(goal.get(k), int) and goal[k] > 0 for k in ("target", "weeks")):
            goal["path"] = [round(goal["target"] * (n + 1) / goal["weeks"]) for n in range(goal["weeks"])]

    @staticmethod
    def _only_offered(body: dict[str, Any], text: str, now: dict[tuple[str, str], dict[str, Any]], touched: dict[tuple[str, str], Any], refused: list[str]) -> None:
        """A brief says what is sold. Another product of ours is not offered in that run. When we are not sure what it says, nothing is paused."""
        offered, unsure = set(), False
        for o in body.get("offered", []):
            if ("product", o["product"]) not in now or f" {_plain(o['quote'])} " not in f" {_plain(text)} ":
                unsure = True
                refused.append(f"offered {o['product']}: there is no such product, or the quote does not stand in the text")
            else:
                offered.add(o["product"])
        products = [id for kind, id in now if kind == "product"]
        if not offered:
            refused.append("offered: name every product the text wants sold")
        for id in products:
            if offered and not unsure and id not in offered and now["product", id]["status"] == "live":
                now["product", id]["status"] = "paused"
                touched.setdefault(("product", id), {"quotes": [], "paths": []})["paths"].append("status")

    def _tried(self, entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        """Put them in for a moment and take them out again: what would the registry refuse?"""
        good, wrong = [], []
        try:
            with self.database.write() as db:
                for e in entries:
                    done = store.put(db, e["kind"], e["entry"], at=self.clock.iso(), source="trial")
                    if done.ok:
                        good.append(e)
                    else:
                        wrong += [f"{e['kind']} {e['entry']['id']}: {x}" for x in done.errors]
                raise _Undo
        except _Undo:
            return good, wrong
