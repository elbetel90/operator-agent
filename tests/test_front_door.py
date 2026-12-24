import json
import stat
import threading

import httpx
import pytest

from operator_agent.front_door.__main__ import read_key
from operator_agent.front_door.capture import Capture, redact
from operator_agent.front_door.relay import FrontDoor, Refused, RelayClient, RelayError
from operator_agent.front_door.store import Store

KEY = "swrelay.v1.abc.topsecret"


class FakeRelay:
    """Plays the relay server: hands out items and keeps the first reply."""

    def __init__(self, items=(), fail=()):
        self.items, self.fail = list(items), list(fail)
        self.replies, self.acked, self.auth, self.door = {}, [], set(), None

    def __call__(self, request):
        self.auth.add(request.headers["authorization"])
        message = json.loads(request.content)
        if "id" not in message:
            return httpx.Response(202)
        if message["method"] == "initialize":
            return self._result(message, {"protocolVersion": "2025-06-18"})
        name, args = message["params"]["name"], message["params"]["arguments"]
        if name in self.fail:
            self.fail.remove(name)
            return httpx.Response(503)
        if name == "endpoint_inbox_next":
            if not self.items:
                self.door.stopping.set()
            out = {"item": self.items.pop(0) if self.items else None}
        elif name == "endpoint_inbox_ack":
            self.acked.append(args["message_id"])
            out = {"acked": True}
        else:
            new = args["message_id"] not in self.replies
            self.replies.setdefault(args["message_id"], args)
            out = {"status": "accepted" if new else "duplicate"}
        return self._result(message, {"content": [{"type": "text", "text": json.dumps(out)}]})

    @staticmethod
    def _result(message, result):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


def serve(tmp_path, items, fail=()):
    relay = FakeRelay(items, fail)
    client = RelayClient("https://relay.test/mcp", KEY, httpx.MockTransport(relay))
    door = relay.door = FrontDoor(client, Store(tmp_path / "d.sqlite"), Capture(tmp_path / "c.jsonl"), retry_s=0)
    door.run()
    return relay, door


def call(n, tool, args=None, kind="call"):
    return {"message_id": f"m{n}", "kind": kind, "tool": tool, "args": args or {}, "run_id": None}


def rows(door, sql):
    with door.store.transaction() as db:
        return [tuple(r) for r in db.execute(sql)]


def test_health_and_every_tool_is_answered(tmp_path):
    now = "2026-01-05T08:00:00+00:00"  # the arguments Sim Hours' own contract check sends
    relay, _ = serve(tmp_path, [call(0, "describe", kind="health"), call(1, "start_session", {
        "run_id": "r", "client_name": "c", "brief": "b", "goal": {"text": "t", "measure": "m"},
        "world": {"mcp_url": "u", "expires_at": now}, "virtual_now": now})])
    assert relay.replies["m0"]["output"].items() >= {"contract": "operator", "contract_version": "1"}.items()
    assert relay.replies["m1"]["output"] == {"accepted": True}
    relay, _ = serve(tmp_path, [call(2, "deliver", {"event_id": "e", "kind": "k", "payload": {}, "virtual_now": now})])
    assert relay.replies["m2"]["output"]["event_id"] == "e"
    relay, _ = serve(tmp_path, [call(3, "status")])
    assert relay.replies["m3"]["output"] == {"state": "idle"}  # accepted, but no worker has shown up
    relay, _ = serve(tmp_path, [call(4, "stop", {"stop_id": "x", "reason": "r", "virtual_now": now})])
    assert relay.replies["m4"]["output"] == {"stopped": True}
    assert relay.auth == {f"Bearer {KEY}"}


def test_unknown_tool_and_kind_get_a_code(tmp_path):
    relay, _ = serve(tmp_path, [call(1, "drop_tables"), call(2, None, kind="probe")])
    assert relay.replies["m1"]["error"] == {"code": "unknown_tool"}
    assert relay.replies["m2"]["error"] == {"code": "unsupported_kind"}


def test_the_same_event_is_recorded_once_with_the_same_answer(tmp_path):
    event = {"run_id": "s1", "event_id": "e1", "text": "yes"}
    _, door = serve(tmp_path, [call(1, "start_session", {"run_id": "s1"})])
    relay, door = serve(tmp_path, [call(2, "deliver", event)])
    again, door = serve(tmp_path, [call(3, "deliver", event), call(2, "deliver", event),
                                   call(4, "deliver", {**event, "event_id": "e2"})])
    assert again.replies["m3"]["output"] == again.replies["m2"]["output"] == relay.replies["m2"]["output"]
    assert rows(door, "SELECT id FROM events ORDER BY seq") == [("e1",), ("e2",)]  # same text, two real events


def test_an_event_goes_to_the_run_its_item_names(tmp_path):
    serve(tmp_path, [call(1, "start_session", {"run_id": "s1"})])
    serve(tmp_path, [call(2, "start_session", {"run_id": "s2"})])
    serve(tmp_path, [{**call(3, "deliver", {"event_id": "e1"}), "run_id": "s1"}])
    _, door = serve(tmp_path, [call(4, "deliver", {"event_id": "e1"})])  # no run named: the newest session
    assert rows(door, "SELECT session FROM events ORDER BY seq") == [("s1",), ("s2",)]


def test_a_failed_ack_does_not_lose_the_item(tmp_path):
    relay, door = serve(tmp_path, [call(1, "deliver", {"event_id": "e1"})], fail=["endpoint_inbox_ack"])
    assert "output" in relay.replies["m1"] and rows(door, "SELECT id FROM events") == [("e1",)]


def test_a_failed_reply_and_poll_are_tried_again(tmp_path):
    relay, _ = serve(tmp_path, [call(1, "status")], fail=["endpoint_inbox_next", "endpoint_reply", "endpoint_reply"])
    assert relay.replies["m1"]["output"] == {"state": "idle"}


def test_stop_survives_a_restart_and_events_are_still_recorded(tmp_path):
    serve(tmp_path, [call(1, "start_session", {"run_id": "s1"})])
    serve(tmp_path, [call(2, "stop", {"run_id": "s1"})])
    relay, door = serve(tmp_path, [call(3, "status", {"run_id": "s1"}), call(4, "deliver", {"run_id": "s1", "event_id": "e1"})])
    assert relay.replies["m3"]["output"] == {"state": "stopped"}
    assert rows(door, "SELECT id FROM events") == [("e1",)]
    # A repeated start does not switch a stopped session back on.
    relay, _ = serve(tmp_path, [call(5, "start_session", {"run_id": "s1"})])
    relay, _ = serve(tmp_path, [call(6, "status", {"run_id": "s1"})])
    assert relay.replies["m6"]["output"] == {"state": "stopped"}


def test_capture_keeps_field_names_and_drops_credentials(tmp_path):
    secret = "eyJhbGciOi.payload.sig"
    args = {"run_id": "s1", "goal": "5 calls", "world": {"mcp_url": "https://w", "agent_token": secret,
            "token_expires_at": "2026-12-26", "headers": {"Authorization": f"Bearer {secret}"}}, "note": f"use {secret}"}
    _, door = serve(tmp_path, [call(1, "start_session", args)])
    text = (tmp_path / "c.jsonl").read_text()
    assert secret not in text and KEY not in text
    seen = json.loads(text)["item"]["args"]
    assert seen["world"]["agent_token"] == "<redacted>" and seen["world"]["token_expires_at"] == "2026-12-26"
    assert seen["goal"] == "5 calls" and set(seen["world"]) == set(args["world"])
    assert secret in rows(door, "SELECT body FROM sessions")[0][0]  # kept where the adapter needs it
    for name in ("d.sqlite", "c.jsonl"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600


def test_redact_lists():
    assert redact({"tokens": ["a"], "names": ["b"]}) == {"tokens": ["<redacted>"], "names": ["b"]}


def test_a_refused_key_ends_the_run(tmp_path):
    client = RelayClient("https://relay.test/mcp", KEY, httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(Refused) as e:
        FrontDoor(client, Store(tmp_path / "d.sqlite"), Capture(None)).run()
    assert KEY not in str(e.value)


def test_a_redirect_is_not_followed():
    client = RelayClient("https://relay.test/mcp", KEY,
                         httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "https://elsewhere.test"})))
    with pytest.raises(RelayError, match="http_302"):
        client.open()
    with pytest.raises(ValueError):
        RelayClient("http://relay.test/mcp", KEY)


def test_parallel_copies_of_one_event_are_recorded_once(tmp_path):
    door = FrontDoor(None, Store(tmp_path / "d.sqlite"), Capture(None))
    threads = [threading.Thread(target=door.answer, args=(call(n, "deliver", {"event_id": "e1"}),)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert rows(door, "SELECT COUNT(*) FROM events") == [(1,)]


def test_the_key_file_must_be_private(tmp_path):
    path = tmp_path / "key"
    with pytest.raises(SystemExit, match="no relay key"):
        read_key(path)
    path.write_text(KEY)
    path.chmod(0o644)
    with pytest.raises(SystemExit, match="chmod 600"):
        read_key(path)
    path.chmod(0o600)
    assert read_key(path) == KEY
