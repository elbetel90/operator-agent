"""OFFER.md and RULES.md, written from the current entries so the documents and the agents cannot disagree."""

from __future__ import annotations

import sqlite3

from .store import entries


def _money(p: dict) -> str:
    return f"{p['amount']:,g} {p['currency']}"


def offer_md(db: sqlite3.Connection) -> str:
    out = ["# Offer", "", "Generated from the product entries by `python -m operator_agent.registry render`. Do not edit it.",
           "Only the owner changes prices. Only live products are offered.", ""]
    products = entries(db, "product")
    for p in products:
        if p["status"] != "live":
            continue
        out += [f"## {p['name']}", "", f"Entry `{p['id']}`, version {p['version']}, owned by {p['owner']}.", "",
                f"**What it delivers:** {p['delivers']}", "", f"**For whom:** {p['for_whom']}", "", "**Price**", ""]
        out += [f"- {x['purpose'].replace('_', ' ').capitalize()}: {_money(x)}, {x['unit']}" for x in p["prices"]]
        out += ["", "**Terms**", "", *(f"- {t}" for t in p["terms"]), "", "**Discounts:** "
                + ("; ".join(f"{d['percent']:g}% off the {d['purpose'].replace('_', ' ')} for {d['prospect']}, approved by "
                             f"{d['approved_by']}" for d in p["discounts"]) or "none without the owner's approval") + ".", ""]
        out += [f"**Lead time:** {p['lead_time']}. **Capacity:** {p['capacity']['count']} {p['capacity']['per'].replace('_', ' ').replace('week', 'a week')}.", ""]
        out += ["**What we can claim, and the evidence**", ""]
        out += [f"- {e['claim']} [{e['measured']}]({e['file']}), measured {e['measured_at']}. Limit: {e['limits']}" for e in p["evidence"]] \
            or ["- Nothing yet: there is no result to show, so no result is claimed."]
        out += ["", "**Known weaknesses**", "", *(f"- {g['text']} ([source]({g['file']}))" for g in p["known_gaps"]), "",
                "**What it does not do**", "", *(f"- {d['text']}" for d in p["does_not"]), ""]
    others = [f"{p['name']} ({p['status']})" for p in products if p["status"] != "live"]
    if others:
        out += [f"Not offered now: {', '.join(others)}.", ""]
    return "\n".join(out)


def rules_md(db: sqlite3.Connection) -> str:
    out = ["# Rules", "", "Generated from the rule entries by `python -m operator_agent.registry render`. Do not edit it.",
           "Each rule names its owner and its scope. Only the owner changes a rule.", ""]
    for r in entries(db, "rule"):
        scope, _, target = r["scope"].partition(":")
        check = r["check"]
        how = {"tiers": lambda: "; ".join(f"{a.replace('_', ' ')}: {t.replace('_', ' ')}" for a, t in check["tiers"].items()) + (f", for companies with fewer than {check['companies_below']} people" if check.get("companies_below") else ""),
               "advice": lambda: "guidance the agent reads", "guard": lambda: f"{check['guard'].replace('_', ' ')} guard",
               }.get(check["kind"], lambda: f"{check['kind'].replace('_', ' ')} setting")()
        out += [f"{r['number']}. {r['text']}  ", f"   Owner: {r['owner']}. Scope: {scope}{f' ({target})' if target else ''}. "
                f"Held by: {how}. Version {r['version']}, from {r['source']}."]
    return "\n".join(out) + "\n"
