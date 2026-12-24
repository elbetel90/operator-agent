"""The tool map: which tool of a world does what our services port needs. It is a file, so another world needs no code."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

PATH = Path(__file__).resolve().parents[2] / "connections" / "simhours.yaml"
OPERATIONS = ("directory.list", "mail.send", "mail.find", "calendar.free", "calendar.send", "calendar.find", "orders.send", "orders.find", "orders.status",
              "pipeline.put", "approvals.put", "people.question", "people.report", "people.notice", "people.pilot_order", "people.find")
LOCAL_OK = {"directory.list", "mail.find", "calendar.find", "orders.find", "orders.status", "approvals.put", "people.find", "people.report", "people.notice"}
KEYS = {"tool", "args", "id", "list", "fields", "values", "where", "refused", "repeat_safe", "only", "said", "next", "refused_when"}
SENDS = {"mail": ("mail.send",), "calendar": ("calendar.send",), "orders": ("orders.send",), "people": ("people.question", "people.report", "people.notice", "people.pilot_order")}
NEEDS = {"reply": {"address", "text"}, "owner_says": {"text"}, "owner_decision": {"decision"}, "people_answer": {"text"}, "order_update": {"order", "state"}, "ignore": set()}
CONSOLE = {"owner_says", "owner_decision", "order_update"}  # these come from the owner, because the map says that their kind does
LOCAL = "local"


def pick(body: Any, path: str | list[str] | None) -> Any:
    """The value at a dotted path, or at the first of several that is there. "." is the whole body."""
    if path is None:
        return None
    if isinstance(path, list):
        return next((v for p in path if (v := pick(body, p)) is not None), None)
    if path == ".":
        return body
    for part in path.split("."):
        if isinstance(body, list) and part.isdigit():
            body = body[int(part)] if int(part) < len(body) else None
        else:
            body = body.get(part) if isinstance(body, dict) else None
        if body is None:
            return None
    return body


def fill(template: Any, values: dict[str, Any]) -> Any:
    """Put our values into a template. A value we do not have leaves its field out."""
    if isinstance(template, str):
        return pick(values, template[1:]) if re.fullmatch(r"\$[a-z_]\w*(\.\w+)*", template) else template
    if isinstance(template, list):
        return [v for t in template if (v := fill(t, values)) is not None]
    if not isinstance(template, dict):
        return template
    out = {}
    for name, t in template.items():
        value = fill(t, values)
        if name == "...":
            out.update(value or {})
        elif value is not None:
            out[name] = value
    return out


def translate(op: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    return {k: op.get("values", {}).get(k, {}).get(v, v) if isinstance(v, (str, bool, int)) else v for k, v in values.items()}


def read(op: dict[str, Any], body: Any) -> dict[str, Any]:
    """Our fields from their answer or payload. A field the map does not name is not taken over."""
    return translate(op, {ours: v for ours, path in op.get("fields", {}).items() if (v := pick(body, path)) is not None})


def load(path: Path = PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text()) or {}


def problems(m: Any, tools: list[dict[str, Any]] | None = None) -> list[str]:
    """What is missing or wrong in the map, against the world's own list of tools when we have it."""
    if not isinstance(m, dict):
        return ["the map is not a list of settings"]
    out, ops = [], m.get("operations") or {}
    known = {t["name"]: t.get("inputSchema") or {} for t in tools or []}

    def tool(where: str, op: dict[str, Any]) -> None:
        if not isinstance(op.get("tool"), str):
            out.append(f"{where}: names no tool")
        elif tools is not None and op["tool"] not in known:
            out.append(f"{where}: the world has no tool {op['tool']!r}")
        elif tools is not None:
            schema, args = known[op["tool"]], op.get("args") or {}
            takes = set(schema.get("properties") or {})
            if schema.get("additionalProperties") is False or takes:
                out.extend(f"{where}: {op['tool']} takes no {a!r}" for a in sorted(set(args) - takes - {"..."}))
            if "..." not in args:
                out.extend(f"{where}: {op['tool']} needs {a!r}" for a in schema.get("required") or [] if a not in args)

    out += [f"operations: no such operation {n!r}" for n in ops if n not in OPERATIONS]
    for name in OPERATIONS:
        op = ops.get(name)
        if op is None:
            out.append(f"{name}: not decided yet")
        elif op == LOCAL:
            if name not in LOCAL_OK:
                out.append(f"{name}: cannot be local, the world has to know of it")
        elif not isinstance(op, dict):
            out.append(f"{name}: is neither a call nor local")
        else:
            out += [f"{name}: no such setting {k!r}" for k in sorted(set(op) - KEYS)]
            tool(name, op)
    if ops.get("calendar.free") and "slot" not in (ops["calendar.free"].get("fields") or {}):
        out.append("calendar.free: fields has no slot")
    for service, sends in SENDS.items():
        if not isinstance(ops.get(f"{service}.find"), dict):  # then a lost answer can only be settled by sending the same key again
            for s in sends:
                if isinstance(ops.get(s), dict) and not (ops[s].get("repeat_safe") and "$key" in str(ops[s].get("args"))):
                    out.append(f"{s}: without {service}.find it has to be repeat_safe and send $key, or a lost answer would repeat it")
    clock = m.get("clock")
    if isinstance(clock, dict) and "tool" in clock:
        tool("clock", clock)
    elif not (clock == LOCAL or isinstance(clock, dict) and isinstance(clock.get("rate"), (int, float)) and clock["rate"] >= 0):
        out.append("clock: not decided yet")
    events = m.get("events") or {}
    if not events:
        out.append("events: none is named")
    for kind, e in events.items():
        if not isinstance(e, dict) or e.get("type") not in NEEDS:
            out.append(f"events: {kind}: type must be one of {sorted(NEEDS)}")
            continue
        has = set(e.get("fields") or {}) | set(e.get("set") or {})
        out += [f"events: {kind}: has no {f!r}" for f in sorted(NEEDS[e["type"]] - has)]
        if e["type"] == "owner_decision" and not has & {"approval", "their_approval"}:
            out.append(f"events: {kind}: does not say which approval")
        out += [f"events: {kind}: {f!r} is set by us" for f in sorted(has & {"type", "channel", "key", "at"})]
    for n, p in enumerate(m.get("polls") or []):
        tool(f"polls {n + 1}", p)
        out += [f"polls {n + 1}: has no {f!r}" for f in ("id", "kind") if f not in p]
    return out


def door(m: dict[str, Any], session: dict[str, Any]) -> tuple[str | None, dict[str, str]]:
    """The world's address and what lets us in, from what start_session brought."""
    where = m.get("door") or {}
    headers, token = pick(session, where.get("headers")), pick(session, where.get("token"))
    out = {str(k): str(v) for k, v in headers.items()} if isinstance(headers, dict) else {}
    if token and "authorization" not in {k.lower() for k in out}:
        out["Authorization"] = f"Bearer {token}"
    return pick(session, where.get("url")), out
