"""Background execution of runs inside the API process.

Single-worker assumption: executions run on threads of this process, bounded by a semaphore.
The orchestrator's lease still guarantees one executor per run, even if two API processes
were (incorrectly) started. A crashed process leaves its runs leased until LEASE_SECONDS pass,
after which they can be resumed.
"""
import logging
import threading
from typing import Callable

from .. import db, orchestrator
from . import events

log = logging.getLogger("agentops.api.executor")


class Busy(Exception):
    pass


class Executor:
    def __init__(self, max_concurrent: int, inline: bool = False):
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._inline = inline
        self._threads: list[threading.Thread] = []

    def acquire(self) -> None:
        """Reserve capacity *before* creating a run, so a busy server never leaves orphaned runs."""
        if not self._slots.acquire(blocking=False):
            raise Busy("all execution slots are in use; try again shortly")

    def release(self) -> None:
        self._slots.release()

    def start(self, run_id: str, gateway_factory: Callable) -> None:
        """Run orchestrator.execute for run_id. Caller must hold a slot from acquire()."""
        if self._inline:
            self._run(run_id, gateway_factory)
            return
        t = threading.Thread(target=self._run, args=(run_id, gateway_factory), name=f"run-{run_id[:8]}", daemon=True)
        self._threads = [x for x in self._threads if x.is_alive()] + [t]
        t.start()

    def join(self, timeout: float = 30) -> None:
        for t in list(self._threads):
            t.join(timeout)

    def _run(self, run_id: str, gateway_factory: Callable) -> None:
        try:
            events.record(run_id, "api", "api", "execution", "execution started")
            run = orchestrator.execute(run_id, events.emitter(run_id), gateway=gateway_factory())
            events.record(run_id, "api", "api", "execution", f"execution finished: {run['status']}")
        except orchestrator.WorkflowError as e:  # e.g. another worker holds the lease
            events.record(run_id, "api", "api", "error", f"execution refused: {e}")
        except Exception as e:  # never kill the server thread; the run stays resumable
            log.exception("execution of %s crashed", run_id)
            events.record(run_id, "api", "api", "error", f"execution crashed: {type(e).__name__}")
        finally:
            self._slots.release()
            if not self._inline:
                db.close()
                events.close()
