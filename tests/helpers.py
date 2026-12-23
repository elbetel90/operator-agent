"""A loaded system for the tests: seeds imported, two companies in the directory, a scripted model."""

import json

from operator_agent.clock import VirtualClock, parse_time
from operator_agent.db import Database
from operator_agent.executor import Executor
from operator_agent.model import ScriptedModel
from operator_agent.registry.store import SEEDS, import_folder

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
