import os
import subprocess
import sys
import time
from pathlib import Path

from app import config

ROOT = Path(__file__).resolve().parent.parent


def test_data_paths_are_redirected_to_temp():
    temp_root = Path(os.environ["DSV_DATA_DIR"]).resolve()
    assert "dsv-pytest-data-" in temp_root.name
    for path in (config.DATA_DIR, config.SETTINGS_PATH, config.STATE_PATH, config.DOCS_DIR,
                 config.DOC_FILES_DIR, config.CAPTURES_DIR, config.BOARD_IMAGES_DIR):
        assert Path(path).resolve().is_relative_to(temp_root), path


def test_zz_full_run_leaves_real_data_unchanged(tmp_path):
    data_dir = ROOT / "data"
    marker = tmp_path / "marker"
    marker.write_text("marker", encoding="utf-8")
    time.sleep(0.05)
    env = os.environ.copy()
    env.pop("DSV_DATA_DIR", None)
    cmd = [sys.executable, "-m", "pytest", "-q", "-k", "not test_zz_full_run_leaves_real_data_unchanged"]
    res = subprocess.run(cmd, cwd=str(ROOT), env=env, text=True, capture_output=True, timeout=300)
    assert res.returncode == 0, res.stdout[-2000:] + "\n" + res.stderr[-2000:]
    newer = subprocess.run(
        ["find", str(data_dir), "-newer", str(marker), "-print"],
        text=True, capture_output=True, check=True,
    ).stdout.split()
    assert newer == [], f"tests modified real data/: {newer}"
