"""Runtime presence markers for active durable Authority instances.

The persisted configuration is the normal cross-interface signal. A process can
also enable Authority through the environment or programmatically. To make that
visible to other interfaces of the same installation, each enabled engine writes
a small marker under the engine config directory while it runs. Legacy and
diagnostic paths can then fail closed even when the persisted configuration is
disabled.

Markers are not evidence and never contain file contents. A dead local process
marker is ignored; unknown liveness fails closed.
"""
from __future__ import annotations

import json
import os
import socket
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from ..contracts.errors import ConfigurationCorrupted

RUNTIME_DIRECTORY = "authority-runtime"
RUNTIME_SCHEMA = 1


@dataclass(frozen=True, slots=True)
class AuthorityRuntimeInstance:
    instance_id: str
    process_id: int | None
    host: str
    database_path: str
    lock_directory: str
    created_at: str
    marker_path: str
    alive: bool | None
    process_start_ref: str = ""


@dataclass(frozen=True, slots=True)
class RuntimeRegistration:
    instance_id: str
    marker_path: str

    def close(self) -> None:
        if not self.marker_path:
            return
        try:
            os.unlink(self.marker_path)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def runtime_directory(config_root: str) -> str:
    if not config_root:
        return ""
    return os.path.join(
        os.path.abspath(os.path.expanduser(config_root)),
        RUNTIME_DIRECTORY,
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def process_start_ref(pid: int | None) -> str:
    """Linux process start reference used to detect PID reuse."""
    if pid is None or pid <= 0:
        return ""
    try:
        with open(f"/proc/{int(pid)}/stat", "r", encoding="utf-8") as file:
            data = file.read()
    except OSError:
        return ""
    end = data.rfind(")")
    if end < 0:
        return ""
    fields = data[end + 2:].split()
    if len(fields) <= 19:
        return ""
    return fields[19]


def _liveness(
    pid: int | None, host: str, start_ref: str = "",
) -> bool | None:
    if pid is None or pid <= 0:
        return None
    if host and host != socket.gethostname():
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    if start_ref:
        current = process_start_ref(pid)
        if current and current != start_ref:
            # The PID now belongs to a different process.
            return False
    return True


def _prepare_directory(directory: str) -> None:
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise ConfigurationCorrupted(
            f"authority runtime directory is unavailable: {exc}"
        ) from exc
    try:
        info = os.lstat(directory)
    except OSError as exc:
        raise ConfigurationCorrupted(
            f"authority runtime directory is unavailable: {exc}"
        ) from exc
    if not os.path.isdir(directory) or os.path.islink(directory):
        raise ConfigurationCorrupted(
            "authority runtime directory must be a real directory"
        )


def register_runtime_instance(
    config_root: str,
    *,
    database_path: str,
    lock_directory: str,
    instance_id: str = "",
) -> RuntimeRegistration:
    directory = runtime_directory(config_root)
    if not directory:
        return RuntimeRegistration("", "")
    _prepare_directory(directory)
    identifier = instance_id or f"runtime-{uuid.uuid4().hex}"
    marker = os.path.join(directory, f"{identifier}.json")
    payload = {
        "schema": RUNTIME_SCHEMA,
        "instance_id": identifier,
        "process_id": os.getpid(),
        "process_start_ref": process_start_ref(os.getpid()),
        "host": socket.gethostname(),
        "database": database_path,
        "lock_directory": lock_directory,
        "created_at": _now(),
    }
    descriptor, temporary = tempfile.mkstemp(
        prefix=".runtime-", suffix=".json", dir=directory
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(payload, file, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, marker)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return RuntimeRegistration(identifier, marker)


def _load_marker(path: str, instance_id: str) -> AuthorityRuntimeInstance:
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError) as exc:
        raise ConfigurationCorrupted(
            f"authority runtime marker is unreadable: {os.path.basename(path)}: "
            f"{exc}"
        ) from exc
    if not isinstance(data, dict) or data.get("schema") != RUNTIME_SCHEMA:
        raise ConfigurationCorrupted(
            "authority runtime marker has an incompatible schema: "
            f"{os.path.basename(path)}"
        )
    try:
        pid = int(data.get("process_id"))
    except (TypeError, ValueError) as exc:
        raise ConfigurationCorrupted(
            "authority runtime marker has an invalid process id: "
            f"{os.path.basename(path)}"
        ) from exc
    host = str(data.get("host") or "")
    start_ref = str(data.get("process_start_ref") or "")
    return AuthorityRuntimeInstance(
        instance_id=str(data.get("instance_id") or instance_id),
        process_id=pid,
        host=host,
        database_path=str(data.get("database") or ""),
        lock_directory=str(data.get("lock_directory") or ""),
        created_at=str(data.get("created_at") or ""),
        marker_path=path,
        alive=_liveness(pid, host, start_ref),
        process_start_ref=start_ref,
    )


def active_runtime_instances(
    config_root: str,
) -> tuple[AuthorityRuntimeInstance, ...]:
    """Return runtime markers that may still own durable authority.

    Invalid markers and unreadable directories raise ``ConfigurationCorrupted``
    so callers can fail closed instead of assuming the installation is idle.
    """
    directory = runtime_directory(config_root)
    if not directory or not os.path.exists(directory):
        return ()
    if os.path.islink(directory) or not os.path.isdir(directory):
        raise ConfigurationCorrupted(
            "authority runtime directory must be a real directory"
        )
    try:
        names = sorted(os.listdir(directory))
    except OSError as exc:
        raise ConfigurationCorrupted(
            f"authority runtime directory is unreadable: {exc}"
        ) from exc
    instances = []
    for name in names:
        if not name.endswith(".json") or name.startswith("."):
            continue
        path = os.path.join(directory, name)
        if os.path.islink(path) or not os.path.isfile(path):
            raise ConfigurationCorrupted(
                "authority runtime marker must be a regular file: "
                f"{name}"
            )
        instances.append(_load_marker(path, name[:-5]))
    return tuple(instances)


def runtime_authority_in_use(config_root: str) -> bool:
    """True when a marker cannot be proven dead."""
    return any(
        instance.alive is not False
        for instance in active_runtime_instances(config_root)
    )
