"""Coalesce simultaneous identical child frames into APK-style sendB lists."""
import asyncio
import contextvars
from collections import deque
from dataclasses import dataclass


@dataclass
class Request:
    device: object
    frame: bytes
    signature: object
    callback: object
    context: object
    future: object


class HubBatches:
    """Per-hub dispatch only: never hold the hub while awaiting readbacks.

    One event-loop turn collects concurrent HA group calls. Only adjacent
    equivalent frames for distinct children merge; conflicting commands and
    repeated commands to one child remain separate and ordered. Explicit
    lists never expand to unknown, unavailable, or unrequested children.
    """

    def __init__(self, send, decode):
        self.send = send
        self.decode = decode
        self.queues = {}
        self.tasks = {}

    async def submit(self, device, frame, callback):
        endpoint = device.endpoint_mac.replace(":", "").replace("-", "").upper()
        future = asyncio.get_running_loop().create_future()
        request = Request(device, frame, self.decode(frame), callback,
                          contextvars.copy_context(), future)
        self.queues.setdefault(endpoint, deque()).append(request)
        if endpoint not in self.tasks:
            self.tasks[endpoint] = asyncio.create_task(self._flush(endpoint))
        return await future

    async def _flush(self, endpoint):
        current = []
        queue = self.queues[endpoint]
        try:
            while queue:
                await asyncio.sleep(0)
                first = queue.popleft()
                if first.future.cancelled():
                    continue
                current = [first]
                targets = {first.device.key}
                # 255 is the vendor's broadcast sentinel, not a count.
                while queue and len(current) < 254:
                    candidate = queue[0]
                    if candidate.future.cancelled():
                        queue.popleft()
                        continue
                    if candidate.signature != first.signature or candidate.device.key in targets:
                        break
                    current.append(queue.popleft())
                    targets.add(candidate.device.key)

                def sent(transport):
                    for item in current:
                        if item.callback is not None:
                            item.context.run(item.callback, transport)
                try:
                    await first.context.run(
                        asyncio.create_task,
                        self.send(first.device, first.frame,
                                  [item.device.mac for item in current], sent),
                    )
                except Exception as err:
                    for item in current:
                        if not item.future.done():
                            item.future.set_exception(err)
                else:
                    for item in current:
                        if not item.future.done():
                            item.future.set_result(None)
                current = []
        finally:
            for item in [*current, *queue]:
                if not item.future.done():
                    item.future.cancel()
            self.queues.pop(endpoint, None)
            self.tasks.pop(endpoint, None)

    async def stop(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
