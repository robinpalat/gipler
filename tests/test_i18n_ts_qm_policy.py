"""Reproducible TS/QM policy for packaged translations."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QTranslator
import PySide6


ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "gipler" / "locales"
LANGUAGES = ("en", "es")
APP = QCoreApplication.instance() or QCoreApplication([])


def _lrelease() -> str | None:
    return shutil.which("pyside6-lrelease") or shutil.which("lrelease")


def _load(path: Path) -> QTranslator:
    translator = QTranslator()
    assert translator.load(str(path)), path
    return translator


def _messages(path: Path):
    root = ET.parse(path).getroot()
    for context in root.findall("context"):
        context_name = context.findtext("name") or ""
        for message in context.findall("message"):
            source = message.findtext("source") or ""
            yield (
                context_name,
                source,
                message.get("numerus") == "yes",
            )


def test_required_ts_and_qm_resources_exist_and_load():
    for language in LANGUAGES:
        ts_path = LOCALES / f"gipler_{language}.ts"
        qm_path = LOCALES / f"gipler_{language}.qm"
        assert ts_path.is_file(), ts_path
        assert qm_path.is_file(), qm_path
        assert ts_path.stat().st_size > 0
        assert qm_path.read_bytes()[:4] not in (b"", b"\x00\x00\x00\x00")
        _load(qm_path)
        assert any(_messages(ts_path))


def test_qm_matches_ts_semantics():
    lrelease = _lrelease()
    if lrelease is None:
        raise AssertionError(
            "pyside6-lrelease/lrelease is required to verify TS/QM equivalence"
        )
    # tests/__init__.py redirects HOME, so preserve the interpreter's
    # site-packages path explicitly for the lrelease subprocess.
    pyside_site = str(Path(PySide6.__file__).resolve().parent.parent)
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (pyside_site, environment.get("PYTHONPATH", "")) if item
    )
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory)
        for language in LANGUAGES:
            ts_path = LOCALES / f"gipler_{language}.ts"
            qm_path = LOCALES / f"gipler_{language}.qm"
            fresh_qm = output / f"{language}.qm"
            subprocess.run(
                [lrelease, str(ts_path), "-qm", str(fresh_qm)],
                check=True,
                capture_output=True,
                text=True,
                env=environment,
            )
            packaged = _load(qm_path)
            compiled = _load(fresh_qm)
            for context, source, numerus in _messages(ts_path):
                values = (1, 2) if numerus else (None,)
                for number in values:
                    if number is None:
                        expected = compiled.translate(context, source)
                        actual = packaged.translate(context, source)
                    else:
                        expected = compiled.translate(context, source, "", number)
                        actual = packaged.translate(context, source, "", number)
                    assert actual == expected, (language, context, source, number)


def test_packaging_declares_qm_wheel_and_ts_sdist():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    package_data = project["tool"]["setuptools"]["package-data"]["gipler"]
    excluded = project["tool"]["setuptools"]["exclude-package-data"]["gipler"]
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "locales/*.qm" in package_data
    assert "locales/*.ts" in excluded
    assert "include gipler/locales/*.ts" in manifest
    assert "include gipler/locales/*.qm" in manifest


def test_runtime_does_not_invoke_qt_linguist():
    source = (ROOT / "gipler" / "i18n" / "translator.py").read_text(encoding="utf-8")
    assert "lrelease" not in source
    assert "subprocess" not in source
