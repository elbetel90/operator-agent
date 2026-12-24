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
from typing import Any, Callable

from ..mcp import McpClient as RelayClient
from ..mcp import McpError as RelayError
from ..mcp import Refused
from .capture import Capture
from .store import Store, answer_for, beat, save_answer
from .tools import TOOLS

logger = logging.getLogger("operator_agent.relay")
WAIT_S = 20
MAX_OUTPUT_BYTES = 64 * 1024


class FrontDoor:
    def __init__(self, client: RelayClient, store: Store, capture: Capture, retry_s: float = 1.0, stopped: Callable[[], Any] | None = None):
        self.client, self.store, self.capture, self.retry_s = client, store, capture, retry_s
        self.stopping = threading.Event()
        self.stopped = stopped or (lambda: None)  # carries a stop into the run at once, without waiting for the worker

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
        if name == "stop":
            self.stopped()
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
                beat(self.store, "relay", "connected" if pause == self.retry_s else "reconnecting")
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
