"""Authenticated Ayla transport with checked responses and refresh serialization."""

from __future__ import annotations

import secrets
import time
from ..logging_utils import COMMAND_TRACE, trace_event, error_kind
from ..protocol import packet_identity
import asyncio
from urllib.parse import quote
from typing import Any
import aiohttp
import ayla_iot_unofficial
from .model import DeviceState


class NomaError(Exception):
    """A sanitized retryable API failure."""


class NomaAuthError(NomaError):
    """Account reauthentication is required."""


class AylaTransport:
    def __init__(self, api):
        self.api = api
        self.cloud_allowed = True
        self._auth_lock = asyncio.Lock()
        self._auth_generation = 0
        self._command_locks: dict[str, asyncio.Lock] = {}
        self.local = None
        self.metadata = {}
        self.last_write_transport = {}

    async def authenticate(self):
        self._check_cloud()
        try:
            await self.api.async_sign_in()
        except ayla_iot_unofficial.AylaAuthError:
            raise NomaAuthError("NOMA iQ credentials were rejected") from None
        except Exception:
            raise NomaError("NOMA iQ sign-in failed") from None

    def _check_cloud(self):
        if not self.cloud_allowed:
            raise NomaError("Cloud access is disabled in Local only mode")

    async def _renew(self, force=False, generation=None):
        self._check_cloud()
        async with self._auth_lock:
            if force and generation is not None and generation != self._auth_generation:
                return
            try:
                if not force:
                    try:
                        self.api.check_auth()
                        return
                    except (
                        ayla_iot_unofficial.AylaAuthExpiringError,
                        ayla_iot_unofficial.AylaNotAuthedError,
                    ):
                        pass
                await self.api.async_refresh_auth()
                self._auth_generation += 1
            except ayla_iot_unofficial.AylaAuthError:
                raise NomaAuthError("NOMA iQ authentication expired") from None
            except Exception:
                raise NomaError("NOMA iQ session renewal failed") from None

    async def request(self, method, path, body=None):
        self._check_cloud()
        base = self.api.eu_ads_url if self.api.europe else self.api.ads_url
        return await self._request_json(method, base + "/apiv1/" + path, body)

    async def _request_json(self, method, url, body=None):
        await self._renew()
        for attempt in range(2):
            generation = self._auth_generation
            try:
                kwargs = {"json": body} if body is not None else {}
                async with await self.api.async_request(
                    method,
                    url,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=20),
                    **kwargs,
                ) as response:
                    if response.status == 401:
                        if attempt:
                            raise NomaAuthError(
                                "NOMA iQ rejected the refreshed session"
                            )
                    elif response.status == 403:
                        raise NomaAuthError("NOMA iQ denied account access")
                    elif response.status < 200 or response.status >= 300:
                        raise NomaError(
                            f"NOMA iQ request failed (HTTP {response.status})"
                        )
                    else:
                        try:
                            return await response.json()
                        except (ValueError, aiohttp.ClientError) as err:
                            raise NomaError("Invalid NOMA iQ response") from None
                await self._renew(force=True, generation=generation)
            except (aiohttp.ClientError, TimeoutError) as err:
                raise NomaError("NOMA iQ connection failed") from None
        raise NomaAuthError("NOMA iQ session could not be renewed")

    async def devices(self) -> dict[str, DeviceState]:
        data = await self.request("GET", "devices.json")
        if not isinstance(data, list):
            raise NomaError("Invalid NOMA iQ device list")
        limit = asyncio.Semaphore(4)

        async def read(item):
            if not isinstance(item, dict) or not isinstance(item.get("device"), dict):
                raise NomaError("Invalid NOMA iQ device entry")
            raw = item["device"]
            serial = raw.get("dsn")
            if not isinstance(serial, str) or not serial:
                return None
            async with limit:
                properties = await self.request(
                    "GET", f"dsns/{quote(serial, safe='')}/properties.json"
                )
            if not isinstance(properties, list):
                raise NomaError("Invalid NOMA iQ property list")
            props = {}
            for item in properties:
                if not isinstance(item, dict) or not isinstance(
                    item.get("property"), dict
                ):
                    raise NomaError("Invalid NOMA iQ property entry")
                prop = item["property"]
                if isinstance(prop.get("name"), str):
                    props[prop["name"]] = dict(prop)
            status = raw.get("connection_status")
            online = status.casefold() != "offline" if isinstance(status, str) else True
            return DeviceState(
                serial,
                str(raw.get("oem_model", "")).casefold(),
                str(raw.get("product_name") or raw.get("name") or "NOMA iQ"),
                props,
                online,
                raw.get("model"),
            )

        metadata = {
            item["device"]["dsn"]: item["device"]
            for item in data
            if isinstance(item, dict)
            and isinstance(item.get("device"), dict)
            and isinstance(item["device"].get("dsn"), str)
        }
        # Await every request before returning an error; do not leave orphan
        # polls running during a failed setup/reload.
        results = await asyncio.gather(
            *(read(item) for item in data), return_exceptions=True
        )
        devices = {}
        for result in results:
            if isinstance(result, BaseException):
                raise result
            if result is not None:
                devices[result.serial] = result
        self.metadata = metadata
        return devices

    async def write(self, device: DeviceState, values: list[tuple[str, Any]]):
        session, slot = packet_identity("iq:" + device.serial)
        trace = dict(session=session, transaction=secrets.token_hex(4), target_slot=slot,
                     endpoint_slot=slot, started=time.monotonic())
        token = COMMAND_TRACE.set(trace)
        trace_event("queued")
        try:
            await self._write_locked(device, values)
            # An acknowledged API/LAN write is not physical verification.
            trace_event("complete", outcome="acknowledged")
        except asyncio.CancelledError:
            trace_event("complete", outcome="cancelled")
            raise
        except ValueError:
            trace_event("complete", outcome="failed", error="api")
            raise
        except NomaError:
            trace_event("complete", outcome="failed", error="api")
            raise
        except Exception as err:
            trace_event("complete", outcome="failed", error=error_kind(err))
            raise NomaError("NOMA iQ command failed") from None
        finally:
            COMMAND_TRACE.reset(token)

    async def _write_locked(self, device: DeviceState, values: list[tuple[str, Any]]):
        # Validate the ENTIRE operation before writing any property. Never
        # mutate API snapshots or assume a successful HTTP request moved hardware.
        for name, value in values:
            device.validate(name, value)
        async with self._command_locks.setdefault(device.serial, asyncio.Lock()):
            trace = COMMAND_TRACE.get()
            trace_event("acquired", queue_ms=(time.monotonic() - trace["started"]) * 1000)
            if (
                self.local
                and self.local.connected(device.serial)
                and all(self.local.supports(device, name) for name, _ in values)
            ):
                trace_event("transport", transport="ayla_lan")
                self.last_write_transport[device.serial] = "local"
                await self.local.write(device, values)
                return
            trace_event("transport", transport="ayla_cloud")
            self.last_write_transport[device.serial] = "cloud"
            for name, value in values:
                response = await self.request(
                    "POST",
                    f"dsns/{quote(device.serial, safe='')}/properties/{quote(name, safe='')}/datapoints.json",
                    {"datapoint": {"value": value}},
                )
                if not isinstance(response, dict) or not isinstance(
                    response.get("datapoint"), dict
                ):
                    raise NomaError("NOMA iQ did not acknowledge the property write")
