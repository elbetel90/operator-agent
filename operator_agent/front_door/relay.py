"""Connect out to the Sim Hours relay and answer what it sends.

The loop and its lessons come from our Week 2 delivery harness (harness/front_door/relay.py):
one warm connection, first answer kept, redirects refused. One thing differs. There, a failed
acknowledgement dropped the item, and it could be lost. Here the item is handled anyway: its
answer is stored by message id, so handling it again changes nothing.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from .. import __version__
from .capture import Capture
from .store import Store, answer_for, save_answer
from .tools import TOOLS

logger = logging.getLogger("operator_agent.relay")
PROTOCOL = "2025-06-18"
WAIT_S = 20
MAX_OUTPUT_BYTES = 64 * 1024


class RelayError(Exception):
    """A relay call failed. The message is a short code, never a body or a key."""


class Refused(RelayError):
    """The relay does not accept our key. Trying again cannot help."""


class RelayClient:
    """MCP over Streamable HTTP. Safe to use from several threads."""

    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None):
        if not url.startswith("https://"):
            raise ValueError("the relay address must be https")
        self.url = url
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream",
                     "MCP-Protocol-Version": PROTOCOL},
            limits=httpx.Limits(keepalive_expiry=15), transport=transport)
        self._lock = threading.Lock()
        self._ready, self._session, self._id = False, None, 0

    def _post(self, message: dict[str, Any], timeout: float) -> Any:
        headers = {"Mcp-Session-Id": self._session} if self._session else {}
        try:
            r = self._http.post(self.url, json=message, headers=headers, timeout=timeout)
        except httpx.HTTPError as e:
            raise RelayError(type(e).__name__) from None
        if r.status_code in (401, 403):
            raise Refused(f"http_{r.status_code}")
        if r.status_code == 404 and self._session:
            self._ready, self._session = False, None  # the session ended; open a new one next time
        if not r.is_success:
            raise RelayError(f"http_{r.status_code}")
        self._session = r.headers.get("mcp-session-id") or self._session
        if not r.content:
            return None
        try:
            if "text/event-stream" in r.headers.get("content-type", ""):
                data = [x[5:].strip() for x in r.text.splitlines() if x.startswith("data:")]
                return json.loads(data[-1]) if data else None
            return r.json()
        except ValueError:
            raise RelayError("not_json") from None

    def _rpc(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        with self._lock:
            self._id += 1
            number = self._id
        answer = self._post({"jsonrpc": "2.0", "id": number, "method": method, "params": params}, timeout)
        if not isinstance(answer, dict) or "result" not in answer:
            raise RelayError(f"{method.replace('/', '_')}_failed")
        return answer["result"]

    def open(self) -> None:
        if self._ready:
            return
        self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                 "clientInfo": {"name": "operator-agent", "version": __version__}}, 30)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 30)
        self._ready = True

    def call(self, tool: str, arguments: dict[str, Any], timeout: float = 30) -> dict[str, Any]:
        self.open()
        result = self._rpc("tools/call", {"name": tool, "arguments": arguments}, timeout)
        if result.get("isError"):
            raise RelayError(f"{tool}_refused")
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        for part in result.get("content", []):
            if part.get("type") == "text":
                try:
                    return json.loads(part["text"])
                except ValueError:
                    break
        raise RelayError(f"{tool}_no_answer")

    def close(self) -> None:
        self._http.close()


class FrontDoor:
    def __init__(self, client: RelayClient, store: Store, capture: Capture, retry_s: float = 1.0):
        self.client, self.store, self.capture, self.retry_s = client, store, capture, retry_s
        self.stopping = threading.Event()

    def answer(self, item: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """The output for one item, or an error code. The same message id gets the same answer."""
        kind, message_id = item.get("kind"), item["message_id"]
        if kind == "health":
            name = item.get("tool") or "describe"
        elif kind == "call":
            name = item.get("tool")
        elif kind == "webhook":
            name = "deliver"  # a world event sent as a webhook is an event like any other
        else:
            return None, "unsupported_kind"
        if name not in TOOLS:
            return None, "unknown_tool"
        args = dict(item.get("args") or {})
        if kind == "webhook":
            args = {"event_id": item.get("webhook_id") or message_id, "kind": item.get("type"), "payload": item.get("body")}
        if item.get("run_id"):
            args.setdefault("run_id", item["run_id"])
        with self.store.transaction() as db:
            output = answer_for(db, message_id)
            if output is None:
                output = TOOLS[name](db, args)
                if len(json.dumps(output).encode()) > MAX_OUTPUT_BYTES:
                    raise ValueError("answer too large")
                save_answer(db, message_id, output)
        return ({} if kind == "webhook" else output), None

    def handle(self, item: dict[str, Any]) -> None:
        message_id = item.get("message_id")
        if not message_id:
            logger.error("item without a message_id")
            return
        try:
            self.client.call("endpoint_inbox_ack", {"message_id": message_id})
        except RelayError as e:
            logger.warning("ack of %s failed (%s); handling it anyway", message_id, e)
        try:
            output, error = self.answer(item)
        except Exception as e:
            logger.error("item %s failed: %s", message_id, type(e).__name__)
            output, error = None, "failed"
        reply = {"message_id": message_id, **({"error": {"code": error}} if error else {"output": output})}
        outcome = "not_sent"
        for attempt in range(3):  # the first reply wins, so sending it again is safe
            try:
                outcome = self.client.call("endpoint_reply", reply).get("status", "unknown")
                break
            except RelayError as e:
                logger.warning("reply to %s failed: %s", message_id, e)
                time.sleep(self.retry_s * attempt)
        logger.info("%s %s %s -> %s", item.get("kind"), item.get("tool", ""), message_id, error or outcome)
        self.capture.write({"item": item, "output": output, "error": error, "reply": outcome})

    def run(self) -> None:
        """Poll until told to stop. A refused key ends the process; anything else is retried."""
        pause = self.retry_s
        with ThreadPoolExecutor(max_workers=4) as pool:
            while not self.stopping.is_set():
                try:
                    item = self.client.call("endpoint_inbox_next", {"wait_s": WAIT_S}, WAIT_S + 15).get("item")
                except Refused:
                    raise
                except RelayError as e:
                    logger.warning("poll failed: %s", e)
                    self.stopping.wait(pause)
                    pause = min(pause * 2, 30)
                    continue
                pause = self.retry_s
                if item:
                    pool.submit(self.handle, item)
