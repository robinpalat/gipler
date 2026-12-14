"""Safe local publication for already-authorized regular-file operations."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import stat
import tempfile

from ...contracts.dto import PublishRequest, PublishResultDTO

_READ_SIZE = 1024 * 1024
_TEMP_PREFIX = ".gipler-publish-"
_TEMP_SUFFIX = ".tmp"


class _Cancelled(Exception):
    pass


def _check_cancel(cancellation: object | None) -> None:
    if cancellation is not None and bool(getattr(cancellation, "cancelled", False)):
        raise _Cancelled


def _hash_file(path: str) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("path is not a regular file")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, _READ_SIZE)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _identity(st: os.stat_result) -> dict:
    return {
        "device": int(st.st_dev),
        "inode": int(st.st_ino),
        "mode": int(st.st_mode),
        "size": int(st.st_size),
        "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        "ctime_ns": int(getattr(st, "st_ctime_ns", int(st.st_ctime * 1_000_000_000))),
        "nlink": int(st.st_nlink),
    }


def _artifact(temp: str, role: str, hash_value: str = "") -> dict:
    result = {
        "artifact_name": os.path.basename(temp) if temp else "",
        "artifact_preserved": bool(temp and os.path.lexists(temp)),
        "artifact_role": role if temp else "",
        "artifact_hash": hash_value if temp else "",
        "artifact_identity": {},
    }
    if result["artifact_preserved"]:
        try:
            result["artifact_identity"] = _identity(os.lstat(temp))
        except OSError:
            pass
    return result


def _remove(path: str) -> tuple[bool, str]:
    try:
        os.unlink(path)
        return True, ""
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _parent_matches(path: str, expected: dict) -> bool:
    try:
        parent_stat = os.lstat(path)
    except OSError:
        return False
    return (
        not stat.S_ISLNK(parent_stat.st_mode)
        and stat.S_ISDIR(parent_stat.st_mode)
        and int(parent_stat.st_dev) == int(expected.get("device", -1))
        and int(parent_stat.st_ino) == int(expected.get("inode", -1))
    )


class LocalSafePublisher:
    """Publish a regular file with temp + fsync + atomic replace semantics."""

    def publish(self, request: PublishRequest) -> PublishResultDTO:
        source = request.source_path
        destination = request.destination_path
        destination_dir = os.path.dirname(destination)
        temporary = ""
        reserved = False
        outcome: PublishResultDTO | None = None
        recorder = getattr(request, "association_recorder", None)
        if not callable(recorder):
            return PublishResultDTO(
                "BLOCKED",
                detail="artifact association recorder is required before publication",
            )
        try:
            _check_cancel(request.cancellation)
            if not os.path.isdir(destination_dir) or os.path.islink(destination_dir):
                return PublishResultDTO("BLOCKED", detail="destination parent is unavailable")
            if request.expected_parent_identity and not _parent_matches(
                destination_dir, request.expected_parent_identity
            ):
                return PublishResultDTO(
                    "BLOCKED", detail="destination parent identity changed"
                )
            source_stat = os.lstat(source)
            if stat.S_ISLNK(source_stat.st_mode) or not stat.S_ISREG(source_stat.st_mode):
                return PublishResultDTO("BLOCKED", detail="source is not a regular file")
            source_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            source_fd = os.open(source, source_flags)
            try:
                before = os.fstat(source_fd)
                fd, temporary = tempfile.mkstemp(
                    dir=destination_dir, prefix=".gipler-publish-", suffix=".tmp"
                )
                digest = hashlib.sha256()
                with os.fdopen(fd, "wb") as target:
                    while True:
                        _check_cancel(request.cancellation)
                        chunk = os.read(source_fd, _READ_SIZE)
                        if not chunk:
                            break
                        digest.update(chunk)
                        target.write(chunk)
                    target.flush()
                    os.fsync(target.fileno())
                after = os.fstat(source_fd)
                if _signature(before) != _signature(after):
                    return PublishResultDTO("FAILED_PREPARATION",
                                            detail="source changed during copy")
            finally:
                os.close(source_fd)

            digest_value = digest.hexdigest()
            if request.expected_source_hash and digest_value != request.expected_source_hash:
                return PublishResultDTO("FAILED_VERIFICATION",
                                        detail="source fingerprint changed")
            if request.preserve_permissions:
                os.chmod(temporary, stat.S_IMODE(before.st_mode))

            artifact_role = (
                "PREVIOUS_CONTENT"
                if not request.expected_destination_absent
                else "STAGING_COPY"
            )
            staging_identity = _identity(os.lstat(temporary))
            anticipated_identity = staging_identity
            if not request.expected_destination_absent:
                try:
                    anticipated_identity = _identity(os.lstat(destination))
                except OSError:
                    pass
            association = {
                "intent_id": request.intent_id,
                "artifact_name": os.path.basename(temporary),
                "operation_kind": request.entry_kind,
                "artifact_role": artifact_role,
                "artifact_expected_hash": (
                    request.expected_previous_hash
                    if not request.expected_destination_absent
                    else digest_value
                ),
                "artifact_staging_hash": digest_value,
                "artifact_identity": anticipated_identity,
                "staging_identity": staging_identity,
                "destination_name": os.path.basename(destination),
                "association_state": "RESERVED",
                "publication_reached": False,
            }
            try:
                recorder(association)
            except Exception as exc:
                return PublishResultDTO(
                    "BLOCKED",
                    detail=(
                        "artifact association could not be persisted: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                )
            reserved = True

            _check_cancel(request.cancellation)
            if request.expected_parent_identity and not _parent_matches(
                destination_dir, request.expected_parent_identity
            ):
                return PublishResultDTO(
                    "BLOCKED", detail="destination parent identity changed"
                )
            if request.expected_destination_absent:
                if os.path.lexists(destination):
                    return PublishResultDTO("BLOCKED", detail="destination appeared")
                outcome = self._publish_new(
                    request, temporary, destination, destination_dir, digest_value
                )
                return outcome
            if not os.path.lexists(destination):
                return PublishResultDTO("BLOCKED", detail="destination disappeared")
            try:
                destination_stat = os.lstat(destination)
            except OSError as exc:
                return PublishResultDTO("BLOCKED", detail=str(exc))
            if not stat.S_ISREG(destination_stat.st_mode):
                return PublishResultDTO("BLOCKED", detail="destination changed type")
            if request.expected_previous_hash and (
                _hash_file(destination) != request.expected_previous_hash
            ):
                return PublishResultDTO("BLOCKED", detail="destination fingerprint changed")
            if not request.expected_previous_hash:
                return PublishResultDTO(
                    "BLOCKED",
                    detail="conditional replacement requires expected destination hash",
                )
            _check_cancel(request.cancellation)
            outcome = self._publish_replace(
                request, temporary, destination, destination_dir, digest_value
            )
            return outcome
        except _Cancelled:
            if outcome is not None and outcome.published:
                return outcome
            return PublishResultDTO("BLOCKED", detail="cancelled before publication")
        except OSError as exc:
            if outcome is not None and outcome.published:
                return self._post_publication_error(
                    temporary,
                    "STAGING_COPY" if request.expected_destination_absent
                    else "PREVIOUS_CONTENT",
                    f"{type(exc).__name__}: {exc}",
                    rollback_state=(
                        "NOT_APPLICABLE" if request.expected_destination_absent
                        else "UNSAFE"
                    ),
                )
            return PublishResultDTO(
                "FAILED_PREPARATION", detail=f"{type(exc).__name__}:{exc}"
            )
        finally:
            if (
                temporary
                and not reserved
                and not (outcome is not None and outcome.artifact_preserved)
            ):
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def cleanup_artifact(self, destination_path: str, artifact_name: str,
                         expected_identity: dict | None = None,
                         expected_hash: str = "") -> tuple[bool, str]:
        """Delete one reserved artifact after durable PUBLISHED evidence.

        This is deliberately a separate operation. It is only called by the
        execution service after PUBLISHED has been committed and the publisher
        result authorized cleanup.
        """
        if (
            not artifact_name
            or os.path.basename(artifact_name) != artifact_name
            or os.sep in artifact_name
            or (os.altsep is not None and os.altsep in artifact_name)
            or not artifact_name.startswith(_TEMP_PREFIX)
            or not artifact_name.endswith(_TEMP_SUFFIX)
        ):
            return False, "artifact name is not a safe Gipler temporary"
        if not expected_identity and not expected_hash:
            return False, "cleanup requires durable identity or hash"
        directory = os.path.dirname(os.path.abspath(destination_path))
        if not os.path.isdir(directory) or os.path.islink(directory):
            return False, "destination directory is unavailable"
        path = os.path.join(directory, artifact_name)
        try:
            st = os.lstat(path)
        except OSError as exc:
            return False, f"{type(exc).__name__}: {exc}"
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False, "artifact is not a regular file"
        if expected_identity:
            device = expected_identity.get(
                "device", expected_identity.get("dev")
            )
            inode = expected_identity.get(
                "inode", expected_identity.get("ino")
            )
            if device is not None and int(st.st_dev) != int(device):
                return False, "artifact device identity does not match"
            if inode is not None and int(st.st_ino) != int(inode):
                return False, "artifact inode identity does not match"
        if expected_hash:
            try:
                if _hash_file(path) != expected_hash:
                    return False, "artifact content hash does not match"
            except OSError as exc:
                return False, f"{type(exc).__name__}: {exc}"
        removed, error = _remove(path)
        if not removed:
            return False, error
        if not _fsync_directory(directory):
            return False, "artifact removed but directory durability is unconfirmed"
        return True, ""

    def _publish_new(self, request: PublishRequest, temporary: str,
                     destination: str, destination_dir: str,
                     digest: str) -> PublishResultDTO:
        try:
            os.link(temporary, destination)
        except FileExistsError:
            return PublishResultDTO("BLOCKED", detail="destination appeared")
        except OSError as exc:
            return PublishResultDTO(
                "FAILED_PREPARATION", detail=f"{type(exc).__name__}: {exc}"
            )
        try:
            return self._finish_new(
                request, temporary, destination, destination_dir, digest
            )
        except Exception as exc:
            return self._post_publication_error(
                temporary, "STAGING_COPY",
                f"{type(exc).__name__}: {exc}",
                published_hash=digest,
                rollback_state="NOT_APPLICABLE",
            )

    def _finish_new(self, request: PublishRequest, temporary: str,
                    destination: str, destination_dir: str,
                    digest: str) -> PublishResultDTO:
        try:
            published_stat = os.lstat(destination)
            published_identity = _identity(published_stat)
        except OSError as exc:
            return self._post_publication_error(
                temporary, "STAGING_COPY", f"{type(exc).__name__}: {exc}",
                published_hash=digest,
                rollback_state="NOT_APPLICABLE",
            )
        try:
            verified = (
                not request.expected_source_hash
                or _hash_file(destination) == request.expected_source_hash
            )
            verify_error = ""
        except OSError as exc:
            verified = False
            verify_error = f"{type(exc).__name__}: {exc}"
        durability = "confirmed" if _fsync_directory(destination_dir) else "unconfirmed"
        artifact = _artifact(temporary, "STAGING_COPY", digest)
        cleanup_confirmed = False
        post_error = verify_error

        if verified and durability == "confirmed":
            return PublishResultDTO(
                "SUCCEEDED", published=True, verified=True,
                durability=durability,
                detail=post_error,
                post_publication_error=post_error,
                cleanup_eligible=True,
                cleanup_confirmed=False,
                published_hash=digest,
                published_identity=published_identity,
                rollback_state="NOT_APPLICABLE",
                **artifact,
            )

        status = (
            "FAILED_VERIFICATION" if not verified else "DURABILITY_UNCONFIRMED"
        )
        detail = (
            verify_error or "published content did not verify"
            if not verified
            else "published directory durability could not be confirmed"
        )
        return PublishResultDTO(
            status, published=True, verified=verified, durability=durability,
            detail=detail, post_publication_error=post_error,
            cleanup_eligible=False,
            cleanup_confirmed=False,
            published_hash=digest,
            published_identity=published_identity,
            rollback_state="NOT_APPLICABLE",
            **artifact,
        )

    def _publish_replace(self, request: PublishRequest, temporary: str,
                         destination: str, destination_dir: str,
                         digest: str) -> PublishResultDTO:
        try:
            temporary_stat = os.lstat(temporary)
        except OSError as exc:
            return PublishResultDTO("FAILED_PREPARATION", detail=str(exc))
        published_identity = (
            int(temporary_stat.st_dev), int(temporary_stat.st_ino)
        )
        if not _exchange_paths(temporary, destination):
            return PublishResultDTO(
                "BLOCKED",
                detail="filesystem does not support conditional replacement",
            )
        try:
            return self._finish_replace(
                request, temporary, destination, destination_dir, digest,
                published_identity,
            )
        except Exception as exc:
            return self._post_publication_error(
                temporary, "PREVIOUS_CONTENT",
                f"{type(exc).__name__}: {exc}",
                published_hash=digest,
                rollback_state="UNSAFE",
            )

    def _finish_replace(self, request: PublishRequest, temporary: str,
                        destination: str, destination_dir: str, digest: str,
                        published_identity: tuple[int, int]) -> PublishResultDTO:
        try:
            published_stat = os.lstat(destination)
        except OSError as exc:
            return self._post_publication_error(
                temporary, "PREVIOUS_CONTENT",
                f"{type(exc).__name__}: {exc}",
                published_hash=digest,
                rollback_state="UNSAFE",
            )
        if (
            stat.S_ISLNK(published_stat.st_mode)
            or not stat.S_ISREG(published_stat.st_mode)
            or (int(published_stat.st_dev), int(published_stat.st_ino))
            != published_identity
        ):
            return PublishResultDTO(
                "FAILED_VERIFICATION", published=True, verified=False,
                durability="uncertain",
                detail="published destination identity is uncertain",
                post_publication_error=(
                    "published destination identity is uncertain"
                ),
                cleanup_confirmed=False,
                published_hash=digest,
                published_identity=_identity(published_stat),
                rollback_state="UNSAFE",
                **_artifact(temporary, "PREVIOUS_CONTENT"),
            )
        published_signature = _signature(published_stat)
        published_identity_dict = _identity(published_stat)
        try:
            old_hash = _hash_file(temporary)
        except OSError as exc:
            return PublishResultDTO(
                "FAILED_VERIFICATION", published=True, verified=False,
                durability="uncertain",
                detail=f"previous destination content could not be verified: {exc}",
                post_publication_error=(
                    f"previous destination content could not be verified: {exc}"
                ),
                cleanup_confirmed=False,
                published_hash=digest,
                published_identity=published_identity_dict,
                rollback_state="UNSAFE",
                **_artifact(temporary, "PREVIOUS_CONTENT"),
            )

        if old_hash != request.expected_previous_hash:
            safe_to_rollback = _rollback_identity_matches(
                destination, published_identity, published_signature,
                digest,
            )
            if safe_to_rollback and _exchange_paths(temporary, destination):
                durability = (
                    "confirmed" if _fsync_directory(destination_dir)
                    else "unconfirmed"
                )
                try:
                    rollback_verified = (
                        _hash_file(destination) == request.expected_previous_hash
                    )
                except OSError:
                    rollback_verified = False
                artifact = _artifact(temporary, "ROLLED_BACK_COPY", digest)
                rollback_detail = "destination changed before publication; restored"
                if not rollback_verified:
                    rollback_state = "UNSAFE"
                    rollback_detail = (
                        "destination was exchanged back but previous content "
                        "could not be verified"
                    )
                else:
                    rollback_state = "SUCCEEDED"
                return PublishResultDTO(
                    "ROLLED_BACK", published=True, verified=False,
                    durability=durability, detail=rollback_detail,
                    post_publication_error="",
                    cleanup_eligible=bool(
                        rollback_verified and durability == "confirmed"
                    ),
                    cleanup_confirmed=False,
                    published_hash=digest,
                    published_identity=published_identity_dict,
                    rollback_state=rollback_state,
                    rollback_detail=rollback_detail,
                    **artifact,
                )
            return PublishResultDTO(
                "FAILED_VERIFICATION", published=True, verified=False,
                durability="uncertain",
                detail="destination changed during conditional replacement",
                post_publication_error=(
                    "destination changed during conditional replacement"
                ),
                cleanup_confirmed=False,
                published_hash=digest,
                published_identity=published_identity_dict,
                rollback_state="UNSAFE",
                rollback_detail="rollback preconditions were not satisfied",
                **_artifact(temporary, "PREVIOUS_CONTENT", old_hash),
            )

        try:
            verified = (
                not request.expected_source_hash
                or _hash_file(destination) == request.expected_source_hash
            )
            verify_error = ""
        except OSError as exc:
            verified = False
            verify_error = f"{type(exc).__name__}: {exc}"
        durability = "confirmed" if _fsync_directory(destination_dir) else "unconfirmed"
        artifact = _artifact(temporary, "PREVIOUS_CONTENT", old_hash)
        cleanup_confirmed = False
        post_error = verify_error

        if verified and durability == "confirmed":
            return PublishResultDTO(
                "SUCCEEDED", published=True, verified=True,
                durability=durability, detail=post_error,
                post_publication_error=post_error,
                cleanup_eligible=True,
                cleanup_confirmed=False,
                published_hash=digest,
                published_identity=published_identity_dict,
                rollback_state="NOT_ATTEMPTED",
                **artifact,
            )

        status = (
            "FAILED_VERIFICATION" if not verified else "DURABILITY_UNCONFIRMED"
        )
        detail = (
            verify_error or "published content did not verify"
            if not verified
            else "published directory durability could not be confirmed"
        )
        return PublishResultDTO(
            status, published=True, verified=verified, durability=durability,
            detail=detail, post_publication_error=post_error,
            cleanup_eligible=False,
            cleanup_confirmed=False,
            published_hash=digest,
            published_identity=published_identity_dict,
            rollback_state="NOT_ATTEMPTED",
            **artifact,
        )

    def _post_publication_error(self, temporary: str, role: str,
                                message: str, *,
                                published_hash: str = "",
                                rollback_state: str = "UNSAFE") -> PublishResultDTO:
        artifact = _artifact(temporary, role)
        return PublishResultDTO(
            "FAILED_VERIFICATION", published=True, verified=False,
            durability="uncertain", detail=message,
            post_publication_error=message,
            cleanup_eligible=False,
            cleanup_confirmed=False,
            published_hash=published_hash,
            rollback_state=rollback_state,
            **artifact,
        )


def _exchange_paths(first: str, second: str) -> bool:
    """Linux renameat2(RENAME_EXCHANGE); fail safe when unavailable."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (AttributeError, OSError):
        return False
    at_fdcwd = -100
    rename_exchange = 2
    result = renameat2(
        at_fdcwd, os.fsencode(first), at_fdcwd, os.fsencode(second),
        rename_exchange,
    )
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
        return False
    return False


def _rollback_identity_matches(destination: str,
                               published_identity: tuple[int, int],
                               published_signature: tuple[int, int, int, int, int, int],
                               expected_hash: str) -> bool:
    try:
        st = os.lstat(destination)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False
        if (int(st.st_dev), int(st.st_ino)) != published_identity:
            return False
        if _signature(st) != published_signature:
            return False
        return _hash_file(destination) == expected_hash
    except OSError:
        return False


def _signature(st: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        int(st.st_dev), int(st.st_ino), int(st.st_mode), int(st.st_size),
        int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        int(getattr(st, "st_ctime_ns", int(st.st_ctime * 1_000_000_000))),
    )


def _fsync_directory(path: str) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        os.fsync(fd)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
