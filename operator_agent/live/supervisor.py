"""Keep the connection and the worker running: start them, start them again when they end, and replace a worker that hangs."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..front_door.store import Store, silent_for
from ..front_door.tools import SILENT_S
from .runs import DOOR

logger = logging.getLogger("operator_agent.supervisor")
PROGRAMS = {"relay": [sys.executable, "-m", "operator_agent.front_door"], "worker": [sys.executable, "-m", "operator_agent.live", "work"]}
WELL_S = 60  # a program that ran this long gets a quick restart again
MOST_S = 60
GRACE_S = 20


class Program:
    def __init__(self, name: str, command: list[str], log: Path, first_s: float, well_s: float):
        self.name, self.command, self.log, self.first_s, self.well_s = name, command, log, first_s, well_s
        self.process: subprocess.Popen[bytes] | None = None
        self.begun, self.next, self.pause, self.starts = 0.0, 0.0, first_s, 0

    def start(self) -> None:
        with self.log.open("ab") as out:
            self.process = subprocess.Popen(self.command, stdout=out, stderr=out, stdin=subprocess.DEVNULL)
        self.begun, self.starts = time.monotonic(), self.starts + 1
        logger.info("%s started (pid %d, start %d)", self.name, self.process.pid, self.starts)

    def look(self) -> None:
        """Start it when it is not running and its pause is over."""
        now = time.monotonic()
        if self.process and (code := self.process.poll()) is not None:
            self.pause = self.first_s if now - self.begun >= self.well_s else min(self.pause * 2, MOST_S)
            self.process, self.next = None, now + self.pause
            logger.warning("%s ended (code %s); again in %.0f s", self.name, code, self.pause)
        if self.process is None and now >= self.next:
            self.start()

    def end(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(GRACE_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


class Supervisor:
    def __init__(self, local: Path, programs: dict[str, list[str]] | None = None, *, silent_s: float = SILENT_S, first_s: float = 1.0, well_s: float = WELL_S, every_s: float = 1.0):
        logs = local / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        self.store, self.silent_s, self.every_s, self.stopping = Store(local / DOOR), silent_s, every_s, threading.Event()
        self.programs = [Program(name, command, logs / f"{name}.log", first_s, well_s) for name, command in (programs or PROGRAMS).items()]

    def look(self) -> None:
        for p in self.programs:
            p.look()
            if p.process is None or time.monotonic() - p.begun < self.silent_s:
                continue
            with self.store.transaction() as db:
                quiet = silent_for(db, p.name)
            if quiet is not None and quiet > self.silent_s:
                logger.error("%s has been silent for %.0f s; it is replaced", p.name, quiet)
                p.process.kill()  # every step is saved whole or not at all, so nothing is half done

    def loop(self) -> None:
        try:
            while not self.stopping.is_set():
                self.look()
                self.stopping.wait(self.every_s)
        finally:
            for p in self.programs:
                p.end()
            logger.info("all programs have ended")
