import os
import sys
import tempfile
from pathlib import Path

# Every test must run against a throwaway data directory: never touch data/.
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="dsv-pytest-data-")
os.environ["DSV_DATA_DIR"] = _TEST_DATA_DIR

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
