import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_sketch_font_wait_helper():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = ROOT / "tests" / "js" / "test_sketch_fonts.mjs"
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "sketch font tests passed" in result.stdout
