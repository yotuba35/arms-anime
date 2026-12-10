"""Runtime configuration, including fallbacks for locally migrated ARM setups."""
import os
from contextvars import ContextVar

VERSION = "0.3.2"
OVERRIDES = ContextVar("arms_settings", default={})


def setting(name, default=None):
    if name in OVERRIDES.get():
        return OVERRIDES.get()[name]
    return os.environ.get(f"ARMS_{name}", os.environ.get(f"ARM_{name}", default))


def recording_root():
    return setting("RECORDING_ROOT", "recorded")


def encode_profile():
    return setting("ENCODE_PROFILE") or None
