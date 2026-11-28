"""Runtime configuration, including fallbacks for locally migrated ARM setups."""
import os

VERSION = "0.2.2-alpha"


def setting(name, default=None):
    return os.environ.get(f"ARMS_{name}", os.environ.get(f"ARM_{name}", default))


def recording_root():
    return setting("RECORDING_ROOT", "recorded")


def encode_profile():
    return setting("ENCODE_PROFILE") or None
