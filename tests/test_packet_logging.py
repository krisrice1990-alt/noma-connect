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
    assert "device_slot=" in caplog.text
    for value in (endpoint, "secret", "192.0.2.99", "example.invalid"):
        assert value not in caplog.text
