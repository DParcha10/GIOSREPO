"""Test isolation: never touch the app's real database or the network tile service."""
import os
import shutil
import tempfile

_tmp = tempfile.mkdtemp(prefix="tiepoint-tests-")
os.environ.setdefault("TIEPOINT_DATABASE_URL", f"sqlite:///{os.path.join(_tmp, 'test.db')}")
os.environ.setdefault("TIEPOINT_REAL_TILES", "0")
# Work on a copy of the drone job list so a test run leaves the tracked file unchanged.
_odm_seed = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app", "data", "drone_odm_tasks.json")
_odm_copy = os.path.join(_tmp, "drone_odm_tasks.json")
if os.path.exists(_odm_seed):
    shutil.copyfile(_odm_seed, _odm_copy)
os.environ.setdefault("GIOS_ODM_TASKS_FILE", _odm_copy)
# The suite runs offline, so imagery reads fail; allow generated stand-ins here and test
# the strict (default) behaviour explicitly in test_provenance.py.
os.environ.setdefault("GIOS_ALLOW_SYNTHETIC_DATA", "true")
