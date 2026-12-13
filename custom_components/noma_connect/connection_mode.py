"""Connection policy shared by both independently authenticated services."""

CONF_CONNECTION_MODE = "connection_mode"
AUTO = "auto"
LOCAL_ONLY = "local_only"


def local_only(entry):
    return getattr(entry, "options", {}).get(CONF_CONNECTION_MODE, AUTO) == LOCAL_ONLY
