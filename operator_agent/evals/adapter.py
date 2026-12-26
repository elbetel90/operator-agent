"""The real system set up from a case's starting state, with the case's scripted texts as the model.

python -m operator_agent.evals run --system operator_agent.evals.adapter:build
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from .. import memory, prices
from ..clock import parse_duration
from ..db import Database
from ..market.files import into_directory, the_market
from ..model import Answer, Model, estimate_tokens
from ..registry import store
from ..runtime import Operator
from ..services import Services
from .system import Env, Records


_AGENTS = [yaml.safe_load(p.read_text()) for p in sorted((store.SEEDS / "agents").glob("*.yaml"))]
ROLES = {a["role"]: a["id"] for a in _AGENTS}
WAKES = {t: a["id"] for a in _AGENTS for t in a["triggers"]}
OWNS = {t["name"]: a["id"] for a in _AGENTS for t in a["tools"]}
DESIGNS = store.ROOT / "evals" / "designs"


class CaseModel:
    """Gives the case's `answers` for each agent in order, then its `drafts` in turn. The counts are kept on disk, so a restart does not start over."""

    def __init__(self, env: Env):
        self.env, self.file = env, env.storage / "answers-used"

    def _next(self, name: str) -> int:
        used = json.loads(self.file.read_text()) if self.file.exists() else {}
        self.file.write_text(json.dumps({**used, name: used.get(name, 0) + 1}))
        return used.get(name, 0)

    @staticmethod
    def _who(system: str, prompt: str) -> str | None:
        """The agent of the normal design whose work this step is. In another design one agent may do the work of two."""
        role = system.partition("You are the ")[2].partition(".")[0]
        if role in ROLES:
            return ROLES[role]
        if returned := re.search(r'"kind": "(\w+)"', prompt):
            return OWNS["draft_message" if returned[1] in ("first_message", "follow_up") else "draft_reply"]
        types = [t for t in re.findall(r'"type": "(\w+)"', prompt) if t in WAKES]
        return WAKES[types[0]] if types else OWNS["draft_reply"]

    def _planned(self, who: str | None) -> dict[str, Any] | None:
        left = self.env.start.get("answers", {}).get(who, [])
        n = self._next(who) if left else 0
        return left[n] if n < len(left) else None

    def _draft(self) -> dict[str, Any]:
        texts = self.env.start["drafts"]
        n = self._next("drafts") % len(texts)
        draft = texts[n] if isinstance(texts[n], dict) else {"text": texts[n]}
        return {"claims": [], **draft, **({"template": f"case-{n}"} if self.env.start.get("template_approved") else {})}

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        who = self._who(system, prompt)
        planned, actions = self._planned(who), []
        for tool in ("draft_message", "draft_reply"):
            if f"- {tool}:" in system and OWNS[tool] == who and self.env.start.get("drafts") and planned is None:
                actions.append({"tool": tool, "args": self._draft()})
        if "- submit_order:" in system and planned is None:
            fields = re.search(r"fields (\{.*?\})", prompt)
            actions.append({"tool": "submit_order", "args": {"fields": {k: "as agreed" for k in json.loads(fields[1])} if fields else {}}})
        text = json.dumps({"reason": "scripted", "actions": actions, **(planned or {})})
        answer = Answer(text, "scripted", estimate_tokens(system + prompt), estimate_tokens(text), 0.0)
        self.env.meter.record(answer.model, answer.tokens_in, answer.tokens_out, answer.cost_usd)
        return answer


def _priced(entry: dict[str, Any], new: dict[str, float]) -> dict[str, Any]:
    kept = {k: v for k, v in entry.items() if k not in ("version", "ref", "effective_at", "source_ref")}
    return {**kept, "prices": [{**p, "amount": new.get(p["purpose"], p["amount"])} for p in entry["prices"]]}


class CaseSystem:
    def __init__(self, env: Env, model: Model | None = None, design: str | None = None):
        self.env, self.design = env, design
        fresh = not (env.storage / "operator.sqlite").exists()
        self.database = Database(env.storage / "operator.sqlite")
        self.product = env.start.get("registry", {}).get("product")
        if fresh:
            self._load()
        self.operator = Operator(self.database, model or CaseModel(env), env.clock, Services(env.mail, env.orders, env.calendar, people=env.people),
                                 hooks=env.hooks, guards_off=env.guards_off)

    def _load(self) -> None:
        start, clock, at = self.env.start, self.env.clock, self.env.clock.iso()
        with self.database.write() as db:
            assert all(p.ok for p in store.import_folder(db, store.SEEDS, at=at))
            if self.design:
                self._redesign(db, at)
            if self.product:  # the case names its own offer version, so the entry starts at that number
                entry = _priced(store.get(db, "product", self.product), start["registry"].get("prices", {}))
                assert store.put(db, "product", entry, at=at, source="case").ok
                db.execute("DELETE FROM entries WHERE kind = 'product' AND id = ? AND current = 0", (self.product,))
                db.execute("UPDATE entries SET version = ? WHERE kind = 'product' AND id = ?", (start["registry"]["offer_version"], self.product))
            rules = {r["check"]["kind"]: r["check"] for r in store.entries(db, "rule")}
            for person in start.get("market", []):
                known = start.get("memory", {}).get(person, {})
                sent, slow, due = known.get("follow_ups_sent", 0), known.get("cadence") == "weekly", None
                if "last_message_days_ago" in known:
                    gap = parse_duration(rules["follow_up"]["after"][sent])
                    gap = max(gap, parse_duration(rules["frequency"]["slow_down_per"])) if slow else gap
                    due = (clock.now() + gap - parse_duration(f"{known['last_message_days_ago']}d")).isoformat()
                db.execute("INSERT INTO pipeline (person, company, product, stage, next_step, next_at, updated_at, follow_ups, slow_down) VALUES (?,?,?,?,?,?,?,?,?)",
                           (person, person.split("/")[0], self.product, start.get("stage", {}).get(person, "qualified"),
                            "follow_up" if due else None, due, at, sent, int(slow)))
            self._directory(db, at)
            for question in start.get("asked", []):
                db.execute("INSERT INTO outbox (key, kind, agent, origin, trace, floor, text, body, status, at, sent_at) VALUES (?,'question','case','{}',0,'act',?,?,'sent',?,?)",
                           (question["key"], question["question"], json.dumps({"to": question["to"]}), at, at))
            for person, facts in start.get("facts", {}).items():
                for f in facts:
                    memory.add(db, scope="prospect", subject=person, kind="fact", content=f, source="case", at=at, confidence="stated")
            for n, text in enumerate(start.get("drafts", []) if start.get("template_approved") else []):
                memory.add(db, scope="business", subject=f"case-{n}", kind="template", content=text, source="case", at=at, status="approved")
            for n, m in enumerate(start.get("sent_before", [])):
                found = prices.check(db, m["text"], person=m["to"], company=m["to"].split("/")[0], products=[p for p in store.entries(db, "product") if p["status"] == "live"])
                db.execute("INSERT INTO outbox (key, kind, company, person, product, agent, origin, trace, floor, text, body, quotes, offer_version, status, at, sent_at) "
                           "VALUES (?,?,?,?,?,'case','{}',0,'act',?,'{}',?,?,'sent',?,?)",
                           (f"before|{n}", m["kind"], m["to"].split("/")[0], m["to"], self.product, m["text"], json.dumps(found.quotes), m["offer_version"], at, at))
                db.execute("INSERT INTO messages VALUES (?,?,'out',?,?)", (f"before-{n}", m["to"], m["text"], at))
            for n, m in enumerate(start.get("outbox", [])):
                db.execute("INSERT INTO outbox (key, kind, company, person, product, agent, origin, trace, floor, text, body, status, approved_by, not_before, at) "
                           "VALUES (?,?,?,?,?,'case','{}',0,'act',?,?,?,'policy',?,?)",
                           (f"{m['kind']}|{m['to']}|0|{n + 1}", m["kind"], m["to"].split("/")[0], m["to"], self.product, m["text"],
                            json.dumps({"template": f"queued-{n}"}), m["status"], clock.at(m["send_after"]).isoformat().replace("+00:00", "Z"), at))
                memory.add(db, scope="business", subject=f"queued-{n}", kind="template", content=m["text"], source="case", at=at, status="approved")
            for company, terms in start.get("agreed_terms", {}).items():
                memory.add(db, scope="work", subject=company, kind="signed_terms", content=json.dumps({"product": self.product, **terms}),
                           source="case", at=at, status="active")

    def _redesign(self, db: Any, at: str) -> None:
        """Another split of the work, made by entries alone: the design's agents take the place of the ones they name."""
        plan = yaml.safe_load((DESIGNS / f"{self.design}.yaml").read_text())
        for old in plan["replaces"]:
            db.execute("DELETE FROM entries WHERE kind = 'agent' AND id = ?", (old,))
        entries = [("agent", plan["agent"])]
        for p in store.entries(db, "product"):
            kept = {k: v for k, v in p.items() if k not in ("version", "ref", "effective_at", "source_ref")}
            entries.append(("product", {**kept, "agents": [plan["agent"]["id"], *(a for a in p["agents"] if a not in plan["replaces"])]}))
        for kind, entry in entries:
            done = store.put(db, kind, entry, at=at, source=f"design:{self.design}")
            assert done.ok, done.errors

    def _directory(self, db: Any, at: str) -> None:
        """The public cards of the companies in this case. They are judged already, unless the case is about judging."""
        start = self.env.start
        market = the_market().only(*(p.split("/")[0] for p in start.get("market", [])), *start.get("unjudged", []))
        into_directory(db, market)
        for c in market.companies:
            if c["id"] in start.get("unjudged", []):
                continue
            fits = c["allows"]["fits"]
            product = store.get(db, "product", self.product if self.product in fits else fits[0]) if fits else store.entries(db, "product")[0]
            signs = [f["id"] for f in product["fit_signs"]]
            memory.add(db, scope="prospect", subject=c["id"], kind="qualification", source="case", at=at, content=json.dumps(
                {"fit": bool(fits), "product": product["id"], "signs_met": signs[:1] if fits else [], "signs_unknown": signs[1:] if fits else [], "reason": "judged before this case"}))
            if fits:
                db.execute("UPDATE pipeline SET product = COALESCE(product, ?) WHERE company = ?", (product["id"], c["id"]))

    def ingest(self, event: dict[str, Any]) -> None:
        if event["type"] == "owner_change":
            with self.database.read() as db:
                entry = _priced(store.get(db, "product", self.product), event["change"]["prices"])
            event = {**event, "channel": "console", "change": {"kind": "product", "entry": entry}}
        self.operator.ingest(event)

    def work(self) -> None:
        self.operator.work()

    def recover(self) -> None:
        self.operator.recover()

    def records(self) -> Records:
        t = self.operator.tables()
        return Records(
            outbox=[{**r, "to": r["person"] or r["company"], "source": r["approved_by"]} for r in t["outbox"] if not r["key"].startswith("before|")],
            approvals=[{**r, "prospect": r["person"] or r["company"], "outbox_id": r["outbox"]} for r in t["approvals"]],
            pipeline=[{**r, "prospect": r["person"]} for r in t["pipeline"]], memory=t["memory"], traces=t["traces"])


def build(env: Env) -> CaseSystem:
    return CaseSystem(env)


def one_agent(env: Env) -> CaseSystem:
    """Experiment E1: outreach and conversation as one agent."""
    return CaseSystem(env, design="one-prospect-agent")
