"""Safe identity classification and wire blocker metadata, offline only."""
import asyncio
import logging
import time
import pytest
from custom_components.noma_connect.local import ChristmasLocal
from custom_components.noma_connect.command_path import CommandPath
from custom_components.noma_connect.logging_utils import COMMAND_TRACE


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,kind", [(b"GET /secret-token HTTP/1.1", "http_like"),
    (b"\x16\x03\x01secret-token", "tls_like"), (b"secret-token@example.invalid", "unknown")])
async def test_identity_log_classifies_without_echoing_bytes(payload, kind, caplog):
    caplog.set_level(logging.DEBUG)
    listener = ChristmasLocal("127.0.0.1")
    reader = asyncio.StreamReader()
    reader.feed_data(payload)
    reader.feed_eof()
    info = dict(connection=7, peer_slot=9, peer_class="unmapped")
    with pytest.raises(ValueError):
        await listener._read_identity(reader, info)
    listener._reject("unexpected_identity_framing", info)
    assert f"prefix_kind={kind}" in caplog.text
    assert "connection=7 peer_slot=9" in caplog.text
    assert "identity_bytes=3" in caplog.text
    for secret in ["secret-token", "example.invalid", "127.0.0.1", repr(payload)]:
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_wire_blocker_logging_and_cancelled_waiter_cleanup(caplog):
    caplog.set_level(logging.DEBUG)
    path = CommandPath(interval=0)
    entered, release = asyncio.Event(), asyncio.Event()
    async def background():
        entered.set()
        await release.wait()
    owner = asyncio.create_task(path.send("PRIVATE_ENDPOINT", background, purpose="keepalive"))
    await entered.wait()
    async def command():
        token = COMMAND_TRACE.set(dict(session="anonymous", transaction="aabbccdd", target_slot=1,
                                       endpoint_slot=2, started=time.monotonic()))
        try:
            await path.send("PRIVATE_ENDPOINT", lambda: None)
        finally:
            COMMAND_TRACE.reset(token)
    waiter = asyncio.create_task(command())
    await asyncio.sleep(0)
    assert "queue_depth=1 blocked_by=keepalive" in caplog.text
    assert "PRIVATE_ENDPOINT" not in caplog.text
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    assert path.waiters == {"PRIVATE_ENDPOINT": 1}
    release.set()
    await owner
    assert not path.active and not path.waiters
