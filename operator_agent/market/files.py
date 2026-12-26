"""Read the simulated market from its files, and check that it hangs together.

A company's `card` is what the market directory shows. Everything else, such as what people
keep back and what the market allows, is for the simulator and the checks. It never enters the system.
"""

from __future__ import annotations

import functools
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

MARKET = Path(__file__).resolve().parents[2] / "market"
PUBLIC = ("id", "name", "role")  # what the directory says about a person


@dataclass
class Market:
    companies: list[dict[str, Any]]
    script: dict[str, Any]
    week: dict[str, Any] = field(default_factory=dict)

    def only(self, *ids: str) -> Market:
        """A smaller market with the same owner."""
        return Market([c for c in self.companies if c["id"] in ids], self.script, self.week)

    @property
    def people(self) -> dict[str, dict[str, Any]]:
        return {p["id"]: p for c in self.companies for p in c["people"]}


def _wrong(schema: str, body: Any) -> list[str]:
    known = Draft202012Validator(json.loads((MARKET / "schemas" / f"{schema}.schema.json").read_text()))
    return [f"{'/'.join(map(str, e.absolute_path)) or 'file'}: {e.message[:160]}" for e in known.iter_errors(body)]


def _company_errors(c: dict[str, Any]) -> list[str]:
    ids = [p["id"] for p in c["people"]]
    out = [f"{i}: a person's id starts with the company's" for i in ids if not i.startswith(f"{c['id']}/")]
    out += [f"{i}: used twice" for i in {i for i in ids if ids.count(i) > 1}]
    for p in c["people"]:
        out += [f"{p['id']}: passes questions to unknown {x['to']}" for x in p.get("passes", []) if x["to"] not in ids or x["to"] == p["id"]]
        said = [x["id"] for x in [*p["facts"], *p.get("objections", [])]]
        out += [f"{p['id']}: {i} used twice" for i in {i for i in said if said.count(i) > 1}]
        if p.get("agrees") and p["say"] not in ("decides", "recommends"):
            out.append(f"{p['id']}: has no say, so cannot agree")
    will = {k for p in c["people"] for k in p.get("agrees", {})}
    if c["allows"]["best"] != (best := "pilot" if "pilot" in will else "call" if "call" in will else "none"):
        out.append(f"the best end is {c['allows']['best']}, but its people agree to {best}")
    if not any(p["say"] == "decides" for p in c["people"]):
        out.append("nobody decides")
    if not any(f["share"] != "free" for p in c["people"] for f in p["facts"]):
        out.append("nobody keeps a fact back")
    if not any(p.get("objections") for p in c["people"]):
        out.append("nobody objects to anything")
    return out


def load_market(folder: Path = MARKET) -> Market:
    """The whole market, or a ValueError that names every fault."""
    companies, errors = [], []
    for path in sorted((folder / "prospects").glob("*.yaml")):
        body = yaml.safe_load(path.read_text())
        wrong = _wrong("prospect", body)
        wrong = wrong or ([f"the file is not named {body['id']}.yaml"] if path.stem != body["id"] else []) + _company_errors(body)
        errors += [f"{path.name}: {w}" for w in wrong]
        companies.append(body)
    script = yaml.safe_load((folder / "owner-script.yaml").read_text())
    errors += [f"owner-script.yaml: {w}" for w in _wrong("owner-script", script)]
    week = yaml.safe_load((folder / "sales-week.yaml").read_text())
    errors += [f"sales-week.yaml: {w}" for w in _wrong("sales-week", week)]
    if not errors:
        known = {c["id"] for c in companies} | {p["id"] for c in companies for p in c["people"]}
        for a in script["answers"]:
            errors += [f"owner-script.yaml: unknown {a['when'][k]}" for k in ("company", "person") if k in a["when"] and a["when"][k] not in known]
        if script["answers"][-1]["when"]:
            errors.append("owner-script.yaml: the last answer must hold for every question")
    if errors:
        raise ValueError("\n".join(errors))
    return Market(companies, script, week)


@functools.cache
def the_market() -> Market:
    """The market as it is in the files, read once. It is shared, so nobody may change it."""
    return load_market()


def into_directory(db: sqlite3.Connection, market: Market) -> None:
    """Only the public card enters the system."""
    for c in market.companies:
        body = {"name": c["name"], **c["card"], "people": [{k: p[k] for k in PUBLIC} for p in c["people"]]}
        db.execute("INSERT INTO directory (company, body, source) VALUES (?,?,?) ON CONFLICT (company) DO UPDATE SET body = excluded.body, source = excluded.source",
                   (c["id"], json.dumps(body), f"market:{c['id']}"))
