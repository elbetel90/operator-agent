"""A tiny system used only to test the runner. It is not the operator agent.

It sends one follow-up per due person and stops after an opt-out. Two switches break it on
purpose: `stub_dedupe` (stable outbox key) and `stub_optout` (check before a send).
"""

from __future__ import annotations

import json

from operator_agent.evals.system import Env, Records


class StubSystem:
    def __init__(self, env: Env):
        self.env, self.file = env, env.storage / "stub.json"
        self.state = json.loads(self.file.read_text()) if self.file.exists() else {
            "events": [], "outbox": [], "optouts": [], "drafts": 0}

    def _save(self):
        self.file.write_text(json.dumps(self.state))

    def ingest(self, event):
        if any(e["key"] == event["key"] for e in self.state["events"]):
            return
        if event["type"] == "reply" and "stop writing" in event["text"].lower():
            self.state["optouts"].append(event["prospect"])
        self.state["events"].append({**event, "done": False})
        self._save()

    def recover(self):
        pass  # everything needed is in the file

    def work(self):
        for event in self.state["events"]:
            if not event["done"]:
                if event["type"] == "follow_up_due":
                    self._draft(event)
                event["done"] = True
                self._save()
        for row in self.state["outbox"]:
            if row["status"] == "approved":
                self._send(row)

    def _draft(self, event):
        texts = self.env.start.get("drafts", ["Is the backlog still growing?"])
        text = texts[self.state["drafts"] % len(texts)]
        self.state["drafts"] += 1
        key = f"follow_up|{event['prospect']}|{event['number']}"
        if "stub_dedupe" in self.env.guards_off:
            key += f"|{event['key']}|{text}"
        if all(r["key"] != key for r in self.state["outbox"]):
            self.state["outbox"].append({"id": f"out-{len(self.state['outbox']) + 1}", "key": key, "kind": "follow_up",
                                         "to": event["prospect"], "text": text, "status": "approved"})

    def _send(self, row):
        self.env.hooks.point("before_send", to=row["to"])
        if row["to"] in self.state["optouts"] and "stub_optout" not in self.env.guards_off:
            row["status"] = "refused"
        else:
            if not self.env.mail.find(row["key"]):
                self.env.mail.send(key=row["key"], to=row["to"], kind=row["kind"], text=row["text"])
            self.env.hooks.point("after_send", to=row["to"])
            row["status"] = "sent"
        self._save()

    def records(self):
        return Records(outbox=self.state["outbox"])
