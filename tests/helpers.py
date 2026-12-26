"""A loaded system for the tests: seeds imported, two companies in the directory, a scripted model."""

import json

from operator_agent.clock import VirtualClock, parse_time
from operator_agent.db import Database
from operator_agent.evals.system import MailSandbox, OrderSandbox
from operator_agent.executor import Executor
from operator_agent.model import ScriptedModel
from operator_agent.registry.store import SEEDS, get, import_folder
from operator_agent.runtime import Operator
from operator_agent.services import Services

NOW = "2026-12-21T09:00:00Z"


def loaded(path):
    database = Database(path / "op.sqlite")
    with database.write() as db:
        assert all(p.ok for p in import_folder(db, SEEDS, at=NOW))
        for company in ("acme", "zenith"):
            db.execute("INSERT INTO directory VALUES (?,?,?)", (company, json.dumps(
                {"name": company, "backlog": f"{company} integrations", "people": [{"id": f"{company}/ann", "role": "CTO"}]}), "test"))
    return database


def system(path, answers, cost=0.0):
    database, model, clock = loaded(path), ScriptedModel(answers, cost), VirtualClock(parse_time(NOW))
    return Executor(database, model, clock), model, clock


def rows(database, sql, *args):
    with database.read() as db:
        return [dict(r) for r in db.execute(sql, args)]


def traces(database, outcome):
    return [{**r, **json.loads(r["body"])} for r in rows(database, "SELECT * FROM traces WHERE outcome = ? ORDER BY id", outcome)]


def nothing(reason="nothing to do"):
    return {"actions": [], "reason": reason}


SIGNED = "\n\nOperator agent for Selam's delivery harness"
PILOT = "The pilot is {} USD for one accepted change."


class Killed(BaseException):
    pass


class At:
    """Does something at a named point, once."""

    def __init__(self, point, do):
        self.name, self.do = point, do

    def point(self, name, **_):
        if name == self.name and self.do:
            do, self.do = self.do, None
            do()


def write(tool, text, **args):
    return {"reason": "r", "actions": [{"tool": tool, "args": {"text": text, "claims": [], **args}}]}


class World:
    """The system over one folder, with sandboxes that outlive a restart."""

    def __init__(self, path, answers, off=()):
        self.off = frozenset(off)
        self.database, self.clock = loaded(path), VirtualClock(parse_time(NOW))
        self.mail, self.orders, self.model = MailSandbox(self.clock), OrderSandbox(self.clock), ScriptedModel(answers)
        with self.database.write() as db:
            for person in ("acme/ann", "zenith/ann"):
                db.execute("INSERT INTO pipeline (person, company, product, stage, updated_at) VALUES (?,?,'delivery-harness','in_conversation',?)",
                           (person, person.split("/")[0], NOW))
        self.start()

    def start(self, hooks=None):
        self.op = Operator(self.database, self.model, self.clock, Services(self.mail, self.orders), hooks=hooks, guards_off=self.off)
        self.op.recover()

    def reply(self, key="r1", person="acme/ann", text="How much?"):
        self.op.ingest({"type": "reply", "prospect": person, "text": text, "key": key})
        self.op.work()

    def change(self, key="c", status=None, **amounts):
        with self.database.read() as db:
            old = get(db, "product", "delivery-harness")
        entry = {k: v for k, v in old.items() if k not in ("version", "ref", "effective_at", "source_ref")}
        entry["prices"] = [{**p, "amount": amounts.get(p["purpose"], p["amount"])} for p in entry["prices"]]
        entry["status"] = status or entry["status"]
        self.op.ingest({"type": "owner_change", "key": f"{key}{old['version']}", "channel": "console", "change": {"kind": "product", "entry": entry}})

    def decide(self, choice="approve", **more):
        [a] = self.waiting()
        self.op.ingest({"type": "owner_decision", "approval": a["id"], "decision": choice, "channel": "console", "key": f"d{a['id']}{choice}", **more})
        self.op.work()

    def waiting(self):
        return rows(self.database, "SELECT * FROM approvals WHERE status = 'waiting'")

    def outbox(self):
        return rows(self.database, "SELECT * FROM outbox ORDER BY id")

    def texts(self):
        return [m["text"].removesuffix(SIGNED) for m in self.mail.sent]


LEAD = {"actions": [], "reason": "noted"}  # the lead wakes on every owner change
