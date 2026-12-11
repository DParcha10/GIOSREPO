"""Test isolation: never touch the app's real database or the network tile service."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="tiepoint-tests-")
os.environ.setdefault("TIEPOINT_DATABASE_URL", f"sqlite:///{os.path.join(_tmp, 'test.db')}")
os.environ.setdefault("TIEPOINT_REAL_TILES", "0")
# The suite runs offline, so imagery reads fail; allow generated stand-ins here and test
# the strict (default) behaviour explicitly in test_provenance.py.
os.environ.setdefault("GIOS_ALLOW_SYNTHETIC_DATA", "true")
