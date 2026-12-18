"""One paced outbound path per Christmas endpoint, independent of transport."""

import asyncio
import inspect
import time

try:
    from .logging_utils import trace_event, error_kind, COMMAND_TRACE
except ImportError:
    from logging_utils import trace_event, error_kind, COMMAND_TRACE


class CommandPath:
    """Share a minimum wire interval across controls, reads and keepalives."""

    def __init__(self, interval=0.5, clock=None, sleep=None):
        self.interval = interval
        self.clock = clock or time.monotonic
        self.sleep = sleep or asyncio.sleep
        self.locks = {}
        self.last_sent = {}
        self.endpoint_intervals = {}
        self.active = {}
        self.waiters = {}

    async def send(self, endpoint, operation, purpose=None):
        queued = self.clock()
        trace = COMMAND_TRACE.get()
        if purpose not in {"status", "keepalive", "identity", "metadata"}:
            purpose = "command" if trace else "background"
        blocker, blocker_transaction = self.active.get(endpoint, ("none", "none"))
        depth = self.waiters.get(endpoint, 0)
        trace_event("wire_queued", queue_depth=depth, blocked_by=blocker,
                    blocked_transaction=blocker_transaction)
        self.waiters[endpoint] = depth + 1
        lock = self.locks.setdefault(endpoint, asyncio.Lock())
        held = False
        try:
            async with lock:
                held = True
                self.active[endpoint] = (purpose, trace["transaction"] if trace else "none")
                queue_ms = (self.clock() - queued) * 1000
                last = self.last_sent.get(endpoint)
                interval = self.endpoint_intervals.get(endpoint, self.interval)
                delay = 0 if last is None else interval - (self.clock() - last)
                if delay > 0:
                    await self.sleep(delay)
                trace_event("wire_ready", queue_ms=queue_ms, pacing_ms=max(0, delay) * 1000)
                started = self.clock()
                result = None
                try:
                    result = operation()
                    if inspect.isawaitable(result):
                        result = await result
                    trace_event("wire_result", outcome="unavailable" if result is False else "success",
                                wire_ms=(self.clock() - started) * 1000)
                    return result
                except asyncio.CancelledError:
                    trace_event("wire_result", outcome="cancelled")
                    raise
                except Exception as err:
                    trace_event("wire_result", outcome="failed", error=error_kind(err),
                                wire_ms=(self.clock() - started) * 1000)
                    raise
                finally:
                    # A failed drain/publish can still have reached the endpoint.
                    if result is not False:
                        self.last_sent[endpoint] = self.clock()
        finally:
            if held:
                self.active.pop(endpoint, None)
            remaining = self.waiters.get(endpoint, 1) - 1
            if remaining:
                self.waiters[endpoint] = remaining
            else:
                self.waiters.pop(endpoint, None)
