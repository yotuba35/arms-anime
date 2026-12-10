"""Discord destination roles shared by the Gateway and management API."""
from dataclasses import dataclass

from .config import setting


@dataclass(frozen=True)
class Routes:
    guild: str
    operations: str
    premieres: str
    reports: str
    warnings: str
    test: str
    test_only: bool
    users: frozenset[str]

    @property
    def command_channels(self):
        return {self.test} if self.test_only else {self.operations}

    @property
    def choice_channels(self):
        return {self.test} if self.test_only else {self.premieres}

    @property
    def cancel_channels(self):
        # Morning summaries are delivered to the report channel.
        return {self.test} if self.test_only else {self.reports}

    @property
    def delivery_channels(self):
        return {self.test} if self.test_only else {self.premieres, self.reports, self.warnings, self.test} - {""}

    @property
    def poll_channel(self):
        return self.test if self.test_only else self.operations

    def channel_for(self, kind):
        if self.test_only or kind in {"test", "test_daily"}:
            return self.test
        if kind in {"premiere", "reminder", "continuation", "conflict"}:
            return self.premieres
        if kind in {"daily", "morning", "result"}:
            return self.reports
        return self.warnings

    def permits(self, guild, channel, user, channels):
        return guild == self.guild and channel in channels and (user is None or user in self.users)


def configured_routes():
    old = setting("DISCORD_CHANNEL", "").strip()
    operations = setting("DISCORD_OPERATIONS_CHANNEL", "").strip() or old
    destinations = tuple(setting(f"DISCORD_{name}_CHANNEL", "").strip() or operations
                         for name in ("PREMIERE", "REPORT", "WARNING"))
    test = setting("DISCORD_TEST_CHANNEL", "").strip()
    guild = setting("DISCORD_GUILD", "").strip()
    users = frozenset(value.strip() for value in setting("DISCORD_USERS", "").split(",") if value.strip())
    test_only = setting("DISCORD_TEST_ONLY") == "1"
    required = {guild, operations, *destinations, *users} | ({test} if test or test_only else set())
    if not users or any(not value.isascii() or not value.isdecimal() or not 1 <= len(value) <= 22 for value in required):
        raise ValueError("Invalid Discord destination configuration")
    return Routes(guild, operations, *destinations, test, test_only, users)
