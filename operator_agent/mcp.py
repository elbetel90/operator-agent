"""A small client for MCP over Streamable HTTP, with our own key. The relay and the world's tools are both called with it."""

from __future__ import annotations

import json
import threading
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import __version__

PROTOCOL = "2025-06-18"


def safe(url: Any) -> bool:
    """https, or this machine itself (tests run their own server)."""
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        return bool(parts.hostname) and (parts.scheme == "https" or parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost"))
    except ValueError:
        return False


def down(url: str, transport: httpx.BaseTransport | None = None) -> str | None:
    """Why nothing can work at this address now, asked without our key. An answer that refuses us is an answer: something is there."""
    try:
        with httpx.Client(transport=transport, timeout=15) as client:
            code = client.get(url).status_code
    except httpx.HTTPError as e:
        return type(e).__name__
    return f"http_{code}" if code >= 500 else None


class McpError(Exception):
    """A call failed. The message is a short code, never a body or a key."""


class Refused(McpError):
    """The other side does not accept our key. Trying again cannot help."""


class McpClient:
    """MCP over Streamable HTTP. Safe to use from several threads."""

    def __init__(self, url: str, key: str | None, transport: httpx.BaseTransport | None = None, headers: dict[str, str] | None = None):
        if not safe(url):
            raise ValueError("the address must be https")
        self.url = url
        self._http = httpx.Client(
            headers={**({"Authorization": f"Bearer {key}"} if key else {}), **(headers or {}), "Accept": "application/json, text/event-stream",
                     "MCP-Protocol-Version": PROTOCOL},
            limits=httpx.Limits(keepalive_expiry=15), transport=transport)
        self._lock = threading.Lock()
        self._ready, self._session, self._id = False, None, 0

    def _post(self, message: dict[str, Any], timeout: float) -> Any:
        headers = {"Mcp-Session-Id": self._session} if self._session else {}
        try:
            r = self._http.post(self.url, json=message, headers=headers, timeout=timeout)
        except httpx.HTTPError as e:
            raise McpError(type(e).__name__) from None
        if r.status_code in (401, 403):
            raise Refused(f"http_{r.status_code}")
        if r.status_code == 404 and self._session:
            self._ready, self._session = False, None  # the session ended; open a new one next time
        if not r.is_success:
            raise McpError(f"http_{r.status_code}")
        self._session = r.headers.get("mcp-session-id") or self._session
        if not r.content:
            return None
        try:
            if "text/event-stream" in r.headers.get("content-type", ""):
                data = [x[5:].strip() for x in r.text.splitlines() if x.startswith("data:")]
                return json.loads(data[-1]) if data else None
            return r.json()
        except ValueError:
            raise McpError("not_json") from None

    def _rpc(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        with self._lock:
            self._id += 1
            number = self._id
        answer = self._post({"jsonrpc": "2.0", "id": number, "method": method, "params": params}, timeout)
        if not isinstance(answer, dict) or "result" not in answer:
            raise McpError(f"{method.replace('/', '_')}_failed")
        return answer["result"]

    def open(self) -> None:
        if self._ready:
            return
        self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                 "clientInfo": {"name": "operator-agent", "version": __version__}}, 30)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 30)
        self._ready = True

    def tools(self) -> list[dict[str, Any]]:
        """Every tool the other side offers, with its input schema."""
        self.open()
        out, more = [], {}
        while True:
            page = self._rpc("tools/list", more, 30)
            out += page.get("tools", [])
            if not page.get("nextCursor") or len(out) > 1000:
                return out
            more = {"cursor": page["nextCursor"]}

    def ask(self, tool: str, arguments: dict[str, Any], timeout: float = 30) -> tuple[Any, bool]:
        """The body of the answer and whether the other side calls it an error. A body that is not JSON comes as text."""
        self.open()
        result = self._rpc("tools/call", {"name": tool, "arguments": arguments}, timeout)
        body = result.get("structuredContent")
        if body is None:
            text = next((p["text"] for p in result.get("content", []) if p.get("type") == "text"), None)
            try:
                body = json.loads(text) if text is not None else None
            except ValueError:
                body = text
        return body, bool(result.get("isError"))

    def call(self, tool: str, arguments: dict[str, Any], timeout: float = 30) -> dict[str, Any]:
        body, wrong = self.ask(tool, arguments, timeout)
        if wrong:
            raise McpError(f"{tool}_refused")
        if not isinstance(body, dict):
            raise McpError(f"{tool}_no_answer")
        return body

    def close(self) -> None:
        self._http.close()
