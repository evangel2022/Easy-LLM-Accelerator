"""Serial, admission-aware request scheduler with FIFO queue and cancellation."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from .errors import QueueFullError, QueueTimeoutError, RequestCancelledError


@dataclass
class Ticket:
    request_id: str
    model_id: str
    created_at: float = field(default_factory=time.time)
    state: str = "new"  # new|queued|active|done|cancelled|timeout|error
    queued_at: float | None = None
    acquired_at: float | None = None
    wait_ms: float | None = None
    cancel_requested: bool = False
    priority: int = 0


class RequestScheduler:
    def __init__(self, max_queue: int = 8, queue_timeout_s: float = 120.0):
        self.max_queue = max(0, int(max_queue))
        self.queue_timeout_s = float(queue_timeout_s)
        self._cond = asyncio.Condition()
        self._queue: list[Ticket] = []
        self._active: Ticket | None = None
        self.stats = {"served": 0, "cancelled_queued": 0, "cancelled_active": 0,
                      "timeouts": 0, "rejected_queue_full": 0}

    async def acquire(self, ticket: Ticket, timeout: float | None = None) -> float:
        timeout = self.queue_timeout_s if timeout is None else float(timeout)
        async with self._cond:
            if self._active is None and not self._queue:
                ticket.state = "active"
                ticket.acquired_at = time.time()
                ticket.wait_ms = 0.0
                self._active = ticket
                return 0.0
            if len(self._queue) >= self.max_queue:
                self.stats["rejected_queue_full"] += 1
                ticket.state = "error"
                raise QueueFullError(
                    f"queue is full (max_queue={self.max_queue}); try again later",
                    details={"max_queue": self.max_queue, "queue_depth": len(self._queue)},
                )
            ticket.state = "queued"
            ticket.queued_at = time.time()
            self._queue.append(ticket)
            self._cond.notify_all()
            deadline = time.monotonic() + max(0.0, timeout)
            while ticket.state == "queued" and not ticket.cancel_requested:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if ticket in self._queue:
                        self._queue.remove(ticket)
                    ticket.state = "timeout"
                    self.stats["timeouts"] += 1
                    self._cond.notify_all()
                    raise QueueTimeoutError(
                        f"request waited more than {timeout:.1f}s in queue",
                        details={"queue_timeout_s": timeout, "queue_depth": len(self._queue)},
                    )
                try:
                    await asyncio.wait_for(self._cond.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    pass
            if ticket.cancel_requested:
                ticket.state = "cancelled"
                if ticket in self._queue:
                    self._queue.remove(ticket)
                self.stats["cancelled_queued"] += 1
                self._cond.notify_all()
                raise RequestCancelledError("request cancelled while queued", details={"request_id": ticket.request_id})
            ticket.wait_ms = (ticket.acquired_at - ticket.created_at) * 1000.0
            return ticket.wait_ms

    async def release(self, ticket: Ticket) -> None:
        async with self._cond:
            if self._active is not ticket:
                # A late release must never disturb another active request.
                return
            self._active = None
            self.stats["served"] += 1
            now = time.time()
            while self._queue:
                nxt = self._queue.pop(0)
                if nxt.cancel_requested or nxt.state == "cancelled":
                    nxt.state = "cancelled"
                    self.stats["cancelled_queued"] += 1
                    continue
                nxt.state = "active"
                nxt.acquired_at = now
                self._active = nxt
                break
            self._cond.notify_all()

    async def cancel(self, ticket: Ticket) -> str:
        async with self._cond:
            if ticket.state == "queued" or ticket in self._queue:
                ticket.cancel_requested = True
                if ticket in self._queue:
                    self._queue.remove(ticket)
                ticket.state = "cancelled"
                self._cond.notify_all()
                return "cancelled_queued"
            if self._active is ticket:
                ticket.cancel_requested = True
                self.stats["cancelled_active"] += 1
                return "cancel_requested_active"
            return "not_active"

    def position(self, ticket: Ticket) -> int | None:
        try:
            return self._queue.index(ticket) + 1
        except ValueError:
            return 1 if ticket is self._active else None

    def snapshot(self) -> dict:
        return {
            "max_queue": self.max_queue,
            "queue_timeout_s": self.queue_timeout_s,
            "queue_depth": len(self._queue),
            "active_request_id": self._active.request_id if self._active else None,
            "stats": dict(self.stats),
        }
