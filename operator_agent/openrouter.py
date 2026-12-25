"""Call a model through OpenRouter, and never spend more than the limit.

Before a call its largest possible cost is set aside in a small ledger on disk, shared by every
process. After it, the real cost from the answer takes its place. A call whose outcome is unknown
keeps the full amount, so the ledger can only be too high.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import yaml

from .model import Answer, ModelError, estimate_tokens

ROOT = Path(__file__).resolve().parents[1]
URL = "https://openrouter.ai/api/v1/chat/completions"
KEY_URL = "https://openrouter.ai/api/v1/key"
KEY_NAME = "OPENROUTER_API_KEY"
TRIES = 3
AGAIN = {408, 429, 500, 502, 503, 504, 529}


class SpendLimit(Exception):
    """The limit is reached. Not a ModelError: trying again later would not help."""


class NoKey(Exception):
    pass


def settings(path: Path = ROOT / "models.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


def read_key(env_file: Path = ROOT / ".env") -> str:
    """From the environment, or from .env. Never printed and never written anywhere."""
    if os.environ.get(KEY_NAME):
        return os.environ[KEY_NAME]
    for line in env_file.read_text().splitlines() if env_file.exists() else []:
        name, _, value = line.strip().removeprefix("export ").partition("=")
        if name.strip() == KEY_NAME and value.strip():
            return value.strip().strip("\"'")
    raise NoKey(f"{KEY_NAME} is not set in the environment or in .env")


class Spend:
    def __init__(self, path: Path, limit_usd: float):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.limit = path, limit_usd
        with closing(self._open()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, at REAL NOT NULL, model TEXT NOT NULL, usd REAL NOT NULL, known INTEGER NOT NULL)")

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def total(self) -> float:
        with closing(self._open()) as db:
            return db.execute("SELECT COALESCE(SUM(usd), 0) FROM calls").fetchone()[0]

    def reserve(self, model: str, usd: float) -> int:
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            spent = db.execute("SELECT COALESCE(SUM(usd), 0) FROM calls").fetchone()[0]
            if spent + usd > self.limit:
                db.execute("ROLLBACK")
                raise SpendLimit(f"{spent:.4f} USD used of {self.limit:.2f}")
            id = db.execute("INSERT INTO calls (at, model, usd, known) VALUES (?,?,?,0)", (time.time(), model, usd)).lastrowid
            db.execute("COMMIT")
            return id

    def settle(self, id: int, usd: float) -> None:
        with closing(self._open()) as db:
            db.execute("UPDATE calls SET usd = ?, known = 1 WHERE id = ?", (usd, id))


class OpenRouter:
    def __init__(self, key: str, tiers: dict[str, dict[str, Any]], spend: Spend, *, transport: httpx.BaseTransport | None = None, wait_s: float = 2.0):
        self.tiers, self.spend, self.wait_s = tiers, spend, wait_s
        self._http = httpx.Client(timeout=90, transport=transport, headers={"Authorization": f"Bearer {key}"})

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        if tier not in self.tiers:
            raise ValueError(f"no model for tier {tier!r}")
        t = self.tiers[tier]
        body = {"model": t["model"], "max_tokens": t["max_tokens"], "reasoning": {"effort": t["effort"]},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "provider": {"data_collection": "deny"}}
        most = (2 * estimate_tokens(system + prompt) * t["usd_in"] + t["max_tokens"] * t["usd_out"]) / 1e6  # twice our estimate of the input
        why = "no answer"
        for n in range(TRIES):
            if n:
                time.sleep(self.wait_s * n)
            id = self.spend.reserve(t["model"], most)
            try:
                response = self._ask(body, t.get("seconds", 90))
            except httpx.ConnectError:
                self.spend.settle(id, 0.0)  # it never arrived
                why = "cannot connect"
                continue
            except httpx.HTTPError as e:
                why = type(e).__name__  # it may have run, so the reservation stays
                continue
            if response.status_code != 200:
                self.spend.settle(id, 0.0)  # refused before the model ran
                why = f"HTTP {response.status_code}"
                if response.status_code in AGAIN:
                    continue
                break
            answer, why, again = self._read(response, id, t["model"])
            if answer:
                return answer
            if not again:
                break
        raise ModelError(why)

    def credit(self) -> float | None:
        """What the key itself may still spend, in USD. None when it has no limit of its own. Our ledger cannot know this."""
        try:
            response = self._http.get(KEY_URL, timeout=20)
            if response.status_code != 200:
                raise ModelError(f"HTTP {response.status_code}")
            left = response.json()["data"]["limit_remaining"]
            return None if left is None else float(left)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            raise ModelError(type(e).__name__) from None

    def _ask(self, body: dict[str, Any], seconds: float) -> httpx.Response:
        """One request with a limit on the whole of it: a server that keeps the line open without an answer would hold up all other work."""
        end, parts = time.monotonic() + seconds, []
        with self._http.stream("POST", URL, json=body, timeout=httpx.Timeout(seconds, connect=10)) as r:
            for part in r.iter_bytes():
                parts.append(part)
                if time.monotonic() > end:
                    raise httpx.ReadTimeout("no whole answer in time")
            return httpx.Response(r.status_code, content=b"".join(parts))

    def _read(self, response: httpx.Response, id: int, model: str) -> tuple[Answer | None, str, bool]:
        """The answer, or why there is none and whether another try may help."""
        try:
            data = response.json()
            usage = data.get("usage") or {}
            if usage.get("cost") is not None:
                self.spend.settle(id, float(usage["cost"]) + float((usage.get("cost_details") or {}).get("upstream_inference_cost") or 0) * bool(usage.get("is_byok")))
            choice = (data.get("choices") or [{}])[0]
            error = data.get("error") or choice.get("error")
            if error:
                return None, f"error {error.get('code')}", error.get("code") in AGAIN
            text = choice["message"]["content"]
            if not text:
                return None, f"empty answer ({choice.get('finish_reason')})", True
            return Answer(text, data.get("model") or model, usage["prompt_tokens"], usage["completion_tokens"], float(usage["cost"])), "", False
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            return None, "unreadable answer", True


def connect(root: Path = ROOT, live: bool = False) -> OpenRouter:
    """A live run has its own limit and ledger, so evals cannot use up what it needs."""
    s = settings(root / "models.yaml")
    spend = Spend(root / ".local" / "live-spend.sqlite", s["live_limit_usd"]) if live else Spend(root / ".local" / "spend.sqlite", s["eval_limit_usd"])
    return OpenRouter(read_key(root / ".env"), s["tiers"], spend)
