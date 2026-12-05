"""Validación e integridad de perfiles.

Cubre AUD-002/PRF-004 (work_dir), AUD-003/PRF-003 (perfiles corruptos)
y AUD-004/PRF-005 (identidad única de referencias). Usa directorios
temporales aislados; nunca el perfil real.
"""
from __future__ import annotations

import builtins
import os
import tempfile
import unittest
from unittest.mock import patch

from gipler.profile import (
    ProfileError,
    Source,
    _validate_work_dir,
    create_profile,
    list_profiles,
    list_workspace_metadata,
    load_profile,
    profile_path,
    save_profile,
)


def _valid_toml(profile_id: str, name: str, work_dir: str, sources: str = "") -> str:
    return (
        "schema = 1\n"
        f'id = "{profile_id}"\n'
        f'name = "{name}"\n'
        f'work_dir = "{work_dir}"\n'
        'created = "2026-01-01T00:00:00+00:00"\n'
        "\n"
        "[view]\n"
        'theme = "oscuro"\n'
        'home_view = "todo"\n'
        'home_repository = ""\n'
        "\n"
        f"{sources}"
    )


def _source_block(source_id: str, name: str, order: int) -> str:
    return (
        "[[sources]]\n"
        f'id = "{source_id}"\n'
        f'name = "{name}"\n'
        'kind = "reference_directory"\n'
        'root = ""\n'
        "enabled = true\n"
        f"order = {order}\n"
        "acts_as_recognizer = true\n"
        "acts_as_destination = false\n"
        'sync_destination = ""\n'
        "sync_enabled = false\n"
        'destination_source_id = ""\n'
        "config = {}\n"
        "\n"
    )


def _write_raw(root: str, profile_id: str, text: str) -> str:
    directory = os.path.join(root, profile_id)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "profile.toml")
    with open(path, "w", encoding="utf-8") as file:
        file.write(text)
    return path


class WorkDirValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def test_empty_work_dir_rejected(self):
        with self.assertRaises(ProfileError) as ctx:
            create_profile("P", "", root=self.root)
        self.assertIn("vacío", str(ctx.exception))
        with self.assertRaises(ProfileError):
            _validate_work_dir("")

    def test_relative_work_dir_rejected(self):
        with self.assertRaises(ProfileError) as ctx:
            create_profile("P", "relative/path", root=self.root)
        self.assertIn("absoluto", str(ctx.exception))
        with self.assertRaises(ProfileError):
            _validate_work_dir("relative/path")

    def test_nonexistent_work_dir_rejected(self):
        missing = os.path.join(self.tmp.name, "no-existe")
        with self.assertRaises(ProfileError) as ctx:
            create_profile("P", missing, root=self.root)
        self.assertIn("no existe", str(ctx.exception))

    def test_valid_work_dir_accepted(self):
        profile = create_profile("P", self.work, root=self.root)
        self.assertEqual(profile.work_dir, os.path.abspath(self.work))
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.work_dir, os.path.abspath(self.work))

    def test_work_dir_that_is_a_file_rejected(self):
        file_path = os.path.join(self.tmp.name, "file.txt")
        with open(file_path, "w", encoding="utf-8") as file:
            file.write("x")
        with self.assertRaises(ProfileError) as ctx:
            create_profile("P", file_path, root=self.root)
        self.assertIn("no es un directorio", str(ctx.exception))

    def test_work_dir_without_permissions_rejected(self):
        if os.geteuid() == 0:
            self.skipTest("el entorno permite leer cualquier directorio como root")
        locked = os.path.join(self.tmp.name, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        with self.assertRaises(ProfileError) as ctx:
            create_profile("P", locked, root=self.root)
        self.assertIn("permisos", str(ctx.exception))

    def test_load_rejects_empty_work_dir(self):
        profile_id = "vacio00000001"
        _write_raw(self.root, profile_id, _valid_toml(profile_id, "Vacio", ""))
        with self.assertRaises(ProfileError) as ctx:
            load_profile(profile_id, self.root)
        self.assertIn("vacío", str(ctx.exception))

    def test_load_rejects_relative_work_dir(self):
        profile_id = "relativ00001"
        _write_raw(self.root, profile_id, _valid_toml(profile_id, "Rel", "relative/path"))
        with self.assertRaises(ProfileError) as ctx:
            load_profile(profile_id, self.root)
        self.assertIn("absoluto", str(ctx.exception))

    def test_load_rejects_nonexistent_work_dir(self):
        profile_id = "inexist000001"
        missing = os.path.join(self.tmp.name, "no-existe")
        _write_raw(self.root, profile_id, _valid_toml(profile_id, "Inex", missing))
        with self.assertRaises(ProfileError) as ctx:
            load_profile(profile_id, self.root)
        self.assertIn("no existe", str(ctx.exception))


class CorruptProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def test_malformed_profile_toml_rejected(self):
        profile = create_profile("Bueno", self.work, root=self.root)
        path = profile_path(profile.id, self.root)
        with open(path, "w", encoding="utf-8") as file:
            file.write("esto no es toml = = =\n")
        with self.assertRaises(ProfileError) as ctx:
            load_profile(profile.id, self.root)
        message = str(ctx.exception)
        self.assertIn(profile.id, message)
        self.assertIn("TOML", message)

    def test_list_reports_corrupt_profile_without_crashing(self):
        good = create_profile("Bueno", self.work, root=self.root)
        bad_id = "corrupto0001"
        _write_raw(self.root, bad_id, "no valid\n")
        report: list[tuple[str, str]] = []
        listed = list_profiles(self.root, report=report)
        self.assertEqual([p.id for p in listed], [good.id])
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0][0], bad_id)
        self.assertIn("TOML", report[0][1])

    def test_create_profile_with_corrupt_profile_present(self):
        bad_id = "corrupto0001"
        _write_raw(self.root, bad_id, "no valid\n")
        profile = create_profile("Nuevo", self.work, root=self.root)
        self.assertTrue(os.path.isfile(profile_path(profile.id, self.root)))
        self.assertIn(profile.id, [p.id for p in list_profiles(self.root)])

    def test_load_does_not_repair_or_overwrite_corrupt_profile(self):
        profile = create_profile("Bueno", self.work, root=self.root)
        path = profile_path(profile.id, self.root)
        with open(path, "w", encoding="utf-8") as file:
            file.write("corrupto = =\n")
        with open(path, "rb") as file:
            before = file.read()
        with self.assertRaises(ProfileError):
            load_profile(profile.id, self.root)
        list_profiles(self.root)
        with open(path, "rb") as file:
            after = file.read()
        self.assertEqual(before, after)


class SourceIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def test_duplicate_source_ids_rejected_on_load(self):
        profile_id = "duplicado001"
        sources = _source_block("src_aaaaaaaa", "Uno", 0) + _source_block(
            "src_aaaaaaaa", "Dos", 1
        )
        _write_raw(self.root, profile_id, _valid_toml(profile_id, "Dup", self.work, sources))
        with self.assertRaises(ProfileError) as ctx:
            load_profile(profile_id, self.root)
        message = str(ctx.exception)
        self.assertIn("duplicado", message)
        self.assertIn("src_aaaaaaaa", message)

    def test_duplicate_source_ids_make_metadata_unavailable(self):
        profile_id = "duplicado002"
        sources = _source_block("src_aaaaaaaa", "Uno", 0) + _source_block(
            "src_aaaaaaaa", "Dos", 1
        )
        _write_raw(
            self.root,
            profile_id,
            _valid_toml(profile_id, "Dup", self.work, sources),
        )
        report: list[tuple[str, str]] = []
        metadata = list_workspace_metadata(self.root, report=report)
        item = next(item for item in metadata if item.id == profile_id)
        self.assertFalse(item.available)
        self.assertIn("duplicado", item.error)
        self.assertEqual(report, [])
        with self.assertRaises(ProfileError):
            load_profile(profile_id, self.root)

    def test_empty_or_invalid_source_id_rejected_on_load(self):
        for index, bad_id in enumerate(("", "../malo", "con espacio")):
            profile_id = f"malo0000000{index}"
            sources = _source_block(bad_id, "Mala", 0)
            _write_raw(
                self.root, profile_id, _valid_toml(profile_id, "Mala", self.work, sources)
            )
            with self.assertRaises(ProfileError):
                load_profile(profile_id, self.root)

    def test_load_existing_profile_with_sources_assignments_exclusions(self):
        profile = create_profile("Completo", self.work, root=self.root)
        profile.add_source(Source(id="src_uno0000", name="Uno"))
        profile.add_source(Source(id="src_dos00000", name="Dos"))
        profile.assign_path("a/b.txt", "src_uno0000")
        profile.exclusions = ["privado/"]
        save_profile(profile, self.root)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.id, profile.id)
        self.assertEqual(loaded.name, "Completo")
        self.assertEqual([s.id for s in loaded.sources], ["src_uno0000", "src_dos00000"])
        self.assertEqual(loaded.assignments, {"a/b.txt": "src_uno0000"})
        self.assertEqual(loaded.exclusions, ["privado/"])

    def test_load_does_not_modify_existing_profile(self):
        profile = create_profile("Intacto", self.work, root=self.root)
        profile.add_source(Source(id="src_uno0000", name="Uno"))
        save_profile(profile, self.root)
        path = profile_path(profile.id, self.root)
        with open(path, "rb") as file:
            before = file.read()
        load_profile(profile.id, self.root)
        list_profiles(self.root)
        with open(path, "rb") as file:
            after = file.read()
        self.assertEqual(before, after)


class StrictProfileValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _write(self, text: str, profile_id: str = "bad000000001") -> str:
        return _write_raw(self.root, profile_id, text)

    def _assert_rejected(self, text: str, label: str) -> None:
        self._write(text)
        with self.assertRaises(ProfileError, msg=label):
            load_profile("bad000000001", self.root)

    def test_name_is_required_and_must_be_text(self):
        base = _valid_toml("bad000000001", "Malo", self.work)
        cases = {
            "ausente": base.replace('name = "Malo"\n', ""),
            "vacío": base.replace('name = "Malo"', 'name = ""'),
            "sólo espacios": base.replace('name = "Malo"', 'name = "   "'),
            "entero": base.replace('name = "Malo"', "name = 123"),
            "lista": base.replace('name = "Malo"', "name = []"),
            "booleano": base.replace('name = "Malo"', "name = true"),
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self._assert_rejected(text, label)
        valid = base.replace('name = "Malo"', 'name = "  Malo  "')
        self._write(valid)
        self.assertEqual(load_profile("bad000000001", self.root).name, "Malo")

    def test_schema_must_be_current_positive_integer(self):
        base = _valid_toml("bad000000001", "Malo", self.work)
        for value in ("0", "-1", "true", "false", '"1"', "1.0", "99"):
            with self.subTest(value=value):
                text = base.replace("schema = 1", f"schema = {value}")
                self._assert_rejected(text, f"schema={value}")
        self._assert_rejected("", "archivo vacío")

    def test_source_scalar_types_are_not_coerced(self):
        source = _source_block("src_ok00000", "R", 0)
        cases = {
            "enabled string": source.replace(
                "enabled = true", 'enabled = "false"'
            ),
            "acts_as_recognizer entero": source.replace(
                "acts_as_recognizer = true", "acts_as_recognizer = 1"
            ),
            "sync_enabled entero": source.replace(
                "sync_enabled = false", "sync_enabled = 0"
            ),
            "order string": source.replace("order = 0", 'order = "0"'),
            "order bool": source.replace("order = 0", "order = true"),
            "order negativo": source.replace("order = 0", "order = -1"),
            "config lista": source.replace("config = {}", "config = []"),
            "config string": source.replace("config = {}", 'config = "x"'),
            "id entero": source.replace('id = "src_ok00000"', "id = 123"),
            "name entero": source.replace('name = "R"', "name = 123"),
            "kind entero": source.replace(
                'kind = "reference_directory"', "kind = 1"
            ),
            "root entero": source.replace('root = ""', "root = 1"),
            "sync_destination entero": source.replace(
                'sync_destination = ""', "sync_destination = 1"
            ),
            "destination_source_id entero": source.replace(
                'destination_source_id = ""', "destination_source_id = 1"
            ),
        }
        for label, source_text in cases.items():
            with self.subTest(label=label):
                text = _valid_toml(
                    "bad000000001", "Malo", self.work, source_text
                )
                self._assert_rejected(text, label)

    def test_view_values_and_structure_are_strict(self):
        base = _valid_toml("bad000000001", "Malo", self.work)
        cases = {
            "view lista": base.replace(
                '[view]\ntheme = "oscuro"\nhome_view = "todo"\n'
                'home_repository = ""',
                "view = []",
            ),
            "theme lista": base.replace('theme = "oscuro"', "theme = []"),
            "home_view entero": base.replace('home_view = "todo"', "home_view = 1"),
            "home_repository bool": base.replace(
                'home_repository = ""', "home_repository = true"
            ),
            "clave desconocida lista": base.replace(
                'home_repository = ""', 'home_repository = ""\nunknown = []'
            ),
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self._assert_rejected(text, label)

    def test_assignments_require_lists_and_text_fields(self):
        source = _source_block("src_ok00000", "R", 0)
        base = _valid_toml("bad000000001", "Malo", self.work, source)
        cases = {
            "path entero": base
            + '\n[[assignments]]\npath = 1\nsource_id = "src_ok00000"\n',
            "path lista": base
            + '\n[[assignments]]\npath = []\nsource_id = "src_ok00000"\n',
            "source_id entero": base
            + '\n[[assignments]]\npath = "a.txt"\nsource_id = 1\n',
            "source_id lista": base
            + '\n[[assignments]]\npath = "a.txt"\nsource_id = []\n',
            "tabla en lugar de lista": base + '\n[assignments]\na = "b"\n',
            "elemento escalar": _valid_toml(
                "bad000000001", "Malo", self.work, source
            ).replace("\n[view]\n", "\nassignments = [1]\n\n[view]\n"),
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self._assert_rejected(text, label)

    def test_unreadable_profile_file_is_reported(self):
        good = create_profile("Sano", self.work, root=self.root)
        bad = "bad000000001"
        path = self._write(_valid_toml(bad, "Malo", self.work))
        target = os.path.abspath(path)
        real_open = builtins.open

        def fake_open(file, *args, **kwargs):
            if not isinstance(file, int) and os.path.abspath(os.fspath(file)) == target:
                raise PermissionError("simulado")
            return real_open(file, *args, **kwargs)

        with patch("builtins.open", side_effect=fake_open):
            with self.assertRaises(ProfileError):
                load_profile(bad, self.root)
            report: list[tuple[str, str]] = []
            listed = list_profiles(self.root, report=report)
        self.assertEqual([item.id for item in listed], [good.id])
        self.assertEqual([item[0] for item in report], [bad])
        self.assertIn("no se pudo leer", report[0][1])

    def test_profile_toml_directory_is_reported_and_not_listed(self):
        good = create_profile("Sano", self.work, root=self.root)
        bad = "bad000000001"
        os.makedirs(os.path.join(self.root, bad, "profile.toml"))
        with self.assertRaises(ProfileError):
            load_profile(bad, self.root)
        report: list[tuple[str, str]] = []
        listed = list_profiles(self.root, report=report)
        self.assertEqual([item.id for item in listed], [good.id])
        self.assertEqual([item[0] for item in report], [bad])

    def test_inaccessible_profile_directory_is_reported(self):
        good = create_profile("Sano", self.work, root=self.root)
        bad = "bad000000001"
        self._write(_valid_toml(bad, "Malo", self.work))
        bad_dir = os.path.abspath(os.path.join(self.root, bad))
        real_scandir = os.scandir

        def fake_scandir(path):
            if os.path.abspath(os.fspath(path)) == bad_dir:
                raise PermissionError("simulado")
            return real_scandir(path)

        with patch("os.scandir", side_effect=fake_scandir):
            report: list[tuple[str, str]] = []
            listed = list_profiles(self.root, report=report)
        self.assertEqual([item.id for item in listed], [good.id])
        self.assertEqual([item[0] for item in report], [bad])
        self.assertIn("no se pudo revisar el perfil", report[0][1])

    def test_inaccessible_profiles_root_is_reported_without_crashing(self):
        good = create_profile("Sano", self.work, root=self.root)
        root_path = os.path.abspath(self.root)
        real_listdir = os.listdir

        def fake_listdir(path):
            if os.path.abspath(os.fspath(path)) == root_path:
                raise PermissionError("simulado")
            return real_listdir(path)

        with patch("os.listdir", side_effect=fake_listdir):
            report: list[tuple[str, str]] = []
            listed = list_profiles(self.root, report=report)
        self.assertEqual(listed, [])
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0][0], "")
        self.assertIn(root_path, report[0][1])
        self.assertIn("simulado", report[0][1])
        self.assertTrue(os.path.isfile(profile_path(good.id, self.root)))

    def test_mixed_profiles_create_and_preserve_corrupt_bytes(self):
        first = create_profile("Alfa", self.work, root=self.root)
        second = create_profile("Beta", self.work, root=self.root)
        bad = "bad000000001"
        bad_path = self._write("esto no es toml = = =\n", bad)
        with open(bad_path, "rb") as file:
            before = file.read()
        report: list[tuple[str, str]] = []
        listed = list_profiles(self.root, report=report)
        self.assertEqual([item.name for item in listed], ["Alfa", "Beta"])
        self.assertEqual([item[0] for item in report], [bad])
        with self.assertRaises(ProfileError):
            load_profile(bad, self.root)
        new = create_profile("Nuevo", self.work, root=self.root)
        self.assertIn(
            new.id, [item.id for item in list_profiles(self.root)]
        )
        with open(bad_path, "rb") as file:
            self.assertEqual(file.read(), before)

    def test_optional_fields_keep_compatible_defaults(self):
        minimal = (
            "schema = 1\n"
            'id = "bad000000001"\n'
            'name = "Malo"\n'
            f'work_dir = "{self.work}"\n'
        )
        self._write(minimal)
        profile = load_profile("bad000000001", self.root)
        self.assertEqual(profile.created, "")
        self.assertEqual(profile.sources, [])
        self.assertEqual(profile.view["theme"], "oscuro")
        self.assertEqual(profile.view["home_view"], "todo")

        with_source = minimal + (
            '\n[[sources]]\n'
            'id = "src_min00000"\n'
            'name = "Mínima"\n'
        )
        self._write(with_source)
        profile = load_profile("bad000000001", self.root)
        source = profile.sources[0]
        self.assertEqual(source.kind, "reference_directory")
        self.assertEqual(source.root, "")
        self.assertTrue(source.enabled)
        self.assertEqual(source.order, 0)
        self.assertTrue(source.acts_as_recognizer)
        self.assertFalse(source.acts_as_destination)
        self.assertEqual(source.sync_destination, "")
        self.assertFalse(source.sync_enabled)
        self.assertEqual(source.destination_source_id, "")
        self.assertEqual(source.config, {})

    def test_invalid_utf8_is_reported(self):
        good = create_profile("Sano", self.work, root=self.root)
        bad = "bad000000001"
        directory = os.path.join(self.root, bad)
        os.makedirs(directory)
        with open(os.path.join(directory, "profile.toml"), "wb") as file:
            file.write(b"\xff\xfe\x00")
        with self.assertRaises(ProfileError):
            load_profile(bad, self.root)
        report: list[tuple[str, str]] = []
        listed = list_profiles(self.root, report=report)
        self.assertEqual([item.id for item in listed], [good.id])
        self.assertEqual([item[0] for item in report], [bad])


if __name__ == "__main__":
    unittest.main()
