"""What the owner wrote on pages in the world: the brief, the rules and the proofs.

The importer reads the words. What stands there line by line, one proof on each line, code takes over by itself.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from .mapping import pick
from .services import Door

NO_MORE = "We claim nothing beyond this."


def fetch(door: Door) -> dict[str, dict[str, str]]:
    """Every page by its id. Empty when the world has none."""
    m = door.map.get("pages")
    if not m:
        return {}
    how, out = m["list"], {}
    for row in pick(door.call(how, {}), how.get("list") or ".") or []:
        id = str(pick(row, how["id"]))
        text = pick(door.call(m["read"], {"id": id}), m["read"]["text"])
        out[id] = {"title": str(pick(row, how.get("title")) or id), "updated": str(pick(row, how.get("updated")) or ""), "text": str(text or "")}
    return out


def words(pages: dict[str, dict[str, str]]) -> str:
    return "\n\n".join(f"# {p['title']}\n{p['text']}" for _, p in sorted(pages.items()))


def _proofs(door: Door, pages: dict[str, dict[str, str]]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """The evidence entries a page lists, and what it says we must not claim."""
    how = (door.map.get("pages") or {}).get("evidence")
    page = pages.get(how["page"]) if how else None
    if not page:
        return [], []
    proofs, day = [], page["updated"][:10] if re.match(r"\d{4}-\d\d-\d\d", page["updated"]) else door.begun.date().isoformat()
    for line in page["text"].splitlines():
        if found := re.search(how["line"], line):
            claim, limit = found["claim"].strip(), NO_MORE
            if (cut := how.get("limits")) and (stated := re.search(cut, claim)):
                claim, limit = claim[:stated.start()].strip(), stated[1].strip()
            proofs.append({"id": found["id"], "claim": claim, "file": f"{how['page']}#{found['id']}", "measured": "as the owner's page states it", "measured_at": day, "limits": limit})
    never = [{"id": f"never-{n}", "text": f"We do not offer {found[1].strip().rstrip('.')}."} for n, found in enumerate(re.finditer(how["never"], page["text"]), 1)] if how.get("never") else []
    return proofs, never


def add_to(door: Door, pages: dict[str, dict[str, str]], products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The product entries that change: with the proofs of the page, and with the fields this world wants in an order."""
    proofs, never = _proofs(door, pages)
    fields, out = door.map.get("order_fields") or {}, []
    for old in products:
        new = deepcopy(old)
        for name, items in (("evidence", proofs), ("does_not", never)):
            ids = {i["id"] for i in items}
            new[name] = [x for x in new[name] if x["id"] not in ids] + items
        if "fields" in new["channel"]:
            new["channel"]["fields"] |= fields
        if new != old:
            new["lineage"] = {"changed_by": "owner", "why": "From the owner's pages."}
            out.append(new)
    return out
