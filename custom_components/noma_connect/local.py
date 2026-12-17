"""Advanced Christmas LAN transport, matching the Android socket path.

One shared TCP listener accepts only endpoints already discovered in a configured
account. Discovery advertises HA's IPv4 address in the app's byte order.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time

from .protocol import log_packet, normalize_mac, packet_identity, parse_message, verify_frame
from .command_path import CommandPath

_LOGGER = logging.getLogger(__name__)

_DATA_KEY = "noma_christmas_lan"
WRITE_TIMEOUT = 3
KEEPALIVE_INTERVAL = 3
MAX_MISSED_KEEPALIVES = 3
DISCOVERY_RETRY_INTERVAL = 60
APP_DISCOVERY_GRACE = 120


def message_length(data):
    """Return a complete report length, or zero until more bytes arrive."""
    if not data:
        return 0
    if data[0] == 0xD5:
        return data[1] + 3 if len(data) >= 2 else 0
    if data.startswith(b"Bdata"):
        return 11 + data[12] + 3 if len(data) >= 13 else 0
    if data.startswith(b"ble"):
        return 4 + data[3] * 7 if len(data) >= 4 else 0
    for prefix, length in (
        (b"mac", 16),
        (b"wifiv=", 16),
        (b"timer=", 12),
        (b"Bswitch", 14),
        (b"Bbright", 14),
        (b"Btheme", 13),
        (b"Bcolor", 15),
        (b"switch", 7),
        (b"bright", 7),
        (b"mode", 5),
        (b"color", 8),
    ):
        if data.startswith(prefix):
            return length
    return 0


class ChristmasLocal:
    """Shared LAN listener with per-account device ownership."""

    def __init__(self, host):
        self.host = host
        self.clients = set()
        self.connections = {}
        self.online = {}
        self.child_presence = {}
        self.network_mode = {}
        self.server = None
        self.discovery = None
        self.tasks = set()
        self.discovery_after = 0.0
        self.command_path = CommandPath()
        self.writer_endpoints = {}
        self.endpoint_addresses = {}
        self.retry_after = {}

    @classmethod
    async def acquire(cls, hass, host, client):
        lock = hass.data.setdefault(_DATA_KEY + "_lock", asyncio.Lock())
        async with lock:
            local = hass.data.get(_DATA_KEY)
            if local is not None and local.host != host:
                raise ValueError(
                    "Christmas accounts must use the same LAN callback address"
                )
            if local is None:
                local = cls(host)
                try:
                    local.server = await asyncio.start_server(
                        local.accept, host, 8080, limit=4096
                    )
                    local.discovery = asyncio.create_task(local.advertise())
                except BaseException:
                    await local.close()
                    raise
                hass.data[_DATA_KEY] = local
            local.clients.add(client)
            return local

    def owners(self, endpoint):
        return [
            client
            for client in self.clients
            if endpoint in {normalize_mac(mac) for mac in client._endpoint_macs()}
        ]

    def connected(self, endpoint):
        writer = self.connections.get(normalize_mac(endpoint))
        return writer is not None and not writer.is_closing()

    async def _write(self, writer, payload, on_sent=None):
        endpoint = self.writer_endpoints.get(writer, f"pending:{id(writer)}")

        async def write():
            if writer.is_closing():
                return False
            try:
                writer.write(payload)
                if on_sent is not None:
                    on_sent()
                await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT)
            except (OSError, TimeoutError):
                # A queued write may have reached the device. Retire the socket
                # but propagate the uncertainty; never replay it via cloud.
                writer.close()
                raise
            return True

        return await self.command_path.send(endpoint, write)

    async def async_send(self, endpoint, payload, on_sent=None):
        writer = self.connections.get(normalize_mac(endpoint))
        if writer is None or writer.is_closing():
            return False
        return await self._write(writer, payload, on_sent=on_sent)

    def send(self, endpoint, payload):
        """Legacy enqueue hook; all actual writes still use the shared path."""
        if not self.connected(endpoint):
            return False
        task = asyncio.create_task(self.async_send(endpoint, payload))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return True

    def app_discovery(self, payload, source):
        """Yield the shared LAN session to a validated vendor-app advertisement."""
        try:
            peer = ipaddress.IPv4Address(source)
        except ipaddress.AddressValueError:
            return
        if str(peer) == self.host or not peer.is_private or peer.is_unspecified:
            return
        addresses = (peer.packed, peer.packed[::-1])
        if payload not in addresses and not (
            len(payload) == 7
            and payload[0] == 0xA5
            and payload[-1] == 0x5A
            and payload[2:6] in addresses
        ):
            return
        self.discovery_after = time.monotonic() + APP_DISCOVERY_GRACE
        for writer in self.connections.values():
            writer.close()

    def discovery_due(self, now):
        """Never redirect connected endpoints, or compete with an active app."""
        return not any(self.connected(mac) for mac in self.connections) and (
            now >= self.discovery_after
        )

    def discovery_targets(self, now):
        """Retry lost known endpoints without redirecting healthy sessions."""
        if now < self.discovery_after:
            return []
        targets = []
        for endpoint, address in self.endpoint_addresses.items():
            if (self.owners(endpoint) and not self.connected(endpoint)
                    and now >= self.retry_after.get(endpoint, 0)):
                session, slot = packet_identity(endpoint)
                _LOGGER.debug("NOMA local recovery session=%s endpoint_slot=%d", session, slot)
                targets.append((address, 5987))
                self.retry_after[endpoint] = now + DISCOVERY_RETRY_INTERVAL
        if not self.endpoint_addresses and self.discovery_due(now):
            targets.append(("255.255.255.255", 5987))
            self.discovery_after = now + DISCOVERY_RETRY_INTERVAL
        return list(dict.fromkeys(targets))

    async def advertise(self):
        address = ipaddress.IPv4Address(self.host).packed
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver = None
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", 5987))
            sock.setblocking(False)
            loop = asyncio.get_running_loop()

            async def receive_app_discovery():
                while True:
                    payload, source = await loop.sock_recvfrom(sock, 64)
                    self.app_discovery(payload, source[0])

            receiver = asyncio.create_task(receive_app_discovery())
            while True:
                now = time.monotonic()
                for target in self.discovery_targets(now):
                    try:
                        await loop.sock_sendto(sock, address, target)
                    except OSError:
                        # A transient routing error must not stop recovery.
                        continue
                await asyncio.sleep(1)
        finally:
            if receiver:
                receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)
            sock.close()

    def notify(self, endpoint):
        for client in self.owners(endpoint):
            if client._state_callback:
                client._state_callback()

    async def accept(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        endpoint = None
        try:
            # The app's identity query is read-only. Some endpoints wait for it.
            await self._write(writer, b"mac?")
            # The app identifies endpoints by ASCII MAC at offsets 3..14.
            hello = await asyncio.wait_for(reader.readexactly(16), 10)
            endpoint = normalize_mac(hello[3:15].decode("ascii"))
            if len(endpoint) != 12 or not all(
                c in "0123456789ABCDEF" for c in endpoint
            ):
                return
            if hello[15] not in (0x61, 0xFF) or not self.owners(endpoint):
                return
            log_packet("lan", endpoint, hello)
            pending_key = f"pending:{id(writer)}"
            self.command_path.locks.pop(pending_key, None)
            last_sent = self.command_path.last_sent.pop(pending_key, None)
            if last_sent is not None:
                self.command_path.last_sent[endpoint] = max(
                    last_sent, self.command_path.last_sent.get(endpoint, 0)
                )
            self.writer_endpoints[writer] = endpoint
            peer = writer.get_extra_info("peername")
            if peer:
                self.endpoint_addresses[endpoint] = peer[0]
            self.retry_after.pop(endpoint, None)
            # MyApp.i0: flag 16 selects Ethernet (0) or Wi-Fi (1).
            previous = self.connections.get(endpoint)
            self.connections[endpoint] = writer
            self.online[endpoint] = {}
            self.child_presence.pop(endpoint, None)
            self.network_mode.pop(endpoint, None)
            if previous:
                previous.close()
            self.notify(endpoint)
            if hello[15] == 0xFF:
                await self._write(writer, b"ble?")
            else:
                # MyApp.i0: a known direct endpoint is asked for its Wi-Fi
                # version; its wifiv= reply is followed by getT.
                await self._write(writer, b"getWifiVersion")
            pending_flags = hello[15] == 0xFF
            buffer = bytearray()
            missed = 0
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        reader.read(1024), KEEPALIVE_INTERVAL
                    )
                except TimeoutError:
                    missed += 1
                    if missed > MAX_MISSED_KEEPALIVES:
                        break
                    # Android MyApp.l.e(): query after three seconds of silence.
                    # These queries read identity/presence; they never alter lights.
                    await self._write(writer, b"ble?" if hello[15] == 0xFF else b"mac?")
                    continue
                missed = 0
                if not chunk:
                    break
                log_packet("lan-chunk", endpoint, chunk)
                buffer.extend(chunk)
                while buffer:
                    if pending_flags:
                        if buffer[0] in (0, 1):
                            if len(buffer) < 2:
                                break
                            if buffer[1] in (0, 1):
                                self.network_mode[endpoint] = (
                                    "ethernet" if buffer[0] == 0 else "wifi"
                                )
                                del buffer[:2]
                                self.notify(endpoint)
                        pending_flags = False
                        if not buffer:
                            break
                    length = message_length(buffer)
                    if length == 0:
                        # Retain partial known prefixes, discard unsupported noise.
                        prefixes = (
                            b"Bdata",
                            b"mac",
                            b"wifiv=",
                            b"timer=",
                            b"ble",
                            b"Bswitch",
                            b"Bbright",
                            b"Btheme",
                            b"Bcolor",
                            b"switch",
                            b"bright",
                            b"mode",
                            b"color",
                        )
                        if (
                            buffer[0] == 0xD5
                            and len(buffer) < 2
                            or buffer.startswith(b"Bdata")
                            and len(buffer) < 13
                            or any(prefix.startswith(buffer) for prefix in prefixes)
                        ):
                            break
                        del buffer[0]
                        continue
                    if length < 6 and buffer[0] == 0xD5:
                        del buffer[0]
                        continue
                    if length > 4096:
                        return
                    if len(buffer) < length:
                        break
                    report = bytes(buffer[:length])
                    del buffer[:length]
                    log_packet("lan", endpoint, report)
                    frame = report[11:] if report.startswith(b"Bdata") else report
                    if frame.startswith(b"\xd5") and not verify_frame(frame):
                        continue
                    if report.startswith(b"mac") and report[15] == 0xFF:
                        pending_flags = True
                    if report.startswith(b"wifiv=") and hello[15] == 0x61:
                        await self._write(writer, b"getT")
                    updates = parse_message(endpoint, report)
                    if report.startswith(b"ble"):
                        previous_presence = self.child_presence.get(endpoint)
                        snapshot = {u.mac_key: u.updates["online"] for u in updates}
                        self.child_presence[endpoint] = (time.monotonic(), snapshot)
                        if (
                            previous_presence is None
                            or previous_presence[1] != snapshot
                        ):
                            self.notify(endpoint)
                    for update in updates:
                        self.online[endpoint][update.mac_key] = update.updates.get(
                            "online", True
                        )
                    for client in self.owners(endpoint):
                        for update in updates:
                            if "online" not in update.updates:
                                update.updates["online"] = True
                        client._apply_updates(updates)
                if len(buffer) > 4096:
                    return
        except OSError, TimeoutError, UnicodeError, asyncio.IncompleteReadError:
            pass
        finally:
            if endpoint and self.connections.get(endpoint) is writer:
                self.connections.pop(endpoint, None)
                session, slot = packet_identity(endpoint)
                _LOGGER.debug("NOMA local session ended session=%s endpoint_slot=%d", session, slot)
                self.retry_after.pop(endpoint, None)
                self.online.pop(endpoint, None)
                self.child_presence.pop(endpoint, None)
                self.network_mode.pop(endpoint, None)
                self.notify(endpoint)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            self.writer_endpoints.pop(writer, None)
            self.tasks.discard(task)

    async def release(self, hass, client):
        lock = hass.data.setdefault(_DATA_KEY + "_lock", asyncio.Lock())
        async with lock:
            self.clients.discard(client)
            for endpoint, writer in list(self.connections.items()):
                if not self.owners(endpoint):
                    self.connections.pop(endpoint, None)
                    self.online.pop(endpoint, None)
                    writer.close()
            if not self.clients:
                hass.data.pop(_DATA_KEY, None)
                await self.close()

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        if self.discovery:
            self.discovery.cancel()
            await asyncio.gather(self.discovery, return_exceptions=True)
        for writer in self.connections.values():
            writer.close()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*list(self.tasks), return_exceptions=True)
        self.connections.clear()
        self.online.clear()
