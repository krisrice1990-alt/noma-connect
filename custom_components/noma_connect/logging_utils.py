"""Allowlisted command tracing and thread-safe sampling; no raw exceptions."""
import contextvars
import logging
import re
import threading
import time

COMMAND_TRACE = contextvars.ContextVar("noma_command_trace", default=None)
_LOGGER = logging.getLogger(__name__)
_lock = threading.Lock()
_samples = {}


def sample(key, interval=60):
    """Return suppressed count when due, otherwise None. Caller uses safe keys."""
    now = time.monotonic()
    with _lock:
        last, count = _samples.get(key, (None, 0))
        if last is not None and now - last < interval:
            _samples[key] = (last, count + 1)
            return None
        _samples[key] = (now, 0)
        return count


def error_kind(error):
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, OSError):
        return "network"
    return "unexpected"


def trace_event(event, trace=None, **values):
    events = {"queued", "acquired", "transport", "dispatched", "complete", "attempt", "read_request", "read_result", "read_ignored", "wire_queued", "wire_ready", "wire_result", "superseded"}
    if event not in events:
        return
    trace = trace if trace is not None else COMMAND_TRACE.get()
    if trace is None or not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    # All string fields have closed vocabularies. Do not add repr(error),
    # device names, addresses, topics, payloads, URLs, or commanded values.
    strings = {
        "transport": {"lan", "mqtt", "ayla_lan", "ayla_cloud"},
        "outcome": {"success", "assumed", "failed", "cancelled", "matched", "mismatch", "timeout", "unavailable", "partial", "acknowledged", "superseded"},
        "error": {"timeout", "network", "unexpected", "api"},
        "source": {"post_write", "status_read"},
        "blocked_by": {"none", "command", "background", "status", "keepalive", "identity", "metadata"},
    }
    numeric = {"queue_ms", "pacing_ms", "wire_ms", "attempt", "read", "opcode", "suppressed", "queue_depth"}
    parts = []
    for key, value in values.items():
        if key in strings and isinstance(value, str) and value in strings[key]:
            parts.append(f"{key}={value}")
        elif key in {"blocked_transaction", "superseded_by"} and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{8}", value):
            parts.append(key + "=" + value)
        elif key in {"fields", "mismatch_fields"} and isinstance(value, (list, tuple)):
            allowed = {"power", "brightness", "theme", "effect", "speed", "motion", "rgb", "online", "type_code"}
            parts.append(key + "=" + ",".join(v for v in value if isinstance(v, str) and v in allowed))
        elif key in numeric and type(value) in (int, float):
            parts.append(f"{key}={value:.3f}" if type(value) is float else f"{key}={value}")
    _LOGGER.debug(
        "NOMA command session=%s transaction=%s target_slot=%d endpoint_slot=%d event=%s elapsed_ms=%.3f %s",
        trace["session"], trace["transaction"], trace["target_slot"], trace["endpoint_slot"],
        event, (time.monotonic() - trace["started"]) * 1000, " ".join(parts),
    )


def background_done(task, logger, kind):
    """Retrieve task failures so asyncio cannot print private exception text."""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        suppressed = sample(("background", kind, error_kind(error)))
        if suppressed is not None:
            logger.warning("NOMA background task stopped kind=%s reason=%s suppressed=%d",
                           kind, error_kind(error), suppressed)
