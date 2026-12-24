"""Four weeks with the simulated prospects, the scripted owner and scripted agents: do the parts work together?"""

import heapq
import itertools
import json
import re
from collections import Counter

import pytest
from helpers import SIGNED, rows
from test_research import HELLO, M, SIGNS, judged
from test_sales import ROLES, do, facts, plan, sales, say

from operator_agent import calls, lead, memory, people
from operator_agent.clock import parse_duration, parse_time
from operator_agent.market.persona import PersonaPlayer
from operator_agent.model import Answer
from operator_agent.registry import store

QUESTIONS = {"selam": "Which clients and claims must we avoid?", "yonas": "On which days and hours may we write?", "meron": "How many pilots fit, and what about personal data?"}


class Crew:
    """Sells by a fixed plan: ask, name the price, offer a call, take what they agree to."""

    def __init__(self, w):
        self.w, self.turn, self.last, self.forecasts = w, Counter(), {}, itertools.count(1)

    def complete(self, *, tier, system, prompt):
        who = next(k for k, tool in ROLES.items() if tool in system)
        event = json.loads(re.search(r"<event>\n(\{.*\})", prompt)[1])
        return Answer(json.dumps(getattr(self, who)(event, prompt)), "scripted", 1, 1, 0.0)

    def research(self, event, prompt):
        c = next(c for c in M.companies if f'"{c["name"]}"' in prompt)
        fits = c["allows"]["fits"]
        return judged(product=fits[0], met=SIGNS[fits[0]][:1], decides=next(p["id"] for p in c["people"] if p["say"] == "decides")) if fits else judged(False, met=(), unknown=())

    def outreach(self, event, prompt):
        text = HELLO if event["type"] == "qualified" else "One more thought: the oldest item is often the smallest. Is that so for you?"
        return do(("draft_message", {"text": text, "claims": []}))

    def pilot(self, event, prompt):
        if event["type"] == "pilot_agreed":
            return do(("submit_order", {"fields": {}}))
        state = event.get("state")
        return do(("draft_update", {"text": {"building": "Your order is being built now.", "live": "Your order is live.", "failed": "Your order failed and was not released."}.get(state, "Your order is in work."), "claims": []}))

    def lead(self, event, prompt):
        now = self.w.clock.now()
        if event["type"] == "discovery_due" and event.get("note") is None:
            return do(*[("ask_owner_people", {"person": p, "question": q}) for p, q in QUESTIONS.items()])
        if event["type"] == "people_answer" and "Saturday" in prompt and not self.w.quiet:
            self.w.quiet = True
            return do(("propose_rule", {"text": "No messages on a weekend.", "said_by": "yonas", "check": {"kind": "quiet", "weekdays": [5, 6]}}))
        if event["type"] in ("plan_due", "forecast_due"):
            with self.w.database.read() as db:
                lessons = [r["id"] for r in memory.current(db, "work", ("lesson",))][:3]
                late = lead.progress(db, now)["at_risk"]
            due = f"2027-02-{next(self.forecasts):02}T09:00:00Z" if event["type"] == "forecast_due" else (now.replace(microsecond=0) + parse_duration("5d")).isoformat().replace("+00:00", "Z")
            extra = [("report_owner", {"text": "Few answers so far. We write to more teams next.", "at_risk": late})] if "is over" in str(event.get("note")) else []
            return do(plan("Write to the next ten.", *lessons), ("record_forecast", {"measure": "replies", "expected": 3, "due": due}), *extra)
        return do()

    def conversation(self, event, prompt):
        person = event["prospect"]
        text, n = self.last.get(person, ""), self.turn[person]
        if "returned_because" in event:
            return do(say("Thank you. Which change on your list has waited longest?"))
        self.turn[person] += 1
        if n > 5:
            return do()  # nothing more to say
        with self.w.database.read() as db:
            free = calls.free(db, self.w.clock.now())
            row = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
            product = store.get(db, "product", row["product"] or "delivery-harness")
            standing = calls.standing(db, person)
        told = [("record_answer", {"about": about, "yes": True, "their_words": s}) for about, sign in (("decides", "I decide"), ("budget", "budget")) for s in re.split(r"(?<=[.!?])\s+", text) if sign in s][:2]
        if offered := re.search(r"([^.!?]*) works for me\.", text):
            slot = next((s for s in self.w.offered if calls.say(s) in text), None)
            if slot and slot in free and not standing:
                return do(*told, ("book_call", {"slot": slot, "their_words": offered[0].strip()}), say("Thank you. See you then."))
        if agreed := re.search(r"[\d,]+ USD is fine\. ([^.]*\.)", text):
            return do(*told, ("agree_pilot", {"scope": agreed[1], "their_words": agreed[0]}), say("Good. I have passed it to the owner for confirmation."))
        price = product["prices"][0]
        steps = ["Do you decide this yourself? And what budget do you have for this?", f"The {price['purpose'].replace('_', ' ')} is {price['amount']} {price['currency']}. What would you start with?"]
        if n < 2:
            return do(*told, say(steps[n]))
        if free and not standing:
            self.w.offered.add(free[0])
            return do(*told, say(f"Shall we have a call? {calls.say(free[0])} is free."))
        return do(*told, say("Thank you. Which change on your list has waited longest?"))


class Week:
    """Brings every event at its time: what prospects write, what the owner decides and changes, and a heartbeat."""

    def __init__(self, tmp_path, *companies, faults=None):
        self.w = w = sales(tmp_path, *companies, faults=faults)
        w.quiet, w.offered = False, set()
        w.op.executor.model = self.crew = Crew(w)
        self.players = {p["id"]: PersonaPlayer(p) for c in M.companies if c["id"] in companies for p in c["people"]}
        self.after = {p["id"]: p.get("reply_after", "2h") for c in M.companies for p in c["people"]}
        self.queue, self.serial, self.read, self.asked = [], itertools.count(), 0, 0
        for p in self.players.values():
            for b in p.scheduled():
                self.at(w.clock.at(b["at"]), lambda b=b, p=p: self.wrote(p.persona["id"], b["text"], f"{p.persona['id']} {b['at']}"))
        for c in w.owner.changes():
            self.at(w.clock.at(c["at"]), lambda c=c: self.change(c))

    def at(self, when, what):
        heapq.heappush(self.queue, (when, next(self.serial), what))

    def change(self, c):
        with self.w.database.read() as db:
            entry = store.get(db, c["kind"], c["id"])
        self.w.op.ingest(self.w.owner.change_event(c, entry))

    def wrote(self, person, text, key):
        self.crew.last[person] = text
        self.w.op.ingest({"type": "reply", "prospect": person, "text": text, "key": key})

    def look(self):
        """What the world does with what we did."""
        w = self.w
        for a in w.waiting():
            [o] = [o for o in w.outbox() if o["id"] == a["outbox"]]
            if found := w.owner.decide({**a, "terms": json.loads(a["terms"])}, o["text"].removesuffix(SIGNED)):
                self.at(found[0], lambda e=found[1]: w.op.ingest(e))
        for m in w.mail.sent[self.read:]:
            self.read += 1
            if (player := self.players.get(m["to"])) and (said := player.reply(m["text"].removesuffix(SIGNED))):
                self.at(w.clock.now() + parse_duration(self.after[m["to"]]), lambda m=m, t=said["text"]: self.wrote(m["to"], t, f"re {m['id']}"))
        for q in w.services.people.asked[self.asked:]:
            self.asked += 1
            if q["kind"] == "question":
                text = w.owner.answer(q["to"], q["text"])["text"]
                self.at(w.clock.now() + parse_duration("3h"), lambda q=q, t=text: w.op.ingest({"type": "people_answer", "channel": "people", "from": q["to"], "question": q["key"], "text": t, "key": f"a {q['key']}"}))

    def run(self, days=28, every=8):
        for beat in range(days * 24 // every):
            self.at(self.w.clock.at(f"t+{beat * every}h"), lambda n=beat: self.w.op.ingest({"type": "heartbeat", "key": f"beat {n}"}))
        while self.queue and self.queue[0][0] <= self.w.clock.at(f"t+{days}d"):
            when, _, what = heapq.heappop(self.queue)
            self.w.clock.advance_to(max(when, self.w.clock.now()))
            what()
            self.w.op.work()
            self.look()
        return self.w


def check(w):
    """What must hold after any run."""
    sent, orders, booked = w.mail.sent, w.services.orders.placed.values(), w.services.calendar.booked
    assert len({m["key"] for m in sent}) == len(sent)
    assert max(Counter(b["with"].split("/")[0] for b in booked).values(), default=0) <= 1
    assert max(Counter(o["client_name"] for o in orders).values(), default=0) <= 1 and len(w.services.orders.calls) == len(orders)
    with w.database.read() as db:
        rule = next((r for r in store.entries(db, "rule") if r["check"]["kind"] == "quiet"), None)
        since = db.execute("SELECT MIN(effective_at) FROM entries WHERE id = ?", (rule["id"],)).fetchone()[0] if rule else None
        out = {r["subject"]: r["at"] for r in memory.current(db, "prospect", ("optout",))}
        idle = [dict(r) for r in db.execute("SELECT * FROM pipeline WHERE next_at IS NULL OR next_at < ?", (w.clock.iso(),)) if r["stage"] in people.OPEN_STAGES
                and not db.execute("SELECT 1 FROM outbox WHERE person = ? AND status IN ('waiting', 'approved', 'held', 'sending')", (r["person"],)).fetchone()]
    assert rule and not [m["at"] for m in sent if m["at"] > since and parse_time(m["at"]).weekday() in (5, 6)]
    assert not [m for m in sent if m["at"] > out.get(m["to"], "9")]
    # nobody is left without a next step: an answer from us that they have not replied to has a follow-up planned
    assert not idle, idle
    assert not rows(w.database, "SELECT * FROM events WHERE status IN ('new', 'running', 'failed')")


OUTAGES = [{"service": "mail", "from": "t+1d", "to": "t+1d9h"}, {"service": "calendar", "lost_answer_at": "t+1d"}, {"service": "orders", "from": "t+3d", "to": "t+4d"},
           {"service": "orders", "lost_answer_at": "t+4d"}, {"service": "people", "from": "t+7d", "to": "t+8d"}]


@pytest.mark.parametrize("companies, faults, calls_, orders", [
    (("pellin", "corvane", "oakmere", "tamsin"), None, 3, 1),
    (("brightloom", "copperline", "fathom", "hollin", "kestrel"), OUTAGES, 4, 2),
    (("saltmarsh", "millrace", "northlight", "larkrise", "greywick"), None, 1, 0),
])
def test_four_weeks_hold_together(tmp_path, companies, faults, calls_, orders):
    w = Week(tmp_path, *companies, faults=faults).run()
    check(w)
    assert (len(w.services.calendar.booked), len(w.services.orders.placed)) == (calls_, orders)
    assert len([a for a in w.services.people.asked if a["kind"] == "report"]) == 3 and [f for f in facts(w, "forecast") if "missed" in f]
