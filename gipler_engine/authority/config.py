"""Centralized durable Authority configuration.

One installation-level file (``authority.json`` under the engine config
directory) is the shared activation signal for GUI, CLI and TUI. Environment
and programmatic paths remain supported, but any disagreement between them and
the persisted configuration fails closed instead of silently diverging.

The resolver is side-effect free: it never creates the database or the lock
directory. Opening the store performs initialization after the configuration
has been validated.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from typing import Mapping

from ..contracts.errors import ConfigurationCorrupted, EngineError
from .runtime import active_runtime_instances

AUTHORITY_CONFIG_FILENAME = "authority.json"
AUTHORITY_CONFIG_SCHEMA = 1
AUTHORITY_ENV_DATABASE = "GIPLER_AUTHORITY_DB"
DEFAULT_DATABASE_NAME = "authority.sqlite3"
DEFAULT_NAMESPACE = "local"

SOURCE_DISABLED = "disabled"
SOURCE_CONFIG = "config"
SOURCE_ENVIRONMENT = "environment"
SOURCE_EXPLICIT = "explicit"
SOURCE_ENVIRONMENT_CONFIG = "environment+config"
SOURCE_EXPLICIT_CONFIG = "explicit+config"
SOURCE_RUNTIME = "runtime"


class AuthorityConfigError(EngineError):
    """Invalid, contradictory or unreadable durable Authority configuration."""

    code = "AUTHORITY_CONFIG_ERROR"


def _error(message: str, code: str) -> AuthorityConfigError:
    return AuthorityConfigError(message, code=code)


def config_path(config_root: str) -> str:
    if not config_root:
        return ""
    return os.path.join(
        os.path.abspath(os.path.expanduser(config_root)),
        AUTHORITY_CONFIG_FILENAME,
    )


@dataclass(frozen=True, slots=True)
class AuthorityConfig:
    enabled: bool
    database_path: str = ""
    lock_directory: str = ""
    namespace_id: str = DEFAULT_NAMESPACE
    source: str = SOURCE_DISABLED
    config_path: str = ""

    @property
    def lock_directory_for(self) -> str:
        return self.lock_directory


def _load_file(path: str) -> dict | None:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError) as exc:
        raise _error(
            f"authority configuration is unreadable: {path}: {exc}",
            "AUTHORITY_CONFIG_INVALID",
        ) from exc
    if not isinstance(data, dict):
        raise _error(
            "authority configuration must be a JSON object",
            "AUTHORITY_CONFIG_INVALID",
        )
    schema = data.get("schema")
    if schema != AUTHORITY_CONFIG_SCHEMA:
        raise _error(
            "authority configuration schema is incompatible: "
            f"{schema!r} (expected {AUTHORITY_CONFIG_SCHEMA})",
            "AUTHORITY_CONFIG_INVALID",
        )
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        raise _error(
            "authority configuration requires a boolean 'enabled'",
            "AUTHORITY_CONFIG_INVALID",
        )
    database = data.get("database", "")
    if database is not None and not isinstance(database, str):
        raise _error(
            "authority configuration 'database' must be a string",
            "AUTHORITY_CONFIG_INVALID",
        )
    namespace = data.get("namespace_id", DEFAULT_NAMESPACE)
    if not isinstance(namespace, str) or not namespace:
        raise _error(
            "authority configuration 'namespace_id' must be a non-empty string",
            "AUTHORITY_CONFIG_INVALID",
        )
    return {
        "enabled": enabled,
        "database": (database or "").strip(),
        "namespace_id": namespace,
    }


def read_authority_config(config_root: str) -> dict | None:
    """Read and validate the persisted document without resolving activation."""
    return _load_file(config_path(config_root))


def _absolute_path(value: str, base: str) -> str:
    expanded = os.path.expanduser(value)
    if not os.path.isabs(expanded):
        expanded = os.path.join(base, expanded)
    return os.path.abspath(expanded)


def _validate_database_path(path: str) -> None:
    if not path:
        raise _error(
            "authority database path is empty",
            "AUTHORITY_CONFIG_INVALID",
        )
    if os.path.lexists(path) and os.path.islink(path):
        raise _error(
            "authority database path must not be a symbolic link",
            "AUTHORITY_CONFIG_INVALID",
        )
    if os.path.exists(path) and not os.path.isfile(path):
        raise _error(
            "authority database path is not a regular file",
            "AUTHORITY_CONFIG_INVALID",
        )
    if os.path.exists(path) and not os.access(path, os.R_OK | os.W_OK):
        raise _error(
            "authority database is not readable and writable",
            "AUTHORITY_CONFIG_INVALID",
        )
    parent = os.path.dirname(path)
    if os.path.exists(parent) and not os.path.isdir(parent):
        raise _error(
            "authority database parent is not a directory",
            "AUTHORITY_CONFIG_INVALID",
        )
    if os.path.isdir(parent) and os.path.islink(parent):
        raise _error(
            "authority database parent must not be a symbolic link",
            "AUTHORITY_CONFIG_INVALID",
        )


def _validate_lock_directory(path: str) -> None:
    if not path:
        raise _error(
            "authority lock directory is empty",
            "AUTHORITY_CONFIG_INVALID",
        )
    if os.path.lexists(path) and os.path.islink(path):
        raise _error(
            "authority lock directory must not be a symbolic link",
            "AUTHORITY_CONFIG_INVALID",
        )
    if os.path.exists(path) and not os.path.isdir(path):
        raise _error(
            "authority lock path is not a directory",
            "AUTHORITY_CONFIG_INVALID",
        )


def resolve_authority_config(
    *,
    config_root: str = "",
    explicit_path: str = "",
    environ: Mapping[str, str] | None = None,
) -> AuthorityConfig:
    """Resolve the single effective Authority configuration.

    Precedence is explicit argument, environment, then the persisted file. All
    present sources must agree; a disabled persisted configuration combined with
    an enabling source is a conflict. The lock directory is always derived from
    the database directory so every interface uses the same OS locks.
    """
    environment = os.environ if environ is None else environ
    path = config_path(config_root)
    persisted = _load_file(path)

    runtime_instances = ()
    if config_root:
        try:
            runtime_instances = active_runtime_instances(config_root)
        except ConfigurationCorrupted as exc:
            raise _error(str(exc), "AUTHORITY_RUNTIME_INVALID") from exc
    live_runtime = tuple(
        instance for instance in runtime_instances
        if instance.alive is not False
    )
    if any(not instance.database_path for instance in live_runtime):
        raise _error(
            "an active Authority instance advertises no database",
            "AUTHORITY_CONFIG_INVALID",
        )
    live_databases = {
        instance.database_path for instance in live_runtime
        if instance.database_path
    }
    if len(live_databases) > 1:
        raise _error(
            "multiple active Authority instances use different databases: "
            + ", ".join(sorted(live_databases)),
            "AUTHORITY_CONFIG_CONFLICT",
        )

    explicit = (explicit_path or "").strip()
    environment_path = (environment.get(AUTHORITY_ENV_DATABASE) or "").strip()

    if persisted is not None and not persisted["enabled"]:
        if explicit or environment_path:
            raise _error(
                "durable Authority is disabled by the installation "
                "configuration but enabled by "
                f"{'the environment' if environment_path else 'an explicit path'}; "
                "remove the override or update the configuration",
                "AUTHORITY_CONFIG_CONFLICT",
            )
        if live_runtime:
            raise _error(
                "durable Authority is disabled by the installation "
                "configuration but another instance is actively using it; "
                "stop that instance or update the configuration",
                "AUTHORITY_CONFIG_CONFLICT",
            )
        return AuthorityConfig(
            enabled=False,
            config_path=path,
        )

    config_database = ""
    namespace_id = DEFAULT_NAMESPACE
    if persisted is not None:
        base = os.path.dirname(path)
        config_database = (
            _absolute_path(persisted["database"], base)
            if persisted["database"]
            else os.path.join(base, DEFAULT_DATABASE_NAME)
        )
        namespace_id = persisted["namespace_id"]

    candidates: list[tuple[str, str]] = []
    if explicit:
        candidates.append(
            (SOURCE_EXPLICIT, _absolute_path(explicit, os.getcwd()))
        )
    if environment_path:
        candidates.append(
            (SOURCE_ENVIRONMENT, _absolute_path(environment_path, os.getcwd()))
        )
    if persisted is not None:
        source = SOURCE_CONFIG
        if explicit:
            source = SOURCE_EXPLICIT_CONFIG
        elif environment_path:
            source = SOURCE_ENVIRONMENT_CONFIG
        candidates.append((source, config_database))

    if not candidates:
        if live_runtime:
            database_path = next(iter(live_databases))
            install_lock = live_runtime[0].lock_directory or os.path.join(
                os.path.dirname(database_path), "locks"
            )
            if not os.path.isfile(database_path):
                raise _error(
                    "an active Authority instance advertises a database that "
                    "does not exist",
                    "AUTHORITY_CONFIG_INVALID",
                )
            if not os.path.isdir(install_lock):
                raise _error(
                    "an active Authority instance advertises a lock directory "
                    "that does not exist",
                    "AUTHORITY_CONFIG_INVALID",
                )
            _validate_database_path(database_path)
            _validate_lock_directory(install_lock)
            return AuthorityConfig(
                enabled=True,
                database_path=database_path,
                lock_directory=install_lock,
                namespace_id=DEFAULT_NAMESPACE,
                source=SOURCE_RUNTIME,
                config_path=path,
            )
        return AuthorityConfig(enabled=False, config_path=path)

    databases = {database for _source, database in candidates}
    if len(databases) > 1:
        rendered = ", ".join(
            f"{source}={database}" for source, database in candidates
        )
        raise _error(
            "contradictory durable Authority database locations: " + rendered,
            "AUTHORITY_CONFIG_CONFLICT",
        )
    database_path = databases.pop()
    if live_databases and next(iter(live_databases)) != database_path:
        raise _error(
            "the configured Authority database does not match the database "
            "used by an active instance: "
            f"{database_path} != {next(iter(live_databases))}",
            "AUTHORITY_CONFIG_CONFLICT",
        )
    _validate_database_path(database_path)
    lock_directory = os.path.join(
        os.path.dirname(database_path), "locks"
    )
    _validate_lock_directory(lock_directory)
    return AuthorityConfig(
        enabled=True,
        database_path=database_path,
        lock_directory=lock_directory,
        namespace_id=namespace_id,
        source=candidates[0][0],
        config_path=path,
    )


def write_authority_config(
    config_root: str,
    *,
    enabled: bool,
    database: str = "",
    namespace_id: str = DEFAULT_NAMESPACE,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Atomically persist the installation Authority configuration.

    Disabling never deletes the database. Enabling refuses to write a
    configuration that contradicts an environment override.
    """
    if not config_root:
        raise _error(
            "an engine config directory is required to persist authority "
            "configuration",
            "AUTHORITY_CONFIG_INVALID",
        )
    directory = os.path.abspath(os.path.expanduser(config_root))
    path = os.path.join(directory, AUTHORITY_CONFIG_FILENAME)
    environment = os.environ if environ is None else environ
    environment_path = (environment.get(AUTHORITY_ENV_DATABASE) or "").strip()
    base = directory
    if enabled:
        selected = (database or "").strip() or DEFAULT_DATABASE_NAME
        resolved_database = _absolute_path(selected, base)
        _validate_database_path(resolved_database)
        _validate_lock_directory(
            os.path.join(os.path.dirname(resolved_database), "locks")
        )
        if environment_path:
            env_database = _absolute_path(environment_path, os.getcwd())
            if env_database != resolved_database:
                raise _error(
                    "the environment enables a different Authority database: "
                    f"{env_database}",
                    "AUTHORITY_CONFIG_CONFLICT",
                )
        payload = {
            "schema": AUTHORITY_CONFIG_SCHEMA,
            "enabled": True,
            "database": resolved_database,
            "namespace_id": namespace_id or DEFAULT_NAMESPACE,
        }
    else:
        if environment_path:
            raise _error(
                "durable Authority is enabled by "
                f"{AUTHORITY_ENV_DATABASE}; unset it before disabling",
                "AUTHORITY_CONFIG_CONFLICT",
            )
        payload = {
            "schema": AUTHORITY_CONFIG_SCHEMA,
            "enabled": False,
        }
        if database:
            payload["database"] = database
        if namespace_id:
            payload["namespace_id"] = namespace_id
    os.makedirs(directory, mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".authority-", suffix=".json", dir=directory
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(payload, file, indent=2, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return path
