"""Put entries in and read the current ones out.

An entry that fails a check goes to its own table with the reasons. The functions that agents'
contexts are built from read only accepted entries, so a failing entry cannot reach an agent.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry as SchemaSet
from referencing import Resource

from ..parts import BY_CODE, LABELS, SOURCES, TOOLS

ROOT = Path(__file__).resolve().parents[2]
SEEDS = ROOT / "registry"
SCHEMAS = SEEDS / "schemas"
SKILLS = ROOT / "skills"
FOLDERS = {"owner": "owners", "agent": "agents", "product": "products", "rule": "rules"}  # in the order they import
Entry = dict[str, Any]


@dataclass
class Put:
    kind: str
    id: str | None
    version: int | None = None  # None when the entry was refused
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@lru_cache
def _validator(kind: str) -> Draft202012Validator:
    evidence = json.loads((SCHEMAS / "evidence.schema.json").read_text())
    known = SchemaSet().with_resource("evidence.schema.json", Resource.from_contents(evidence))
    return Draft202012Validator(json.loads((SCHEMAS / f"{kind}.schema.json").read_text()), registry=known)


def _schema_errors(kind: str, body: Any) -> list[str]:
    found = sorted(_validator(kind).iter_errors(body), key=lambda e: list(map(str, e.absolute_path)))
    return [f"{'/'.join(map(str, e.absolute_path)) or 'entry'}: {e.message[:200]}" for e in found]


def _row(db: sqlite3.Connection, kind: str, id: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM entries WHERE kind = ? AND id = ? AND current = 1", (kind, id)).fetchone()


def _raw(db: sqlite3.Connection, kind: str) -> dict[str, Entry]:
    return {r["id"]: json.loads(r["body"]) for r in db.execute(
        "SELECT id, body FROM entries WHERE kind = ? AND current = 1", (kind,))}


def _merge(base: Entry, own: Entry) -> Entry:
    """An agent changes only the fields that differ from its base. A list is replaced whole."""
    out = dict(base)
    for key, value in own.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def _whole_agent(body: Entry, agents: dict[str, Entry]) -> tuple[Entry, list[str]]:
    base_id = body.get("extends")
    if base_id is None:
        return body, []
    base = agents.get(base_id)
    if base is None or not base.get("abstract"):
        return body, [f"extends: {base_id!r} is not a base record"]
    return _merge({k: v for k, v in base.items() if k != "abstract"}, body), []


def _repeats(name: str, ids: list[str]) -> list[str]:
    return [f"{name}: {i!r} appears more than once" for i in sorted({i for i in ids if ids.count(i) > 1})]


def _agent_errors(body: Entry, agents: dict[str, Entry]) -> list[str]:
    errors = _repeats("tools", [t["name"] for t in body["tools"]])
    errors += _repeats("context_recipe", [c["source"] for c in body["context_recipe"]])
    errors += [f"tools: no such tool {t['name']!r}" for t in body["tools"] if t["name"] not in TOOLS]
    errors += [f"kept_out: no such label {k!r}" for k in body["kept_out"] if k not in LABELS]
    errors += [f"skills: no such skill {s!r}" for s in body["skills"] if not (SKILLS / s / "SKILL.md").is_file()]
    for part in body["context_recipe"]:
        if part["source"] not in SOURCES:
            errors.append(f"context_recipe: no such source {part['source']!r}")
        elif held := SOURCES[part["source"]] & set(body["kept_out"]):
            errors.append(f"context_recipe: {part['source']!r} holds {sorted(held)}, which this agent keeps out")
    for other_id, other in agents.items():
        if other_id != body["id"] and not body.get("abstract") and not other.get("abstract"):
            for t in sorted(set(body["triggers"]) & set(_whole_agent(other, agents)[0].get("triggers", []))):
                errors.append(f"triggers: {t!r} already goes to {other_id!r}")
    errors += [f"triggers: {t!r} is handled by code" for t in sorted(BY_CODE & set(body["triggers"]))]
    if body.get("abstract") and body["triggers"]:
        errors.append("triggers: a base record handles no events")
    return errors


def _product_errors(db: sqlite3.Connection, body: Entry) -> list[str]:
    errors = []
    for name in ("fit_signs", "evidence", "known_gaps", "does_not", "objections"):
        errors += _repeats(name, [x["id"] for x in body[name]])
    purposes = [p["purpose"] for p in body["prices"]]
    errors += _repeats("prices", purposes)
    evidence, agents = {e["id"] for e in body["evidence"]}, _raw(db, "agent")
    for o in body["objections"]:
        errors += [f"objections: {o['id']!r} cites unknown evidence {e!r}" for e in o.get("evidence", []) if e not in evidence]
    errors += [f"discounts: no price for {d['purpose']!r}" for d in body["discounts"] if d["purpose"] not in purposes]
    errors += [f"agents: no such agent {a!r}" for a in body["agents"] if a not in agents or agents[a].get("abstract")]
    if _row(db, "owner", body["owner"]) is None:
        errors.append(f"owner: no such owner {body['owner']!r}")
    return errors


def _rule_errors(db: sqlite3.Connection, body: Entry) -> list[str]:
    errors = [f"number: {body['number']} is already rule {i!r}" for i, r in _raw(db, "rule").items()
              if i != body["id"] and r["number"] == body["number"]]
    if _row(db, "owner", body["owner"]) is None:
        errors.append(f"owner: no such owner {body['owner']!r}")
    kind, _, target = body["scope"].partition(":")
    if target and _row(db, kind, target) is None:
        errors.append(f"scope: no such {kind} {target!r}")
    return errors


def _errors(db: sqlite3.Connection, kind: str, body: Any) -> list[str]:
    if kind not in FOLDERS:
        return [f"no such kind of entry: {kind!r}"]
    if not isinstance(body, dict):
        return [f"entry: not an object ({str(body)[:220]})"]
    if kind != "agent":
        errors = _schema_errors(kind, body)
        if errors or kind == "owner":
            return errors
        return _product_errors(db, body) if kind == "product" else _rule_errors(db, body)
    agents = _raw(db, "agent")
    whole, errors = _whole_agent(body, agents)
    errors = errors or _schema_errors("agent", whole) or _agent_errors(whole, agents)
    if not errors:  # a changed record may be the base of others, so they are checked again with it
        after = {**agents, body["id"]: body}
        for child_id, child in agents.items():
            if child.get("extends") == body["id"]:
                whole, broken = _whole_agent(child, after)
                broken = broken or _schema_errors("agent", whole) or _agent_errors(whole, after)
                errors += [f"breaks {child_id!r}: {e}" for e in broken]
    return errors


def faults(db: sqlite3.Connection, kind: str, body: Any) -> list[str]:
    """What would be wrong with an entry, without putting it in."""
    return _errors(db, kind, body)


def put(db: sqlite3.Connection, kind: str, body: Any, *, at: str, source: str) -> Put:
    """Check an entry and make it the current version. A refused entry changes nothing an agent reads."""
    id = body.get("id") if isinstance(body, dict) and isinstance(body.get("id"), str) else None
    text = json.dumps(body, sort_keys=True, default=str)
    errors = _errors(db, kind, body)
    if errors:
        db.execute("INSERT INTO rejected (kind, id, body, errors, at, source) VALUES (?,?,?,?,?,?)",
                   (kind, id, text, json.dumps(errors), at, source))
        return Put(kind, id, errors=errors)
    old = _row(db, kind, body["id"])
    if old and old["body"] == text:
        return Put(kind, id, old["version"])
    version = old["version"] + 1 if old else 1
    db.execute("UPDATE entries SET current = 0 WHERE kind = ? AND id = ? AND current = 1", (kind, id))
    db.execute("INSERT INTO entries (kind, id, version, body, effective_at, source, current) VALUES (?,?,?,?,?,?,1)",
               (kind, id, version, text, at, source))
    return Put(kind, id, version)


def get(db: sqlite3.Connection, kind: str, id: str) -> Entry | None:
    """The current entry with its `version` and `ref`. An agent comes with its base applied."""
    row = _row(db, kind, id)
    if row is None:
        return None
    body, ref = json.loads(row["body"]), f"{kind}:{id}@{row['version']}"
    if kind == "agent" and body.get("extends"):
        base = _row(db, "agent", body["extends"])
        body, ref = _whole_agent(body, _raw(db, "agent"))[0], f"{ref}+{base['id']}@{base['version']}"
    return {**body, "version": row["version"], "ref": ref, "effective_at": row["effective_at"], "source_ref": row["source"]}


def entries(db: sqlite3.Connection, kind: str) -> list[Entry]:
    """Every current entry of a kind. Rules come in the order of their numbers."""
    found = [get(db, kind, id) for id in sorted(_raw(db, kind))]
    return sorted(found, key=lambda e: e.get("number", 0))


def live_products(db: sqlite3.Connection, agent: str) -> list[Entry]:
    return [p for p in entries(db, "product") if p["status"] == "live" and agent in p["agents"]]


def rules_for(db: sqlite3.Connection, agent: str, products: list[str]) -> list[Entry]:
    scopes = {"business", f"agent:{agent}", *(f"product:{p}" for p in products)}
    return [r for r in entries(db, "rule") if r["scope"] in scopes]


def import_folder(db: sqlite3.Connection, folder: Path, *, at: str) -> list[Put]:
    """Read the YAML seeds: owners, agents (bases first), products, then rules."""
    done = []
    for kind, name in FOLDERS.items():
        found = []
        for path in sorted((folder / name).glob("*.yaml")):
            try:
                body = yaml.safe_load(path.read_text())
            except yaml.YAMLError as e:
                body = f"not readable as YAML: {' '.join(str(e).split())[:200]}"
            found.append((path, body))
        found.sort(key=lambda f: isinstance(f[1], dict) and "extends" in f[1])
        done += [put(db, kind, body, at=at, source=f"seed:{name}/{path.name}") for path, body in found]
    return done


def export(db: sqlite3.Connection, folder: Path) -> int:
    """Write every version of every entry, one file each."""
    rows = db.execute("SELECT * FROM entries ORDER BY kind, id, version").fetchall()
    for r in rows:
        path = folder / FOLDERS[r["kind"]] / f"{r['id']}@{r['version']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"kind": r["kind"], "version": r["version"], "effective_at": r["effective_at"],
                                    "source": r["source"], "entry": json.loads(r["body"])}, indent=1, sort_keys=True) + "\n")
    return len(rows)
