"""The tool map: which tool of a world does what our services port needs. It is a file, so another world needs no code."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

PATH = Path(__file__).resolve().parents[2] / "connections" / "simhours.yaml"
OPERATIONS = ("directory.list", "mail.send", "mail.find", "calendar.free", "calendar.send", "calendar.find", "orders.send", "orders.find", "orders.status",
              "pipeline.put", "approvals.put", "people.question", "people.report", "people.notice", "people.pilot_order", "people.find")
MAY = ("approvals.status", "posts.send", "posts.find")  # a world may lack these, and nothing waits for them
LOCAL_OK = {"directory.list", "mail.find", "calendar.find", "orders.find", "orders.status", "approvals.put", "people.find", "people.report", "people.notice"}
KEYS = {"tool", "args", "id", "list", "fields", "values", "where", "refused", "repeat_safe", "only", "said", "next", "refused_when",
        "before", "kinds", "join", "take", "times", "per", "rank", "reasons", "decided", "most", "every", "harmless", "instead", "asks", "limit", "once", "skip"}
SMALL = {"tool", "args", "when", "each", "values", "refused", "refused_when", "most", "once"}  # what a call in `before` may have
FOUND = {"tool", "args", "list", "where", "value", "take"}
SENDS = {"mail": ("mail.send",), "calendar": ("calendar.send",), "orders": ("orders.send",), "people": ("people.question", "people.report", "people.notice", "people.pilot_order"), "posts": ("posts.send",)}
NEEDS = {"reply": {"address", "text"}, "owner_says": {"text"}, "owner_decision": {"decision"}, "people_answer": {"text"}, "order_update": {"order", "state"}, "owner_sets": {"text"}, "ignore": set()}
CONSOLE = {"owner_says", "owner_sets", "owner_decision", "order_update"}  # these come from the owner, because the map says that their kind does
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
    out = {ours: v for ours, path in op.get("fields", {}).items() if (v := pick(body, path)) is not None}
    for field, pattern in op.get("take", {}).items():
        if field in out:
            out[field] = part(pattern, out[field])
    return translate(op, {k: v for k, v in out.items() if v is not None})


def shape(body: Any, deep: int = 2) -> str:
    """The names of the fields, without what stands in them."""
    if not isinstance(body, dict):
        return type(body).__name__
    return "{" + ", ".join(f"{k}: {shape(v, deep - 1)}" if isinstance(v, dict) and deep > 1 else str(k) for k, v in body.items()) + "}"


def part(pattern: str, value: Any) -> str | None:
    """The part of a value that a pattern marks with its first group. None when the value looks different."""
    found = re.search(pattern, str(value))
    return found[1] if found else None


def at(times: dict[str, Any], begun: datetime, code: Any) -> datetime | None:
    """The time behind a code such as "day 3, 10:00". The day is counted from the start of the run."""
    found = re.search(times["pattern"], str(code))
    if not found:
        return None
    day = begun.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=int(found["day"]) - times.get("first_day", 0))
    return day + timedelta(hours=int(found["hour"]), minutes=int(found["minute"]))


def cut(op: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Keep a field within the length they take."""
    most = op.get("most", {})
    return {k: v[:most[k] - 1] + "\u2026" if k in most and isinstance(v, str) and len(v) > most[k] else v for k, v in args.items()}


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

    def pattern(where: str, text: Any, *groups: str) -> None:
        try:
            has = re.compile(text)
        except (re.error, TypeError):
            out.append(f"{where}: is no pattern")
            return
        if missing := [g for g in groups if g not in has.groupindex] if groups else [] if has.groups else ["a group"]:
            out.append(f"{where}: the pattern lacks {', '.join(missing)}")

    def small(where: str, calls: Any) -> None:
        for n, b in enumerate(calls or []):
            tool(f"{where} {n + 1}", b)
            out.extend(f"{where} {n + 1}: no such setting {k!r}" for k in sorted(set(b) - SMALL))
            if "$key" not in str(b.get("args")):
                out.append(f"{where} {n + 1}: must send $key, because it is made again together with the main call")

    out += [f"operations: no such operation {n!r}" for n in ops if n not in OPERATIONS + MAY]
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
            small(f"{name}: before", op.get("before"))
            if op.get("before") and not (op.get("repeat_safe") or name.endswith(".put")):
                out.append(f"{name}: with `before` it has to be repeat_safe")
            for kind, other in (op.get("kinds") or {}).items():
                tool(f"{name}: {kind}", other)
            if op.get("join"):
                tool(f"{name}: join", op["join"])
            for where in (op, op.get("join") or {}):
                for field, text in (where.get("take") or {}).items():
                    pattern(f"{name}: take {field}", text)
            if op.get("times"):
                pattern(f"{name}: times", op["times"].get("pattern"), "day", "hour", "minute")
            if op.get("asks"):
                tool(f"{name}: asks", op["asks"])
    for name in MAY:
        if isinstance(ops.get(name), dict):
            out += [f"{name}: no such setting {k!r}" for k in sorted(set(ops[name]) - KEYS)]
            tool(name, ops[name])
    for name, f in (m.get("found") or {}).items():
        tool(f"found: {name}", f)
        out += [f"found: {name}: no such setting {k!r}" for k in sorted(set(f) - FOUND)] + ([] if "value" in f else [f"found: {name}: has no 'value'"])
        if f.get("take"):
            pattern(f"found: {name}", f["take"])
    if pages := m.get("pages"):
        for name in ("list", "read"):
            tool(f"pages: {name}", pages.get(name) or {})
        if e := pages.get("evidence"):
            pattern("pages: evidence", e.get("line"), "id", "claim")
    if ops.get("calendar.free") and "slot" not in (ops["calendar.free"].get("fields") or {}):
        out.append("calendar.free: fields has no slot")
    for service, sends in SENDS.items():
        if not isinstance(ops.get(f"{service}.find"), dict):  # then a lost answer can only be settled by sending the same key again
            for s in sends:
                if isinstance(ops.get(s), dict) and not ops[s].get("harmless") and not (ops[s].get("repeat_safe") and "$key" in str(ops[s].get("args"))):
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
        out += [f"events: {kind}: has no {f!r}" for f in sorted(NEEDS[e["type"]] - has - ({"address"} if "their_person" in has else set()))]
        small(f"events: {kind}: then", e.get("then"))
        if e["type"] == "owner_decision" and not has & {"approval", "their_approval"}:
            out.append(f"events: {kind}: does not say which approval")
        out += [f"events: {kind}: {f!r} is set by us" for f in sorted(has & {"type", "channel", "key", "at"})]
    out += [f"rules: {r.get('id') if isinstance(r, dict) else r!r}: needs id, text and check" for r in m.get("rules") or [] if not isinstance(r, dict) or {"id", "text", "check"} - set(r)]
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
