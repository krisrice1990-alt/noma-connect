"""Packet logs expose framing metadata only, including unknown packets."""
import logging
from custom_components.noma_connect.protocol import log_packet, build_frame


def test_logs_never_include_identifiers_or_values(caplog):
    caplog.set_level(logging.DEBUG)
    endpoint = "AABBCCDDEEFF"
    sensitive = b"secret@example.invalid password=secret-token 192.0.2.99"
    log_packet("mqtt", endpoint, sensitive)
    log_packet("lan", endpoint, b"wifiv=" + sensitive)
    log_packet("lan", endpoint, build_frame(0xB1, b"\x03", key=9))
    assert "kind=unknown" in caplog.text
    assert "kind=wifiv=" in caplog.text
    assert "opcode=0xB1" in caplog.text
    assert "endpoint_slot=" in caplog.text
    for value in (endpoint, "secret", "192.0.2.99", "example.invalid"):
        assert value not in caplog.text


def test_forwarded_a6_identifies_receiver_and_embedded_light(caplog):
    from custom_components.noma_connect.protocol import packet_identity, StateUpdate
    from custom_components.noma_connect.api import NomaClient

    caplog.set_level(logging.DEBUG)
    hub, child = "112233445566", "001122334455"
    session, hub_slot = packet_identity(hub)
    _, child_slot = packet_identity(child)
    frame = build_frame(0xA6, bytes([1, 50, 0, 4, 6, 0, 10, 20, 30]), key=7)
    report = b"Bdata" + bytes.fromhex(child) + frame
    log_packet("lan", hub, report)
    assert f"session={session}" in caplog.text
    assert f"endpoint_slot={hub_slot}" in caplog.text
    assert f"target_slots=[{child_slot}]" in caplog.text
    assert "opcode=0xA6" in caplog.text
    client = NomaClient(None, "", "")
    client._apply_updates([StateUpdate(child, {"power": True})])
    assert f"target_slot={child_slot}" in caplog.text
    assert hub not in caplog.text and child not in caplog.text


def test_bad_or_partial_bdata_never_claims_a_target(caplog):
    caplog.set_level(logging.DEBUG)
    log_packet("lan-chunk", "112233445566", b"Bdata\x00\x11")
    assert "target_slots=[]" in caplog.text
    assert "opcode=none" in caplog.text


def test_new_log_session_does_not_reuse_old_identification(monkeypatch):
    import custom_components.noma_connect.protocol as protocol

    old_session, _ = protocol.packet_identity("001122334455")
    monkeypatch.setattr(protocol, "_packet_session", "new-session")
    monkeypatch.setattr(protocol, "_packet_slots", {})
    new_session, slot = protocol.packet_identity("AABBCCDDEEFF")
    assert new_session != old_session
    assert slot == 1


def test_direct_switch_target_equals_receiver(caplog):
    from custom_components.noma_connect.protocol import packet_identity

    caplog.set_level(logging.DEBUG)
    _, slot = packet_identity("AABBCCDDEEFF")
    log_packet("mqtt", "AABBCCDDEEFF", b"switch\x00")
    assert f"endpoint_slot={slot}" in caplog.text
    assert f"target_slots=[{slot}]" in caplog.text


def test_bad_checksum_does_not_attribute_forwarded_payload(caplog):
    caplog.set_level(logging.DEBUG)
    frame = bytearray(build_frame(0xA6, bytes([1, 50, 0, 4, 6, 0, 10, 20, 30]), key=7))
    frame[-2] ^= 1
    log_packet("lan", "AABBCCDDEEFF", b"Bdata" + bytes.fromhex("001122334455") + bytes(frame))
    assert "target_slots=[]" in caplog.text
    assert "opcode=none" in caplog.text
