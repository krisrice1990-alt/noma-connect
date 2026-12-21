"""Async client for the NOMA Advanced Christmas cloud.

HA-free: this module knows nothing about Home Assistant. It implements,
exactly like the Android app:

* REST login at noma-api.echo-xm.com (OAuth2 password grant using the
  app's own hard-coded client credentials) and /device/searchlist.
* Guest AWS credentials from the app's Cognito Identity pool
  (GetId -> GetCredentialsForIdentity, no user identity, like the app).
* MQTT over WebSocket to the app's AWS IoT endpoint using a SigV4
  presigned URL and paho-mqtt in its own thread, with callbacks
  marshalled onto the asyncio event loop.
"""

from __future__ import annotations

import asyncio
import copy
import contextvars
import hashlib
import hmac
import json
import logging
import ssl
import secrets
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import aiohttp

try:  # Home Assistant package context
    from .const import (
        API_ACCEPT_HEADER,
        API_LINELIST_URL,
        API_SEARCHLIST_URL,
        API_TOKEN_URL,
        AWS_REGION,
        COGNITO_IDENTITY_POOL_ID,
        COGNITO_IDENTITY_URL,
        CREDENTIAL_REFRESH_MARGIN,
        EFFECT_MODE_RAW,
        SOLID_THEME_IDS,
        THEME_RGB,
        IOT_ENDPOINT,
        IOT_PORT,
        OAUTH_CLIENT_ID,
        OAUTH_CLIENT_SECRET,
        OP_COMBO,
        OP_DIMMER,
        OP_LIGHTSHOW,
        OP_MOTION,
        OP_POWER,
        OP_READ_AIRBLOWN,
        OP_READ_STATUS,
        OP_READ_TYPE,
        OP_SPEED,
        OP_THEME,
        PUBLISH_TOPIC_TEMPLATE,
        SUBSCRIBE_TOPIC_TEMPLATE,
    )
    from .protocol import (
        NomaDevice,
        StateUpdate,
        build_frame,
        build_rgb_frames,
        dexor_frame,
        log_packet,
        merge_searchlist,
        normalize_mac,
        packet_identity,
        parse_message,
        parse_searchlist,
        wrap_sendb,
    )
except ImportError:  # standalone / test context
    from const import (  # type: ignore[no-redef]
        API_ACCEPT_HEADER,
        API_LINELIST_URL,
        API_SEARCHLIST_URL,
        API_TOKEN_URL,
        AWS_REGION,
        COGNITO_IDENTITY_POOL_ID,
        COGNITO_IDENTITY_URL,
        CREDENTIAL_REFRESH_MARGIN,
        EFFECT_MODE_RAW,
        SOLID_THEME_IDS,
        THEME_RGB,
        IOT_ENDPOINT,
        IOT_PORT,
        OAUTH_CLIENT_ID,
        OAUTH_CLIENT_SECRET,
        OP_COMBO,
        OP_DIMMER,
        OP_LIGHTSHOW,
        OP_MOTION,
        OP_POWER,
        OP_READ_AIRBLOWN,
        OP_READ_STATUS,
        OP_READ_TYPE,
        OP_SPEED,
        OP_THEME,
        PUBLISH_TOPIC_TEMPLATE,
        SUBSCRIBE_TOPIC_TEMPLATE,
    )
    from protocol import (  # type: ignore[no-redef]
        NomaDevice,
        StateUpdate,
        build_frame,
        build_rgb_frames,
        dexor_frame,
        log_packet,
        merge_searchlist,
        normalize_mac,
        packet_identity,
        parse_message,
        parse_searchlist,
        wrap_sendb,
    )

try:
    from .logging_utils import COMMAND_TRACE, trace_event, error_kind, sample, background_done
except ImportError:
    from logging_utils import COMMAND_TRACE, trace_event, error_kind, sample, background_done

_LOGGER = logging.getLogger(__name__)


class NomaError(Exception):
    """Base error for the NOMA client."""


class NomaAuthError(NomaError):
    """The account credentials were rejected (re-login will not help)."""


class NomaApiError(NomaError):
    """The cloud API or transport failed in a retryable way."""


# ---------------------------------------------------------------------------
# REST client
# ---------------------------------------------------------------------------


class NomaRestClient:
    """OAuth2 login + device list against noma-api.echo-xm.com."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self.cloud_allowed = True
        self._access_token: Optional[str] = None
        self._refresh_token: Optional[str] = None

    @property
    def access_token(self) -> Optional[str]:
        return self._access_token

    async def async_login(self) -> None:
        """Log in with the account email/password (password grant)."""
        if not self.cloud_allowed:
            raise NomaApiError("Cloud access is disabled in Local only mode")
        form = {
            "username": self._email,
            "password": self._password,
            "grant_type": "password",
            "client_id": OAUTH_CLIENT_ID,
            "client_secret": OAUTH_CLIENT_SECRET,
        }
        try:
            async with self._session.post(
                API_TOKEN_URL,
                data=form,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status in (400, 401, 403):
                    raise NomaAuthError(f"NOMA login rejected (HTTP {resp.status})")
                if resp.status != 200:
                    raise NomaApiError(f"NOMA login failed (HTTP {resp.status})")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise NomaApiError("NOMA login request failed") from None
        if not isinstance(body, dict) or not body.get("access_token"):
            raise NomaAuthError("NOMA login response carried no access token")
        self._access_token = body["access_token"]
        self._refresh_token = body.get("refresh_token")

    async def _async_get(self, url: str) -> Any:
        """Authenticated GET with one re-login retry on 401."""
        if not self.cloud_allowed:
            raise NomaApiError("Cloud access is disabled in Local only mode")
        for attempt in (1, 2):
            if self._access_token is None:
                await self.async_login()
            headers = {
                "Authorization": f"Bearer {self._access_token}",
                "Accept": API_ACCEPT_HEADER,
            }
            try:
                async with self._session.get(
                    url, headers=headers, timeout=aiohttp.ClientTimeout(total=30)
                ) as resp:
                    if resp.status == 401:
                        if attempt == 1:
                            # Token expired/revoked: the app simply logs in
                            # again with the stored password. Do the same.
                            self._access_token = None
                            continue
                        raise NomaAuthError("NOMA API kept rejecting the token")
                    if resp.status != 200:
                        raise NomaApiError(f"NOMA API request failed (HTTP {resp.status})")
                    return await resp.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                raise NomaApiError("NOMA API request failed") from None
        raise NomaApiError("unreachable")  # pragma: no cover

    async def async_get_searchlist(self) -> list[NomaDevice]:
        """Fetch and parse the account's full device list."""
        data = await self._async_get(API_SEARCHLIST_URL)
        if not isinstance(data, dict):
            raise NomaApiError("Unexpected /device/searchlist response shape")
        return parse_searchlist(data)

    async def async_get_linelist(self) -> list[str]:
        """Fetch the list of currently-online device MACs."""
        data = await self._async_get(API_LINELIST_URL)
        if not isinstance(data, dict) or not isinstance(data.get("devices"), list):
            raise NomaApiError("Invalid NOMA online-status response")
        macs: list[str] = []
        for entry in data["devices"]:
            if (
                isinstance(entry, dict)
                and isinstance(entry.get("mac"), str)
                and entry["mac"]
            ):
                macs.append(entry["mac"])
            elif isinstance(entry, str) and entry:
                macs.append(entry)
            else:
                raise NomaApiError("Invalid NOMA online-status device")
        for mac in macs:
            normalized = normalize_mac(mac)
            if len(normalized) != 12 or any(
                c not in "0123456789ABCDEF" for c in normalized
            ):
                raise NomaApiError("Invalid NOMA online-status address")
        return macs

    async def async_validate(self) -> list[NomaDevice]:
        """Login + searchlist, used by the config flow to prove the
        credentials work before an entry is created."""
        await self.async_login()
        return await self.async_get_searchlist()


# ---------------------------------------------------------------------------
# Cognito guest credentials + SigV4 presigned IoT websocket URL
# ---------------------------------------------------------------------------


class AwsGuestCredentials:
    """Temporary guest credentials from the app's Cognito Identity pool."""

    def __init__(
        self,
        access_key_id: str,
        secret_access_key: str,
        session_token: str,
        expiration: Optional[float],
    ) -> None:
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.session_token = session_token
        # Unix epoch seconds; AWS guest credentials last about an hour.
        self.expiration = expiration or (time.time() + 3600)

    def expires_within(self, seconds: float) -> bool:
        return time.time() + seconds >= self.expiration


async def async_get_guest_credentials(
    session: aiohttp.ClientSession,
) -> AwsGuestCredentials:
    """GetId -> GetCredentialsForIdentity with no logins, like the app."""

    async def _call(target: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityService.{target}",
        }
        try:
            async with session.post(
                COGNITO_IDENTITY_URL,
                data=json.dumps(payload),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status != 200:
                    raise NomaApiError(f"Cognito {target} failed (HTTP {resp.status})")
                return body
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise NomaApiError(f"Cognito {target} request failed") from None

    identity = await _call("GetId", {"IdentityPoolId": COGNITO_IDENTITY_POOL_ID})
    identity_id = identity.get("IdentityId")
    if not identity_id:
        raise NomaApiError("Cognito GetId returned no identity id")
    result = await _call("GetCredentialsForIdentity", {"IdentityId": identity_id})
    creds = result.get("Credentials") or {}
    if not creds.get("AccessKeyId") or not creds.get("SecretKey"):
        raise NomaApiError("Cognito returned no guest credentials")
    return AwsGuestCredentials(
        access_key_id=creds["AccessKeyId"],
        secret_access_key=creds["SecretKey"],
        session_token=creds.get("SessionToken", ""),
        expiration=creds.get("Expiration"),
    )


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def build_iot_websocket_path(creds: AwsGuestCredentials) -> str:
    """SigV4-presigned /mqtt path for AWS IoT MQTT-over-WebSocket.

    Follows the AWS recipe the app's AWSIotMqttManager uses internally:
    the session token is appended *after* the signature is computed.
    """
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    scope = f"{date_stamp}/{AWS_REGION}/iotdevicegateway/aws4_request"

    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{creds.access_key_id}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-SignedHeaders": "host",
    }
    canonical_qs = "&".join(
        f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
        for k, v in sorted(query.items())
    )
    canonical_request = "\n".join(
        [
            "GET",
            "/mqtt",
            canonical_qs,
            f"host:{IOT_ENDPOINT}",
            "",
            "host",
            hashlib.sha256(b"").hexdigest(),
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_date = _sign(("AWS4" + creds.secret_access_key).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, AWS_REGION)
    k_service = _sign(k_region, "iotdevicegateway")
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(
        k_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    path = f"/mqtt?{canonical_qs}&X-Amz-Signature={signature}"
    if creds.session_token:
        path += "&X-Amz-Security-Token=" + urllib.parse.quote(
            creds.session_token, safe="-_.~"
        )
    return path


# ---------------------------------------------------------------------------
# MQTT client (paho in its own thread)
# ---------------------------------------------------------------------------


class NomaMqttClient:
    """Persistent MQTT-over-WebSocket connection to the app's IoT endpoint."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_update: Callable[[list[StateUpdate]], None],
        on_connection: Callable[[bool], None],
    ) -> None:
        self._loop = loop
        self._on_update = on_update
        self._on_connection = on_connection
        self._client: Any = None
        self._connected = False
        self._topics: list[str] = []
        self._creds: Optional[AwsGuestCredentials] = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def credentials(self) -> Optional[AwsGuestCredentials]:
        return self._creds

    def set_endpoints(self, endpoint_macs: list[str]) -> None:
        """(Re)build the subscription list from the account's endpoints
        (standalone devices + hubs)."""
        self._topics = [
            SUBSCRIBE_TOPIC_TEMPLATE.format(mac=mac) for mac in endpoint_macs
        ]
        if self._client is not None and self._connected:
            for topic in self._topics:
                self._client.subscribe(topic, qos=0)

    async def async_connect(self, creds: AwsGuestCredentials) -> None:
        # Cancelling an executor await does not stop its thread. Finish the
        # attempt before unload closes it, so it cannot reconnect after unload.
        pending = self._loop.run_in_executor(None, self._connect_blocking, creds)
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            try:
                await pending
            except Exception:  # noqa: BLE001 - preserve cancellation over transport failure
                _LOGGER.debug("NOMA connection attempt ended during cancellation")
            raise
        self._creds = creds

    def _connect_blocking(self, creds: AwsGuestCredentials) -> None:
        import paho.mqtt.client as mqtt  # deferred: heavy-ish import

        self._connected = False
        self._loop.call_soon_threadsafe(self._on_connection, False)
        if self._client is not None:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:  # noqa: BLE001 - best effort teardown
                _LOGGER.debug("NOMA MQTT teardown failed reason=unexpected")
            self._client = None

        client_kwargs: dict[str, Any] = {}
        # paho-mqtt 2.x (the version Home Assistant ships and pins in its
        # package constraints) wants an explicit callback API version.
        # VERSION1 keeps the 1.x callback signatures used by the handlers
        # below. The guard keeps paho 1.x working too.
        if hasattr(mqtt, "CallbackAPIVersion"):
            client_kwargs["callback_api_version"] = mqtt.CallbackAPIVersion.VERSION1
        client = mqtt.Client(
            **client_kwargs,
            client_id=str(uuid.uuid4()),
            transport="websockets",
            protocol=mqtt.MQTTv311,
        )
        client.ws_set_options(path=build_iot_websocket_path(creds))
        client.tls_set_context(ssl.create_default_context())
        client.reconnect_delay_set(min_delay=5, max_delay=300)
        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        self._client = client
        try:
            client.connect(IOT_ENDPOINT, IOT_PORT, keepalive=60)
            client.loop_start()
        except Exception:
            self._client = None
            self._stop_blocking(client)
            raise

    async def async_refresh_credentials(self, creds: AwsGuestCredentials) -> None:
        """Reconnect with fresh credentials before the old ones expire."""
        _LOGGER.debug("Refreshing AWS guest credentials for MQTT reconnect")
        await self.async_connect(creds)

    async def async_disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await self._loop.run_in_executor(None, self._stop_blocking, client)
        self._connected = False

    @staticmethod
    def _stop_blocking(client: Any) -> None:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("NOMA MQTT teardown failed reason=unexpected")

    # -- paho callbacks (run on paho's thread) -----------------------------

    def _handle_connect(self, client, userdata, flags, rc):  # noqa: ANN001
        if client is not self._client:
            return
        if rc == 0:
            self._connected = True
            for topic in self._topics:
                client.subscribe(topic, qos=0)
            _LOGGER.debug(
                "NOMA MQTT connected; subscribed to %d topics", len(self._topics)
            )
        else:
            self._connected = False
            _LOGGER.warning("NOMA MQTT connect failed, rc=%s", rc)
        self._loop.call_soon_threadsafe(self._on_connection, self._connected)

    def _handle_disconnect(self, client, userdata, rc):  # noqa: ANN001
        if client is not self._client:
            return
        self._connected = False
        if rc != 0:
            _LOGGER.debug("NOMA MQTT disconnected unexpectedly, rc=%s", rc)
        self._loop.call_soon_threadsafe(self._on_connection, False)

    def _handle_message(self, client, userdata, msg):  # noqa: ANN001
        try:
            topic = msg.topic or ""
            endpoint_mac = topic.rsplit("/", 1)[-1]
            log_packet("mqtt", endpoint_mac, bytes(msg.payload))
            updates = parse_message(endpoint_mac, bytes(msg.payload))
        except Exception:  # noqa: BLE001 - never crash paho's thread
            suppressed = sample(("mqtt", "callback_failure"))
            if suppressed is not None:
                _LOGGER.debug("NOMA MQTT callback failed reason=unexpected suppressed=%d", suppressed)
            return
        if updates:
            self._loop.call_soon_threadsafe(self._on_update, updates)

    # -- publishing ---------------------------------------------------------

    def publish(self, endpoint_mac: str, payload: bytes) -> None:
        """Publish raw bytes to an endpoint's command topic (QoS 0)."""
        if self._client is None or not self._connected:
            raise NomaApiError("NOMA MQTT is disconnected; command was not sent")
        topic = PUBLISH_TOPIC_TEMPLATE.format(mac=endpoint_mac)
        try:
            result = self._client.publish(topic, payload, qos=0)
        except Exception:  # noqa: BLE001
            raise NomaApiError("NOMA MQTT could not send the command") from None
        if result.rc != 0:
            raise NomaApiError(f"NOMA MQTT rejected the command (rc={result.rc})")


# ---------------------------------------------------------------------------
# High-level client: REST + MQTT + device registry + commands
# ---------------------------------------------------------------------------


try:
    from .command_path import CommandPath
    from .hub_batch import HubBatches
except ImportError:
    from command_path import CommandPath
    from hub_batch import HubBatches


CONTROL_VERIFY_TIMEOUT = 3.0
# Within one attempt's verify budget, re-send the read-only status query
# at this interval: a hub busy applying rapid writes may drop or coalesce
# the first query, and waiting out the full timeout before re-asking
# turned that into a ~3.4s confirmation.
CONTROL_VERIFY_REASK_INTERVAL = 0.9
# A matching report can arrive just after the attempt deadline. Keep the
# attempt open briefly so that in-flight reply confirms the command
# instead of starting another status read.
CONTROL_VERIFY_GRACE = 0.35


class NomaClient:
    """Owns the account session: device registry, MQTT, commands."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
    ) -> None:
        self.rest = NomaRestClient(session, email, password)
        self._session = session
        self.devices: dict[str, NomaDevice] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._state_callback: Optional[Callable[[], None]] = None
        self._mqtt: Optional[NomaMqttClient] = None
        self._cred_task: Optional[asyncio.Task] = None
        self._mqtt_needs_connect = True
        self._mqtt_connect_lock = asyncio.Lock()
        self._yield_task = None
        self.local = None
        self.local_only = False
        self._status_task: asyncio.Task | None = None
        self._control_locks = {}
        self._gen1_locks = {}
        self._gen1_reports = {}
        self.command_path = CommandPath()
        self._hub_batches = HubBatches(self._async_send_wire, dexor_frame)
        # APK child-status scheduling uses 500 ms, separate from writes.
        # This gate never holds the shared wire while waiting for a reply.
        self.hub_status_path = CommandPath(interval=0.5)
        self.status_sleep = asyncio.sleep
        self._control_tasks = set()
        self._staged_frames = None
        self._verifications = {}
        self._controls_stopped = False
        self._assumed_state_callback = None
        self._assumed_save_tasks = set()

    # -- wiring -------------------------------------------------------------

    def set_state_callback(self, callback: Callable[[], None]) -> None:
        """Callback invoked (on the event loop) whenever device state
        changes via MQTT push."""
        self._state_callback = callback

    def set_assumed_state_callback(self, callback) -> None:
        """Async callback persisting a string's assumed state."""
        self._assumed_state_callback = callback

    def _schedule_assumed_save(self, device) -> None:
        """Persist assumed state after a genuine report replaces it."""
        if self._assumed_state_callback is None or device.is_hub:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._save_assumed_safely(device))
        self._assumed_save_tasks.add(task)
        task.add_done_callback(self._assumed_save_tasks.discard)

    async def _save_assumed_safely(self, device) -> None:
        try:
            await self._assumed_state_callback(device)
        except Exception as err:  # persistence must not fail a command
            _LOGGER.debug(
                "NOMA assumed state save failed (%s)", type(err).__name__
            )

    @property
    def mqtt_connected(self) -> bool:
        return bool(self._mqtt and self._mqtt.connected)

    def device_available(self, device):
        endpoint = normalize_mac(device.endpoint_mac)
        local = bool(
            self.local
            and self.local.connected(endpoint)
            and (
                not device.hub_mac
                or self.local.online.get(endpoint, {}).get(device.key, False)
            )
        )
        return local or bool(device.online and self.mqtt_connected)

    # -- device list ----------------------------------------------------------

    async def async_refresh_devices(self) -> dict[str, NomaDevice]:
        """Re-fetch searchlist and merge it into the live registry."""
        fresh = await self.rest.async_get_searchlist()
        self.devices = merge_searchlist(self.devices, fresh)
        if self._mqtt is not None:
            self._mqtt.set_endpoints(self._endpoint_macs())
        return self.devices

    def _endpoint_macs(self) -> list[str]:
        """MACs that own an MQTT topic: standalone devices and hubs."""
        return [d.mac for d in self.devices.values() if d.hub_mac is None]

    def get_device(self, mac: str) -> Optional[NomaDevice]:
        return self.devices.get(normalize_mac(mac))

    # -- MQTT lifecycle ----------------------------------------------------

    async def async_start_mqtt(self) -> None:
        """Fetch guest credentials and open the MQTT connection."""
        if self._cred_task is not None and not self._cred_task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._mqtt = NomaMqttClient(
            self._loop, self._apply_updates, self._connection_changed
        )
        self._mqtt.set_endpoints(self._endpoint_macs())
        self._mqtt_needs_connect = True
        try:
            await self._async_connect_mqtt()
        except asyncio.CancelledError:
            await self._mqtt.async_disconnect()
            raise
        except Exception as err:  # noqa: BLE001 - keep recovery alive for transport failures
            # Never log the exception text: a transport may include its signed URL.
            _LOGGER.warning(
                "NOMA MQTT startup failed (%s); retrying in 60 seconds",
                type(err).__name__,
            )
        self._cred_task = asyncio.create_task(
            self._credential_watchdog(), name="noma_mqtt_recovery"
        )

    async def _async_connect_mqtt(self) -> None:
        """Serialize reconnects from the watchdog and a local-session handoff."""
        async with self._mqtt_connect_lock:
            self._mqtt_needs_connect = True
            creds = await async_get_guest_credentials(self._session)
            assert self._mqtt is not None
            await self._mqtt.async_refresh_credentials(creds)
            self._mqtt_needs_connect = False

    def local_yielded(self) -> None:
        """Restore the Auto cloud report path without competing for LAN."""
        if self.local_only or self._controls_stopped or self._mqtt is None:
            return
        if self._yield_task is not None and not self._yield_task.done():
            return
        self._yield_task = asyncio.create_task(self._recover_cloud_after_yield())
        self._yield_task.add_done_callback(
            lambda task: background_done(task, _LOGGER, "app_cloud_handoff"))

    async def _recover_cloud_after_yield(self) -> None:
        try:
            if not self.mqtt_connected:
                await self._async_connect_mqtt()
            # A connected broker is not evidence that reports are flowing.
            # Reassert subscriptions, then request read-only child state.
            self._mqtt.set_endpoints(self._endpoint_macs())
            self.request_all_status()
            _LOGGER.debug("NOMA Auto cloud handoff ready; state refresh requested")
        except Exception as err:  # noqa: BLE001 - preserve watchdog recovery
            self._mqtt_needs_connect = True
            _LOGGER.debug("NOMA Auto cloud handoff pending error=%s; watchdog will retry",
                          type(err).__name__)

    async def async_stop(self) -> None:
        self._controls_stopped = True
        if self._yield_task is not None:
            self._yield_task.cancel()
            await asyncio.gather(self._yield_task, return_exceptions=True)
            self._yield_task = None
        controls = list(self._control_tasks)
        for task in controls:
            task.cancel()
        await asyncio.gather(*controls, return_exceptions=True)
        await self._hub_batches.stop()
        for pending in self._verifications.values():
            pending["event"].set()
        if self._status_task is not None:
            self._status_task.cancel()
            await asyncio.gather(self._status_task, return_exceptions=True)
            self._status_task = None
        if self._cred_task is not None:
            self._cred_task.cancel()
            try:
                await self._cred_task
            except asyncio.CancelledError:
                pass
            self._cred_task = None
        if self._mqtt is not None:
            await self._mqtt.async_disconnect()
            self._mqtt = None

    async def _credential_watchdog(self) -> None:
        """Refresh guest credentials before expiry and reconnect MQTT
        with a fresh presigned URL (the old URL cannot be reused)."""
        while True:
            await asyncio.sleep(60)
            if self._mqtt is None:
                continue
            creds = self._mqtt.credentials
            if (
                self._mqtt_needs_connect
                or not self._mqtt.connected
                or creds is None
                or creds.expires_within(CREDENTIAL_REFRESH_MARGIN)
            ):
                try:
                    await self._async_connect_mqtt()
                except Exception as err:  # noqa: BLE001 - the recovery task must survive
                    _LOGGER.warning(
                        "NOMA MQTT renewal/reconnect failed (%s); retrying in 60 seconds",
                        type(err).__name__,
                    )

    # -- MQTT callbacks (already on the event loop) -------------------------

    def _apply_updates(self, updates: list[StateUpdate]) -> None:
        changed = False
        for update in updates:
            session, target_slot = packet_identity(update.mac_key)
            device = self.devices.get(update.mac_key)
            routine = set(update.updates) == {"online"} and device is not None and device.online == update.updates["online"]
            suppressed = sample((session, target_slot, "online")) if routine else 0
            pending_now = self._verifications.get(update.mac_key)
            if device is None:
                disposition = "unknown_device"
            elif pending_now is not None:
                disposition = "held"
            else:
                disposition = "applied"
            changed_fields = []
            if device is not None:
                changed_fields = sorted(
                    name for name, value in update.updates.items()
                    if getattr(device, name, None) != value
                )
            if suppressed is not None:
                power = update.updates.get("power")
                brightness = update.updates.get("brightness")
                theme = update.updates.get("theme")
                if "rgb" in update.updates and update.updates.get("rgb") != (0, 0, 0):
                    rgb = "reported"
                elif {"power", "brightness", "theme"} & set(update.updates):
                    rgb = "absent"
                else:
                    rgb = "none"
                _LOGGER.debug(
                    "NOMA state report fields: %s session=%s target_slot=%d suppressed=%d disposition=%s changed=%s power=%s brightness=%s theme=%s rgb=%s",
                    sorted(update.updates), session, target_slot, suppressed, disposition,
                    changed_fields or "-",
                    "on" if power is True else "off" if power is False else "-",
                    brightness if type(brightness) is int else "-",
                    theme if type(theme) is int else "-",
                    rgb,
                )
            if device is None:
                continue
            captured = self._gen1_reports.get(update.mac_key)
            if captured is not None:
                captured.update(update.updates)
            # Colour 0 is "no colour reported" (the parser already omits
            # it; guard here too so no path can overwrite a known or
            # commanded colour with black, or clear its assumed marking).
            genuine = {
                k: v
                for k, v in update.updates.items()
                if not (k == "rgb" and v == (0, 0, 0))
            }
            pending = self._verifications.get(update.mac_key)
            if pending is not None:
                # Only hub controls wait for full A6 readbacks. Gen 1 uses
                # assumed command state and consumes reports immediately.
                if pending["reading"]:
                    # A report resolves the wait when it carries every
                    # field this command must verify. Demanding a full
                    # power+brightness+theme report even for a plain
                    # power toggle ignored partial reports that already
                    # proved the commanded state and burned the whole
                    # verify timeout. Missing/black rgb stays
                    # unverifiable (assumed), as before, so it is not
                    # required to be present.
                    required = set(pending["expected"]) - {"rgb"}
                    complete = (
                        required.issubset(update.updates)
                        and not required.intersection(update.derived_fields)
                    )
                    report = update
                    if complete:
                        pending["last_report"] = report
                        pending["rgb_unverified"] = (
                            "rgb" in pending["expected"]
                            and report.updates.get("rgb") in (None, (0, 0, 0))
                        )
                        pending["confirmed"] = all(
                            self._report_matches(k, report.updates.get(k), v)
                            for k, v in pending["expected"].items()
                        )
                        mismatched = sorted(
                            k for k, v in pending["expected"].items()
                            if not self._report_matches(k, report.updates.get(k), v)
                        )
                        trace_event(
                            "read_result", trace=pending.get("trace"),
                            outcome="matched" if pending["confirmed"] else "mismatch",
                            fields=sorted(report.updates),
                            mismatch_fields=mismatched or None,
                            source=pending.get("confirmation_source", "status_read"),
                        )
                        pending["event"].set()
                        if pending["confirmed"]:
                            # Publish the matching report immediately so
                            # Home Assistant does not wait for the verify
                            # loop to unwind.
                            for attr, value in genuine.items():
                                if attr in {"power", "brightness", "theme", "effect", "speed", "rgb"}:
                                    device.mark_reported([attr])
                                if getattr(device, attr, None) != value:
                                    setattr(device, attr, value)
                                    changed = True
                            if set(device.assumed_fields) & set(genuine):
                                changed = True
                            device.clear_assumed(list(genuine))
                    else:
                        trace_event("read_ignored", trace=pending.get("trace"), outcome="partial", fields=sorted(report.updates))
                # Unconfirmed reports stay held until the wait finishes.
                continue
            if device.assumed_fields:
                remaining = [f for f in device.assumed_fields if f not in genuine]
                if remaining != device.assumed_fields:
                    replaced = set(device.assumed_fields) - set(remaining)
                    device.clear_assumed(replaced)
                    changed = True
                    if replaced & {"power", "rgb", "theme", "effect", "speed"}:
                        self._schedule_assumed_save(device)
            for attr, value in genuine.items():
                if attr in {"power", "brightness", "theme", "effect", "speed", "rgb"}:
                    device.mark_reported([attr])
                if getattr(device, attr, None) != value:
                    setattr(device, attr, value)
                    changed = True
        if changed and self._state_callback is not None:
            self._state_callback()

    @staticmethod
    def _report_matches(field_name, reported, expected) -> bool:
        """Whether one readback field confirms the commanded value.

        Missing/black rgb is unverifiable, not a mismatch: some hub
        strings never report their colour. A genuine non-black colour
        must still match exactly. Theme 46 is the reported custom-RGB
        state for a commanded DIY palette (modelled as 45), so the two
        confirm each other; every other field must match exactly.
        """
        if field_name == "rgb" and reported in (None, (0, 0, 0)):
            return True
        if field_name == "theme" and {reported, expected} == {45, 46}:
            return True
        return reported == expected

    def _connection_changed(self, connected: bool) -> None:
        if connected:
            # Resync hub children after reconnect. Standalone Gen 1 devices
            # use direct notifications, not the hub's A6 status query.
            self.request_all_status()
        if self._state_callback is not None:
            self._state_callback()

    # -- commands ------------------------------------------------------------

    def _route_frame(self, device, frame):
        if device.hub_mac:
            hub = self.devices.get(normalize_mac(device.hub_mac))
            return (hub.mac if hub is not None else device.hub_mac), wrap_sendb(
                frame, [device.mac]
            )
        return device.mac, frame

    async def _async_send_paced(self, device, frame, on_sent=None):
        def sent(transport):
            decoded = dexor_frame(frame)
            trace_event("dispatched", transport=transport, opcode=decoded[0] if decoded else -1)
            if on_sent:
                on_sent()
        if device.hub_mac:
            if dexor_frame(frame)[0] == OP_READ_STATUS:
                trace = COMMAND_TRACE.get()
                async def read_if_current():
                    if trace is None and any(
                        self.devices.get(key) is not None
                        and normalize_mac(self.devices[key].endpoint_mac) == normalize_mac(device.endpoint_mac)
                        for key in self._verifications
                    ):
                        return False
                    if trace is not None:
                        pending = self._verifications.get(device.key)
                        if pending is None or pending.get("trace") is not trace or pending.get("superseded") or pending["confirmed"]:
                            return False
                    await self._async_send_wire(device, frame, None, sent)
                return await self.hub_status_path.send(
                    normalize_mac(device.endpoint_mac), read_if_current,
                    purpose="status",
                )
            return await self._hub_batches.submit(device, frame, sent)
        return await self._async_send_wire(device, frame, None, sent)

    async def _async_send_wire(self, device, frame, targets, on_sent):
        endpoint, payload = self._route_frame(device, frame)
        if targets is not None:
            payload = wrap_sendb(frame, targets)
        if self._controls_stopped:
            raise NomaApiError("Integration is unloading")
        trace_event("transport", transport="lan" if self.local else "mqtt")
        if self.local and await self.local.async_send(
            endpoint, payload, on_sent=lambda: on_sent("lan")
        ):
            return
        if self.local_only:
            raise NomaApiError(
                "Local connection unavailable; cloud fallback is disabled"
            )
        if self._mqtt is None:
            raise NomaApiError("NOMA MQTT is not started; command was not sent")
        trace_event("transport", transport="mqtt")
        path = self.local.command_path if self.local else self.command_path

        def publish():
            if self._controls_stopped:
                raise NomaApiError("Integration is unloading")
            self._mqtt.publish(endpoint, payload)
            on_sent("mqtt")

        await path.send(normalize_mac(endpoint), publish, purpose="status" if dexor_frame(frame)[0] == OP_READ_STATUS else None)

    async def async_control(self, device, operation):
        """Trace one task-local command; no identifiers or requested values."""
        session, target = packet_identity(device.mac)
        trace = dict(session=session, transaction=secrets.token_hex(4), target_slot=target,
                     endpoint_slot=packet_identity(device.endpoint_mac)[1], started=time.monotonic())
        token = COMMAND_TRACE.set(trace)
        blocker = self._verifications.get(device.key, {}).get("trace")
        lock = self._control_locks.get(device.key) if device.hub_mac else self._gen1_locks.get(device.key)
        waiting = lock is not None and lock.locked()
        trace_event("queued", blocked_by="command" if waiting else "none",
                    blocked_transaction=blocker["transaction"] if waiting and blocker else "none")
        task = asyncio.current_task()
        self._control_tasks.add(task)
        try:
            if not device.hub_mac:
                lock = self._gen1_locks.setdefault(device.key, asyncio.Lock())
                async with lock:
                    trace_event("acquired", queue_ms=(time.monotonic() - trace["started"]) * 1000)
                    await self._async_gen1_control(device, operation)
            else:
                result = await self._async_control_locked(device, operation)
                if result == "superseded":
                    trace_event("complete", outcome="superseded")
                    return
            current = self.devices.get(device.key, device)
            trace_event("complete", outcome="assumed" if current.assumed_fields else "success")
        except asyncio.CancelledError:
            trace_event("complete", outcome="cancelled")
            raise
        except OSError as err:
            trace_event("complete", outcome="failed", error=error_kind(err))
            # HA may log the exception chain. Preserve the error category,
            # but never expose a transport's URL, address, or payload text.
            if isinstance(err, TimeoutError):
                raise TimeoutError("NOMA command transport timed out; delivery may be uncertain") from None
            raise OSError("NOMA command transport failed; delivery may be uncertain") from None
        except NomaError:
            trace_event("complete", outcome="failed", error="api")
            raise
        except Exception:
            trace_event("complete", outcome="failed", error="unexpected")
            raise NomaApiError("NOMA command failed unexpectedly") from None
        finally:
            self._control_tasks.discard(task)
            COMMAND_TRACE.reset(token)

    async def _async_gen1_control(self, device, operation):
        """Dispatch once, show commanded fields as assumed, prefer real reports."""
        if self._controls_stopped:
            raise NomaApiError("Integration is unloading")
        device = self.devices.get(device.key, device)
        if not self.device_available(device):
            raise NomaApiError("Device unavailable; command was not sent")
        original = copy.deepcopy(device.__dict__)
        self._staged_frames = []
        try:
            operation(device)
            desired = dict(device.__dict__)
            frames = self._staged_frames
        finally:
            device.__dict__.clear()
            device.__dict__.update(original)
            self._staged_frames = None
        if not frames:
            return
        fields = {k for k in ("power", "brightness", "theme", "rgb", "effect", "speed", "motion")
                  if desired.get(k) != original.get(k)}
        opcodes = {dexor_frame(frame)[0] for _, frame in frames}
        for opcode, field in ((OP_POWER, "power"), (OP_DIMMER, "brightness"), (OP_THEME, "theme")):
            if opcode in opcodes:
                fields.add(field)
        reports = {}
        try:
            for target, frame in frames:
                await self._async_send_paced(
                    target, frame,
                    on_sent=lambda: self._gen1_reports.setdefault(device.key, reports),
                )
            if self._controls_stopped:
                raise NomaApiError("Integration is unloading")
            # Discovery may replace the model while writes are in flight.
            device = self.devices.get(device.key, device)
            for field in fields - reports.keys():
                setattr(device, field, desired[field])
            device.clear_assumed(reports.keys())
            device.mark_assumed(fields - reports.keys())
            for field in ("last_rgb", "last_color_theme"):
                setattr(device, field, desired.get(field))
            if self._state_callback:
                self._state_callback()
            if (
                self._assumed_state_callback is not None
                and fields & {"power", "brightness", "rgb", "theme", "effect", "speed"}
            ):
                # Persist commanded power/colour/effect so a restart
                # restores the assumed state instead of reverting to
                # unknown or a stale cached power.
                await self._save_assumed_safely(device)
        finally:
            self._gen1_reports.pop(device.key, None)

    @staticmethod
    def _control_baseline(device, previous):
        """Keep confirmed/restored provenance across superseded writes."""
        snapshot = copy.deepcopy(device.__dict__)
        if previous is not None and not previous.get("confirmed"):
            snapshot = copy.deepcopy(previous.get("before", snapshot))
            report = previous.get("last_report")
            if report is not None:
                # A real mismatching report still describes measured state.
                # Carry it forward instead of an optimistic predecessor.
                baseline = copy.deepcopy(device)
                baseline.__dict__.update(snapshot)
                genuine = {k: v for k, v in report.updates.items()
                           if not (k == "rgb" and v == (0, 0, 0))}
                for name, value in genuine.items():
                    setattr(baseline, name, value)
                baseline.clear_assumed(genuine)
                baseline.mark_reported(set(genuine) & {
                    "power", "brightness", "theme", "effect", "speed", "rgb"})
                snapshot = copy.deepcopy(baseline.__dict__)
        return snapshot

    @staticmethod
    def _restore_control_baseline(device, before, fields):
        """Restore affected values/provenance without reverting unrelated updates."""
        fields = set(fields)
        for name in fields:
            if name in before:
                setattr(device, name, copy.deepcopy(before[name]))
        for name in ("assumed_fields", "reported_fields"):
            retained = set(getattr(device, name)) - fields
            restored = set(before.get(name, [])) & fields
            setattr(device, name, sorted(retained | restored))
        for name in ("assumed_at", "reported_at"):
            stamps = getattr(device, name)
            for field in fields:
                stamps.pop(field, None)
                if field in before.get(name, {}):
                    stamps[field] = before[name][field]

    async def _async_control_locked(self, device, operation):
        """Order writes, then confirm without blocking later commands."""
        lock = self._control_locks.setdefault(device.key, asyncio.Lock())
        async with lock:
            trace = COMMAND_TRACE.get()
            if trace:
                trace_event("acquired", queue_ms=(time.monotonic() - trace["started"]) * 1000)
            if self._controls_stopped:
                raise NomaApiError("Integration is unloading")
            device = self.devices.get(device.key, device)
            if not self.device_available(device):
                raise NomaApiError("Device unavailable; command was not sent")
            original = copy.deepcopy(device.__dict__)
            self._staged_frames = []
            try:
                previous = self._verifications.get(device.key)
                if previous is not None:
                    # Stage from the last dispatched intent without publishing
                    # it as measured state. Do not derive a new write from an
                    # obsolete snapshot while its predecessor awaits a report.
                    for name in ("power", "brightness", "theme", "rgb", "effect", "speed", "motion", "last_rgb", "last_color_theme"):
                        if name in previous.get("desired", {}):
                            setattr(device, name, previous["desired"][name])
                operation(device)
                desired = dict(device.__dict__)
                frames = self._staged_frames
            finally:
                device.__dict__.clear()
                device.__dict__.update(original)
                self._staged_frames = None
            if not frames:
                return
            expected = {
                k: desired[k]
                for k in (
                    "power",
                    "brightness",
                    "theme",
                    "rgb",
                    "effect",
                    "speed",
                    "motion",
                )
                if desired.get(k) is not None
                and (k == "power" or desired.get(k) != original.get(k))
            }
            if not expected:
                raise NomaApiError("No verifiable state for this command")
            rollback_fields = set(expected)
            if previous is not None and not previous.get("confirmed"):
                rollback_fields.update(previous.get("rollback_fields", previous["expected"]))
                report = previous.get("last_report")
                if report is not None:
                    rollback_fields.update(set(report.updates) & {
                        "power", "brightness", "theme", "effect", "speed", "rgb", "motion"})
            if rollback_fields & {"rgb", "theme"}:
                rollback_fields.update({"last_rgb", "last_color_theme"})
            pending = dict(
                key=device.key,
                expected=expected,
                desired=desired,
                before=self._control_baseline(device, previous),
                rollback_fields=sorted(rollback_fields),
                event=asyncio.Event(),
                confirmed=False,
                reading=False,
                read_fields={},
                rgb_unverified=False,
                trace=COMMAND_TRACE.get(),
                confirmation_source="post_write",
            )
            previous = self._verifications.get(device.key)
            if previous is not None:
                previous["superseded"] = True
                previous["event"].set()
                trace_event("superseded", trace=previous.get("trace"),
                            superseded_by=trace["transaction"] if trace else "none")
            self._verifications[device.key] = pending
            try:
                for index, (target, frame) in enumerate(frames):
                    await self._async_send_paced(target, frame,
                        on_sent=(lambda: pending.update(reading=True)) if index == len(frames) - 1 else None)
            except BaseException:
                if self._verifications.get(device.key) is pending:
                    self._verifications.pop(device.key, None)
                    current = self.devices.get(device.key, device)
                    self._restore_control_baseline(current, pending["before"], pending["rollback_fields"])
                    if self._state_callback is not None:
                        self._state_callback()
                raise
            # Show the dispatched intent immediately so Home Assistant does
            # not sit on the previous state for the whole verify window.
            # Confirmation still requires a matching report; a failed wait
            # restores the previous values unless a genuine report arrived.
            current = self.devices.get(device.key, device)
            for name, value in expected.items():
                setattr(current, name, value)
            current.mark_assumed(list(expected))
            if self._state_callback is not None:
                self._state_callback()
        # Writes stay ordered; waiting for a report must not hold the next write.
        return await self._async_confirm_control(device, desired, expected, pending)

    async def _async_confirm_control(self, device, desired, expected, pending):
        """Confirm the latest dispatched intent; retire superseded waits."""
        try:
            # Like the app, consume a complete report already received
            # after the final write. No extra query is needed in that case.
            for attempt in range(0, 4):
                if pending.get("superseded"):
                    return "superseded"
                if attempt == 0 and not (pending["event"].is_set() and pending["confirmed"]):
                    continue
                if attempt:
                    trace_event("attempt", attempt=attempt)
                    pending["confirmed"] = False
                    pending["event"].clear()
                    pending["read_fields"].clear()
                    # Same overall budget per attempt as before, but
                    # re-ask with the read-only status query inside it
                    # instead of one long wait: a dropped/coalesced
                    # first query then costs one re-ask interval, not
                    # the full timeout.
                    loop = asyncio.get_running_loop()
                    deadline = None
                    read = 0
                    while True:
                        if pending.get("superseded"):
                            return "superseded"
                        if pending["confirmed"]:
                            break
                        pending["event"].clear()
                        read += 1
                        trace_event("read_request", attempt=attempt, read=read)
                        sent_at = loop.time()
                        await self._async_send_paced(
                            device, build_frame(OP_READ_STATUS),
                            on_sent=lambda: pending.update(reading=True, confirmation_source="status_read"),
                        )
                        if pending.get("superseded") or pending["confirmed"]:
                            break
                        # A sibling's scheduled read is not a response wait.
                        # Start this attempt's budget after its first query
                        # reaches the wire, not while queued for the hub.
                        if deadline is None:
                            deadline = loop.time() + CONTROL_VERIFY_TIMEOUT
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            trace_event("read_result", outcome="timeout", attempt=attempt, read=read)
                            break
                        try:
                            await asyncio.wait_for(
                                pending["event"].wait(),
                                min(CONTROL_VERIFY_REASK_INTERVAL, remaining),
                            )
                        except TimeoutError:
                            pass
                        if pending.get("superseded"):
                            return "superseded"
                        if pending["confirmed"]:
                            break
                        # Mismatches can be delayed replies to older writes.
                        # They must not spend all three attempts immediately.
                        # Keep listening, re-asking only at the bounded read
                        # cadence, with no repeated control writes.
                        pause = min(
                            sent_at + CONTROL_VERIFY_REASK_INTERVAL, deadline
                        ) - loop.time()
                        next_read = loop.time() + max(0, pause)
                        while pause > 0 and not pending["confirmed"] and not pending.get("superseded"):
                            pending["event"].clear()
                            try:
                                await asyncio.wait_for(pending["event"].wait(), pause)
                            except TimeoutError:
                                pass
                            pause = next_read - loop.time()
                        if loop.time() >= deadline:
                            # The reply to the last status query may still
                            # be in flight. Accept it before declaring the
                            # attempt timed out.
                            grace = min(CONTROL_VERIFY_GRACE, CONTROL_VERIFY_TIMEOUT)
                            if grace > 0 and not pending["confirmed"] and not pending.get("superseded"):
                                pending["event"].clear()
                                try:
                                    await asyncio.wait_for(pending["event"].wait(), grace)
                                except TimeoutError:
                                    pass
                            if pending.get("superseded"):
                                return "superseded"
                            if pending["confirmed"]:
                                break
                            trace_event("read_result", outcome="timeout", attempt=attempt, read=read)
                            break
                    if not pending["event"].is_set():
                        continue
                    if pending.get("superseded"):
                        return "superseded"
                    if self._controls_stopped:
                        raise NomaApiError("Integration is unloading")
                    if not pending["confirmed"]:
                        continue
                if pending.get("superseded"):
                    return "superseded"
                if self._controls_stopped:
                    raise NomaApiError("Integration is unloading")
                if pending["confirmed"]:
                    current = self.devices.get(device.key, device)
                    for key in ("last_rgb", "last_color_theme"):
                        setattr(current, key, desired.get(key))
                    if "rgb" in expected:
                        # Show the requested colour. When the readbacks
                        # never reported a colour it stays assumed
                        # until a genuine non-black report replaces it;
                        # the finally-block report application omits
                        # black rgb, so it cannot revert this.
                        current.rgb = desired["rgb"]
                        if pending["rgb_unverified"]:
                            current.mark_assumed(["rgb"])
                        else:
                            current.clear_assumed(["rgb"])
                    return
            raise NomaApiError(
                "Device did not confirm the requested state after three attempts"
            )
        finally:
            owns_pending = self._verifications.get(device.key) is pending
            if owns_pending:
                self._verifications.pop(device.key, None)
            if (
                owns_pending
                and not pending.get("superseded")
                and not pending.get("confirmed")
            ):
                current = self.devices.get(device.key, device)
                self._restore_control_baseline(current, pending.get("before") or {}, pending.get("rollback_fields", pending["expected"]))
                if self._state_callback is not None:
                    self._state_callback()
            if (
                owns_pending and not pending.get("superseded")
                and not self._controls_stopped
                and pending.get("last_report") is not None
            ):
                self._apply_updates([pending["last_report"]])
                # Save the final merged report/assumption, not the transient
                # state before the report was applied. Complete storage before
                # returning a successful command to HA.
                if self._assumed_state_callback is not None:
                    await self._save_assumed_safely(self.devices.get(device.key, device))

    def _send(self, device: NomaDevice, frame: bytes) -> None:
        if self._staged_frames is not None:
            self._staged_frames.append((device, frame))
            return
        raise NomaApiError("Use the asynchronous verified command path")

    def request_all_status(self) -> None:
        """Queue one paced read-only sweep; repeated triggers share that sweep."""
        if not self.mqtt_connected and self.local is None:
            return
        if self._status_task is not None and not self._status_task.done():
            return
        context = contextvars.copy_context()
        context.run(COMMAND_TRACE.set, None)
        self._status_task = asyncio.create_task(self._request_status_sweep(), context=context)
        self._status_task.add_done_callback(lambda task: background_done(task, _LOGGER, "status_sweep"))

    async def _request_status_sweep(self) -> None:
        # One sequential sweep per endpoint, concurrent across independent hubs.
        # Reads use the shared hub read scheduler without child control locks.
        endpoints = {}
        for device in self.devices.values():
            if device.hub_mac:
                endpoint = normalize_mac(device.endpoint_mac)
                endpoints.setdefault(endpoint, []).append(device.key)

        async def sweep(keys):
            first = True
            for key in keys:
                if not first:
                    # The app staggers child-discovery status requests. This
                    # scheduling wait must not hold the hub command wire lock.
                    await self.status_sleep(0.5)
                first = False
                # Active controls already request genuine state. Do not place
                # periodic reads behind them or ahead of their next command.
                if any(k in self._verifications or (self._control_locks.get(k) is not None and self._control_locks[k].locked())
                       for k in keys):
                    return
                # Reads have their own hub scheduler. Holding a child control
                # lock during its scheduling delay would delay a new user write.
                device = self.devices.get(key)
                if device is None:
                    continue
                try:
                    await self._async_send_paced(device, build_frame(OP_READ_STATUS))
                except (NomaError, OSError):
                    _LOGGER.debug("NOMA status request failed; retrying on next poll")

        await asyncio.gather(*(sweep(keys) for keys in endpoints.values()))

    def set_power(self, device: NomaDevice, on: bool) -> None:
        self._send(device, build_frame(OP_POWER, bytes([1 if on else 0])))
        device.power = on

    def set_rgb(self, device: NomaDevice, rgb: tuple[int, int, int]) -> None:
        """Set every bulb to the exact RGB using the app's DIY palette path."""
        for frame in build_rgb_frames(device.type_code, rgb):
            self._send(device, frame)
        # The app reapplies DIY animation via CD/CE, never CF with a fake
        # preset byte. Keep the chosen animation for colors; exit a fixed show
        # into steady color.
        mode = (device.effect or 1) if device.theme not in range(1, 6) else 1
        self.set_lightshow(device, EFFECT_MODE_RAW[mode])
        if mode != 1:
            self._send(device, build_frame(OP_SPEED, bytes([device.speed or 5])))
        device.rgb = rgb
        device.last_rgb = rgb
        device.last_color_theme = None
        device.theme = 45  # DIY palette, not the single-byte C4 preset family
        device.effect = mode

    def set_brightness(self, device: NomaDevice, percent: int) -> None:
        """percent is the app's 0-100 dimmer scale. 0 means power off,
        exactly like the app (it never sends dimmer 0)."""
        percent = max(0, min(100, percent))
        if percent == 0:
            self.set_power(device, False)
            return
        self._send(device, build_frame(OP_DIMMER, bytes([percent])))
        device.brightness = percent

    def set_theme(self, device: NomaDevice, theme_id: int) -> None:
        """Set the programme, exactly like the app (MyApp.N0, opcode
        0xC4, one programme byte). The app sends only this frame when a
        programme is picked; the device keeps its animation mode and
        speed."""
        self._send(device, build_frame(OP_THEME, bytes([theme_id & 0xFF])))
        device.theme = theme_id
        if theme_id in SOLID_THEME_IDS:
            device.rgb = THEME_RGB[theme_id]
            device.last_rgb = device.rgb
            device.last_color_theme = theme_id

    def set_lightshow(self, device: NomaDevice, value: int) -> None:
        """Send the raw animation-mode byte (MyApp.B0, opcode 0xCD)."""
        self._send(device, build_frame(OP_LIGHTSHOW, bytes([value & 0xFF])))

    def set_effect_mode(self, device: NomaDevice, mode: int) -> None:
        """Set the animation mode (internal numbering: 1 Steady,
        2 Glimmer, 3 Chasing), the way the app does: the B0 lightshow
        frame with the raw mode byte, then the t0 combo frame carrying
        programme + raw mode + speed so the mode applies to the
        programme currently showing."""
        raw = EFFECT_MODE_RAW.get(mode)
        if raw is None:
            return
        self.set_lightshow(device, raw)
        if device.theme in (45, 46):
            if mode != 1:
                self._send(device, build_frame(OP_SPEED, bytes([device.speed or 5])))
        else:
            self._send_combo(device, effect=mode)
        device.effect = mode

    def _send_combo(
        self,
        device: NomaDevice,
        *,
        effect: Optional[int] = None,
        speed: Optional[int] = None,
    ) -> None:
        """MyApp.t0 combo frame (opcode 0xCF): programme byte, raw
        animation-mode byte, speed byte (0 when Steady, like the app)."""
        programme = device.theme if device.theme is not None else 1
        mode = effect if effect is not None else (device.effect or 1)
        raw = EFFECT_MODE_RAW.get(mode, 2)
        speed = (
            0 if mode == 1 else (speed if speed is not None else (device.speed or 5))
        )
        self._send(
            device,
            build_frame(
                OP_COMBO,
                bytes([programme & 0xFF, raw & 0xFF, speed & 0xFF]),
            ),
        )

    def set_speed(self, device: NomaDevice, value: int) -> None:
        """Set speed the way the app's product-page speed slider does
        (MyApp.t0 combo frame with the current programme and animation
        mode). For the LightShow programmes (1-5) the app's replay path
        also uses the plain speed frame (MyApp.M0, opcode 0xCE)."""
        value = max(1, min(10, value))
        if device.theme in (45, 46):
            self._send(device, build_frame(OP_SPEED, bytes([value])))
        else:
            if device.theme is not None and 1 <= device.theme <= 5:
                self._send(device, build_frame(OP_SPEED, bytes([value])))
            self._send_combo(device, speed=value)
        device.speed = value

    def set_motion(self, device: NomaDevice, on: bool) -> None:
        self._send(device, build_frame(OP_MOTION, bytes([1 if on else 0])))
        device.motion = on

    def request_type(self, device: NomaDevice) -> None:
        self._send(device, build_frame(OP_READ_TYPE))

    def request_airblown_status(self, device: NomaDevice) -> None:
        self._send(device, build_frame(OP_READ_AIRBLOWN))
