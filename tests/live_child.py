"""The worker as its own process, with scripted agents instead of a model: python live_child.py LOCAL MAP RUN COMPANY..."""

import logging
import pickle
import signal
import sys
import time
from pathlib import Path

from live_world import LiveCrew

from operator_agent.db import Database
from operator_agent.live.runs import alone, end_with_parent
from operator_agent.live.worker import Worker
from operator_agent.market.crew import Crew


class Slow(LiveCrew):
    """What the script has said already is kept in a file: a real model sees it in the thread, this one has to remember."""

    def complete(self, **asked):
        time.sleep(0.02)  # so that a kill also hits a step that is under way
        kept = self.path.parent / "crew.pickle"
        if self.crew is None and asked["tier"] != "reader" and kept.exists():
            self.crew = Crew(Database(self.path), None, self.market)
            self.crew.__dict__.update(pickle.loads(kept.read_bytes()))
        answer = super().complete(**asked)
        if self.crew:
            new = kept.with_suffix(".new")
            new.write_bytes(pickle.dumps({k: getattr(self.crew, k) for k in ("turn", "offered", "named", "ruled")}))
            new.replace(kept)
        return answer


if __name__ == "__main__":
    local, map_path, run, *companies = sys.argv[1:]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    lock = alone(Path(local), "worker")
    worker = Worker(Path(local), lambda: Slow(Path(local), run, companies), map_path=Path(map_path), idle_s=0.05)
    signal.signal(signal.SIGTERM, lambda *_: worker.stopping.set())
    end_with_parent(worker.stopping, every=0.2)
    worker.loop()
