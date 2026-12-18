"""One paced outbound path per Christmas endpoint, independent of transport."""

import asyncio
import inspect
import time

try:
    from .logging_utils import trace_event, error_kind
except ImportError:
    from logging_utils import trace_event, error_kind


class CommandPath:
    """Share a minimum wire interval across controls, reads and keepalives."""

    def __init__(self, interval=0.5, clock=None, sleep=None):
        self.interval = interval
        self.clock = clock or time.monotonic
        self.sleep = sleep or asyncio.sleep
        self.locks = {}
        self.last_sent = {}
        self.endpoint_intervals = {}

    async def send(self, endpoint, operation):
        queued = self.clock()
        trace_event("wire_queued")
        lock = self.locks.setdefault(endpoint, asyncio.Lock())
        async with lock:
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
