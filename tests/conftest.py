import os
import sys
import tempfile
from pathlib import Path

# Point the app at a throwaway data folder BEFORE it is imported.
_tmp = tempfile.mkdtemp(prefix="booknook-test-")
os.environ["DATA_DIR"] = _tmp
os.environ["LIBRARY_DIRS"] = _tmp
os.environ["ENRICH_ONLINE"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
