"""Offline acceptance against a production DB copy. No lifespan, ticks, scans or external clients."""
import sys
from pathlib import Path
import pytest
from test_ux_phase_f import check_flow
from verify_phase_e import digest
from arms.store import connect

root = Path(sys.argv[1])
with connect(root / "arm.sqlite", readonly=True) as db:
    before = digest(db)
with pytest.MonkeyPatch.context() as patch:
    check_flow(root, patch)
with connect(root / "arm.sqlite", readonly=True) as db:
    assert digest(db) == before
print("data-f: password change, old rejection, new login, restart, revocation verified; booking/recording ledgers unchanged")
