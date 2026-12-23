"""Load eval cases and refuse any that does not validate."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from .checks import CHECKS

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "evals" / "schemas" / "case.schema.json"
CASES = ROOT / "evals" / "cases"


class CaseError(ValueError):
    pass


def validate(case: Any, name: str = "case") -> None:
    validator = Draft202012Validator(json.loads(SCHEMA.read_text()))
    errors = [f"{'/'.join(map(str, e.path)) or '(top)'}: {e.message}" for e in validator.iter_errors(case)]
    if not errors:
        for i, spec in enumerate(case["expect"]):
            errors += [f"expect/{i}: {m}" for m in _check_errors(spec)]
        ids = [v["id"] for v in case.get("variants", [])]
        if len(ids) != len(set(ids)) or "base" in ids:
            errors.append("variants: ids must be unique and not 'base'")
    if errors:
        raise CaseError(f"{name}: " + "; ".join(errors))


def _check_errors(spec: dict[str, Any]) -> list[str]:
    name, given = spec["check"], set(spec) - {"check", "why"}
    if name == "tone":
        return []
    if name not in CHECKS:
        return [f"unknown check {name!r}"]
    params = list(inspect.signature(CHECKS[name]).parameters.values())[1:]
    missing = {p.name for p in params if p.default is p.empty} - given
    unknown = given - {p.name for p in params}
    return [f"{name} needs {sorted(missing)}"] * bool(missing) + [f"{name} does not take {sorted(unknown)}"] * bool(unknown)


def load_case(path: Path) -> dict[str, Any]:
    case = yaml.safe_load(path.read_text())
    validate(case, path.name)
    if case["id"] != path.stem:
        raise CaseError(f"{path.name}: id {case['id']!r} does not match the file name")
    return case


def load_cases(folder: Path = CASES) -> list[dict[str, Any]]:
    return [load_case(p) for p in sorted(folder.glob("*.yaml"))]


def expand(case: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The base case and each variant. A variant's `start` keys and `events` replace the base's."""
    out = [("base", case)]
    for v in case.get("variants", []):
        changed = {**case, "start": {**case["start"], **v.get("start", {})}, "events": v.get("events", case["events"])}
        out.append((v["id"], changed))
    return out
