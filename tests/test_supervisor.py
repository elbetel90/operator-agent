"""Real processes on this machine: they are killed and hang, the connection breaks, and nothing is lost or done twice."""

import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from live_world import Play, Server, World, owner_entry, start, write_map

from operator_agent import postrun
from operator_agent.db import Database
from operator_agent.front_door.store import Store, beat
from operator_agent.live.runs import alone, folder
from operator_agent.live.status import status
from operator_agent.live.supervisor import Supervisor

HERE = Path(__file__).parent


def until(what, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


@pytest.fixture
def live(tmp_path, monkeypatch):
    companies, local, run = ("corvane", "oakmere", "copperline"), tmp_path / "local", "run-1"
    world = World(companies=companies)
    server, key = Server(world), tmp_path / "relay.key"
    key.write_text("swrelay.v1.test.key")
    key.chmod(0o600)
    monkeypatch.setenv("SIMHOURS_OPERATOR_KEY_FILE", str(key))
    monkeypatch.setenv("SIMHOURS_RELAY_URL", f"{server.url}/relay")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(HERE), str(HERE.parent)]))
    programs = {"relay": [sys.executable, "-m", "operator_agent.front_door", "--local", str(local)],
                "worker": [sys.executable, str(HERE / "live_child.py"), str(local), str(write_map(tmp_path / "map.yaml")), run, *companies]}
    supervisor = Supervisor(local, programs, first_s=0.05, well_s=0.3, every_s=0.02)
    thread = threading.Thread(target=supervisor.loop)
    thread.start()
    supervisor.local, supervisor.server, supervisor.world, supervisor.run = local, server, world, run
    yield supervisor
    supervisor.stopping.set()
    thread.join(60)
    server.close()


def pid(supervisor, name):
    p = next(p for p in supervisor.programs if p.name == name).process
    return p.pid if p and p.poll() is None else None


def kill(supervisor, name):
    until(lambda: pid(supervisor, name))
    os.kill(pid(supervisor, name), signal.SIGKILL)


def test_real_kills_of_both_processes_repeat_and_lose_nothing(live):
    dice, play, path = random.Random(int(os.environ.get("KILL_SEED", 4))), Play(live.world, days=12, twice=5), folder(live.local, live.run) / "operator.sqlite"
    live.server.give("start_session", start(live.run, url=f"{live.server.url}/world"))
    until(lambda: path.exists() and "brief" in status(live.local).get("start_steps_done", []))

    def quiet():
        """Everything given is taken, and nothing waits that could be done now."""
        with Database(path).read() as db:
            taken = {r["id"] for r in db.execute("SELECT id FROM taken WHERE state = 'done'")}
            busy = db.execute("SELECT 1 FROM events WHERE status IN ('new', 'running') AND arrived = 1 AND not_before IS NULL UNION ALL SELECT 1 FROM outbox WHERE status = 'sending' "
                              "UNION ALL SELECT 1 FROM puts WHERE done = 0").fetchone()
            heart = db.execute("SELECT body FROM state WHERE name = 'heartbeat'").fetchone()
        with Store(live.local / "front-door.sqlite").transaction() as db:
            said = db.execute("SELECT at, doing FROM beats WHERE name = 'worker'").fetchone()
        return given <= taken and not busy and heart and said["doing"] == "waiting for events" and said["at"] > since
    given, kills, since = set(), 0, 0.0
    while event := play.next():
        given.add(event["event_id"])
        live.server.give("deliver", event)
        if dice.random() < 0.18:
            time.sleep(dice.random() * 0.15)
            kill(live, dice.choice(("relay", "worker", "worker")))
            kills += 1
        since = time.time()  # the market's clock moves on only when the worker has nothing left to do
        until(quiet, 30)
        play.react(owner_entry(Database(path)))
    s = live.world.services
    assert not {k: v for k, v in postrun.check(Database(path), play.left()).items() if v}
    assert kills >= 6 and s.mail.sent
    now = status(live.local)
    assert now["starts"] >= 3 and now["state"] == "running" and now["pipeline"] and not now["events_without_a_place"] and "SILENT" not in str(now["programs"])
    assert (live.local / "logs" / "worker.log").read_text().count("start number") >= 3


def test_the_connection_comes_back_after_an_outage_and_answers_health(live):
    first = live.server.give("status", {})
    until(lambda: first in live.server.replies)
    assert live.server.replies[first]["output"] == {"state": "idle"}
    live.server.down = True
    process = pid(live, "relay")
    time.sleep(1.5)
    second = live.server.give("describe", {})
    live.server.down = False
    until(lambda: second in live.server.replies)
    assert live.server.replies[second]["output"]["contract"] == "operator" and pid(live, "relay") == process  # the same process reconnected
    assert "poll failed" in status(live.local)["last_error"]["relay"]


def test_a_program_that_hangs_is_replaced_and_one_that_fails_at_once_is_not_hammered(tmp_path):
    hang = [sys.executable, "-c", "import time; time.sleep(60)"]
    s = Supervisor(tmp_path, {"worker": hang, "relay": [sys.executable, "-c", "raise SystemExit(2)"]}, silent_s=0.4, first_s=0.2, every_s=0.02)
    beat(Store(tmp_path / "front-door.sqlite"), "worker", "at work")
    thread = threading.Thread(target=s.loop)
    thread.start()
    time.sleep(2.5)
    s.stopping.set()
    thread.join(30)
    worker, relay = s.programs
    assert worker.starts >= 2 and 2 <= relay.starts <= 4 and all(p.process is None or p.process.poll() is not None for p in s.programs)
    assert worker.starts <= 5  # a new one gets its time before it is judged


def test_a_second_worker_is_not_let_in_and_none_outlives_its_supervisor(tmp_path):
    first = alone(tmp_path, "worker")
    code = "import sys; from pathlib import Path; from operator_agent.live.runs import alone; alone(Path(sys.argv[1]), 'worker')"
    assert "running already" in subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, cwd=HERE.parent).stderr
    first.close()
    assert subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=HERE.parent).returncode == 0
    child = "import threading, sys, os; from operator_agent.live.runs import end_with_parent; e = threading.Event(); end_with_parent(e, 0.1); print(os.getpid(), flush=True); e.wait(20)"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(20)"
    p = subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE, text=True, cwd=HERE.parent)
    orphan = int(p.stdout.readline())
    p.kill()
    p.wait()

    def gone():
        try:
            return Path(f"/proc/{orphan}/stat").read_text().split()[2] == "Z"
        except OSError:
            return True
    until(gone, 5)
