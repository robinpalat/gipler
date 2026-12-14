"""InventoryReader implementation over a read-only filesystem scan."""

from __future__ import annotations

import os
import uuid

from ...contracts.dto import CaptureRequest, CaptureResultDTO, HashRequest
from .hasher import LocalContentHasher
from .scanner import scan_root
from ..runtime.clock import SystemClock

_MAX_STABILITY_ATTEMPTS = 3
_INTERNAL_KEYS = (
    "_source_path",
    "_source_parent",
    "_source_name",
    "_parent_dev",
    "_parent_ino",
    "_expected_dev",
    "_expected_ino",
)


def _cancelled(cancellation: object | None) -> bool:
    return cancellation is not None and bool(getattr(cancellation, "cancelled", False))


class LocalInventoryReader:
    """Capture one physical root into a technical CaptureResultDTO.

    Hash calculation and descriptor identity checks are delegated to
    ContentHasher. The reader retries unstable reads with a bounded budget.
    """

    def __init__(self, hasher: object | None = None, clock: object | None = None,
                 max_stability_attempts: int = _MAX_STABILITY_ATTEMPTS) -> None:
        self.hasher = hasher or LocalContentHasher()
        self.clock = clock or SystemClock()
        self.max_stability_attempts = max(1, int(max_stability_attempts))

    def capture(self, request: CaptureRequest) -> CaptureResultDTO:
        started_at = self.clock.now_iso()
        scan = scan_root(request.root_path, request.cancellation)
        entries = [dict(entry) for entry in scan.entries]
        errors = list(scan.errors)
        unstable = list(scan.unstable)
        cancelled = scan.cancelled
        if not scan.secure:
            errors.append(
                "SECURITY_FALLBACK:path-based traversal; descriptor guarantees unavailable"
            )

        if scan.root_ok:
            for entry in entries:
                if cancelled:
                    break
                if _cancelled(request.cancellation):
                    cancelled = True
                    break
                if entry.get("kind") != "FILE" or entry.get("observation") == "ERROR":
                    continue
                outcome = self._capture_file(request, entry, errors)
                if outcome == "cancelled":
                    cancelled = True
                    break
                if outcome == "unstable":
                    relative_path = str(entry.get("relative_path", ""))
                    if relative_path not in unstable:
                        unstable.append(relative_path)
                    errors.append(f"UNSTABLE_ENTRY:{relative_path}")

        if not scan.root_ok:
            status = "INVALID"
            availability = scan.availability
        elif cancelled:
            status = "PARTIAL"
            availability = "PARTIALLY_READABLE"
            if "CANCELLED" not in errors:
                errors.append("CANCELLED")
        elif errors or unstable:
            status = "PARTIAL"
            availability = "PARTIALLY_READABLE"
        else:
            status = "COMPLETE"
            availability = "AVAILABLE"

        for entry in entries:
            entry["device"] = int(entry.get("_expected_dev", 0) or 0)
            entry["inode"] = int(entry.get("_expected_ino", 0) or 0)
            for key in _INTERNAL_KEYS:
                entry.pop(key, None)

        return CaptureResultDTO(
            root_id=request.root_id,
            status=status,
            entries=tuple(entries),
            errors=tuple(errors),
            availability=availability,
            started_at=started_at,
            finished_at=self.clock.now_iso(),
            unstable=tuple(unstable),
            capture_id=f"cap-{uuid.uuid4().hex}",
            cancelled=cancelled,
            root_path=scan.root_path or request.root_path,
            root_device=scan.root_device,
            root_inode=scan.root_inode,
            normalization=request.normalization,
            secure=scan.secure,
        )

    def _capture_file(self, request: CaptureRequest, entry: dict,
                      errors: list[str]) -> str:
        relative_path = str(entry.get("relative_path", ""))
        source_path = str(entry.get("_source_path") or os.path.join(
            request.root_path, *relative_path.split("/")
        ))
        source_parent = str(entry.get("_source_parent", "") or "")
        source_name = str(entry.get("_source_name", "") or "")
        last_kind = "read"
        last_detail = "unknown read failure"

        for _ in range(self.max_stability_attempts):
            if _cancelled(request.cancellation):
                return "cancelled"
            try:
                result = self.hasher.fingerprint(HashRequest(
                    path=source_path,
                    algorithm="sha256",
                    cancellation=request.cancellation,
                    parent_path=source_parent,
                    name=source_name,
                    expected_dev=entry.get("_expected_dev"),
                    expected_ino=entry.get("_expected_ino"),
                    expected_parent_dev=entry.get("_parent_dev"),
                    expected_parent_ino=entry.get("_parent_ino"),
                ))
            except Exception as exc:  # infrastructure must report, not hide, failures
                last_kind = "read"
                last_detail = f"{type(exc).__name__}:{exc}"
                continue

            if _cancelled(request.cancellation):
                return "cancelled"
            if result.error:
                if result.error.startswith("CANCELLED"):
                    return "cancelled"
                if result.error.startswith("UNSTABLE_READ"):
                    last_kind = "changed"
                    last_detail = result.error
                    continue
                if result.error.startswith("READ_ERROR"):
                    last_kind = "read"
                    last_detail = result.error
                    continue
                entry["observation"] = "ERROR"
                if result.error.startswith((
                    "SYMLINK", "NOT_REGULAR", "FILE_IDENTITY_MISMATCH",
                    "PARENT_IDENTITY_MISMATCH", "PARENT_NOT_DIRECTORY",
                )):
                    errors.append(
                        f"IDENTITY_MISMATCH:{relative_path}:{result.error}"
                    )
                else:
                    errors.append(f"HASH_ERROR:{relative_path}:{result.error}")
                return "error"
            if not result.value:
                last_kind = "read"
                last_detail = "empty fingerprint"
                continue

            entry["fingerprint"] = {"algorithm": "sha256", "value": result.value}
            entry["observation"] = "STABLE"
            if result.size or result.mode or result.mtime:
                entry["size"] = int(result.size)
                entry["mode"] = int(result.mode)
                entry["mtime"] = float(result.mtime)
            return "ok"

        if last_kind == "changed":
            entry["observation"] = "UNSTABLE"
            return "unstable"

        entry["observation"] = "ERROR"
        if last_kind == "metadata":
            errors.append(f"METADATA_ERROR:{relative_path}:{last_detail}")
        else:
            errors.append(f"READ_ERROR:{relative_path}:{last_detail}")
        return "error"
