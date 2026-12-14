"""Read/write Git integration for a single physical reference directory.

The module is intentionally independent from Gipler's profile, recognition,
comparison, and copy state.  It only talks to the system ``git`` executable,
using argument lists (never a shell), and returns plain dataclasses that the
GUI can display.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from typing import Mapping

from PySide6.QtCore import QCoreApplication

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)

DEFAULT_TIMEOUT = 120
STATUS_TIMEOUT = 30
DETECT_TIMEOUT = 15


def _git_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Git", source, None, n)


class GitError(RuntimeError):
    """A Git command could not be executed or returned a failure."""

    def __init__(
        self,
        message: str,
        *,
        command: tuple[str, ...] = (),
        stdout: str = "",
        stderr: str = "",
        returncode: int | None = None,
        code: str = "",
        diagnostic: GitDiagnostic | None = None,
    ):
        super().__init__(message)
        self.command = command
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.code = code
        self.diagnostic = diagnostic


@dataclass(frozen=True)
class GitRepository:
    path: str
    top_level: str


@dataclass(frozen=True)
class GitStatus:
    repository: str
    branch: str = ""
    oid: str = ""
    detached: bool = False
    upstream: str = ""
    ahead: int | None = None
    behind: int | None = None
    staged: int = 0
    modified: int = 0
    untracked: int = 0
    unmerged: int = 0
    remotes: tuple[str, ...] = ()
    remote_urls: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not (self.staged or self.modified or self.untracked or self.unmerged)

    @property
    def has_remote(self) -> bool:
        return bool(self.remotes or self.remote_urls)

    @property
    def uses_https_remote(self) -> bool:
        return any(
            url.startswith(("https://", "http://")) for url in self.remote_urls
        )

    @property
    def uses_ssh_remote(self) -> bool:
        return any(
            url.startswith("ssh://") or (":" in url and "@" in url)
            for url in self.remote_urls
        )

    @property
    def branch_name(self) -> str:
        if self.branch:
            return self.branch
        if self.detached and self.oid:
            return f"HEAD {self.oid[:7]}"
        return _git_text("sin rama")

    @property
    def state_summary(self) -> str:
        parts: list[str] = []
        if self.staged:
            parts.append(_git_text("%n preparado", self.staged))
        if self.modified:
            parts.append(_git_text("%n modificado", self.modified))
        if self.untracked:
            parts.append(
                _git_text("%1 sin seguimiento").replace(
                    "%1", str(self.untracked)
                )
            )
        if self.unmerged:
            parts.append(_git_text("%n conflicto", self.unmerged))
        if not parts:
            parts.append(_git_text("limpio"))
        if self.upstream:
            if self.ahead is not None and self.behind is not None:
                if self.ahead or self.behind:
                    parts.append(f"↑{self.ahead} ↓{self.behind}")
                else:
                    parts.append(_git_text("al día"))
        else:
            parts.append(_git_text("sin remoto"))
        return " · ".join(parts)

    @property
    def summary(self) -> str:
        return f"{self.branch_name} · {self.state_summary}"


@dataclass(frozen=True)
class GitFileStatus:
    """Estado de un archivo dentro del repositorio Git."""

    path: str
    staged: bool = False
    unstaged: bool = False
    untracked: bool = False
    ignored: bool = False
    conflict: bool = False
    tracked_clean: bool = False
    index_status: str = "."
    worktree_status: str = "."

    @property
    def statuses(self) -> frozenset[str]:
        if self.conflict:
            return frozenset({"conflicts"})
        if self.untracked:
            return frozenset({"untracked"})
        if self.ignored:
            return frozenset({"ignored"})
        out: set[str] = set()
        if self.staged:
            out.add("staged")
        if self.unstaged:
            out.add("modified_unstaged")
        if self.tracked_clean:
            out.add("tracked_clean")
        return frozenset(out)

    @property
    def status_code(self) -> str:
        """Stable status code independent from the visible label."""
        if self.conflict:
            return "CONFLICT"
        if self.untracked:
            return "UNTRACKED"
        if self.ignored:
            return "IGNORED"
        if self.staged and self.unstaged:
            return "STAGED_AND_UNSTAGED"
        if self.staged:
            if self.index_status == "A":
                return "STAGED_ADDED"
            if self.index_status == "D":
                return "STAGED_DELETED"
            if self.index_status in ("R", "C"):
                return "STAGED_RENAMED"
            return "STAGED"
        if self.unstaged:
            if self.worktree_status == "D":
                return "UNSTAGED_DELETED"
            return "MODIFIED_UNSTAGED"
        if self.tracked_clean:
            return "TRACKED_CLEAN"
        return ""

    @property
    def status_label(self) -> str:
        from gipler.report import display_axis_b

        return _git_text(display_axis_b(self.status_code))


AUTHENTICATION_ERROR_CODES = frozenset({
    "AUTHENTICATION_FAILED",
    "SSH_AUTHENTICATION_FAILED",
})


@dataclass(frozen=True)
class GitOperationResult:
    kind: str
    repository: str
    ok: bool
    message: str
    stdout: str = ""
    stderr: str = ""
    returncode: int | None = None
    refresh_comparison: bool = False
    code: str = ""
    # New semantic contracts. Legacy fields remain authoritative for existing
    # consumers until the follow-up migration.
    diagnostic: GitDiagnostic | None = None
    severity: GitSeverity | None = None
    parameters: Mapping[str, object] = field(default_factory=dict)
    failure: GitFailure | None = None

    def __post_init__(self) -> None:
        if self.failure is None:
            return
        if self.code and self.code != self.failure.code:
            raise ValueError("code contradicts failure.code")
        if self.severity is not None and self.severity != self.failure.severity:
            raise ValueError("severity contradicts failure.severity")
        if self.diagnostic is not None and self.diagnostic != self.failure.diagnostic:
            raise ValueError("diagnostic contradicts failure.diagnostic")
        if not self.code:
            object.__setattr__(self, "code", self.failure.code)
        if self.severity is None:
            object.__setattr__(self, "severity", self.failure.severity)
        if self.diagnostic is None:
            object.__setattr__(self, "diagnostic", self.failure.diagnostic)
        if not self.parameters:
            object.__setattr__(self, "parameters", dict(self.failure.parameters))


def classify_git_failure(
    kind: str,
    diagnostic: GitDiagnostic,
    *,
    repository: str = "",
    remote_urls: tuple[str, ...] | None = None,
    upstream: str | None = None,
    unmerged: int | None = None,
) -> GitFailure:
    """Classify one Git operation failure without depending on UI text.

    Structured context is evaluated first. The legacy textual classifier is
    used only as evidence for conditions that do not have a structured signal
    (notably remote authentication and some pull/push outcomes).
    """
    parameters = {
        "operation": kind,
        "phase": diagnostic.phase,
        "repository": repository,
        "unmerged": unmerged,
        "has_remote": None if remote_urls is None else bool(remote_urls),
        "has_upstream": None if upstream is None else bool(upstream),
    }
    if not diagnostic.started:
        return GitFailure(
            code="GIT_EXECUTABLE_MISSING",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    if diagnostic.timed_out:
        return GitFailure(
            code="GIT_TIMEOUT",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    if unmerged is not None and unmerged > 0 and kind in {
        "stage", "commit", "pull", "discard"
    }:
        return GitFailure(
            code="GIT_CONFLICT",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    if kind == "pull" and upstream == "":
        return GitFailure(
            code="PULL_NO_UPSTREAM",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    if kind == "push" and upstream == "":
        return GitFailure(
            code="PUSH_NO_UPSTREAM",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    if kind == "stage" and (unmerged is None or unmerged == 0):
        return GitFailure(
            code="STAGE_FAILED",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    if kind == "unstage":
        return GitFailure(
            code="UNSTAGE_FAILED",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            retryable=None,
            parameters=parameters,
        )
    legacy_code, _legacy_message = friendly_error_info(
        kind, diagnostic.stderr, diagnostic.stdout, diagnostic.returncode
    )
    if legacy_code != "GIT_COMMAND_FAILED":
        code = legacy_code
    else:
        code = "GIT_COMMAND_FAILED"
    return GitFailure(
        code=code,
        operation=kind,
        severity=GitSeverity.ERROR,
        diagnostic=diagnostic,
        retryable=None,
        parameters=parameters,
    )


def _git_executable() -> str | None:
    return shutil.which("git")


def _environment(optional_locks: bool = False, no_prompt: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    if optional_locks:
        env["GIT_OPTIONAL_LOCKS"] = "0"
    if no_prompt:
        env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run_sync(
    args: list[str],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=timeout,
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        command = tuple(str(arg) for arg in args)
        diagnostic = GitDiagnostic(
            command=command,
            phase="execute",
            started=False,
        )
        raise GitError(
            "No se encontró el ejecutable Git en el sistema.",
            command=command,
            diagnostic=diagnostic,
        ) from exc
    except subprocess.TimeoutExpired as exc:
        command = tuple(str(arg) for arg in args)
        diagnostic = GitDiagnostic(
            command=command,
            phase="execute",
            started=True,
            timed_out=True,
        )
        raise GitError(
            f"Git no respondió en {timeout} segundos. La operación se detuvo.",
            command=command,
            diagnostic=diagnostic,
        ) from exc


def _observation_failure(
    code: str,
    operation: str,
    diagnostic: GitDiagnostic,
    *,
    repository: str = "",
    status: object | None = None,
    files: tuple[object, ...] = (),
    complete: bool = False,
    severity: GitSeverity = GitSeverity.ERROR,
    parameters: Mapping[str, object] | None = None,
) -> GitObservationResult:
    failure = GitFailure(
        code=code,
        operation=operation,
        severity=severity,
        diagnostic=diagnostic,
        parameters=parameters or {"repository": repository, "phase": diagnostic.phase},
    )
    return GitObservationResult(
        repository=repository,
        status=status,
        files=tuple(files),
        failure=failure,
        diagnostic=diagnostic,
        severity=severity,
        complete=complete,
    )


def _detect_repository_observation(
    path: str, *, timeout: int = DETECT_TIMEOUT
) -> tuple[GitRepository | None, GitObservationResult | None]:
    root = os.path.abspath(os.path.expanduser(path)) if path else ""
    command = ("git", "-C", root, "rev-parse", "--show-toplevel")
    base_params = {"repository": root, "phase": "detect"}
    if not root or not os.path.isdir(root) or not os.path.lexists(os.path.join(root, ".git")):
        diagnostic = GitDiagnostic(
            command=command,
            phase="detect",
            started=False,
            parameters=base_params,
        )
        return None, _observation_failure(
            "NOT_A_GIT_REPOSITORY", "detect", diagnostic,
            repository=root, parameters=base_params,
        )
    git = _git_executable()
    if git is None:
        diagnostic = GitDiagnostic(
            command=command,
            phase="detect",
            started=False,
            parameters=base_params,
        )
        return None, _observation_failure(
            "GIT_EXECUTABLE_MISSING", "detect", diagnostic,
            repository=root, parameters=base_params,
        )
    try:
        result = _run_sync(
            [git, "-C", root, "rev-parse", "--show-toplevel"],
            timeout=timeout,
            env=_environment(optional_locks=True),
        )
    except GitError as exc:
        diagnostic = exc.diagnostic or GitDiagnostic(
            command=command, phase="detect", started=False, parameters=base_params
        )
        failure = classify_git_failure("status", diagnostic, repository=root)
        return None, _observation_failure(
            failure.code, "detect", diagnostic,
            repository=root, parameters=base_params,
        )
    diagnostic = GitDiagnostic(
        command=command,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        phase="detect",
        parameters=base_params,
    )
    if result.returncode != 0:
        failure = classify_git_failure("status", diagnostic, repository=root)
        return None, _observation_failure(
            failure.code, "detect", diagnostic,
            repository=root, parameters=base_params,
        )
    top = result.stdout.strip().splitlines()
    if not top:
        return None, _observation_failure(
            "NOT_A_GIT_REPOSITORY", "detect", diagnostic,
            repository=root, parameters=base_params,
        )
    top_level = top[-1].strip()
    try:
        if os.path.normcase(os.path.realpath(top_level)) != os.path.normcase(
            os.path.realpath(root)
        ):
            return None, _observation_failure(
                "NOT_A_GIT_REPOSITORY", "detect", diagnostic,
                repository=root, parameters=base_params,
            )
    except OSError:
        return None, _observation_failure(
            "NOT_A_GIT_REPOSITORY", "detect", diagnostic,
            repository=root, parameters=base_params,
        )
    return GitRepository(path=root, top_level=top_level), None


def detect_repository(
    path: str, *, timeout: int = DETECT_TIMEOUT
) -> GitRepository | None:
    """Compatibility wrapper: structured observation is available via observe APIs."""
    detected, _observation = _detect_repository_observation(path, timeout=timeout)
    return detected


def parse_status(
    repository: str,
    output: str,
    *,
    remotes: tuple[str, ...] = (),
    remote_urls: tuple[str, ...] = (),
) -> GitStatus:
    """Parse ``git status --porcelain=v2 --branch -z`` output."""
    branch = ""
    oid = ""
    detached = False
    upstream = ""
    ahead: int | None = None
    behind: int | None = None
    staged = modified = untracked = unmerged = 0

    for record in output.split("\0"):
        if not record:
            continue
        if record.startswith("# branch.oid "):
            oid = record[len("# branch.oid ") :].strip()
        elif record.startswith("# branch.head "):
            head = record[len("# branch.head ") :].strip()
            if head == "(detached)":
                detached = True
                branch = ""
            else:
                branch = head
        elif record.startswith("# branch.upstream "):
            upstream = record[len("# branch.upstream ") :].strip()
        elif record.startswith("# branch.ab "):
            for part in record[len("# branch.ab ") :].split():
                if part.startswith("+"):
                    try:
                        ahead = int(part[1:])
                    except ValueError:
                        ahead = None
                elif part.startswith("-"):
                    try:
                        behind = int(part[1:])
                    except ValueError:
                        behind = None
        elif record.startswith(("1 ", "2 ", "u ")):
            xy = record[2:4]
            if len(xy) != 2:
                continue
            x, y = xy[0], xy[1]
            if record.startswith("u "):
                unmerged += 1
                continue
            if x != ".":
                staged += 1
            if y != ".":
                modified += 1
        elif record.startswith("? "):
            untracked += 1

    return GitStatus(
        repository=repository,
        branch=branch,
        oid=oid,
        detached=detached,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        staged=staged,
        modified=modified,
        untracked=untracked,
        unmerged=unmerged,
        remotes=remotes,
        remote_urls=remote_urls,
    )


def _read_remotes_observation(
    git: str, repository: str, *, timeout: int = STATUS_TIMEOUT
) -> tuple[tuple[str, ...], tuple[str, ...], GitFailure | None]:
    command = (git, "-C", repository, "remote", "-v")
    try:
        result = _run_sync(
            list(command),
            timeout=timeout,
            env=_environment(optional_locks=True),
        )
    except GitError as exc:
        diagnostic = exc.diagnostic or GitDiagnostic(
            command=command,
            phase="remotes",
            started=False,
            parameters={"repository": repository, "phase": "remotes"},
        )
        failure = classify_git_failure("status", diagnostic, repository=repository)
        return (), (), GitFailure(
            code=failure.code,
            operation="remotes",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repository, "phase": "remotes"},
        )
    diagnostic = GitDiagnostic(
        command=command,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        phase="remotes",
        parameters={"repository": repository, "phase": "remotes"},
    )
    if result.returncode != 0:
        return (), (), GitFailure(
            code="GIT_REMOTE_QUERY_FAILED",
            operation="remotes",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repository, "phase": "remotes"},
        )
    names, urls = parse_remotes(result.stdout)
    return names, urls, None


def observe_git_status(
    repository: str, *, timeout: int = STATUS_TIMEOUT
) -> GitObservationResult:
    """Observe status with a structured result, preserving partial data."""
    detected, detection_failure = _detect_repository_observation(repository)
    if detected is None:
        assert detection_failure is not None
        return detection_failure
    git = _git_executable()
    command = (
        git,
        "-C",
        detected.path,
        "status",
        "--porcelain=v2",
        "--branch",
        "--untracked-files=normal",
        "-z",
    )
    if git is None:
        diagnostic = GitDiagnostic(
            command=command,
            phase="status",
            started=False,
            parameters={"repository": detected.path, "phase": "status"},
        )
        return _observation_failure(
            "GIT_EXECUTABLE_MISSING", "status", diagnostic,
            repository=detected.path,
        )
    try:
        result = _run_sync(
            list(command),
            timeout=timeout,
            env=_environment(optional_locks=True),
        )
    except GitError as exc:
        diagnostic = exc.diagnostic or GitDiagnostic(
            command=command,
            phase="status",
            started=False,
            parameters={"repository": detected.path, "phase": "status"},
        )
        failure = classify_git_failure("status", diagnostic, repository=detected.path)
        return _observation_failure(
            failure.code, "status", diagnostic,
            repository=detected.path,
        )
    diagnostic = GitDiagnostic(
        command=command,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        phase="status",
        parameters={"repository": detected.path, "phase": "status"},
    )
    if result.returncode != 0:
        failure = classify_git_failure("status", diagnostic, repository=detected.path)
        return _observation_failure(
            failure.code, "status", diagnostic,
            repository=detected.path,
        )
    names, urls, remote_failure = _read_remotes_observation(
        git, detected.path, timeout=timeout
    )
    status = parse_status(
        detected.path,
        result.stdout,
        remotes=names,
        remote_urls=urls,
    )
    if remote_failure is not None:
        return GitObservationResult(
            repository=detected.path,
            status=status,
            files=(),
            failure=remote_failure,
            diagnostic=diagnostic,
            severity=GitSeverity.ERROR,
            complete=False,
        )
    return GitObservationResult(
        repository=detected.path,
        status=status,
        files=(),
        diagnostic=diagnostic,
        severity=GitSeverity.INFO,
        complete=True,
    )


def git_status(repository: str, *, timeout: int = STATUS_TIMEOUT) -> GitStatus:
    """Compatibility wrapper over the structured status observer."""
    observed = observe_git_status(repository, timeout=timeout)
    if observed.status is None:
        failure = observed.failure
        raise GitError(
            "No se pudo observar el repositorio Git.",
            code=failure.code if failure is not None else "",
            diagnostic=observed.diagnostic,
            stdout=observed.diagnostic.stdout if observed.diagnostic else "",
            stderr=observed.diagnostic.stderr if observed.diagnostic else "",
            returncode=observed.diagnostic.returncode if observed.diagnostic else None,
        )
    return observed.status


def parse_remotes(output: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Parse ``git remote -v`` into unique names and URLs."""
    names: list[str] = []
    urls: list[str] = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[0] not in names:
            names.append(parts[0])
        if parts[1] not in urls:
            urls.append(parts[1])
    return tuple(names), tuple(urls)


def _read_file_list_observation(
    git: str,
    repository: str,
    args: list[str],
    *,
    phase: str,
    timeout: int = STATUS_TIMEOUT,
) -> tuple[tuple[str, ...], GitFailure | None]:
    command = (git, "-C", repository, *args)
    try:
        result = _run_sync(
            list(command),
            timeout=timeout,
            env=_environment(optional_locks=True),
        )
    except GitError as exc:
        diagnostic = exc.diagnostic or GitDiagnostic(
            command=command,
            phase=phase,
            started=False,
            parameters={"repository": repository, "phase": phase},
        )
        failure = classify_git_failure("status", diagnostic, repository=repository)
        return (), GitFailure(
            code=failure.code,
            operation=phase,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repository, "phase": phase},
        )
    diagnostic = GitDiagnostic(
        command=command,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        phase=phase,
        parameters={"repository": repository, "phase": phase},
    )
    if result.returncode != 0:
        return (), GitFailure(
            code="GIT_COMMAND_FAILED",
            operation=phase,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repository, "phase": phase},
        )
    return tuple(part for part in result.stdout.split("\0") if part), None




def parse_status_files(
    repository: str,
    output: str,
    tracked_paths: tuple[str, ...] | list[str],
    untracked_paths: tuple[str, ...] | list[str],
    ignored_paths: tuple[str, ...] | list[str],
) -> list[GitFileStatus]:
    """Build file states from ``status`` output and path lists."""
    by_path: dict[str, GitFileStatus] = {
        path: GitFileStatus(path=path, tracked_clean=True)
        for path in tracked_paths
    }
    for path in untracked_paths:
        by_path[path] = replace(
            by_path.get(path, GitFileStatus(path=path)),
            untracked=True,
            tracked_clean=False,
            index_status="?",
            worktree_status="?",
        )
    for path in ignored_paths:
        by_path[path] = replace(
            by_path.get(path, GitFileStatus(path=path)),
            ignored=True,
            tracked_clean=False,
            index_status="!",
            worktree_status="!",
        )

    for record in output.split("\0"):
        if not record:
            continue
        if record.startswith(("1 ", "2 ")):
            parts = record.split(" ", 8)
            if len(parts) < 9:
                continue
            xy = parts[1]
            path = parts[8]
            if len(xy) != 2:
                continue
            x, y = xy[0], xy[1]
            if x in (".", "?") and y in (".", "?"):
                continue
            current = by_path.get(path, GitFileStatus(path=path))
            by_path[path] = replace(
                current,
                staged=(x != ".") or current.staged,
                unstaged=(y not in (".", "?")) or current.unstaged,
                tracked_clean=False,
                index_status=x,
                worktree_status=y,
            )
        elif record.startswith("u "):
            parts = record.split(" ", 10)
            if len(parts) < 11:
                continue
            path = parts[10]
            current = by_path.get(path, GitFileStatus(path=path))
            by_path[path] = replace(
                current,
                conflict=True,
                tracked_clean=False,
                index_status="U",
                worktree_status="U",
            )
        elif record.startswith("? "):
            path = record[2:]
            current = by_path.get(path, GitFileStatus(path=path))
            by_path[path] = replace(
                current,
                untracked=True,
                tracked_clean=False,
                index_status="?",
                worktree_status="?",
            )

    return [by_path[path] for path in sorted(by_path)]


def observe_git_status_files(
    repository: str, *, timeout: int = STATUS_TIMEOUT
) -> GitObservationResult:
    """Observe status and file inventory as one structured, partial-aware result."""
    observed = observe_git_status(repository, timeout=timeout)
    if observed.status is None:
        return observed
    if not observed.repository:
        return observed
    git = _git_executable()
    if git is None:
        diagnostic = GitDiagnostic(
            command=("git", "-C", observed.repository, "ls-files"),
            phase="files",
            started=False,
            parameters={"repository": observed.repository, "phase": "files"},
        )
        return _observation_failure(
            "GIT_EXECUTABLE_MISSING", "files", diagnostic,
            repository=observed.repository,
            status=observed.status,
        )
    tracked, tracked_failure = _read_file_list_observation(
        git, observed.repository, ["ls-files", "-z"], phase="files_tracked", timeout=timeout
    )
    untracked, untracked_failure = _read_file_list_observation(
        git,
        observed.repository,
        ["ls-files", "--others", "--exclude-standard", "-z"],
        phase="files_untracked",
        timeout=timeout,
    )
    ignored, ignored_failure = _read_file_list_observation(
        git,
        observed.repository,
        ["ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
        phase="files_ignored",
        timeout=timeout,
    )
    failures = [
        failure for failure in (tracked_failure, untracked_failure, ignored_failure)
        if failure is not None
    ]
    status_output = observed.diagnostic.stdout if observed.diagnostic else ""
    try:
        files = tuple(
            parse_status_files(
                observed.repository, status_output, tracked, untracked, ignored
            )
        )
    except Exception:
        diagnostic = GitDiagnostic(
            command=("git", "-C", observed.repository, "status", "--porcelain=v2", "-z"),
            phase="files",
            started=False,
            parameters={"repository": observed.repository, "phase": "files"},
        )
        return _observation_failure(
            "GIT_COMMAND_FAILED", "files", diagnostic,
            repository=observed.repository,
            status=observed.status,
            complete=False,
        )
    if failures:
        failure = failures[0]
        secondary = list(failures[1:])
        if observed.failure is not None:
            secondary.append(observed.failure)
    else:
        failure = observed.failure
        secondary = []
    complete = bool(observed.complete and not failures)
    if failure is not None:
        return GitObservationResult(
            repository=observed.repository,
            status=observed.status,
            files=files,
            failure=failure,
            diagnostic=failure.diagnostic or observed.diagnostic,
            severity=GitSeverity.ERROR,
            complete=complete,
            warnings=tuple(secondary),
        )
    return GitObservationResult(
        repository=observed.repository,
        status=observed.status,
        files=files,
        diagnostic=observed.diagnostic,
        severity=GitSeverity.INFO,
        complete=True,
    )


def git_status_files(
    repository: str, *, timeout: int = STATUS_TIMEOUT
) -> list[GitFileStatus]:
    """Compatibility wrapper over the structured status/file observer."""
    observed = observe_git_status_files(repository, timeout=timeout)
    if observed.status is None:
        failure = observed.failure
        raise GitError(
            "No se pudo observar el inventario Git.",
            code=failure.code if failure is not None else "",
            diagnostic=observed.diagnostic,
            stdout=observed.diagnostic.stdout if observed.diagnostic else "",
            stderr=observed.diagnostic.stderr if observed.diagnostic else "",
            returncode=observed.diagnostic.returncode if observed.diagnostic else None,
        )
    return list(observed.files)


def has_staged_changes(repository: str, *, timeout: int = STATUS_TIMEOUT) -> bool:
    """Return whether the index contains changes, without touching it."""
    git = _git_executable()
    if git is None:
        raise GitError("No se encontró el ejecutable Git en el sistema.")
    result = _run_sync(
        [git, "-C", repository, "diff", "--cached", "--name-only", "-z"],
        timeout=timeout,
        env=_environment(optional_locks=True),
    )
    if result.returncode != 0:
        raise GitError(
            friendly_error("commit", result.stderr, result.stdout, result.returncode),
            stdout=result.stdout,
            stderr=result.stderr,
            returncode=result.returncode,
        )
    return bool(result.stdout.replace("\0", "").strip())


def validate_commit_message(message: str) -> str:
    clean = (message or "").strip()
    if not clean:
        raise GitError("El mensaje del commit no puede estar vacío.")
    return clean


def _operation_args(kind: str, message: str = "") -> list[str]:
    if kind == "fetch":
        return ["fetch"]
    if kind == "pull":
        return ["pull", "--ff-only"]
    if kind == "commit":
        return ["commit", "-m", validate_commit_message(message)]
    if kind == "push":
        return ["push"]
    raise ValueError(f"operación Git desconocida: {kind}")


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def friendly_error_info(
    kind: str, stderr: str = "", stdout: str = "", returncode: int | None = None
) -> tuple[str, str]:
    """Return a stable code and a presentable message for a Git failure."""
    detail = (stderr or stdout or "").strip()
    low = detail.casefold()
    first = _first_line(detail)

    if "not a git repository" in low:
        return (
            "NOT_A_GIT_REPOSITORY",
            "El directorio ya no es un repositorio Git válido.",
        )
    if "safe.directory" in low:
        return (
            "GIT_SAFE_DIRECTORY",
            (
                "Git rechazó el repositorio por seguridad (safe.directory). "
                "Revise la configuración de Git del usuario."
            ),
        )
    # Textual patterns are auxiliary compatibility evidence only. They cover
    # known EN/ES messages because Git exposes no structured authentication or
    # network cause; unknown/localized text still falls back to a generic code.
    ssh_failure = (
        "permission denied (publickey" in low
        or "no such identity" in low
        or "host key verification failed" in low
        or "askpass" in low
        or "can't open display" in low
        or "permiso denegado (publickey" in low
        or "no se encontró la identidad" in low
        or "verificación de la clave del host" in low
        or "no se pudo abrir la pantalla" in low
    )
    auth_failure = (
        "authentication failed" in low
        or "permission denied" in low
        or "could not read username" in low
        or "terminal prompts disabled" in low
        or "no se pudo autenticar" in low
        or "autenticación fallida" in low
        or "permiso denegado" in low
        or "no se pudo leer el nombre de usuario" in low
        or "prompts de terminal deshabilitados" in low
    )
    connection_failure = (
        "could not resolve host" in low
        or "failed to connect" in low
        or "connection timed out" in low
        or "network is unreachable" in low
        or "no se pudo resolver el host" in low
        or "no se pudo conectar" in low
        or "tiempo de espera de la conexión" in low
        or "red inalcanzable" in low
    )
    if kind in ("fetch", "pull", "push"):
        if ssh_failure:
            return (
                "SSH_AUTHENTICATION_FAILED",
                (
                    "No se pudo autenticar por SSH. Si la clave tiene passphrase, "
                    "Gipler intenta mostrar un diálogo gráfico; también puede "
                    "cargarla en ssh-agent o revisar la configuración SSH del usuario."
                ),
            )
        if auth_failure:
            return (
                "AUTHENTICATION_FAILED",
                (
                    "No se pudo autenticar con el remoto. "
                    "Revise sus credenciales o su agente SSH."
                ),
            )
        if connection_failure:
            return (
                "REMOTE_CONNECTION_FAILED",
                "No se pudo conectar con el remoto. Revise la red o el remoto.",
            )
    if kind == "pull":
        if (
            "not possible to fast-forward" in low
            or "diverging branches" in low
            or "would be overwritten by merge" in low
            or "no es posible avanzar" in low
            or "ramas divergentes" in low
        ):
            return (
                "PULL_NOT_FAST_FORWARD",
                (
                    "Pull detenido: la rama no puede avanzar mediante fast-forward. "
                    "No se hizo merge ni se descartaron cambios."
                ),
            )
        if (
            "local changes" in low
            or "please commit your changes or stash them" in low
            or "would be overwritten by" in low
            or "cambios locales" in low
            or "confirme los cambios o guárdelos" in low
        ):
            return (
                "PULL_LOCAL_CHANGES",
                (
                    "Pull detenido: hay cambios locales que impiden la actualización. "
                    "No se descartó ningún cambio."
                ),
            )
        if (
            "no tracking information" in low
            or "there is no tracking information" in low
            or "no such remote" in low
        ):
            return (
                "PULL_NO_UPSTREAM",
                "Pull detenido: la rama actual no tiene una rama remota configurada.",
            )
    if kind == "push":
        if (
            "non-fast-forward" in low
            or "fetch first" in low
            or "[rejected]" in low
            or "failed to push some refs" in low
            or "rechazado" in low
        ):
            return (
                "PUSH_REJECTED",
                (
                    "Push rechazado: el remoto tiene cambios que no están en local. "
                    "No se hizo merge, rebase ni reset."
                ),
            )
        if (
            "no configured push destination" in low
            or "no upstream branch" in low
            or "has no upstream branch" in low
        ):
            return (
                "PUSH_NO_UPSTREAM",
                "Push detenido: la rama actual no tiene un remoto configurado.",
            )
    if kind == "stage":
        return (
            "STAGE_FAILED",
            "No se pudieron preparar los archivos seleccionados.",
        )
    if kind == "commit":
        if "nothing to commit" in low or "nada que confirmar" in low:
            return (
                "COMMIT_NOTHING_STAGED",
                "No hay archivos preparados para el commit.",
            )
        if "please tell me who you are" in low or "dime quién eres" in low:
            return (
                "COMMIT_IDENTITY_MISSING",
                (
                    "Git no tiene configurado user.name o user.email. "
                    "Configúrelos antes de hacer el commit."
                ),
            )
    if first:
        return "GIT_COMMAND_FAILED", first
    return (
        "GIT_COMMAND_FAILED",
        f"Git terminó con código {returncode if returncode is not None else 'desconocido'}.",
    )


def friendly_error(
    kind: str, stderr: str = "", stdout: str = "", returncode: int | None = None
) -> str:
    """Translate common Git failures into actionable Spanish messages."""
    return _git_text(friendly_error_info(kind, stderr, stdout, returncode)[1])


def _operation_diagnostic(
    command: tuple[str, ...],
    *,
    phase: str,
    repository: str,
    kind: str,
    returncode: int | None = None,
    stdout: str = "",
    stderr: str = "",
    started: bool = True,
    timed_out: bool = False,
) -> GitDiagnostic:
    return GitDiagnostic(
        command=command,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        phase=phase,
        parameters={"repository": repository, "operation": kind},
        started=started,
        timed_out=timed_out,
    )


def _operation_failure_result(
    *,
    kind: str,
    repository: str,
    message: str,
    diagnostic: GitDiagnostic,
    failure: GitFailure,
    stdout: str = "",
    stderr: str = "",
    returncode: int | None = None,
) -> GitOperationResult:
    return GitOperationResult(
        kind=kind,
        repository=repository,
        ok=False,
        message=message,
        stdout=stdout,
        stderr=stderr,
        returncode=returncode,
        refresh_comparison=False,
        code=failure.code,
        diagnostic=diagnostic,
        severity=GitSeverity.ERROR,
        parameters=dict(failure.parameters),
        failure=failure,
    )


def run_operation(
    repository: str,
    kind: str,
    *,
    message: str = "",
    timeout: int = DEFAULT_TIMEOUT,
) -> GitOperationResult:
    """Run one of the four supported operations and never a destructive one."""
    if kind not in ("fetch", "pull", "commit", "push"):
        raise ValueError(f"operación Git desconocida: {kind}")
    detected = detect_repository(repository)
    if detected is None:
        diagnostic = _operation_diagnostic(
            ("git", "-C", repository, "rev-parse", "--show-toplevel"),
            phase="detect",
            repository=repository,
            kind=kind,
            started=False,
        )
        failure = GitFailure(
            code="NOT_A_GIT_REPOSITORY",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repository, "phase": "detect"},
        )
        return _operation_failure_result(
            kind=kind,
            repository=repository,
            message="El directorio ya no es un repositorio Git válido.",
            diagnostic=diagnostic,
            failure=failure,
        )
    try:
        args = _operation_args(kind, message)
    except GitError as exc:
        command = ("git", "-C", detected.path, kind)
        diagnostic = exc.diagnostic or _operation_diagnostic(
            command,
            phase="operation",
            repository=detected.path,
            kind=kind,
            started=False,
        )
        failure = GitFailure(
            code="COMMIT_MESSAGE_EMPTY" if kind == "commit" else "GIT_COMMAND_FAILED",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": detected.path, "phase": "operation"},
        )
        return _operation_failure_result(
            kind=kind,
            repository=detected.path,
            message=str(exc),
            diagnostic=diagnostic,
            failure=failure,
            stdout=exc.stdout,
            stderr=exc.stderr,
            returncode=exc.returncode,
        )
    command = tuple([git := _git_executable() or "git", "-C", detected.path, *args])
    if kind == "commit":
        try:
            if not has_staged_changes(detected.path):
                diagnostic = _operation_diagnostic(
                    ("git", "-C", detected.path, "diff", "--cached", "--name-only", "-z"),
                    phase="commit",
                    repository=detected.path,
                    kind=kind,
                )
                failure = GitFailure(
                    code="COMMIT_NOTHING_STAGED",
                    operation=kind,
                    severity=GitSeverity.ERROR,
                    diagnostic=diagnostic,
                    parameters={"repository": detected.path, "phase": "commit"},
                )
                return _operation_failure_result(
                    kind="commit",
                    repository=detected.path,
                    message=(
                        "No hay archivos preparados para el commit. "
                        "Prepare archivos en el índice Git antes de confirmar."
                    ),
                    diagnostic=diagnostic,
                    failure=failure,
                )
        except GitError as exc:
            diagnostic = exc.diagnostic or _operation_diagnostic(
                ("git", "-C", detected.path, "diff", "--cached", "--name-only", "-z"),
                phase="commit",
                repository=detected.path,
                kind="commit",
                started=False,
            )
            failure = classify_git_failure(
                "commit",
                diagnostic,
                repository=detected.path,
            )
            return _operation_failure_result(
                kind="commit",
                repository=detected.path,
                message=str(exc),
                diagnostic=diagnostic,
                failure=failure,
                stdout=exc.stdout,
                stderr=exc.stderr,
                returncode=exc.returncode,
            )
    if git == "git" and _git_executable() is None:
        diagnostic = _operation_diagnostic(
            command,
            phase="operation",
            repository=detected.path,
            kind=kind,
            started=False,
        )
        failure = GitFailure(
            code="GIT_EXECUTABLE_MISSING",
            operation=kind,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": detected.path, "phase": "operation"},
        )
        return _operation_failure_result(
            kind=kind,
            repository=detected.path,
            message="No se encontró el ejecutable Git en el sistema.",
            diagnostic=diagnostic,
            failure=failure,
        )
    try:
        result = _run_sync(
            list(command),
            timeout=timeout,
            env=_environment(no_prompt=True),
        )
    except GitError as exc:
        diagnostic = exc.diagnostic or _operation_diagnostic(
            command,
            phase="operation",
            repository=detected.path,
            kind=kind,
            started=False,
        )
        failure = classify_git_failure(
            kind,
            diagnostic,
            repository=detected.path,
        )
        return _operation_failure_result(
            kind=kind,
            repository=detected.path,
            message=str(exc),
            diagnostic=diagnostic,
            failure=failure,
            stdout=exc.stdout,
            stderr=exc.stderr,
            returncode=exc.returncode,
        )
    diagnostic = _operation_diagnostic(
        command,
        phase="operation",
        repository=detected.path,
        kind=kind,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
    )
    ok = result.returncode == 0
    if ok:
        failure = None
        severity = GitSeverity.INFO
        code = ""
        message_text = {
            "fetch": "Fetch completado.",
            "pull": "Pull completado.",
            "commit": "Commit creado.",
            "push": "Push completado.",
        }[kind]
    else:
        failure = classify_git_failure(
            kind,
            diagnostic,
            repository=detected.path,
        )
        severity = GitSeverity.ERROR
        code = failure.code
        _, message_text = friendly_error_info(
            kind, result.stderr, result.stdout, result.returncode
        )
    return GitOperationResult(
        kind=kind,
        repository=detected.path,
        ok=ok,
        message=message_text,
        code=code,
        stdout=result.stdout,
        stderr=result.stderr,
        returncode=result.returncode,
        refresh_comparison=ok and kind in ("pull", "commit"),
        diagnostic=diagnostic,
        severity=severity,
        parameters=dict(failure.parameters) if failure is not None else {},
        failure=failure,
    )


def git_discard_file(
    repository: str,
    path: str,
    *,
    staged: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
) -> GitOperationResult:
    """Discard one tracked path without touching other files or commits.

    Uses ``git restore`` only. Conflicts, untracked/ignored paths and
    renames are rejected before any write.
    """
    detected = detect_repository(repository)
    if detected is None:
        raise GitError("El directorio ya no es un repositorio Git válido.")
    git = _git_executable()
    if git is None:
        raise GitError("No se encontró el ejecutable Git en el sistema.")
    root = detected.path
    relative = path.replace(os.sep, "/").strip("/")
    absolute = os.path.abspath(os.path.join(root, *relative.split("/")))
    if os.path.commonpath((root, absolute)) != root:
        raise GitError("La ruta queda fuera del repositorio.")

    files = {item.path: item for item in git_status_files(root, timeout=timeout)}
    current = files.get(relative)
    if current is None:
        raise GitError("El archivo ya no está registrado en Git.")
    if current.conflict:
        raise GitError("Conflicto sin resolver: el descarte genérico está bloqueado.")
    if current.untracked:
        raise GitError("Archivo sin seguimiento: no se descarta como cambio de HEAD.")
    if current.ignored:
        raise GitError("Archivo ignorado: no hay cambios de HEAD que descartar.")
    if not (current.staged or current.unstaged):
        raise GitError("El archivo no tiene cambios que descartar.")

    for extra in ([], ["--cached"]):
        result = _run_sync(
            [git, "-C", root, "diff", *extra, "--name-status", "-M", "--", relative],
            timeout=timeout,
            env=_environment(optional_locks=True),
        )
        if result.returncode == 0 and any(
            line.startswith(("R", "C"))
            for line in result.stdout.splitlines()
            if line
        ):
            raise GitError(
                "Renombrado o copiado detectado: el descarte no puede delimitarse con seguridad."
            )

    in_head = _run_sync(
        [git, "-C", root, "cat-file", "-e", f"HEAD:{relative}"],
        timeout=timeout,
        env=_environment(optional_locks=True),
    )
    if in_head.returncode != 0:
        raise GitError("El archivo no existe en HEAD; no se descarta automáticamente.")

    args = [git, "-C", root, "restore", "--source=HEAD", "--worktree"]
    if staged:
        args.append("--staged")
    args.extend(["--", relative])
    command = tuple(args)
    result = _run_sync(list(command), timeout=timeout, env=_environment())
    diagnostic = _operation_diagnostic(
        command,
        phase="discard",
        repository=root,
        kind="discard",
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
    )
    if result.returncode != 0:
        failure = classify_git_failure(
            "discard", diagnostic, repository=root
        )
        raise GitError(
            friendly_error("discard", result.stderr, result.stdout, result.returncode),
            command=command,
            stdout=result.stdout,
            stderr=result.stderr,
            returncode=result.returncode,
            code=failure.code,
            diagnostic=diagnostic,
        )
    return GitOperationResult(
        kind="discard",
        repository=root,
        ok=True,
        message="Cambios de Git descartados.",
        stdout=result.stdout,
        stderr=result.stderr,
        returncode=result.returncode,
        refresh_comparison=True,
        diagnostic=diagnostic,
        severity=GitSeverity.INFO,
    )
