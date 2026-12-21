"""Advanced Christmas LAN transport, matching the Android socket path.

One shared TCP listener accepts only endpoints already discovered in a configured
account. Discovery advertises HA's IPv4 address in the app's byte order.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import itertools
import socket
import time

from .protocol import log_packet, normalize_mac, packet_identity, parse_message, verify_frame, dexor_frame
from .logging_utils import sample, background_done
from .command_path import CommandPath

_LOGGER = logging.getLogger(__name__)

_DATA_KEY = "noma_christmas_lan"
WRITE_TIMEOUT = 3
KEEPALIVE_INTERVAL = 3
MAX_MISSED_KEEPALIVES = 3
DISCOVERY_RETRY_INTERVAL = 60
APP_DISCOVERY_GRACE = 120
BROADCAST_ADDRESS = "255.255.255.255"
# Unicast recovery attempts per lost endpoint before escalating to one
# broadcast advertisement (the form the vendor app itself sends, and the
# only form a reload ever used). Broadcasts are additionally throttled
# globally so healthy endpoints are not repeatedly redirected.
RECOVERY_UNICAST_ATTEMPTS = 2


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
        self.refresh_after_app = set()
        self.app_recovery_endpoints = set()
        self.command_path = CommandPath()
        self.writer_endpoints = {}
        self._rejections = {}
        self._connection_ids = itertools.count(1)
        self.endpoint_addresses = {}
        self.retry_after = {}
        self.recovery_attempts = {}
        self.broadcast_after = 0.0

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
                    local.discovery.add_done_callback(lambda task: background_done(task, _LOGGER, "discovery"))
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

        purpose = {b"ble?": "keepalive", b"mac?": "identity",
                   b"getT": "metadata", b"getWifiVersion": "metadata"}.get(payload)
        if purpose is None:
            frame = payload
            if payload.startswith(b"sendB") and len(payload) >= 6 and payload[5] != 255:
                frame = payload[6 + payload[5] * 6:]
            decoded = dexor_frame(frame)
            if decoded and decoded[0] == 0xA6:
                purpose = "status"
        return await self.command_path.send(endpoint, write, purpose=purpose)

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
        task.add_done_callback(lambda task: background_done(task, _LOGGER, "local_send"))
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
        now = time.monotonic()
        yielded = len(self.connections)
        handoff_needed = now >= self.discovery_after or any(
            not writer.is_closing() for writer in self.connections.values()
        )
        # Log the yield transition only, without addresses, so a session
        # ending because we handed LAN control to the app is distinguishable
        # from an endpoint going silent. Repeated advertisements while the
        # grace is already active only extend it.
        if now >= self.discovery_after:
            _LOGGER.debug(
                "NOMA local session yielded to vendor app sessions=%d grace_seconds=%d",
                yielded,
                APP_DISCOVERY_GRACE,
            )
        else:
            suppressed = sample(("local", "vendor_app_active"))
            if suppressed is not None:
                _LOGGER.debug("NOMA vendor app active; local recovery deferred grace_seconds=%d suppressed=%d",
                              APP_DISCOVERY_GRACE, suppressed)
        self.discovery_after = now + APP_DISCOVERY_GRACE
        self.refresh_after_app.update(self.connections)
        self.app_recovery_endpoints.update(self.connections)
        for writer in self.connections.values():
            writer.close()
        if handoff_needed:
            for client in self.clients:
                handoff = getattr(client, "local_yielded", None)
                if handoff:
                    handoff()

    def discovery_due(self, now):
        """Never redirect connected endpoints, or compete with an active app."""
        return not any(self.connected(mac) for mac in self.connections) and (
            now >= self.discovery_after
        )

    def discovery_targets(self, now):
        """Retry lost known endpoints, escalating to broadcast if needed.

        Returns ``((host, port), kind)`` pairs where kind is ``"unicast"``
        or ``"broadcast"``. A lost endpoint first gets
        RECOVERY_UNICAST_ATTEMPTS advertisements directly to its last known
        address; if it still has not reconnected, one broadcast
        advertisement is sent instead, because an endpoint that has been in
        a vendor-app session (or whose address changed) may only answer
        the broadcast form. The broadcast carries this host's own callback
        address, so a healthy endpoint that hears it is redirected back to
        the same controller it is already connected to, and broadcasts are
        throttled to one per retry interval across all endpoints. Vendor
        app grace suppresses every form of recovery advertisement.
        """
        if now < self.discovery_after:
            return []
        targets = []
        # Once vendor advertisements stop for the full grace period, use
        # the vendor's broadcast form (as on initial load), once and under
        # the same global throttle. No unicast-only delay after app use.
        app_recovery = {
            endpoint for endpoint in self.app_recovery_endpoints
            if self.owners(endpoint) and not self.connected(endpoint)
        }
        broadcast_due = bool(app_recovery) and now >= self.broadcast_after
        if broadcast_due:
            self.app_recovery_endpoints.difference_update(app_recovery)
            for endpoint in app_recovery:
                self.retry_after[endpoint] = now + DISCOVERY_RETRY_INTERVAL
                self.recovery_attempts.pop(endpoint, None)
            _LOGGER.debug("NOMA local recovery after vendor app kind=broadcast endpoints=%d",
                          len(app_recovery))
        for endpoint, address in list(self.endpoint_addresses.items()):
            if not self.owners(endpoint):
                self.recovery_attempts.pop(endpoint, None)
                continue
            if self.connected(endpoint):
                self.recovery_attempts.pop(endpoint, None)
                continue
            if now < self.retry_after.get(endpoint, 0):
                continue
            attempt = self.recovery_attempts.get(endpoint, 0) + 1
            session, slot = packet_identity(endpoint)
            if attempt > RECOVERY_UNICAST_ATTEMPTS and now >= self.broadcast_after:
                broadcast_due = True
                # Restart the unicast cycle; if the broadcast also fails,
                # the endpoint escalates again after the same attempts.
                self.recovery_attempts[endpoint] = 0
                _LOGGER.debug(
                    "NOMA local recovery session=%s endpoint_slot=%d kind=broadcast attempt=%d",
                    session, slot, attempt,
                )
            else:
                # Hold at the threshold while a broadcast is throttled so
                # the next retry after the throttle expires escalates.
                self.recovery_attempts[endpoint] = min(
                    attempt, RECOVERY_UNICAST_ATTEMPTS
                )
                targets.append(((address, 5987), "unicast"))
                _LOGGER.debug(
                    "NOMA local recovery session=%s endpoint_slot=%d kind=unicast attempt=%d",
                    session, slot, attempt,
                )
            self.retry_after[endpoint] = now + DISCOVERY_RETRY_INTERVAL
        if broadcast_due:
            targets.append(((BROADCAST_ADDRESS, 5987), "broadcast"))
            self.broadcast_after = now + DISCOVERY_RETRY_INTERVAL
        if (
            not self.endpoint_addresses
            and self.discovery_due(now)
            and now >= self.broadcast_after
        ):
            targets.append(((BROADCAST_ADDRESS, 5987), "broadcast"))
            self.broadcast_after = now + DISCOVERY_RETRY_INTERVAL
            _LOGGER.debug("NOMA local discovery kind=broadcast")
        # Dedupe by destination, preserving order (several lost endpoints
        # share the one broadcast; identical unicast addresses collapse).
        seen = set()
        unique = []
        for target, kind in targets:
            if target not in seen:
                seen.add(target)
                unique.append((target, kind))
        return unique

    async def advertise(self):
        address = ipaddress.IPv4Address(self.host).packed
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver = None
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # LAN discovery must listen on every interface to hear the
            # hub and the vendor app; payloads are validated before use.
            sock.bind(("0.0.0.0", 5987))  # codeql[py/bind-socket-all-network-interfaces]
            sock.setblocking(False)
            loop = asyncio.get_running_loop()

            async def receive_app_discovery():
                while True:
                    payload, source = await loop.sock_recvfrom(sock, 64)
                    self.app_discovery(payload, source[0])

            receiver = asyncio.create_task(receive_app_discovery())
            while True:
                now = time.monotonic()
                for target, kind in self.discovery_targets(now):
                    try:
                        await loop.sock_sendto(sock, address, target)
                    except OSError as err:
                        # A transient routing error must not stop recovery,
                        # but it must not look like a successful attempt.
                        # Exception type only: the text may carry addresses.
                        _LOGGER.debug(
                            "NOMA local discovery send failed kind=%s error=%s",
                            kind,
                            type(err).__name__,
                        )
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

    def _reject(self, reason, identity=None):
        now = time.monotonic()
        if reason == "http_probe":
            return
        last, count = self._rejections.get(reason, (None, 0))
        if last is not None and now - last < 60:
            self._rejections[reason] = (last, count + 1)
            return
        self._rejections[reason] = (now, 0)
        identity = identity or {}
        _LOGGER.debug(
            "NOMA local connection rejected reason=%s suppressed=%d session=%s connection=%d peer_slot=%d peer_class=%s prefix_kind=%s failure_kind=%s identity_bytes=%d skipped_bytes=%d pre_reports=%d",
            reason, count, identity.get("session", "unknown"), identity.get("connection", 0), identity.get("peer_slot", 0),
            identity.get("peer_class", "unknown"), identity.get("prefix_kind", "none"),
            identity.get("failure_kind", "none"), identity.get("identity_bytes", 0),
            identity.get("skipped_bytes", 0), identity.get("pre_reports", 0),
        )

    async def _read_identity(self, reader, identity=None):
        """Allow known early reports before mac, without trusting their sender."""
        identity = identity if identity is not None else {}
        async def read(size):
            try:
                data = await reader.readexactly(size)
            except asyncio.IncompleteReadError as err:
                identity["identity_bytes"] = identity.get("identity_bytes", 0) + len(err.partial)
                raise
            identity["identity_bytes"] = identity.get("identity_bytes", 0) + len(data)
            return data

        skipped = 0
        while skipped < 1024:
            prefix = await read(3)
            known = {b"mac": "mac", b"ble": "ble", b"Bda": "Bdata", b"wif": "wifiv", b"tim": "timer", b"Bsw": "Bswitch", b"Bbr": "Bbright", b"Bth": "Btheme", b"Bco": "Bcolor", b"swi": "switch", b"bri": "bright", b"mod": "mode", b"col": "color"}
            kind = known.get(prefix, "http_like" if prefix in (b"GET", b"POS", b"HEA") else "tls_like" if prefix[:2] == b"\x16\x03" else "binary" if prefix[:1] == b"\xd5" else "unknown")
            identity.setdefault("prefix_kind", kind)
            identity["failure_kind"] = kind
            if prefix == b"mac":
                return prefix + await read(13)
            if prefix == b"ble":
                count = await read(1)
                size = count[0] * 7
                if skipped + 4 + size > 1024:
                    break
                await read(size)
                skipped += 4 + size
                identity["skipped_bytes"] = skipped
                identity["pre_reports"] = identity.get("pre_reports", 0) + 1
                _LOGGER.debug("NOMA local pre-identity report kind=ble bytes=%d", 4 + size)
            elif prefix == b"Bda":
                header = prefix + await read(10)
                if not header.startswith(b"Bdata") or header[11] != 0xD5:
                    break
                size = header[12] + 1
                if skipped + 13 + size > 1024:
                    break
                frame = header[11:] + await read(size)
                if not verify_frame(frame):
                    identity["failure_kind"] = "invalid_Bdata_frame"
                    break
                skipped += 13 + size
                identity["skipped_bytes"] = skipped
                identity["pre_reports"] = identity.get("pre_reports", 0) + 1
                _LOGGER.debug("NOMA local pre-identity report kind=Bdata bytes=%d", 13 + size)
            else:
                fixed = {
                    b"wif": (b"wifiv=", 16), b"tim": (b"timer=", 12),
                    b"Bsw": (b"Bswitch", 14), b"Bbr": (b"Bbright", 14),
                    b"Bth": (b"Btheme", 13), b"Bco": (b"Bcolor", 15),
                    b"swi": (b"switch", 7), b"bri": (b"bright", 7),
                    b"mod": (b"mode", 5), b"col": (b"color", 8),
                }
                if prefix not in fixed:
                    break
                expected, length = fixed[prefix]
                if skipped + length > 1024:
                    break
                report = prefix + await read(length - 3)
                if not report.startswith(expected):
                    break
                skipped += length
                identity["skipped_bytes"] = skipped
                identity["pre_reports"] = identity.get("pre_reports", 0) + 1
                _LOGGER.debug("NOMA local pre-identity report kind=%s bytes=%d", kind, length)
        raise ValueError("identity framing")

    async def accept(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        endpoint = None
        end_reason = "eof"
        peer = writer.get_extra_info("peername")
        address = peer[0] if isinstance(peer, tuple) and peer and isinstance(peer[0], str) else None
        session, peer_slot = packet_identity("peer:" + address) if address else (packet_identity("unknown_peer")[0], 0)
        identity = dict(session=session, connection=next(self._connection_ids), peer_slot=peer_slot,
                        peer_class="known_endpoint" if address and address in self.endpoint_addresses.values() else "unmapped")
        try:
            # The app's identity query is read-only. Some endpoints wait for it.
            await self._write(writer, b"mac?")
            # The app identifies endpoints by ASCII MAC at offsets 3..14.
            try:
                hello = await asyncio.wait_for(self._read_identity(reader, identity), 10)
            except ValueError:
                # Port 8080 also receives unrelated HTTP probes. Those are
                # not Christmas endpoints and should not look like device
                # handshake failures.
                if identity.get("prefix_kind") == "http_like":
                    self._reject("http_probe", identity)
                else:
                    self._reject("unexpected_identity_framing", identity)
                return
            endpoint = normalize_mac(hello[3:15].decode("ascii"))
            if len(endpoint) != 12 or not all(
                c in "0123456789ABCDEF" for c in endpoint
            ):
                # Categorical reason only; never log the claimed identity.
                self._reject("invalid_identity", identity)
                return
            if hello[15] not in (0x61, 0xFF):
                self._reject("unsupported_flag", identity)
                return
            if not self.owners(endpoint):
                self._reject("unconfigured_endpoint", identity)
                return
            _LOGGER.debug("NOMA local identity accepted session=%s connection=%d peer_slot=%d endpoint_slot=%d", session, identity["connection"], peer_slot, packet_identity(endpoint)[1])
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
            self.recovery_attempts.pop(endpoint, None)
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
                # After the vendor app releases the LAN session, child
                # state may have changed while Home Assistant was not
                # receiving hub reports.
                self.app_recovery_endpoints.discard(endpoint)
                if endpoint in self.refresh_after_app:
                    self.refresh_after_app.discard(endpoint)
                    for client in self.owners(endpoint):
                        client.request_all_status()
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
                        end_reason = "keepalive_timeout"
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
                        self._reject("oversized_report", identity)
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
                    self._reject("oversized_report", identity)
                    return
        except UnicodeError:
            self._reject("invalid_identity", identity)
        except TimeoutError, asyncio.IncompleteReadError:
            end_reason = "timeout_or_incomplete"
            if endpoint is None:
                self._reject("incomplete_identity", identity)
        except OSError:
            end_reason = "network_error"
            suppressed = sample(("local", "network_error"))
            if suppressed is not None:
                _LOGGER.debug("NOMA local transport failed reason=network_error suppressed=%d", suppressed)
        finally:
            if endpoint and self.connections.get(endpoint) is writer:
                self.connections.pop(endpoint, None)
                session, slot = packet_identity(endpoint)
                _LOGGER.debug("NOMA local session ended session=%s endpoint_slot=%d reason=%s", session, slot, end_reason)
                self.retry_after.pop(endpoint, None)
                self.online.pop(endpoint, None)
                self.child_presence.pop(endpoint, None)
                self.network_mode.pop(endpoint, None)
                self.notify(endpoint)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                _LOGGER.debug("NOMA local close failed reason=network_error")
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
