"""Persistent administrator accounts and the login on/off switch.

One small JSON file next to the recorder database. It holds only scrypt password hashes (never a plain
password) and is replaced atomically with 0600 permissions, like the administrator password file.
"""
import json
import os
import tempfile
from pathlib import Path

DEFAULT = {"version": 1, "login_enabled": True, "users": []}
MAX_USERS = 20


def valid(data):
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("login_enabled"), bool):
        return False
    users = data.get("users")
    if not isinstance(users, list) or len(users) > MAX_USERS:
        return False
    seen = set()
    for user in users:
        if (not isinstance(user, dict) or not isinstance(user.get("login"), str)
                or not isinstance(user.get("password"), str) or not user["password"].startswith("arms-scrypt-v1$")
                or not isinstance(user.get("created_at"), (int, float)) or user["login"].casefold() in seen):
            return False
        seen.add(user["login"].casefold())
    return True


class AuthStore:
    """In-memory state mirrored to `path`. Without a path nothing is persisted (tests, demos)."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.data = json.loads(json.dumps(DEFAULT))
        # A damaged file is never overwritten and never turns the login off: the shared password keeps working
        # and every change is refused until the file is repaired or removed.
        self.damaged = False
        if self.path and self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = None
            if valid(loaded):
                self.data = loaded
            else:
                self.damaged = True

    def save(self, data):
        """Persist `data` and adopt it. Raises OSError, leaving the previous state, when it cannot be written."""
        if self.path:
            temporary = None
            try:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd, temporary = tempfile.mkstemp(prefix=".arms-auth-", dir=self.path.parent)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(data, stream, ensure_ascii=False, indent=1)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
        self.data = data
