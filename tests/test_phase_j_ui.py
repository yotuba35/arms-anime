"""Runs the Node operation-regression tests for the Phase J delete dialog (tests/js)."""
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).parent / "js"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the browser-side tests")
def test_recorded_library_dialog_operations():
    done = subprocess.run(["node", "--test", str(TESTS / "recorded_library.test.js")], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
