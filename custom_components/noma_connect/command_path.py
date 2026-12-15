"""One paced outbound path per Christmas endpoint, independent of transport."""

import asyncio
import inspect
import time


class CommandPath:
    """Share a minimum wire interval across controls, reads and keepalives."""

    def __init__(self, interval=0.5, clock=None, sleep=None):
        self.interval = interval
        self.clock = clock or time.monotonic
        self.sleep = sleep or asyncio.sleep
        self.locks = {}
        self.last_sent = {}

    async def send(self, endpoint, operation):
        lock = self.locks.setdefault(endpoint, asyncio.Lock())
        async with lock:
            last = self.last_sent.get(endpoint)
            delay = 0 if last is None else self.interval - (self.clock() - last)
            if delay > 0:
                await self.sleep(delay)
            result = None
            try:
                result = operation()
                if inspect.isawaitable(result):
                    result = await result
                return result
            finally:
                # A failed drain/publish can still have reached the endpoint.
                if result is not False:
                    self.last_sent[endpoint] = self.clock()
