"""Aislamiento global del entorno de pruebas."""
import atexit
import os
import shutil
import tempfile

_TEST_HOME = tempfile.mkdtemp(prefix="gipler-test-home-")
os.environ["HOME"] = _TEST_HOME
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TEST_HOME, ".config")
os.environ.setdefault("GIPLER_LANG", "es")
os.makedirs(os.environ["XDG_CONFIG_HOME"], exist_ok=True)
atexit.register(shutil.rmtree, _TEST_HOME, ignore_errors=True)
