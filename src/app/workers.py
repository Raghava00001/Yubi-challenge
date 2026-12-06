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

import time
from collections import deque
from collections.abc import Callable, Sequence
from multiprocessing.connection import Connection, wait
from multiprocessing.context import BaseContext
from typing import Any

# One chunk per worker at a time. Two (one queued in the pipe) was tried and deadlocks:
# the parent blocks writing the queued chunk while the worker blocks writing its result.
PREFETCH = 1


def _worker_main(task_r: Connection, res_w: Connection, init: Callable[..., None], initargs: tuple,
                 fn_lookup: Callable[[], Callable[[Any], Any]]) -> None:  # fmt: skip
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
        # progress[w] = when w last started a chunk or returned a result (watchdog clock)
        inflight: dict[_Worker, deque[int]] = {}
        progress: dict[_Worker, float] = {}

        def run_local(cid: int) -> None:
            results[cid], done[cid] = self._local()(chunks[cid]), True

        def died(w: _Worker, why: str) -> None:
            lost = inflight.pop(w, deque())
            progress.pop(w, None)
            w.stop(kill=True)
            self.workers.remove(w)
            if self.respawns_left > 0:
                self.respawns_left -= 1
                self.workers.append(self._spawn())
            if not lost:
                return
            running = lost[0]  # the chunk it was working on; the queued ones never started
            deaths[running] += 1
            if deaths[running] >= 2 or not self.workers:
                run_local(running)
                self.events.append(f"worker crashed ({why}) on {label(running)} twice; ran it in-process")
            else:
                self.events.append(f"worker crashed ({why}) on {label(running)}; retried on a fresh worker")
            for cid in reversed(lost):
                if not done[cid]:
                    pending.appendleft(cid)

        while not all(done):
            for w in list(self.workers):
                q = inflight.setdefault(w, deque())
                while pending and len(q) < PREFETCH:
                    cid = pending.popleft()
                    if not q:
                        progress[w] = time.monotonic()
                    q.append(cid)
                    try:
                        w.task_w.send((cid, chunks[cid]))
                    except OSError:
                        died(w, "pipe closed")
                        break
            busy = {w.res_r: w for w, q in inflight.items() if q}
            if not busy:
                if pending and not self.workers:  # every worker gone and no respawns left
                    run_local(pending.popleft())
                continue
            for r in wait(list(busy), timeout=1.0):
                w = busy[r]  # type: ignore[index]
                try:
                    cid, out = w.res_r.recv()
                except (EOFError, OSError):
                    died(w, "exited")
                    continue
                inflight[w].remove(cid)
                progress[w] = time.monotonic()
                results[cid], done[cid] = out, True
            now = time.monotonic()
            for w, q in list(inflight.items()):
                if q and now - progress[w] > self.chunk_timeout:
                    died(w, f"no result in {self.chunk_timeout:.0f} s")
        return results

    def close(self, kill: bool = False) -> None:
        """Graceful when idle; kill=True on an error path, where a worker may be mid-send."""
        for w in self.workers:
            w.stop(kill=kill)
        self.workers.clear()
