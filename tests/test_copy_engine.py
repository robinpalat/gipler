"""Tests del motor de copia (solo directorios temporales)."""
import json
import os
import secrets

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from gipler.copy_engine import (
    _sha,
    _sha_fd,
    _temp_marker_name,
    _validate_temp_owner,
    build_operations,
    execute_operations,
    preview,
)
from gipler.profile import Source, create_profile, save_profile
from gipler.profile_analysis import analyze_profile
from gipler.report import Row
from .helpers import git, make_repo, write, commit_all


def _setup(extra_dev=None, extra_repo=None, local=None, ignore=None, links=None):
    import tempfile

    tmp = tempfile.TemporaryDirectory()
    root = tmp.name
    dev = os.path.join(root, "dev")
    repo = make_repo(root, "repo")
    os.makedirs(os.path.join(dev, "Ext"))
    for rel in ("Ext/cnfg.sh", "Ext/same.txt", "Ext/mod.txt"):
        write(os.path.join(dev, *rel.split("/")), "x\n")
        write(os.path.join(repo, *rel.split("/")), "x\n")
    if ignore:
        write(os.path.join(repo, ".gitignore"), ignore)
    commit_all(repo)
    if local:
        for rel, content in local.items():
            write(os.path.join(repo, *rel.split("/")), content)
    if links:
        for rel, target in links.items():
            path = os.path.join(dev, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.symlink(target, path)
    if extra_dev:
        for rel, content in extra_dev.items():
            write(os.path.join(dev, *rel.split("/")), content, executable=rel.endswith(".sh"))
    if extra_repo:
        for rel, content in extra_repo.items():
            write(os.path.join(repo, *rel.split("/")), content)

    import uuid

    profile = create_profile(f"CopyEngine {uuid.uuid4().hex[:8]}", dev)
    profile.sources = [
        Source(
            id="src_000000",
            name="Repo",
            root=repo,
            order=0,
            acts_as_recognizer=True,
            acts_as_destination=True,
            sync_enabled=True,
            sync_destination=repo,
        )
    ]
    dev_files = set()
    for base, _dirs, files in os.walk(dev):
        for name in files:
            dev_files.add(os.path.relpath(os.path.join(base, name), dev).replace(os.sep, "/"))
    for rel in sorted(dev_files):
        profile.assign_path(rel, "src_000000")
    save_profile(profile)
    analysis = analyze_profile(profile)
    rows = [
        row
        for source_rows in analysis.rows_by_source.values()
        for row in source_rows
    ]
    repos = {"src_000000": repo}

    def sel(paths):
        return {(r.destination, r.path) for r in rows if r.path in paths}

    return tmp, dev, repo, rows, analysis, repos, sel


def _ops(tmp, dev, repo, rows, analysis, repos, paths):
    selection = {(r.destination, r.path) for r in rows if r.path in paths}
    return build_operations(rows, selection, dev, repos, analysis.snapshot)


class CopyEngineTests(unittest.TestCase):
    def test_new_and_modified_copy(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/new.txt": "n\n", "Ext/mod.txt": "new\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/new.txt", "Ext/mod.txt"})
        self.assertTrue(all(o.status == "copiable" for o in ops), ops)
        res = execute_operations(ops, authorized=True)
        self.assertTrue(all(r["status"] == "copiada" for r in res), res)
        self.assertEqual(open(os.path.join(repo, "Ext/mod.txt")).read(), "new\n")
        self.assertEqual(open(os.path.join(repo, "Ext/new.txt")).read(), "n\n")

    def test_identical_not_proposed_and_local_blocked(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/same.txt": "x\n", "Ext/mod.txt": "v2\n"},
            local={"Ext/mod.txt": "local\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/same.txt", "Ext/mod.txt"})
        by_path = {o.path: o for o in ops}
        self.assertEqual(by_path["Ext/same.txt"].status, "identica")
        self.assertEqual(by_path["Ext/mod.txt"].status, "bloqueada")
        self.assertTrue(any("modificacion_local" in b for b in by_path["Ext/mod.txt"].blockers))
        res = execute_operations(ops, authorized=True)
        self.assertEqual(open(os.path.join(repo, "Ext/mod.txt")).read(), "local\n")

    def test_untracked_dest_and_ignored(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_repo={"Ext/mod.txt": "untracked\n", "skip.log": "z\n"},
            ignore="*.log\n")
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"skip.log"})
        self.assertTrue(any(o.status == "bloqueada" for o in ops))

    def test_changed_after_analysis_blocks(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/mod.txt": "v2\n"})
        self.addCleanup(tmp.cleanup)
        write(os.path.join(dev, "Ext/mod.txt"), "v3\n")
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/mod.txt"})
        self.assertEqual(ops[0].status, "bloqueada")

    def test_path_escape_blocked(self):
        from gipler.report import Row
        rows = [Row("../evil.txt", "núcleo", "src_000000", "new_in_dev", "untracked", [])]
        dev = "/tmp/dev-escape-test"
        repo = "/tmp/repo-escape-test"
        for d in (dev, repo):
            os.makedirs(d, exist_ok=True)
        write(os.path.join(dev, "..", "evil.txt"), "x\n")
        ops = build_operations(rows, {("src_000000", "../evil.txt")}, dev, {"src_000000": repo}, {"dev": {}, "repos": {}})
        self.assertEqual(ops[0].status, "bloqueada")

    def test_symlink_internal_and_external(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/exec.sh": "#!/bin/bash\n"},
            links={"Ext/link_int": "exec.sh", "Ext/link_ext": "/etc/passwd"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/link_ext"})
        self.assertTrue(any("symlink_externo" in b for b in ops[0].blockers))

    def test_exec_bit_preserved_and_cancelled(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/exec.sh": "#!/bin/bash\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/exec.sh"})
        res = execute_operations(ops, authorized=False)
        self.assertEqual(res[0]["status"], "cancelada")
        self.assertFalse(os.path.exists(os.path.join(repo, "Ext/exec.sh")))
        res = execute_operations(ops, authorized=True)
        self.assertTrue(os.access(os.path.join(repo, "Ext/exec.sh"), os.X_OK))

    def test_mixed_selection(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/new.txt": "n\n", "Ext/mod.txt": "v2\n"},
            local={"Ext/mod.txt": "l\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/new.txt", "Ext/mod.txt"})
        res = execute_operations(ops, authorized=True)
        by = {r["path"]: r["status"] for r in res}
        self.assertEqual(by["Ext/new.txt"], "copiada")
        self.assertEqual(by["Ext/mod.txt"], "bloqueada")
        self.assertIn("Vista previa", preview(ops))

    def test_tui_prepare_then_authorize_only(self):
        from gipler.tui import ProfileState
        from gipler.profile import load_profile

        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/new.txt": "n\n"})
        self.addCleanup(tmp.cleanup)
        profile = load_profile(analysis.profile_id)
        st = ProfileState(profile, analysis)
        for r in rows:
            if r.path == "Ext/new.txt":
                st.selection.add((r.destination, r.path))
        ops = st.prepare()
        self.assertTrue(ops and ops[0].status == "copiable")
        self.assertFalse(os.path.exists(os.path.join(repo, "Ext/new.txt")))
        res = st.authorize_and_execute()
        self.assertTrue(os.path.exists(os.path.join(repo, "Ext/new.txt")))
        self.assertEqual(res[0]["status"], "copiada")

    def test_dest_created_after_analysis_not_overwritten(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/new.txt": "n\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/new.txt"})
        write(os.path.join(repo, "Ext/new.txt"), "intruso\n")
        res = execute_operations(ops, authorized=True)
        self.assertEqual(res[0]["status"], "bloqueada")
        self.assertEqual(open(os.path.join(repo, "Ext/new.txt")).read(), "intruso\n")

    def test_dest_modified_after_analysis_not_overwritten(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/mod.txt": "v2\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/mod.txt"})
        write(os.path.join(repo, "Ext/mod.txt"), "otro\n")
        res = execute_operations(ops, authorized=True)
        self.assertEqual(res[0]["status"], "bloqueada")
        self.assertEqual(open(os.path.join(repo, "Ext/mod.txt")).read(), "otro\n")

    def test_dest_symlink_after_analysis_blocked(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/mod.txt": "v2\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/mod.txt"})
        p = os.path.join(repo, "Ext/mod.txt")
        os.unlink(p)
        os.symlink("/etc/hostname", p)
        res = execute_operations(ops, authorized=True)
        self.assertEqual(res[0]["status"], "bloqueada")
        self.assertTrue(os.path.islink(p))
        self.assertEqual(os.readlink(p), "/etc/hostname")

    def test_parent_dir_swapped_to_external_symlink(self):
        import shutil
        import tempfile

        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/mod.txt": "v2\n"})
        self.addCleanup(tmp.cleanup)
        outside = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(outside, ignore_errors=True))
        write(os.path.join(outside, "mod.txt"), "outside\n")
        parent = os.path.join(repo, "Ext")
        shutil.rmtree(parent)
        os.symlink(outside, parent)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/mod.txt"})
        res = execute_operations(ops, authorized=True)
        self.assertEqual(res[0]["status"], "bloqueada")
        self.assertEqual(open(os.path.join(outside, "mod.txt")).read(), "outside\n")

    def test_source_intact(self):
        tmp, dev, repo, rows, analysis, repos, sel = _setup(
            extra_dev={"Ext/mod.txt": "v2\n"})
        self.addCleanup(tmp.cleanup)
        ops = _ops(tmp, dev, repo, rows, analysis, repos, {"Ext/mod.txt"})
        execute_operations(ops, authorized=True)
        self.assertEqual(open(os.path.join(dev, "Ext/mod.txt")).read(), "v2\n")


class WriteIntegrityTests(unittest.TestCase):
    """Integridad de la escritura del motor: nada de éxito con copias incompletas."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = os.path.join(self.tmp.name, "dev")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)

    @staticmethod
    def _write(root, rel, content):
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _new_op(self, rel, content):
        src = self._write(self.dev, rel, content)
        row = Row(rel, "núcleo", "principal", "new_in_dev", "untracked", [])
        snapshot = {"dev": {rel: _sha(src)}, "repos": {"principal": {}}}
        ops = build_operations(
            [row], {("principal", rel)}, self.dev, {"principal": self.repo}, snapshot
        )
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0].status, "copiable")
        return ops[0]

    def _existing_op(self, rel, src_content, dst_content):
        src = self._write(self.dev, rel, src_content)
        dst = self._write(self.repo, rel, dst_content)
        row = Row(rel, "núcleo", "principal", "modified_in_dev", "tracked_clean", [])
        snapshot = {
            "dev": {rel: _sha(src)},
            "repos": {"principal": {rel: _sha(dst)}},
        }
        ops = build_operations(
            [row], {("principal", rel)}, self.dev, {"principal": self.repo}, snapshot
        )
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0].status, "copiable")
        return ops[0]

    def test_full_write_with_real_files(self):
        content = b"contenido completo de integracion\n" * 100
        op = self._new_op("full.bin", content)
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        with open(os.path.join(self.repo, "full.bin"), "rb") as file:
            self.assertEqual(file.read(), content)

    def test_partial_write_requires_multiple_calls(self):
        content = b"A" * 1000
        op = self._new_op("partial.bin", content)
        real_write = os.write
        calls = []

        def partial(fd, data):
            calls.append(len(data))
            return real_write(fd, data[:7])

        with patch("os.write", side_effect=partial):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertGreater(len(calls), 1)
        with open(os.path.join(self.repo, "partial.bin"), "rb") as file:
            self.assertEqual(file.read(), content)

    def test_zero_byte_write_is_failure(self):
        op = self._new_op("zero.bin", b"datos")
        with patch("os.write", return_value=0):
            results = execute_operations([op], authorized=True)
        self.assertNotEqual(results[0]["status"], "copiada")
        self.assertEqual(results[0]["status"], "error")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "zero.bin")))

    def test_write_exception_is_failure(self):
        op = self._new_op("exc.bin", b"datos")
        with patch("os.write", side_effect=OSError("ENOSPC simulado")):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "exc.bin")))

    def test_existing_destination_failure_is_not_success(self):
        op = self._existing_op("existing.bin", b"nuevo", b"viejo")
        with patch("os.write", side_effect=OSError("ENOSPC simulado")):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        self.assertNotEqual(results[0]["status"], "copiada")

    def test_empty_file(self):
        op = self._new_op("empty.bin", b"")
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertEqual(os.path.getsize(os.path.join(self.repo, "empty.bin")), 0)

    def test_large_file_multiple_writes(self):
        content = os.urandom(1024 * 1024)
        op = self._new_op("large.bin", content)
        real_write = os.write
        calls = []

        def chunked(fd, data):
            calls.append(len(data))
            return real_write(fd, data[:65536])

        with patch("os.write", side_effect=chunked):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertGreater(len(calls), 1)
        with open(os.path.join(self.repo, "large.bin"), "rb") as file:
            self.assertEqual(file.read(), content)

    def test_incomplete_write_never_reports_success(self):
        op = self._new_op("incomplete.bin", b"x" * 500)
        real_write = os.write
        state = {"count": 0}

        def short_then_fail(fd, data):
            state["count"] += 1
            if state["count"] == 1:
                return real_write(fd, data[:5])
            raise OSError("fallo posterior")

        with patch("os.write", side_effect=short_then_fail):
            results = execute_operations([op], authorized=True)
        self.assertNotEqual(results[0]["status"], "copiada")
        self.assertEqual(results[0]["status"], "error")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "incomplete.bin")))

    def test_existing_destination_survives_write_failure(self):
        op = self._existing_op("keep.bin", b"nuevo", b"contenido anterior")
        with patch("os.write", side_effect=OSError("ENOSPC simulado")):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        with open(os.path.join(self.repo, "keep.bin"), "rb") as file:
            self.assertEqual(file.read(), b"contenido anterior")

    def test_new_destination_leaves_no_partial_on_failure(self):
        op = self._new_op("no-partial.bin", b"contenido")
        with patch("os.write", side_effect=OSError("ENOSPC simulado")):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "no-partial.bin")))

    def test_existing_destination_survives_fsync_failure(self):
        op = self._existing_op("keep-fsync.bin", b"nuevo", b"contenido anterior")
        real_fsync = os.fsync
        state = {"count": 0}

        def bad_fsync(fd):
            state["count"] += 1
            if state["count"] == 1:
                raise OSError("fsync simulado")
            return real_fsync(fd)

        with patch("os.fsync", side_effect=bad_fsync):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        with open(os.path.join(self.repo, "keep-fsync.bin"), "rb") as file:
            self.assertEqual(file.read(), b"contenido anterior")

    def test_existing_destination_survives_verification_failure(self):
        op = self._existing_op("keep-verify.bin", b"nuevo", b"contenido anterior")
        real_sha_fd = _sha_fd
        state = {"count": 0}

        def flaky_sha(fd):
            state["count"] += 1
            if state["count"] == 2:  # 1: destino, 2: verificación final
                return "0" * 64
            return real_sha_fd(fd)

        with patch("gipler.copy_engine._sha_fd", side_effect=flaky_sha):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        with open(os.path.join(self.repo, "keep-verify.bin"), "rb") as file:
            self.assertEqual(file.read(), b"contenido anterior")

    def test_successful_replace_is_integral(self):
        op = self._existing_op("replace.bin", b"nuevo contenido", b"contenido anterior")
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        with open(os.path.join(self.repo, "replace.bin"), "rb") as file:
            self.assertEqual(file.read(), b"nuevo contenido")

    def test_directory_fsync_success_reports_confirmed_durability(self):
        op = self._new_op("durable-ok.bin", b"contenido")
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertEqual(results[0]["durability"], "confirmed")
        self.assertNotIn("detail", results[0])

    def test_existing_destination_survives_publish_with_unconfirmed_durability(self):
        op = self._existing_op("durable-existing.bin", b"NUEVO", b"ANTERIOR")
        real_fsync = os.fsync
        calls = {"count": 0}

        def fail_directory_fsync(fd):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("fsync de directorio simulado")
            return real_fsync(fd)

        with patch("os.fsync", side_effect=fail_directory_fsync):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertEqual(results[0]["durability"], "unconfirmed")
        self.assertIn("durabilidad", results[0]["detail"])
        self.assertIn("fsync de directorio simulado", results[0]["detail"])
        with open(os.path.join(self.repo, "durable-existing.bin"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")
        self.assertEqual(
            [name for name in os.listdir(self.repo) if name.startswith(".gipler-tmp-")],
            [],
        )

    def test_new_destination_survives_publish_with_unconfirmed_durability(self):
        op = self._new_op("durable-new.bin", b"NUEVO")
        real_fsync = os.fsync
        calls = {"count": 0}

        def fail_directory_fsync(fd):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("fsync de directorio simulado")
            return real_fsync(fd)

        with patch("os.fsync", side_effect=fail_directory_fsync):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertEqual(results[0]["durability"], "unconfirmed")
        self.assertIn("durabilidad", results[0]["detail"])
        with open(os.path.join(self.repo, "durable-new.bin"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")
        self.assertEqual(
            [name for name in os.listdir(self.repo) if name.startswith(".gipler-tmp-")],
            [],
        )

    def test_symlink_destination_is_blocked(self):
        os.symlink("/etc/passwd", os.path.join(self.repo, "link.bin"))
        self._write(self.dev, "link.bin", b"contenido")
        row = Row("link.bin", "núcleo", "principal", "new_in_dev", "untracked", [])
        snapshot = {
            "dev": {"link.bin": _sha(os.path.join(self.dev, "link.bin"))},
            "repos": {"principal": {}},
        }
        op = build_operations(
            [row], {("principal", "link.bin")}, self.dev, {"principal": self.repo}, snapshot
        )[0]
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "bloqueada")
        self.assertTrue(os.path.islink(os.path.join(self.repo, "link.bin")))

    def test_permissions_are_applied_on_replace(self):
        self._write(self.dev, "perm.bin", b"nuevo")
        os.chmod(os.path.join(self.dev, "perm.bin"), 0o750)
        self._write(self.repo, "perm.bin", b"viejo")
        row = Row("perm.bin", "núcleo", "principal", "modified_in_dev", "tracked_clean", [])
        snapshot = {
            "dev": {"perm.bin": _sha(os.path.join(self.dev, "perm.bin"))},
            "repos": {"principal": {"perm.bin": _sha(os.path.join(self.repo, "perm.bin"))}},
        }
        op = build_operations(
            [row], {("principal", "perm.bin")}, self.dev, {"principal": self.repo}, snapshot
        )[0]
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        self.assertEqual(
            os.stat(os.path.join(self.repo, "perm.bin")).st_mode & 0o777, 0o750
        )


class HardLinkIntegrityTests(unittest.TestCase):
    """Los hard links del destino no deben modificarse al copiar."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = os.path.join(self.tmp.name, "dev")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)

    def _write(self, root, rel, content):
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _op(self, rel, src_content, dst_content=None):
        src = self._write(self.dev, rel, src_content)
        if dst_content is not None:
            dst = self._write(self.repo, rel, dst_content)
            dst_hash = _sha(dst)
            axis_a = "modified_in_dev"
            axis_b = "tracked_clean"
        else:
            dst_hash = None
            axis_a = "new_in_dev"
            axis_b = "untracked"
        row = Row(rel, "núcleo", "principal", axis_a, axis_b, [])
        snapshot = {
            "dev": {rel: _sha(src)},
            "repos": {"principal": {rel: dst_hash} if dst_hash else {}},
        }
        ops = build_operations(
            [row], {("principal", rel)}, self.dev, {"principal": self.repo}, snapshot
        )
        self.assertEqual(len(ops), 1)
        return ops[0]

    def test_external_hard_link_not_modified(self):
        op = self._op("a.txt", b"NUEVO", b"ANTERIOR")
        outside = os.path.join(self.tmp.name, "externo.txt")
        os.link(os.path.join(self.repo, "a.txt"), outside)
        inode_before = os.lstat(os.path.join(self.repo, "a.txt")).st_ino
        with open(outside, "rb") as file:
            self.assertEqual(file.read(), b"ANTERIOR")

        results = execute_operations([op], authorized=True)

        self.assertEqual(results[0]["status"], "copiada")
        with open(os.path.join(self.repo, "a.txt"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")
        with open(outside, "rb") as file:
            self.assertEqual(file.read(), b"ANTERIOR")
        self.assertNotEqual(os.lstat(os.path.join(self.repo, "a.txt")).st_ino, inode_before)
        self.assertFalse(os.path.samefile(os.path.join(self.repo, "a.txt"), outside))

    def test_multiple_hard_links_same_directory(self):
        op = self._op("b.txt", b"NUEVO", b"ANTERIOR")
        link1 = os.path.join(self.repo, "b_link1.txt")
        link2 = os.path.join(self.repo, "b_link2.txt")
        os.link(os.path.join(self.repo, "b.txt"), link1)
        os.link(os.path.join(self.repo, "b.txt"), link2)
        inode_before = os.lstat(os.path.join(self.repo, "b.txt")).st_ino
        self.assertEqual(os.lstat(os.path.join(self.repo, "b.txt")).st_nlink, 3)

        results = execute_operations([op], authorized=True)

        self.assertEqual(results[0]["status"], "copiada")
        with open(os.path.join(self.repo, "b.txt"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")
        with open(link1, "rb") as file:
            self.assertEqual(file.read(), b"ANTERIOR")
        with open(link2, "rb") as file:
            self.assertEqual(file.read(), b"ANTERIOR")
        self.assertNotEqual(os.lstat(os.path.join(self.repo, "b.txt")).st_ino, inode_before)
        self.assertTrue(os.path.samefile(link1, link2))

    def test_normal_destination_has_nlink_one(self):
        op = self._op("c.txt", b"NUEVO", b"ANTERIOR")
        self.assertEqual(os.lstat(os.path.join(self.repo, "c.txt")).st_nlink, 1)
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        with open(os.path.join(self.repo, "c.txt"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")

    def test_nonexistent_destination(self):
        op = self._op("d.txt", b"NUEVO")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "d.txt")))
        results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "copiada")
        with open(os.path.join(self.repo, "d.txt"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")

    def test_reported_result_matches_physical_state(self):
        op = self._op("e.txt", b"NUEVO-CONTENIDO", b"ANTERIOR")
        results = execute_operations([op], authorized=True)
        reported = results[0]["status"]
        with open(os.path.join(self.repo, "e.txt"), "rb") as file:
            physical = file.read()
        self.assertEqual(reported, "copiada")
        self.assertEqual(physical, b"NUEVO-CONTENIDO")


class ConcurrentPublicationTests(unittest.TestCase):
    """La publicación no debe sustituir un destino concurrente."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = os.path.join(self.tmp.name, "dev")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)

    def _write(self, root: str, rel: str, content: bytes) -> str:
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _op(self, rel: str, src_content: bytes, dst_content: bytes | None = None):
        src = self._write(self.dev, rel, src_content)
        if dst_content is not None:
            dst = self._write(self.repo, rel, dst_content)
            axis_a = "modified_in_dev"
            axis_b = "tracked_clean"
            repos = {"principal": {rel: _sha(dst)}}
        else:
            axis_a = "new_in_dev"
            axis_b = "untracked"
            repos = {"principal": {}}
        row = Row(rel, "núcleo", "principal", axis_a, axis_b, [])
        snapshot = {"dev": {rel: _sha(src)}, "repos": repos}
        op = build_operations(
            [row], {("principal", rel)}, self.dev, {"principal": self.repo}, snapshot
        )[0]
        self.assertEqual(op.status, "copiable")
        return op

    def _temps(self) -> list[str]:
        return [
            name
            for name in os.listdir(self.repo)
            if name.startswith(".gipler-tmp-")
        ]

    def _run_with_fchmod_hook(self, op, hook):
        real_fchmod = os.fchmod
        called = {"value": False}

        def fchmod(fd, mode):
            if not called["value"]:
                called["value"] = True
                hook()
            return real_fchmod(fd, mode)

        with patch("os.fchmod", side_effect=fchmod):
            return execute_operations([op], authorized=True)

    def test_new_destination_appearing_before_publish_is_preserved(self):
        rel = "appear.txt"
        op = self._op(rel, b"NUEVO")
        target = os.path.join(self.repo, rel)

        def hook():
            self._write(self.repo, rel, b"CONCURRENTE")

        results = self._run_with_fchmod_hook(op, hook)
        self.assertEqual(results[0]["status"], "bloqueada")
        self.assertEqual(results[0]["detail"], "destino_aparecio")
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b"CONCURRENTE")
        self.assertEqual(self._temps(), [])

    def test_existing_destination_content_change_before_publish_is_preserved(self):
        rel = "content.txt"
        op = self._op(rel, b"NUEVO", b"ANTERIOR")
        target = os.path.join(self.repo, rel)

        def hook():
            with open(target, "wb") as file:
                file.write(b"CONCURRENTE")

        results = self._run_with_fchmod_hook(op, hook)
        self.assertEqual(results[0]["status"], "bloqueada")
        self.assertEqual(results[0]["detail"], "destino_cambio_desde_analisis")
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b"CONCURRENTE")
        self.assertEqual(self._temps(), [])

    def test_existing_destination_inode_change_before_publish_is_preserved(self):
        rel = "inode.txt"
        op = self._op(rel, b"NUEVO", b"ANTERIOR")
        target = os.path.join(self.repo, rel)

        def hook():
            os.unlink(target)
            self._write(self.repo, rel, b"ANTERIOR")

        results = self._run_with_fchmod_hook(op, hook)
        self.assertEqual(results[0]["status"], "bloqueada")
        self.assertEqual(results[0]["detail"], "destino_cambio_desde_analisis")
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b"ANTERIOR")
        self.assertEqual(self._temps(), [])

    def test_destination_becoming_symlink_is_preserved(self):
        rel = "link.txt"
        op = self._op(rel, b"NUEVO", b"ANTERIOR")
        target = os.path.join(self.repo, rel)

        def hook():
            os.unlink(target)
            os.symlink("/etc/passwd", target)

        results = self._run_with_fchmod_hook(op, hook)
        self.assertEqual(results[0]["status"], "bloqueada")
        self.assertEqual(results[0]["detail"], "destino_es_symlink_o_no_regular")
        self.assertTrue(os.path.islink(target))
        self.assertEqual(os.readlink(target), "/etc/passwd")
        self.assertEqual(self._temps(), [])

    def test_destination_becoming_directory_is_preserved(self):
        rel = "directory.txt"
        op = self._op(rel, b"NUEVO", b"ANTERIOR")
        target = os.path.join(self.repo, rel)

        def hook():
            os.unlink(target)
            os.mkdir(target)

        results = self._run_with_fchmod_hook(op, hook)
        self.assertEqual(results[0]["status"], "bloqueada")
        self.assertEqual(results[0]["detail"], "destino_no_regular")
        self.assertTrue(os.path.isdir(target))
        self.assertEqual(self._temps(), [])

    def test_publish_error_preserves_existing_destination(self):
        rel = "publish.txt"
        op = self._op(rel, b"NUEVO", b"ANTERIOR")
        target = os.path.join(self.repo, rel)
        with patch("os.replace", side_effect=OSError("replace simulado")):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b"ANTERIOR")
        self.assertEqual(self._temps(), [])

    def test_normal_existing_and_new_destinations_still_publish(self):
        existing = self._op("existing.txt", b"NUEVO", b"ANTERIOR")
        new = self._op("new.txt", b"NUEVO")
        results = execute_operations([existing, new], authorized=True)
        self.assertEqual([item["status"] for item in results], ["copiada", "copiada"])
        with open(os.path.join(self.repo, "existing.txt"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")
        with open(os.path.join(self.repo, "new.txt"), "rb") as file:
            self.assertEqual(file.read(), b"NUEVO")
        self.assertEqual(
            os.lstat(os.path.join(self.repo, "new.txt")).st_nlink, 1
        )
        self.assertEqual(self._temps(), [])


class TempOwnershipTests(unittest.TestCase):
    """Propiedad verificable y lock de los temporales de copia."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = os.path.join(self.tmp.name, "dev")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)

    def _write(self, root: str, rel: str, content: bytes) -> str:
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _op(self, rel: str, src_content: bytes, dst_content: bytes | None = None):
        src = self._write(self.dev, rel, src_content)
        if dst_content is not None:
            dst = self._write(self.repo, rel, dst_content)
            axis_a = "modified_in_dev"
            axis_b = "tracked_clean"
            repos = {"principal": {rel: _sha(dst)}}
        else:
            axis_a = "new_in_dev"
            axis_b = "untracked"
            repos = {"principal": {}}
        row = Row(rel, "núcleo", "principal", axis_a, axis_b, [])
        snapshot = {"dev": {rel: _sha(src)}, "repos": repos}
        return build_operations(
            [row], {("principal", rel)}, self.dev, {"principal": self.repo}, snapshot
        )[0]

    def _parent_fd(self) -> int:
        return os.open(self.repo, os.O_RDONLY | os.O_DIRECTORY)

    def _temp_names(self) -> list[str]:
        return [
            name
            for name in os.listdir(self.repo)
            if name.startswith(".gipler-tmp-")
            and not name.startswith(".gipler-tmp-owner-")
        ]

    def _marker_names(self) -> list[str]:
        return [
            name
            for name in os.listdir(self.repo)
            if name.startswith(".gipler-tmp-owner-")
        ]

    def test_ownership_marker_and_distinct_tokens(self):
        ops = [
            self._op("one.txt", b"ONE"),
            self._op("two.txt", b"TWO"),
        ]
        seen: list[tuple[str, str]] = []
        real_fchmod = os.fchmod

        def hook(fd, mode):
            temps = self._temp_names()
            markers = self._marker_names()
            if temps and markers:
                parent_fd = self._parent_fd()
                try:
                    self.assertTrue(
                        _validate_temp_owner(parent_fd, temps[0], markers[0])
                    )
                finally:
                    os.close(parent_fd)
                seen.append((temps[0], markers[0]))
            return real_fchmod(fd, mode)

        with patch("os.fchmod", side_effect=hook):
            results = execute_operations(ops, authorized=True)
        self.assertEqual([item["status"] for item in results], ["copiada", "copiada"])
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0][0], seen[1][0])
        self.assertNotEqual(seen[0][1], seen[1][1])
        self.assertEqual(self._temp_names(), [])
        self.assertEqual(self._marker_names(), [])

    def test_active_temporary_cannot_be_locked_twice(self):
        if fcntl is None:
            self.skipTest("flock no disponible")
        op = self._op("locked.txt", b"LOCKED")
        real_fchmod = os.fchmod
        checked = {"value": False}

        def hook(fd, mode):
            temps = self._temp_names()
            if temps and not checked["value"]:
                checked["value"] = True
                parent_fd = self._parent_fd()
                try:
                    temp_fd = os.open(
                        temps[0], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd
                    )
                    try:
                        with self.assertRaises(OSError):
                            fcntl.flock(temp_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    finally:
                        os.close(temp_fd)
                finally:
                    os.close(parent_fd)
            return real_fchmod(fd, mode)

        with patch("os.fchmod", side_effect=hook):
            result = execute_operations([op], authorized=True)
        self.assertEqual(result[0]["status"], "copiada")
        self.assertTrue(checked["value"])

    def test_invalid_marker_identity_mismatch_and_symlink_are_rejected(self):
        parent_fd = self._parent_fd()
        self.addCleanup(os.close, parent_fd)
        token = secrets.token_hex(16)
        temp_name = f".gipler-tmp-{os.getpid()}-{token}"
        marker_name = _temp_marker_name(token)
        temp_path = os.path.join(self.repo, temp_name)
        marker_path = os.path.join(self.repo, marker_name)
        with open(temp_path, "wb") as file:
            file.write(b"TEMP")
        stat_data = os.stat(temp_path)
        marker = {
            "version": 1,
            "token": token,
            "temp": temp_name,
            "device": stat_data.st_dev,
            "inode": stat_data.st_ino,
            "pid": os.getpid(),
        }
        with open(marker_path, "w", encoding="utf-8") as file:
            json.dump(marker, file)
        self.assertTrue(_validate_temp_owner(parent_fd, temp_name, marker_name))

        invalid_identity = dict(marker, inode=stat_data.st_ino + 1)
        with open(marker_path, "w", encoding="utf-8") as file:
            json.dump(invalid_identity, file)
        self.assertFalse(_validate_temp_owner(parent_fd, temp_name, marker_name))

        with open(marker_path, "w", encoding="utf-8") as file:
            file.write("not-json")
        self.assertFalse(_validate_temp_owner(parent_fd, temp_name, marker_name))

        other_token = secrets.token_hex(16)
        other_temp = f".gipler-tmp-{os.getpid()}-{other_token}"
        other_marker = _temp_marker_name(other_token)
        os.symlink("/etc/hostname", os.path.join(self.repo, other_temp))
        valid_for_symlink = dict(
            marker,
            token=other_token,
            temp=other_temp,
        )
        with open(os.path.join(self.repo, other_marker), "w", encoding="utf-8") as file:
            json.dump(valid_for_symlink, file)
        self.assertFalse(
            _validate_temp_owner(parent_fd, other_temp, other_marker)
        )

    def test_controlled_failure_cleans_marker_and_temporary(self):
        op = self._op("cleanup.txt", b"NEW", b"OLD")
        real_fsync = os.fsync

        def fail_first(fd):
            if not getattr(fail_first, "failed", False):
                fail_first.failed = True
                raise OSError("fallo controlado")
            return real_fsync(fd)

        with patch("os.fsync", side_effect=fail_first):
            results = execute_operations([op], authorized=True)
        self.assertEqual(results[0]["status"], "error")
        with open(os.path.join(self.repo, "cleanup.txt"), "rb") as file:
            self.assertEqual(file.read(), b"OLD")
        self.assertEqual(self._temp_names(), [])
        self.assertEqual(self._marker_names(), [])

    def test_abrupt_process_releases_lock_and_keeps_marker(self):
        if fcntl is None:
            self.skipTest("flock no disponible")
        rel = "abrupt.txt"
        self._write(self.dev, rel, b"NEW-CONTENT")
        self._write(self.repo, rel, b"OLD-CONTENT")
        ready = os.path.join(self.tmp.name, "ready")
        child_code = r"""
import hashlib
import os
import sys
import time
from gipler.report import Row
from gipler.copy_engine import build_operations, execute_operations

base = sys.argv[1]
dev = os.path.join(base, "dev")
repo = os.path.join(base, "repo")
ready = os.path.join(base, "ready")
rel = "abrupt.txt"
src = os.path.join(dev, rel)
dst = os.path.join(repo, rel)

def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as file:
        h.update(file.read())
    return h.hexdigest()

row = Row(rel, "núcleo", "principal", "modified_in_dev", "tracked_clean", [])
snapshot = {
    "dev": {rel: sha(src)},
    "repos": {"principal": {rel: sha(dst)}},
}
op = build_operations(
    [row], {("principal", rel)}, dev, {"principal": repo}, snapshot
)[0]
real_write = os.write
state = {"first": False}

def slow_write(fd, data):
    count = real_write(fd, data)
    if not state["first"]:
        state["first"] = True
        with open(ready, "w", encoding="utf-8") as file:
            file.write("ready")
        time.sleep(60)
    return count

os.write = slow_write
execute_operations([op], authorized=True)
"""
        env = os.environ.copy()
        project_root = os.path.dirname(os.path.dirname(__file__))
        env["PYTHONPATH"] = project_root + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code, self.tmp.name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            deadline = time.monotonic() + 10
            while not os.path.exists(ready) and proc.poll() is None:
                if time.monotonic() > deadline:
                    self.fail("el proceso hijo no creó el temporal")
                time.sleep(0.02)
            if not os.path.exists(ready):
                self.fail(f"el proceso hijo terminó antes: {proc.stderr.read()}")
            temps = self._temp_names()
            markers = self._marker_names()
            self.assertEqual(len(temps), 1)
            self.assertEqual(len(markers), 1)
            parent_fd = self._parent_fd()
            try:
                self.assertTrue(
                    _validate_temp_owner(parent_fd, temps[0], markers[0])
                )
            finally:
                os.close(parent_fd)
            parent_fd = self._parent_fd()
            try:
                temp_fd = os.open(
                    temps[0], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd
                )
                try:
                    with self.assertRaises(OSError):
                        fcntl.flock(temp_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(temp_fd)
            finally:
                os.close(parent_fd)
            proc.kill()
            proc.wait(timeout=5)
            self.assertTrue(os.path.exists(os.path.join(self.repo, temps[0])))
            self.assertTrue(os.path.exists(os.path.join(self.repo, markers[0])))
            parent_fd = self._parent_fd()
            try:
                temp_fd = os.open(
                    temps[0], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd
                )
                try:
                    fcntl.flock(temp_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(temp_fd, fcntl.LOCK_UN)
                finally:
                    os.close(temp_fd)
            finally:
                os.close(parent_fd)
            with open(os.path.join(self.repo, rel), "rb") as file:
                self.assertEqual(file.read(), b"OLD-CONTENT")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
