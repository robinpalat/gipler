"""Functional and architectural tests for the inventory subsystem."""
from __future__ import annotations

import ast
import errno
import hashlib
import os
import stat
import tempfile
import time
import unicodedata
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.contracts.dto import CaptureRequest, CaptureResultDTO, HashRequest, HashResultDTO
from gipler_engine.domain.analysis.captures import CaptureStatus
from gipler_engine.domain.analysis.captures import CaptureResult, InventoryCapture
from gipler_engine.domain.inventory.entries import EntryKind, InventoryEntry, ObservationState
from gipler_engine.domain.inventory.values import ContentFingerprint
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader
from gipler_engine.infrastructure.filesystem.hasher import LocalContentHasher
from gipler_engine.infrastructure.filesystem import scanner as scanner_module
from gipler_engine.infrastructure.runtime.cancellation import CooperativeCancellationToken

ROOT = Path(__file__).resolve().parents[1]


def _capture(root: Path, reader: LocalInventoryReader | None = None,
             root_id: str = "root-1", token: object | None = None) -> object:
    return (reader or LocalInventoryReader()).capture(CaptureRequest(
        root_id=root_id,
        root_path=str(root),
        revision_id="rev-1",
        cancellation=token,
    ))


def _by_path(result: object) -> dict[str, dict]:
    return {entry["relative_path"]: entry for entry in result.entries}


def _error_has(result: object, code: str) -> bool:
    return any(error.startswith(code) for error in result.errors)


def _raw_entry(relative_path: str, kind: str = "FILE", observation: str = "STABLE",
               fingerprint: dict | None = None) -> dict:
    entry = {
        "relative_path": relative_path,
        "kind": kind,
        "exists": True,
        "size": 1,
        "mode": 0o644,
        "mtime": 1.0,
        "link_target": "",
        "observation": observation,
    }
    if fingerprint is not None:
        entry["fingerprint"] = fingerprint
    return entry


def test_capture_exposes_root_identity_and_secure_traversal(tmp_path: Path) -> None:
    result = _capture(tmp_path)
    stat = tmp_path.stat()
    assert result.root_path == os.path.normpath(str(tmp_path))
    assert result.root_device == stat.st_dev
    assert result.root_inode == stat.st_ino
    assert result.normalization == "nfc"
    assert result.secure is True


def test_empty_root_is_a_complete_capture(tmp_path: Path) -> None:
    result = _capture(tmp_path)
    assert result.status == "COMPLETE"
    assert result.availability == "AVAILABLE"
    assert result.entries == ()
    assert result.errors == ()
    assert result.unstable == ()
    assert result.cancelled is False
    assert result.capture_id


def test_regular_files_nested_directories_and_empty_directories(tmp_path: Path) -> None:
    (tmp_path / "alpha.txt").write_bytes(b"alpha")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "beta.bin").write_bytes(b"beta")
    (tmp_path / "empty").mkdir()
    result = _capture(tmp_path)
    entries = _by_path(result)
    assert result.status == "COMPLETE"
    assert set(entries) == {"alpha.txt", "nested", "nested/beta.bin", "empty"}
    assert entries["alpha.txt"]["kind"] == "FILE"
    assert entries["nested"]["kind"] == "DIRECTORY"
    assert entries["nested/beta.bin"]["kind"] == "FILE"
    assert entries["empty"]["kind"] == "DIRECTORY"
    assert entries["alpha.txt"]["size"] == 5
    assert entries["alpha.txt"]["fingerprint"]["value"] == hashlib.sha256(b"alpha").hexdigest()


def test_sha256_and_permission_metadata(tmp_path: Path) -> None:
    target = tmp_path / "mode.txt"
    target.write_bytes(b"content")
    os.chmod(target, 0o640)
    result = _capture(tmp_path)
    entry = _by_path(result)["mode.txt"]
    assert entry["fingerprint"] == {
        "algorithm": "sha256",
        "value": hashlib.sha256(b"content").hexdigest(),
    }
    assert entry["mode"] == stat.S_IMODE(os.stat(target).st_mode)
    assert entry["mtime"] > 0


def test_symlinks_are_independent_and_targets_are_not_traversed(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "inside.txt").write_text("inside", encoding="utf-8")
    os.symlink("real", tmp_path / "link-to-dir")
    os.symlink("real/inside.txt", tmp_path / "link-to-file")
    os.symlink("does/not/exist", tmp_path / "broken")
    os.symlink(".", tmp_path / "loop")
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    try:
        (outside / "outside.txt").write_text("outside", encoding="utf-8")
        os.symlink(str(outside), tmp_path / "external")
        result = _capture(tmp_path)
    finally:
        for child in outside.iterdir():
            child.unlink()
        outside.rmdir()

    entries = _by_path(result)
    assert entries["link-to-dir"]["kind"] == "SYMLINK"
    assert entries["link-to-dir"]["link_target"] == "real"
    assert entries["link-to-file"]["kind"] == "SYMLINK"
    assert entries["link-to-file"]["link_target"] == "real/inside.txt"
    assert entries["broken"]["kind"] == "SYMLINK"
    assert entries["broken"]["link_target"] == "does/not/exist"
    assert entries["loop"]["kind"] == "SYMLINK"
    assert entries["external"]["kind"] == "SYMLINK"
    assert "link-to-dir/inside.txt" not in entries
    assert "external/outside.txt" not in entries
    assert "loop/real" not in entries
    assert entries["link-to-dir"].get("fingerprint") is None
    assert entries["link-to-file"].get("fingerprint") is None
    assert result.status == "COMPLETE"


def test_relative_paths_are_canonical_nfc_but_read_the_actual_file(tmp_path: Path) -> None:
    disk_name = unicodedata.normalize("NFD", "café.txt")
    target = tmp_path / disk_name
    target.write_bytes(b"unicode")
    result = _capture(tmp_path)
    entries = _by_path(result)
    canonical = unicodedata.normalize("NFC", disk_name)
    assert canonical in entries
    assert entries[canonical]["fingerprint"]["value"] == hashlib.sha256(b"unicode").hexdigest()


def test_missing_root_is_invalid_not_empty(tmp_path: Path) -> None:
    result = _capture(tmp_path / "missing")
    assert result.status == "INVALID"
    assert result.availability == "UNAVAILABLE"
    assert result.entries == ()
    assert _error_has(result, "ROOT_NOT_FOUND")


def test_inaccessible_root_is_invalid(tmp_path: Path) -> None:
    real_scandir = os.scandir
    root_ino = tmp_path.stat().st_ino

    def blocked(path: object) -> object:
        if isinstance(path, int) and os.fstat(path).st_ino == root_ino:
            raise PermissionError("simulated denial")
        return real_scandir(path)

    with patch("gipler_engine.infrastructure.filesystem.scanner.os.scandir", side_effect=blocked):
        result = _capture(tmp_path)
    assert result.status == "INVALID"
    assert result.availability == "INACCESSIBLE"
    assert result.entries == ()
    assert _error_has(result, "ROOT_INACCESSIBLE")


def test_localized_enumeration_error_yields_partial_capture(tmp_path: Path) -> None:
    (tmp_path / "ok.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "blocked").mkdir()
    (tmp_path / "blocked" / "hidden.txt").write_text("hidden", encoding="utf-8")
    real_scandir = os.scandir
    blocked_ino = (tmp_path / "blocked").stat().st_ino

    def blocked(path: object) -> object:
        if isinstance(path, int) and os.fstat(path).st_ino == blocked_ino:
            raise PermissionError("simulated denial")
        return real_scandir(path)

    with patch("gipler_engine.infrastructure.filesystem.scanner.os.scandir", side_effect=blocked):
        result = _capture(tmp_path)
    entries = _by_path(result)
    assert result.status == "PARTIAL"
    assert result.availability == "PARTIALLY_READABLE"
    assert entries["blocked"]["kind"] == "DIRECTORY"
    assert entries["ok.txt"]["kind"] == "FILE"
    assert "blocked/hidden.txt" not in entries
    assert _error_has(result, "ENUMERATION_ERROR")


def test_file_read_error_is_partial_and_retried(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_bytes(b"read me")

    class FailingHasher:
        def __init__(self) -> None:
            self.calls = 0

        def fingerprint(self, request: object) -> HashResultDTO:
            self.calls += 1
            return HashResultDTO(request.path, "sha256", error="READ_ERROR:OSError:denied")

    hasher = FailingHasher()
    result = _capture(tmp_path, LocalInventoryReader(hasher=hasher))
    entry = _by_path(result)["file.txt"]
    assert result.status == "PARTIAL"
    assert entry["observation"] == "ERROR"
    assert entry.get("fingerprint") is None
    assert _error_has(result, "READ_ERROR")
    assert hasher.calls == 3


def test_unstable_file_is_not_presented_with_a_trusted_hash(tmp_path: Path) -> None:
    (tmp_path / "changing.txt").write_bytes(b"start")

    class UnstableHasher:
        def __init__(self) -> None:
            self.calls = 0

        def fingerprint(self, request: object) -> HashResultDTO:
            self.calls += 1
            return HashResultDTO(request.path, "sha256", error="UNSTABLE_READ")

    hasher = UnstableHasher()
    result = _capture(tmp_path, LocalInventoryReader(hasher=hasher))
    entry = _by_path(result)["changing.txt"]
    assert result.status == "PARTIAL"
    assert result.unstable == ("changing.txt",)
    assert entry["observation"] == "UNSTABLE"
    assert entry.get("fingerprint") is None
    assert _error_has(result, "UNSTABLE_ENTRY")
    assert hasher.calls == 3


def test_bounded_retry_can_stabilize(tmp_path: Path) -> None:
    target = tmp_path / "flaky.txt"
    target.write_bytes(b"one")

    class FlakyHasher:
        def __init__(self) -> None:
            self.calls = 0

        def fingerprint(self, request: object) -> HashResultDTO:
            self.calls += 1
            if self.calls < 3:
                return HashResultDTO(request.path, "sha256", error="UNSTABLE_READ")
            data = Path(request.path).read_bytes()
            return HashResultDTO(
                request.path, "sha256",
                value=hashlib.sha256(data).hexdigest(),
                size=len(data), mode=stat.S_IMODE(target.stat().st_mode),
                mtime=target.stat().st_mtime,
            )

    hasher = FlakyHasher()
    result = _capture(tmp_path, LocalInventoryReader(hasher=hasher))
    entry = _by_path(result)["flaky.txt"]
    assert result.status == "COMPLETE"
    assert entry["observation"] == "STABLE"
    assert entry["fingerprint"]["value"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert hasher.calls == 3


def test_hasher_verifies_descriptor_identity(tmp_path: Path) -> None:
    target = tmp_path / "identity.txt"
    target.write_bytes(b"identity")
    st = target.stat()
    result = LocalContentHasher().fingerprint(HashRequest(
        path=str(target), algorithm="sha256",
        expected_dev=st.st_dev, expected_ino=st.st_ino + 1,
    ))
    assert result.error == "FILE_IDENTITY_MISMATCH"
    assert result.value == ""


def test_hasher_detects_same_size_change_during_read(tmp_path: Path) -> None:
    target = tmp_path / "same-size.txt"
    target.write_bytes(b"abcdef")
    real_read = os.read

    def mutating_read(fd: int, length: int) -> bytes:
        data = real_read(fd, length)
        time.sleep(0.01)
        with open(target, "r+b") as file:
            file.seek(0)
            file.write(b"ABC")
        return data

    with patch("gipler_engine.infrastructure.filesystem.hasher.os.read",
               side_effect=mutating_read):
        result = LocalContentHasher().fingerprint(HashRequest(str(target)))
    assert result.error == "UNSTABLE_READ"
    assert result.value == ""


def test_hasher_rejects_replaced_regular_file_with_same_size(tmp_path: Path) -> None:
    original = tmp_path / "original.txt"
    replacement = tmp_path / "replacement.txt"
    original.write_bytes(b"original")
    replacement.write_bytes(b"replaced")
    scanned = scanner_module.scan_root(str(tmp_path))
    raw = next(entry for entry in scanned.entries if entry["relative_path"] == "original.txt")
    os.replace(replacement, original)
    result = LocalContentHasher().fingerprint(HashRequest(
        path=raw["_source_path"], algorithm="sha256",
        parent_path=raw["_source_parent"], name=raw["_source_name"],
        expected_dev=raw["_expected_dev"], expected_ino=raw["_expected_ino"],
        expected_parent_dev=raw["_parent_dev"], expected_parent_ino=raw["_parent_ino"],
    ))
    assert result.error == "FILE_IDENTITY_MISMATCH"
    assert result.value == ""


def test_hasher_rejects_symlink_substitution(tmp_path: Path) -> None:
    original = tmp_path / "original.txt"
    target = tmp_path / "target.txt"
    original.write_bytes(b"original")
    target.write_bytes(b"target")
    scanned = scanner_module.scan_root(str(tmp_path))
    raw = next(entry for entry in scanned.entries if entry["relative_path"] == "original.txt")
    original.unlink()
    os.symlink(target, original)
    result = LocalContentHasher().fingerprint(HashRequest(
        path=raw["_source_path"], algorithm="sha256",
        parent_path=raw["_source_parent"], name=raw["_source_name"],
        expected_dev=raw["_expected_dev"], expected_ino=raw["_expected_ino"],
        expected_parent_dev=raw["_parent_dev"], expected_parent_ino=raw["_parent_ino"],
    ))
    assert result.error == "SYMLINK_NOT_HASHED"
    assert result.value == ""


def test_scanner_rejects_symlink_parent_component(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "file.txt").write_text("file", encoding="utf-8")
    link = tmp_path / "link-root"
    os.symlink(real, link)
    result = _capture(link)
    assert result.status == "INVALID"
    assert _error_has(result, "ROOT_SYMLINK") or _error_has(result, "ROOT_UNSAFE_PATH")


def test_scanner_rejects_intermediate_symlink_component(tmp_path: Path) -> None:
    real = tmp_path / "real"
    child = real / "child"
    child.mkdir(parents=True)
    (child / "file.txt").write_text("file", encoding="utf-8")
    link = tmp_path / "link"
    os.symlink(real, link)
    result = _capture(link / "child")
    assert result.status == "INVALID"
    assert result.entries == ()


def test_scanner_rejects_directory_open_race(tmp_path: Path) -> None:
    raced = tmp_path / "raced"
    raced.mkdir()
    (raced / "hidden.txt").write_text("hidden", encoding="utf-8")
    real_open = scanner_module.os.open

    def racing_open(path: object, flags: int, dir_fd: int | None = None,
                    *args: object, **kwargs: object) -> int:
        if path == "raced" and dir_fd is not None:
            raise OSError(errno.ELOOP, "simulated symlink substitution")
        return real_open(path, flags, dir_fd=dir_fd, *args, **kwargs)

    with patch("gipler_engine.infrastructure.filesystem.scanner.os.open",
               side_effect=racing_open):
        result = _capture(tmp_path)
    assert result.status == "PARTIAL"
    assert _error_has(result, "ENUMERATION_ERROR")
    assert "raced/hidden.txt" not in _by_path(result)


def test_nfc_collision_reports_both_sources(tmp_path: Path) -> None:
    nfc = "café.txt"
    nfd = unicodedata.normalize("NFD", nfc)
    if nfc == nfd:
        pytest.skip("filesystem/Unicode implementation does not expose an NFC/NFD collision")
    first = tmp_path / nfc
    second = tmp_path / nfd
    first.write_bytes(b"nfc")
    second.write_bytes(b"nfd")
    if first.stat().st_ino == second.stat().st_ino:
        pytest.skip("filesystem normalizes the two names to the same file")
    result = _capture(tmp_path)
    assert result.status == "PARTIAL"
    collision = next(error for error in result.errors if error.startswith("PATH_COLLISION"))
    assert "kept=" in collision
    assert "discarded=" in collision
    entries = _by_path(result)
    assert nfc in entries
    assert len(entries) == 1


def test_nfc_directory_collision_reports_omitted_subtree(tmp_path: Path) -> None:
    nfc = "café-dir"
    nfd = unicodedata.normalize("NFD", nfc)
    if nfc == nfd:
        pytest.skip("filesystem/Unicode implementation does not expose an NFC/NFD collision")
    first = tmp_path / nfc
    second = tmp_path / nfd
    first.mkdir()
    second.mkdir()
    (first / "first.txt").write_text("first", encoding="utf-8")
    (second / "second.txt").write_text("second", encoding="utf-8")
    if first.stat().st_ino == second.stat().st_ino:
        pytest.skip("filesystem normalizes the two names to the same directory")
    result = _capture(tmp_path)
    assert result.status == "PARTIAL"
    assert any(error.startswith("PATH_COLLISION") for error in result.errors)
    assert any(error.startswith("SUBTREE_OMITTED") for error in result.errors)
    entries = _by_path(result)
    assert ("café-dir/first.txt" in entries) != ("café-dir/second.txt" in entries)


def test_metadata_error_without_determinable_type_is_explicit(tmp_path: Path) -> None:
    (tmp_path / "mystery").write_text("mystery", encoding="utf-8")
    real_stat = scanner_module.os.stat

    def failing_stat(path: object, *args: object, **kwargs: object) -> object:
        if path == "mystery":
            raise PermissionError("simulated metadata denial")
        return real_stat(path, *args, **kwargs)

    with patch("gipler_engine.infrastructure.filesystem.scanner.os.stat",
               side_effect=failing_stat):
        result = _capture(tmp_path)
    assert result.status == "PARTIAL"
    assert _error_has(result, "METADATA_ERROR")
    assert "mystery" not in _by_path(result)


def test_capture_closes_descriptors(tmp_path: Path) -> None:
    fd_root = Path("/proc/self/fd")
    if not fd_root.exists():
        pytest.skip("/proc/self/fd is not available on this platform")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "b.txt").write_text("b", encoding="utf-8")
    reader = LocalInventoryReader()
    hasher = LocalContentHasher()
    target = tmp_path / "a.txt"
    st = target.stat()
    token = CooperativeCancellationToken()
    token.cancel()
    before = len(list(fd_root.iterdir()))
    for _ in range(20):
        result = reader.capture(CaptureRequest("root-1", str(tmp_path), "rev-1"))
        assert result.status == "COMPLETE"
        failed = hasher.fingerprint(HashRequest(
            str(target), expected_dev=st.st_dev, expected_ino=st.st_ino + 1,
        ))
        assert failed.error
        cancelled = hasher.fingerprint(HashRequest(str(target), cancellation=token))
        assert cancelled.error == "CANCELLED"
    after = len(list(fd_root.iterdir()))
    assert after <= before + 2


def test_domain_rejects_invalid_fingerprint_and_duplicate_identity() -> None:
    from gipler_engine.domain.shared.ids import RevisionId, RootId
    from gipler_engine.domain.shared.paths import RelativePath

    with pytest.raises(ValueError):
        InventoryEntry(
            RootId("root"), RelativePath("directory"), EntryKind.DIRECTORY,
            fingerprint=ContentFingerprint("sha256", "bad"),
        )
    entry = InventoryEntry(
        RootId("root"), RelativePath("file.txt"), EntryKind.FILE,
        fingerprint=ContentFingerprint("sha256", "good"),
    )
    with pytest.raises(ValueError):
        InventoryCapture(
            RootId("root"), RevisionId("rev-1"),
            CaptureResult(RootId("root"), CaptureStatus.COMPLETE),
            (entry, entry),
        )


def test_fake_reader_duplicate_identity_is_rejected(tmp_path: Path) -> None:
    class FakeReader:
        def capture(self, request: object) -> CaptureResultDTO:
            return CaptureResultDTO(
                root_id="root-1", status="COMPLETE",
                entries=(_raw_entry("dup.txt"), _raw_entry("dup.txt")),
            )

    with tempfile.TemporaryDirectory() as tmp:
        capture = InventoryCaptureService(FakeReader()).capture(
            CaptureRequest("root-1", tmp, "rev-1")
        )
    assert capture.result.status is CaptureStatus.PARTIAL
    assert len(capture.entries) == 1
    assert any(error.startswith("DUPLICATE_IDENTITY") for error in capture.result.errors)


def test_fake_reader_fingerprint_is_rejected_outside_stable_file() -> None:
    class FakeReader:
        def capture(self, request: object) -> CaptureResultDTO:
            return CaptureResultDTO(
                root_id="root-1", status="COMPLETE",
                entries=(
                    _raw_entry("unstable.txt", observation="UNSTABLE",
                               fingerprint={"algorithm": "sha256", "value": "bad"}),
                    _raw_entry("directory", kind="DIRECTORY",
                               fingerprint={"algorithm": "sha256", "value": "bad"}),
                ),
            )

    with tempfile.TemporaryDirectory() as tmp:
        capture = InventoryCaptureService(FakeReader()).capture(
            CaptureRequest("root-1", tmp, "rev-1")
        )
    assert capture.result.status is CaptureStatus.PARTIAL
    assert all(entry.fingerprint is None for entry in capture.entries)
    assert any(error.startswith("FINGERPRINT_REJECTED") for error in capture.result.errors)


def test_fake_reader_invalid_availability_degrades_status() -> None:
    class FakeReader:
        def capture(self, request: object) -> CaptureResultDTO:
            return CaptureResultDTO(
                root_id="root-1", status="COMPLETE",
                availability="NOT_A_STATE", entries=(_raw_entry("file.txt"),),
            )

    with tempfile.TemporaryDirectory() as tmp:
        capture = InventoryCaptureService(FakeReader()).capture(
            CaptureRequest("root-1", tmp, "rev-1")
        )
    assert capture.result.status is CaptureStatus.PARTIAL
    assert capture.result.availability.value == "UNAVAILABLE"
    assert any(error.startswith("INVALID_AVAILABILITY") for error in capture.result.errors)


def test_path_fallback_is_explicit_and_still_hashes(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_bytes(b"fallback")
    with patch.object(scanner_module, "_HAS_SECURE_WALK", False):
        result = _capture(tmp_path)
    assert result.status == "PARTIAL"
    assert _error_has(result, "SECURITY_FALLBACK")
    assert _by_path(result)["file.txt"]["fingerprint"]["value"] == (
        hashlib.sha256(b"fallback").hexdigest()
    )


def test_root_change_during_capture_is_invalid(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_text("file", encoding="utf-8")
    real_open_root = scanner_module._open_root_fd
    calls = 0

    def racing_open_root(path: str) -> int:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise FileNotFoundError(path)
        return real_open_root(path)

    with patch("gipler_engine.infrastructure.filesystem.scanner._open_root_fd",
               side_effect=racing_open_root):
        result = _capture(tmp_path)
    assert result.status == "INVALID"
    assert _error_has(result, "ROOT_CHANGED")


def test_cancellation_is_reported_explicitly(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_bytes(b"content")
    token = CooperativeCancellationToken()
    token.cancel()
    result = _capture(tmp_path, token=token)
    assert result.status == "PARTIAL"
    assert result.cancelled is True
    assert result.errors == ("CANCELLED",)
    assert result.entries == ()


def test_cancellation_after_hashing_stops_capture(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_bytes(b"a")
    (tmp_path / "b.txt").write_bytes(b"b")
    token = CooperativeCancellationToken()

    class CancellingHasher:
        def __init__(self) -> None:
            self.calls = 0

        def fingerprint(self, request: object) -> HashResultDTO:
            self.calls += 1
            token.cancel()
            return HashResultDTO(request.path, "sha256", value=hashlib.sha256(b"x").hexdigest())

    hasher = CancellingHasher()
    result = _capture(tmp_path, LocalInventoryReader(hasher=hasher), token=token)
    assert result.status == "PARTIAL"
    assert result.cancelled is True
    assert _error_has(result, "CANCELLED")
    assert hasher.calls == 1


def test_captures_are_independent_per_root_and_map_to_domain(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "one.txt").write_text("one", encoding="utf-8")
    (second / "two.txt").write_text("two", encoding="utf-8")
    reader = LocalInventoryReader()
    service = InventoryCaptureService(reader)
    captures = service.capture_many((
        CaptureRequest("root-a", str(first), "rev-a"),
        CaptureRequest("root-b", str(second), "rev-b"),
    ))
    assert len(captures) == 2
    assert captures[0].capture_id != captures[1].capture_id
    assert captures[0].root_id == "root-a"
    assert captures[1].root_id == "root-b"
    assert {entry.relative_path.value for entry in captures[0].entries} == {"one.txt"}
    assert {entry.relative_path.value for entry in captures[1].entries} == {"two.txt"}
    assert captures[0].result.status is CaptureStatus.COMPLETE
    assert captures[0].entries[0].kind is EntryKind.FILE
    assert captures[0].entries[0].observation is ObservationState.STABLE
    assert captures[0].entries[0].fingerprint is not None


def test_capture_does_not_modify_examined_content(tmp_path: Path) -> None:
    target = tmp_path / "keep.txt"
    target.write_bytes(b"immutable")
    before = (target.read_bytes(), target.stat().st_mtime_ns, target.stat().st_mode)
    (tmp_path / "dir").mkdir()
    (tmp_path / "dir" / "nested.txt").write_bytes(b"nested")
    nested_before = (
        (tmp_path / "dir" / "nested.txt").read_bytes(),
        (tmp_path / "dir" / "nested.txt").stat().st_mtime_ns,
    )
    _capture(tmp_path)
    after = (target.read_bytes(), target.stat().st_mtime_ns, target.stat().st_mode)
    nested_after = (
        (tmp_path / "dir" / "nested.txt").read_bytes(),
        (tmp_path / "dir" / "nested.txt").stat().st_mtime_ns,
    )
    assert before == after
    assert nested_before == nested_after


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module)
    return found


def test_inventory_architecture_boundaries() -> None:
    domain_inventory = list((ROOT / "gipler_engine" / "domain" / "inventory").rglob("*.py"))
    domain_inventory.append(ROOT / "gipler_engine" / "domain" / "analysis" / "captures.py")
    forbidden_domain = {"os", "pathlib", "hashlib", "sqlite3", "json", "PySide6", "PyQt5", "PyQt6"}
    for path in domain_inventory:
        imports = _imports(path)
        assert not (imports & forbidden_domain), f"{path}: {imports & forbidden_domain}"

    inventory_files = domain_inventory + [
        ROOT / "gipler_engine" / "application" / "analysis" / "capture.py",
        ROOT / "gipler_engine" / "infrastructure" / "filesystem" / "scanner.py",
        ROOT / "gipler_engine" / "infrastructure" / "filesystem" / "inventory_reader.py",
        ROOT / "gipler_engine" / "infrastructure" / "filesystem" / "hasher.py",
    ]
    forbidden_inventory = {
        "gipler_engine.domain.comparison",
        "gipler_engine.domain.operations",
        "gipler_engine.application.comparison",
        "gipler_engine.application.operations",
        "PySide6",
        "PyQt5",
        "PyQt6",
    }
    for path in inventory_files:
        imports = _imports(path)
        for imported in imports:
            assert not imported.startswith("gipler."), f"{path}: legacy import {imported}"
            assert not any(imported == item or imported.startswith(item + ".")
                           for item in forbidden_inventory), f"{path}: forbidden import {imported}"
