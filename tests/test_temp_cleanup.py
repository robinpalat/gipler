"""Recuperación conservadora de temporales de copia (AUD-016)."""
from __future__ import annotations

import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

from gipler.copy_engine import _temp_marker_name
from gipler.temp_cleanup import cleanup_orphan_temporaries


class TempCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)

    def _token(self) -> str:
        return secrets.token_hex(16)

    def _temp_name(self, token: str, pid: int = 1234) -> str:
        return f".gipler-tmp-{pid}-{token}"

    def _create_owned(
        self,
        *,
        token: str | None = None,
        content: bytes = b"TEMPORAL",
        pid: int = 1234,
    ) -> tuple[str, str]:
        token = token or self._token()
        temp_name = self._temp_name(token, pid)
        marker_name = _temp_marker_name(token)
        temp_path = os.path.join(self.repo, temp_name)
        with open(temp_path, "wb") as file:
            file.write(content)
        temp_stat = os.stat(temp_path)
        marker = {
            "version": 1,
            "token": token,
            "temp": temp_name,
            "device": temp_stat.st_dev,
            "inode": temp_stat.st_ino,
            "pid": pid,
        }
        with open(os.path.join(self.repo, marker_name), "w", encoding="utf-8") as file:
            json.dump(marker, file)
        return temp_name, marker_name

    def _exists(self, name: str) -> bool:
        return os.path.lexists(os.path.join(self.repo, name))

    def test_valid_orphan_is_recovered(self):
        temp_name, marker_name = self._create_owned()
        with open(os.path.join(self.repo, "destination"), "wb") as file:
            file.write(b"DESTINATION")
        report = cleanup_orphan_temporaries(self.repo)
        self.assertEqual(report.recovered, (temp_name,))
        self.assertFalse(self._exists(temp_name))
        self.assertFalse(self._exists(marker_name))
        with open(os.path.join(self.repo, "destination"), "rb") as file:
            self.assertEqual(file.read(), b"DESTINATION")

    def test_active_lock_is_preserved(self):
        if fcntl is None:
            self.skipTest("flock no disponible")
        temp_name, marker_name = self._create_owned()
        temp_path = os.path.join(self.repo, temp_name)
        fd = os.open(temp_path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report = cleanup_orphan_temporaries(self.repo)
        finally:
            os.close(fd)
        self.assertEqual(report.active, (temp_name,))
        self.assertTrue(self._exists(temp_name))
        self.assertTrue(self._exists(marker_name))

    def test_other_process_active_lock_is_preserved(self):
        if fcntl is None:
            self.skipTest("flock no disponible")
        temp_name, marker_name = self._create_owned()
        ready = os.path.join(self.tmp.name, "lock-ready")
        code = r"""
import fcntl
import os
import sys
import time
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
with open(sys.argv[2], "w", encoding="utf-8") as file:
    file.write("ready")
time.sleep(30)
"""
        proc = subprocess.Popen(
            [sys.executable, "-c", code, os.path.join(self.repo, temp_name), ready],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 10
            while not os.path.exists(ready) and proc.poll() is None:
                if time.monotonic() > deadline:
                    self.fail("el proceso de lock no arrancó")
                time.sleep(0.02)
            if not os.path.exists(ready):
                self.fail(f"el proceso de lock falló: {proc.stderr.read()}")
            report = cleanup_orphan_temporaries(self.repo)
            self.assertEqual(report.active, (temp_name,))
            self.assertTrue(self._exists(temp_name))
            self.assertTrue(self._exists(marker_name))
        finally:
            proc.kill()
            proc.wait(timeout=5)

    def test_foreign_name_is_preserved(self):
        name = ".gipler-tmp-foreign"
        path = os.path.join(self.repo, name)
        with open(path, "wb") as file:
            file.write(b"FOREIGN")
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(name, report.foreign)
        with open(path, "rb") as file:
            self.assertEqual(file.read(), b"FOREIGN")

    def test_missing_marker_and_corrupt_marker_are_preserved(self):
        no_marker, _ = self._create_owned()
        os.unlink(os.path.join(self.repo, _temp_marker_name(no_marker.split("-")[-1])))
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(no_marker, report.foreign)
        self.assertTrue(self._exists(no_marker))

        corrupt_temp, corrupt_marker = self._create_owned()
        with open(os.path.join(self.repo, corrupt_marker), "w", encoding="utf-8") as file:
            file.write("not-json")
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(corrupt_marker, report.invalid_markers)
        self.assertTrue(self._exists(corrupt_temp))
        self.assertTrue(self._exists(corrupt_marker))

    def test_identity_mismatch_is_preserved(self):
        temp_name, marker_name = self._create_owned()
        marker_path = os.path.join(self.repo, marker_name)
        with open(marker_path, encoding="utf-8") as file:
            marker = json.load(file)
        marker["inode"] += 1
        with open(marker_path, "w", encoding="utf-8") as file:
            json.dump(marker, file)
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(marker_name, report.invalid_markers)
        self.assertTrue(self._exists(temp_name))
        self.assertTrue(self._exists(marker_name))

    def test_symlink_temp_is_preserved(self):
        token = self._token()
        temp_name = self._temp_name(token)
        marker_name = _temp_marker_name(token)
        os.symlink("/etc/hostname", os.path.join(self.repo, temp_name))
        marker = {
            "version": 1,
            "token": token,
            "temp": temp_name,
            "device": 0,
            "inode": 0,
            "pid": 1234,
        }
        with open(os.path.join(self.repo, marker_name), "w", encoding="utf-8") as file:
            json.dump(marker, file)
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(temp_name, report.foreign)
        self.assertTrue(os.path.islink(os.path.join(self.repo, temp_name)))
        self.assertTrue(self._exists(marker_name))

    def test_temp_substitution_before_recovery_is_preserved(self):
        temp_name, marker_name = self._create_owned()
        temp_path = os.path.join(self.repo, temp_name)
        real_stat = os.stat
        replaced = {"value": False}

        def replace_on_final_stat(path, *args, **kwargs):
            if path == temp_name and kwargs.get("dir_fd") is not None and not replaced["value"]:
                replaced["value"] = True
                os.unlink(temp_path)
                with open(temp_path, "wb") as file:
                    file.write(b"CONCURRENT")
            return real_stat(path, *args, **kwargs)

        with patch("gipler.temp_cleanup.os.stat", side_effect=replace_on_final_stat):
            report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(temp_name, report.ambiguous)
        with open(temp_path, "rb") as file:
            self.assertEqual(file.read(), b"CONCURRENT")
        self.assertTrue(self._exists(marker_name))

    def test_marker_substitution_before_recovery_is_preserved(self):
        temp_name, marker_name = self._create_owned()
        marker_path = os.path.join(self.repo, marker_name)
        real_stat = os.stat
        replaced = {"value": False}

        def replace_on_final_stat(path, *args, **kwargs):
            if path == marker_name and kwargs.get("dir_fd") is not None and not replaced["value"]:
                replaced["value"] = True
                os.unlink(marker_path)
                with open(marker_path, "w", encoding="utf-8") as file:
                    file.write("replaced")
            return real_stat(path, *args, **kwargs)

        with patch("gipler.temp_cleanup.os.stat", side_effect=replace_on_final_stat):
            report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(marker_name, report.ambiguous)
        self.assertTrue(self._exists(temp_name))
        with open(marker_path, encoding="utf-8") as file:
            self.assertEqual(file.read(), "replaced")

    def test_hardlinked_temp_is_ambiguous(self):
        temp_name, marker_name = self._create_owned()
        link = os.path.join(self.repo, "linked")
        os.link(os.path.join(self.repo, temp_name), link)
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(temp_name, report.ambiguous)
        self.assertTrue(self._exists(temp_name))
        self.assertTrue(self._exists(marker_name))
        with open(link, "rb") as file:
            self.assertEqual(file.read(), b"TEMPORAL")

    def test_marker_without_temp_is_preserved(self):
        token = self._token()
        temp_name = self._temp_name(token)
        marker_name = _temp_marker_name(token)
        marker = {
            "version": 1,
            "token": token,
            "temp": temp_name,
            "device": 1,
            "inode": 1,
            "pid": 1234,
        }
        with open(os.path.join(self.repo, marker_name), "w", encoding="utf-8") as file:
            json.dump(marker, file)
        report = cleanup_orphan_temporaries(self.repo)
        self.assertIn(marker_name, report.ambiguous)
        self.assertTrue(self._exists(marker_name))

    def test_permission_error_is_reported(self):
        with patch(
            "gipler.temp_cleanup.os.listdir",
            side_effect=PermissionError("permiso denegado"),
        ):
            report = cleanup_orphan_temporaries(self.repo)
        self.assertTrue(report.errors)
        self.assertEqual(report.recovered, ())

    def test_failure_during_recovery_preserves_artifacts(self):
        temp_name, marker_name = self._create_owned()
        real_unlink = os.unlink

        def fail_temp(path, *args, **kwargs):
            if path == temp_name:
                raise OSError("fallo de recuperación simulado")
            return real_unlink(path, *args, **kwargs)

        with patch("gipler.temp_cleanup.os.unlink", side_effect=fail_temp):
            report = cleanup_orphan_temporaries(self.repo)
        self.assertTrue(report.errors)
        self.assertTrue(self._exists(temp_name))
        self.assertTrue(self._exists(marker_name))

    def test_two_cleaners_recover_at_most_once(self):
        temp_name, marker_name = self._create_owned()
        code = r"""
import json
import sys
from gipler.temp_cleanup import cleanup_orphan_temporaries
report = cleanup_orphan_temporaries(sys.argv[1])
print(json.dumps({"recovered": report.recovered}))
"""
        env = os.environ.copy()
        project_root = os.path.dirname(os.path.dirname(__file__))
        env["PYTHONPATH"] = project_root + os.pathsep + env.get("PYTHONPATH", "")
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", code, self.repo],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            for _ in range(2)
        ]
        outputs = [proc.communicate(timeout=20) for proc in procs]
        recovered = 0
        for proc, (stdout, stderr) in zip(procs, outputs):
            self.assertEqual(proc.returncode, 0, stderr)
            recovered += len(json.loads(stdout)["recovered"])
        self.assertLessEqual(recovered, 1)
        self.assertFalse(self._exists(temp_name))
        self.assertFalse(self._exists(marker_name))

    def test_non_utf8_name_does_not_crash(self):
        raw_name = b".gipler-tmp-foreign-\xff"
        path = os.path.join(os.fsencode(self.repo), raw_name)
        with open(path, "wb") as file:
            file.write(b"NONUTF8")
        report = cleanup_orphan_temporaries(self.repo)
        self.assertTrue(os.path.exists(path))
        self.assertTrue(report.recovered == ())


if __name__ == "__main__":
    unittest.main()
