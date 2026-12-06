"""Bound the queue and supervise cancellable subprocesses against a wall deadline."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryFile
import sys
from threading import Event, Lock
from time import monotonic

from .store import Conflict, wire

LOG = logging.getLogger(__name__)
PKG = Path(__file__).resolve().parents[1]
SOLVER_FILES = ("domain.py", "planning.py", "optimization.py", "simulation.py",
                "heuristics.py", "pilot.py", "codec.py", "business.py", "service/worker.py")
ALGORITHM = "zavoz-stage4-" + sha256(b"".join((PKG/key).read_bytes() for key in SOLVER_FILES)).hexdigest()[:16]


class Jobs:
    def __init__(self, store, workers=1, queue_capacity=4):
        self.store = store
        self.maximum = workers+queue_capacity
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="zavoz-job")
        self.lock = Lock()
        self.pending = {}
        self.closing = False

    def enqueue(self, snapshot, actor, seconds):
        with self.lock:
            if self.closing or len(self.pending) >= self.maximum:
                raise Conflict("compute queue is full")
            began = monotonic()
            key = self.store.enqueue(snapshot["id"],snapshot["context"]["forecast_id"],actor,ALGORITHM,
                                     {"budget_seconds": seconds, "solver": "scipy-highs",
                                      "scipy_version": version("scipy")},self.maximum)
            stopped = Event()
            self.pending[key] = stopped
            self.pool.submit(self.run, key, snapshot, began, began+seconds, stopped)
        return key

    def cancel(self, key, actor, *, admin=False):
        with self.lock:
            run = self.store.run(key)
            if not admin and run["actor"] != actor:
                raise PermissionError
            if not self.store.finish(key, "cancelled", actor=actor):
                raise Conflict("run is already terminal")
            if key in self.pending:
                self.pending[key].set()

    def close(self):
        with self.lock:
            self.closing = True
            for event in self.pending.values():
                event.set()
        self.pool.shutdown(wait=True)

    def run(self, key, snapshot, began, deadline, stopped):
        child = None
        try:
            if stopped.is_set():
                self.store.finish(key, "cancelled", error="stopped")
                return
            if not self.store.start(key):
                return
            seconds = deadline-monotonic()
            if seconds <= 0:
                self.store.finish(key,"timed_out",error="wall budget expired in queue")
                return
            request = wire({"payload": snapshot["payload"],"context": snapshot["context"],
                            "seconds": seconds}).encode()
            env = os.environ.copy()
            env.update({
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
            })
            with TemporaryFile() as feed:
                feed.write(request)
                feed.seek(0)
                child = subprocess.Popen([sys.executable,"-m","zavoz.service.worker"], stdin=feed,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
                while not stopped.is_set() and (left := deadline-monotonic()) > 0:
                    try:
                        output, _ = child.communicate(timeout=min(.05,left))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                else:
                    child.kill()
                    child.communicate()
                    status = "cancelled" if stopped.is_set() else "timed_out"
                    self.store.finish(key,status,error="stopped" if stopped.is_set() else "wall budget expired")
                    return
            self.commit(key, output, child.returncode, began, deadline, stopped,
                        binding=(snapshot["id"], snapshot["context"]["forecast_id"]))
        except Exception:
            LOG.exception("run supervision failed")
            self.store.finish(key,"failed",error="calculation failed")
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.communicate()
            with self.lock:
                self.pending.pop(key,None)

    def commit(self, key, output, returncode, began, deadline, stopped, *, binding=None):
        if stopped.is_set():
            self.store.finish(key,"cancelled",error="stopped")
        elif monotonic() >= deadline:
            self.store.finish(key,"timed_out",error="wall budget expired")
        elif returncode:
            self.store.finish(key,"failed",error="calculation process failed")
        else:
            result, verified = json.loads(output)
            records = result.pop("alternatives")
            result["queue_and_child_seconds"] = monotonic()-began
            if monotonic() >= deadline:
                self.store.finish(key,"timed_out",error="wall budget expired")
                return
            solver_status = result["report"]["solution"]["status"]
            status = ("verified" if verified else "infeasible" if solver_status == "infeasible"
                      else "timed_out" if solver_status == "limit" else "failed")
            if status in {"timed_out", "failed"}:
                self.store.finish(key,status,error="no complete verified recommendation")
            else:
                self.store.finish(key,status,result=result,alternatives=records,deadline=deadline,binding=binding)
