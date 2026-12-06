"""A small process pool that cannot hang when a worker dies.

Why not `concurrent.futures.ProcessPoolExecutor`: all its workers share one result
pipe, and the parent keeps that pipe's write end open. If a worker is killed while
it is part-way through writing a result, the parent blocks forever waiting for the
rest of the message. The other workers also block on the lock the dead worker held.
This was reproduced here 3 times out of 3 (a SIGKILL mid-send) and is fixed by design:

* each worker has its **own** task and result pipe, and the parent closes its copy
  of the worker's write end, so a worker's death reads as end-of-file at once;
* a watchdog kills a worker whose chunk takes longer than `chunk_timeout`;
* a chunk whose worker died is re-run on a fresh worker; if that worker dies too,
  the chunk runs in the parent process (the old "retry, then serial" policy);
* after `max_respawns` deaths the pool stops respawning and the rest runs serially.

Results are returned in chunk order, so output stays identical for any worker count.
"""

from __future__ import annotations

import signal
import time
from collections import deque
from collections.abc import Callable, Sequence
from multiprocessing.connection import Connection, wait
from multiprocessing.context import BaseContext
from typing import Any

# One chunk per worker at a time. Queuing a second chunk in the pipe was tried and
# deadlocks: the parent blocks writing it while the worker blocks writing its result.


def _worker_main(task_r: Connection, res_w: Connection, init: Callable[..., None], initargs: tuple,
                 fn_lookup: Callable[[], Callable[[Any], Any]]) -> None:  # fmt: skip
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C goes to the parent, which stops the workers
    init(*initargs)
    fn = fn_lookup()
    while True:
        try:
            msg = task_r.recv()
        except (EOFError, OSError):
            return
        if msg is None:
            return
        cid, payload = msg
        res_w.send((cid, fn(payload)))


class _Worker:
    def __init__(self, ctx: BaseContext, init: Callable[..., None], initargs: tuple, fn_lookup: Callable[[], Any]) -> None:
        task_r, self.task_w = ctx.Pipe(duplex=False)
        self.res_r, res_w = ctx.Pipe(duplex=False)
        self.proc = ctx.Process(target=_worker_main, args=(task_r, res_w, init, initargs, fn_lookup), daemon=True)  # type: ignore[attr-defined]
        self.proc.start()
        task_r.close()  # the parent keeps only its own ends: the worker's death becomes EOF here
        res_w.close()

    def stop(self, kill: bool = False) -> None:
        if not kill:
            try:
                self.task_w.send(None)
            except OSError:
                kill = True
        self.proc.join(timeout=0 if kill else 2)
        if self.proc.is_alive():
            self.proc.kill()
            self.proc.join()
        for c in (self.task_w, self.res_r):
            c.close()


class SafePool:
    def __init__(self, n: int, ctx: BaseContext, init: Callable[..., None], initargs: tuple,
                 fn_lookup: Callable[[], Callable[[Any], Any]], local_fn: Callable[[], Callable[[Any], Any]],
                 chunk_timeout: float = 60.0, max_respawns: int = 8) -> None:  # fmt: skip
        self._spawn = lambda: _Worker(ctx, init, initargs, fn_lookup)
        self._local = local_fn
        self.chunk_timeout = chunk_timeout
        self.respawns_left = max_respawns
        self.workers: list[_Worker] = [self._spawn() for _ in range(n)]
        self.events: list[str] = []

    def map(self, chunks: Sequence[Any], label: Callable[[int], str] = str) -> list[Any]:
        results: list[Any] = [None] * len(chunks)
        done = [False] * len(chunks)
        pending = deque(range(len(chunks)))
        deaths = [0] * len(chunks)
        busy: dict[_Worker, tuple[int, float]] = {}  # worker -> (chunk, when it started)

        def finish_locally(cid: int) -> None:
            results[cid], done[cid] = self._local()(chunks[cid]), True

        def died(w: _Worker, why: str) -> None:
            cid, _ = busy.pop(w)
            w.stop(kill=True)
            self.workers.remove(w)
            if self.respawns_left > 0:
                self.respawns_left -= 1
                self.workers.append(self._spawn())
            deaths[cid] += 1
            if deaths[cid] >= 2:
                finish_locally(cid)
                self.events.append(f"worker crashed ({why}) on {label(cid)} twice; ran it in-process")
            elif not self.workers:
                finish_locally(cid)
                self.events.append(f"worker crashed ({why}) on {label(cid)}; no workers left, ran it in-process")
            else:
                pending.appendleft(cid)
                self.events.append(f"worker crashed ({why}) on {label(cid)}; retried on a fresh worker")

        while not all(done):
            for w in [w for w in self.workers if w not in busy]:
                if not pending:
                    break
                cid = pending.popleft()
                busy[w] = (cid, time.monotonic())
                try:
                    w.task_w.send((cid, chunks[cid]))
                except OSError:  # it died while idle
                    died(w, "pipe closed")
            if not busy:
                if pending and not self.workers:  # every worker gone and no respawns left
                    finish_locally(pending.popleft())
                continue
            readers = {w.res_r: w for w in busy}
            for r in wait(list(readers), timeout=1.0):
                w = readers[r]  # type: ignore[index]
                try:
                    cid, out = w.res_r.recv()
                except (EOFError, OSError):  # died, possibly part-way through sending
                    died(w, "exited")
                    continue
                busy.pop(w)
                results[cid], done[cid] = out, True
            now = time.monotonic()
            for w, (_cid, started) in list(busy.items()):
                if now - started > self.chunk_timeout:
                    died(w, f"no result in {self.chunk_timeout:.0f} s")
        return results

    def close(self, kill: bool = False) -> None:
        """Graceful when idle; kill=True on an error path, where a worker may be mid-send."""
        for w in self.workers:
            w.stop(kill=kill)
        self.workers.clear()
