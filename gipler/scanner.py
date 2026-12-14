"""Fase 1 — Scanner (Fase 1 del encargo, §5.1/§9 de la spec).

Recorre un árbol sin modificarlo y, para repos Git, deduce el estado Git
con comandos de solo lectura (git ls-files / git diff --name-only /
git check-ignore). Nunca ejecuta git add, commit, push ni checkout.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass, field, replace
from typing import Mapping

from .git_contracts import GitDiagnostic, GitFailure, GitQueryResult, GitSeverity

GIT_OUTPUT_MALFORMED = "GIT_OUTPUT_MALFORMED"

GIT_READONLY = [
    ["ls-files", "-z"],
    ["diff", "--name-only", "-z"],
    ["diff", "--cached", "--name-only", "-z"],
    ["check-ignore", "-z", "--stdin"],
]


@dataclass
class Entry:
    path: str  # relativa, posix
    exists: bool = True
    ftype: str = "file"  # file | symlink | dir
    size: int = 0
    mtime: float = 0.0
    sha256: str = ""
    mode: int = 0  # permisos ordinarios (st_mode & 0o777)
    link_target: str = ""  # solo si es symlink
    link_is_dir: bool = False  # symlink que apunta a un directorio
    git_state: str = ""  # tracked_clean | tracked_modified | untracked | ignored
    # Desglose de tracked_modified (independiente de git_state):
    git_change: str = ""  # "" | contenido | permisos | contenido+permisos
    git_stage: str = ""   # "" | staged | unstaged | staged+unstaged

    @property
    def executable(self) -> bool:
        return bool(self.mode & 0o111)

    @property
    def is_symlink(self) -> bool:
        return self.ftype == "symlink"


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _query_failure(
    command: tuple[str, ...],
    *,
    code: str,
    phase: str,
    repository: str,
    stdout: str = "",
    stderr: str = "",
    returncode: int | None = None,
    started: bool = True,
    timed_out: bool = False,
) -> GitQueryResult[str]:
    diagnostic = GitDiagnostic(
        command=command,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        phase=phase,
        parameters={"repository": repository, "phase": phase},
        started=started,
        timed_out=timed_out,
    )
    failure = GitFailure(
        code=code,
        operation="scanner",
        severity=GitSeverity.ERROR,
        diagnostic=diagnostic,
        parameters={"repository": repository, "phase": phase},
    )
    return GitQueryResult(
        value=None,
        diagnostic=diagnostic,
        complete=False,
        failure=failure,
    )


def _git_query(
    repo: str,
    args: list[str],
    *,
    stdin: str = "",
    phase: str = "scanner",
    timeout: int = 120,
    valid_returncodes: tuple[int, ...] = (0,),
) -> GitQueryResult[str]:
    """Run one read-only Git command and retain its full diagnostic."""
    command = ("git", "-C", repo, *args)
    try:
        result = subprocess.run(
            list(command),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return _query_failure(
            command,
            code="GIT_EXECUTABLE_MISSING",
            phase=phase,
            repository=repo,
            started=False,
        )
    except subprocess.TimeoutExpired:
        return _query_failure(
            command,
            code="GIT_TIMEOUT",
            phase=phase,
            repository=repo,
            started=True,
            timed_out=True,
        )
    except UnicodeDecodeError:
        return _query_failure(
            command,
            code=GIT_OUTPUT_MALFORMED,
            phase="parse",
            repository=repo,
            started=True,
        )
    except OSError:
        return _query_failure(
            command,
            code="GIT_COMMAND_FAILED",
            phase=phase,
            repository=repo,
            started=False,
        )
    diagnostic = GitDiagnostic(
        command=command,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        phase=phase,
        parameters={"repository": repo, "phase": phase},
    )
    if result.returncode not in valid_returncodes:
        failure = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="scanner",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repo, "phase": phase},
        )
        return GitQueryResult(
            value=None,
            diagnostic=diagnostic,
            complete=False,
            failure=failure,
        )
    return GitQueryResult(value=result.stdout, diagnostic=diagnostic)


def _raise_query_error(result: GitQueryResult[object]) -> None:
    """Raise the existing GitError without inventing a second error hierarchy."""
    from .git_integration import GitError

    failure = result.failure
    diagnostic = result.diagnostic
    raise GitError(
        "No se pudo consultar Git.",
        command=tuple(diagnostic.command),
        stdout=diagnostic.stdout,
        stderr=diagnostic.stderr,
        returncode=diagnostic.returncode,
        code=failure.code if failure is not None else "GIT_COMMAND_FAILED",
        diagnostic=diagnostic,
    )


def _git_text(repo: str, args: list[str], stdin: str = "") -> str:
    """Legacy private text helper; never returns an empty result on failure."""
    result = _git_query(repo, args, stdin=stdin)
    if not result.ok:
        _raise_query_error(result)
    return result.value or ""


def _git_lines_observed(
    repo: str,
    args: list[str],
    stdin: str = "",
    *,
    phase: str = "scanner",
    valid_returncodes: tuple[int, ...] = (0,),
) -> GitQueryResult[frozenset[str]]:
    query = _git_query(
        repo,
        args,
        stdin=stdin,
        phase=phase,
        valid_returncodes=valid_returncodes,
    )
    if not query.ok:
        return GitQueryResult(
            value=None,
            diagnostic=query.diagnostic,
            complete=False,
            failure=query.failure,
            warnings=query.warnings,
        )
    return GitQueryResult(
        value=frozenset(part for part in (query.value or "").split("\0") if part),
        diagnostic=query.diagnostic,
    )


def _merge_set_queries(
    first: GitQueryResult[frozenset[str]],
    second: GitQueryResult[frozenset[str]],
) -> GitQueryResult[frozenset[str]]:
    if first.ok and second.ok:
        return GitQueryResult(
            value=(first.value or frozenset()) | (second.value or frozenset()),
            diagnostic=first.diagnostic,
        )
    values = [item.value for item in (first, second) if item.value is not None]
    value = frozenset().union(*values) if values else None
    failures = [item.failure for item in (first, second) if item.failure is not None]
    primary = failures[0] if failures else None
    return GitQueryResult(
        value=value,
        diagnostic=(primary.diagnostic if primary is not None else first.diagnostic),
        complete=False,
        failure=primary,
        warnings=tuple(failures[1:]),
    )


def git_sets_observed(repo: str) -> dict[str, GitQueryResult[frozenset[str]]]:
    """Observe the four Git sets without turning failures into empty sets."""
    tracked = _merge_set_queries(
        _git_lines_observed(repo, ["ls-files", "--cached", "-z"], phase="tracked"),
        _git_lines_observed(
            repo, ["ls-files", "--cached", "-z", "--others"], phase="tracked"
        ),
    )
    modified = _merge_set_queries(
        _git_lines_observed(repo, ["diff", "--name-only", "-z"], phase="modified"),
        _git_lines_observed(
            repo, ["diff", "--cached", "--name-only", "-z"], phase="modified"
        ),
    )
    untracked = _git_lines_observed(
        repo,
        ["ls-files", "--others", "--exclude-standard", "-z"],
        phase="untracked",
    )
    ignored = _git_lines_observed(
        repo,
        ["ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
        phase="ignored",
    )
    return {
        "tracked": tracked,
        "modified": modified,
        "untracked": untracked,
        "ignored": ignored,
    }


def git_sets(repo: str) -> dict[str, set[str]]:
    """Compatibility wrapper: success only; failure raises GitError."""
    observed = git_sets_observed(repo)
    for query in observed.values():
        if not query.ok:
            _raise_query_error(query)
    return {
        key: set(query.value or frozenset())
        for key, query in observed.items()
    }


def git_ignored_paths_observed(
    repo: str, paths: list[str]
) -> GitQueryResult[frozenset[str]]:
    if not paths:
        command = ("git", "-C", repo, "check-ignore", "-z", "--stdin")
        diagnostic = GitDiagnostic(
            command=command,
            phase="ignored",
            started=False,
            parameters={"repository": repo, "phase": "ignored"},
        )
        return GitQueryResult(value=frozenset(), diagnostic=diagnostic)
    # `git check-ignore` exits 1 when there are no matches. That is a valid
    # empty observation, not a command failure.
    return _git_lines_observed(
        repo,
        ["check-ignore", "-z", "--stdin"],
        "\0".join(paths),
        phase="ignored",
        valid_returncodes=(0, 1),
    )


def git_ignored_paths(repo: str, paths: list[str]) -> set[str]:
    """Compatibility wrapper: success only; failure raises GitError."""
    result = git_ignored_paths_observed(repo, paths)
    if not result.ok:
        _raise_query_error(result)
    return set(result.value or frozenset())


def _parse_raw(output: str) -> tuple[dict[str, tuple[str, str, str, str]], bool]:
    parsed: dict[str, tuple[str, str, str, str]] = {}
    malformed = False
    for line in output.splitlines():
        if not line:
            continue
        if "\t" not in line:
            malformed = True
            continue
        meta, path = line.split("\t", 1)
        parts = meta.split()
        if len(parts) < 5 or not parts[0].startswith(":"):
            malformed = True
            continue
        if parts[4][:1] in ("R", "C"):
            continue
        parsed[path] = (parts[0][1:], parts[1], parts[2], parts[3])
    return parsed, malformed


def _git_raw_observed(
    repo: str, args: list[str], *, phase: str
) -> GitQueryResult[dict[str, tuple[str, str, str, str]]]:
    query = _git_query(repo, args, phase=phase)
    if not query.ok:
        return GitQueryResult(
            value=None,
            diagnostic=query.diagnostic,
            complete=False,
            failure=query.failure,
            warnings=query.warnings,
        )
    parsed, malformed = _parse_raw(query.value or "")
    if malformed:
        diagnostic = replace(query.diagnostic, phase="parse")
        failure = GitFailure(
            code=GIT_OUTPUT_MALFORMED,
            operation="scanner",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repo, "phase": "parse"},
        )
        return GitQueryResult(
            value=parsed,
            diagnostic=diagnostic,
            complete=False,
            failure=failure,
        )
    return GitQueryResult(value=parsed, diagnostic=query.diagnostic)


def _git_raw(repo: str, args: list[str]) -> dict[str, tuple[str, str, str, str]]:
    """Compatibility wrapper: success only; failure raises GitError."""
    result = _git_raw_observed(repo, args, phase="raw")
    if not result.ok:
        _raise_query_error(result)
    return result.value or {}


def _parse_numstat(output: str) -> tuple[dict[str, tuple[str, str]], bool]:
    parsed: dict[str, tuple[str, str]] = {}
    malformed = False
    for line in output.splitlines():
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            malformed = True
            continue
        path = parts[2]
        if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
            path = path[1:-1]
        parsed[path] = (parts[0], parts[1])
    return parsed, malformed


def _git_numstat_observed(
    repo: str, args: list[str], *, phase: str
) -> GitQueryResult[dict[str, tuple[str, str]]]:
    query = _git_query(repo, args, phase=phase)
    if not query.ok:
        return GitQueryResult(
            value=None,
            diagnostic=query.diagnostic,
            complete=False,
            failure=query.failure,
            warnings=query.warnings,
        )
    parsed, malformed = _parse_numstat(query.value or "")
    if malformed:
        diagnostic = replace(query.diagnostic, phase="parse")
        failure = GitFailure(
            code=GIT_OUTPUT_MALFORMED,
            operation="scanner",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": repo, "phase": "parse"},
        )
        return GitQueryResult(
            value=parsed,
            diagnostic=diagnostic,
            complete=False,
            failure=failure,
        )
    return GitQueryResult(value=parsed, diagnostic=query.diagnostic)


def _git_numstat(repo: str, args: list[str]) -> dict[str, tuple[str, str]]:
    """Compatibility wrapper: success only; failure raises GitError."""
    result = _git_numstat_observed(repo, args, phase="numstat")
    if not result.ok:
        _raise_query_error(result)
    return result.value or {}


def _is_content(a: str, b: str) -> bool:
    """numstat: `0 0` = solo cambio de modo; `- -` = binario con contenido."""
    if a == "-" or b == "-":
        return True
    return not (a == "0" and b == "0")


def git_change_details_observed(
    repo: str,
) -> GitQueryResult[dict[str, tuple[str, str]]]:
    raw_unstaged = _git_raw_observed(repo, ["diff", "--raw"], phase="diff_raw")
    numstat = _git_numstat_observed(
        repo, ["diff", "--numstat"], phase="diff_numstat"
    )
    raw_staged = _git_raw_observed(
        repo, ["diff", "--cached", "--raw"], phase="diff_cached_raw"
    )
    unstaged: dict[str, list[bool]] = {}
    staged: dict[str, list[bool]] = {}
    for path, (oldm, newm, _, _) in (raw_unstaged.value or {}).items():
        slot = unstaged.setdefault(path, [False, False])
        if oldm != "000000" and newm != "000000" and oldm != newm:
            slot[1] = True
    for path, (a, b) in (numstat.value or {}).items():
        if _is_content(a, b):
            unstaged.setdefault(path, [False, False])[0] = True
    for path, (oldm, newm, olds, news) in (raw_staged.value or {}).items():
        slot = staged.setdefault(path, [False, False])
        if olds == "0000000" or news == "0000000":
            slot[0] = True
        elif olds != news:
            slot[0] = True
        if oldm != "000000" and newm != "000000" and oldm != newm:
            slot[1] = True

    details: dict[str, tuple[str, str]] = {}
    for path in set(unstaged) | set(staged):
        u = unstaged.get(path, [False, False])
        s = staged.get(path, [False, False])
        content, mode = u[0] or s[0], u[1] or s[1]
        if not content and not mode:
            continue
        change = (
            "contenido+permisos" if content and mode
            else "contenido" if content
            else "permisos"
        )
        has_u, has_s = any(u), any(s)
        stage = "staged+unstaged" if has_u and has_s else "unstaged" if has_u else "staged"
        details[path] = (change, stage)

    queries = (raw_unstaged, numstat, raw_staged)
    failures = [query.failure for query in queries if query.failure is not None]
    if failures:
        has_data = any(query.value is not None for query in queries)
        return GitQueryResult(
            value=details if has_data else None,
            diagnostic=failures[0].diagnostic or raw_unstaged.diagnostic,
            complete=False,
            failure=failures[0],
            warnings=tuple(failures[1:]),
        )
    return GitQueryResult(value=details, diagnostic=raw_unstaged.diagnostic)


def git_change_details(repo: str) -> dict[str, tuple[str, str]]:
    """Compatibility wrapper: success only; failure raises GitError."""
    result = git_change_details_observed(repo)
    if not result.ok:
        _raise_query_error(result)
    return result.value or {}


def _scan_physical(root: str) -> dict[str, Entry]:
    entries: dict[str, Entry] = {}
    root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        symlink_dirs = [
            name
            for name in dirnames
            if os.path.islink(os.path.join(dirpath, name))
        ]
        for name in sorted(filenames) + symlink_dirs:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            st = os.lstat(full)
            e = Entry(path=rel)
            if os.path.islink(full):
                e.ftype = "symlink"
                e.link_target = os.readlink(full)
                e.link_is_dir = name in symlink_dirs
                e.sha256 = hashlib.sha256(
                    ("symlink:" + e.link_target).encode()
                ).hexdigest()
            else:
                e.ftype = "file"
            e.size = st.st_size
            e.mtime = st.st_mtime
            e.mode = st.st_mode & 0o777
            if e.ftype == "file":
                try:
                    e.sha256 = _sha256_file(full)
                except OSError:
                    e.sha256 = ""
            entries[rel] = e
    return entries


@dataclass(frozen=True)
class GitScanObservation:
    sets: Mapping[str, GitQueryResult[frozenset[str]]]
    changes: GitQueryResult[dict[str, tuple[str, str]]]


@dataclass(frozen=True)
class GitScanResult:
    entries: Mapping[str, Entry]
    git: GitScanObservation | None = None
    complete: bool = True
    failure: GitFailure | None = None
    warnings: tuple[GitFailure, ...] = ()

    @property
    def ok(self) -> bool:
        return self.complete and self.failure is None

    @property
    def partial(self) -> bool:
        return not self.complete


def _apply_git_state(
    entries: dict[str, Entry],
    sets: Mapping[str, GitQueryResult[frozenset[str]]],
    changes: dict[str, tuple[str, str]] | None,
) -> None:
    tracked = sets["tracked"].value or frozenset()
    modified = sets["modified"].value or frozenset()
    untracked = sets["untracked"].value or frozenset()
    ignored = sets["ignored"].value or frozenset()
    all_paths = set(entries) | set(tracked)
    for p in sorted(all_paths - set(entries)):
        entries[p] = Entry(path=p, exists=False, ftype="file")
    for p, entry in entries.items():
        if p in ignored:
            entry.git_state = "ignored"
        elif p in untracked:
            entry.git_state = "untracked"
        elif p in tracked:
            entry.git_state = "tracked_modified" if p in modified else "tracked_clean"
        else:
            entry.git_state = "untracked"
        if changes is not None and p in changes:
            entry.git_change, entry.git_stage = changes[p]


def scan_tree_observed(root: str, *, git: bool = False) -> GitScanResult:
    """Scan physical entries and keep Git observation completeness explicit."""
    entries = _scan_physical(root)
    if not git:
        return GitScanResult(entries=entries)
    sets = git_sets_observed(root)
    changes = git_change_details_observed(root)
    queries = [*sets.values(), changes]
    failures = [query.failure for query in queries if query.failure is not None]
    sets_complete = all(query.ok for query in sets.values())
    changes_complete = changes.ok
    complete = sets_complete and changes_complete
    if sets_complete:
        _apply_git_state(
            entries,
            sets,
            changes.value if changes_complete else None,
        )
    failure = failures[0] if failures else None
    warnings = tuple(failures[1:])
    return GitScanResult(
        entries=entries,
        git=GitScanObservation(sets=sets, changes=changes),
        complete=complete,
        failure=failure,
        warnings=warnings,
    )


def scan_tree(root: str, git: bool = False) -> dict[str, Entry]:
    """Legacy scanner API: complete success only, otherwise structured GitError."""
    result = scan_tree_observed(root, git=git)
    if git and not result.complete:
        failure = result.failure
        diagnostic = (
            failure.diagnostic
            if failure is not None and failure.diagnostic is not None
            else GitDiagnostic(
                command=("git", "-C", root),
                phase="scanner",
                started=False,
                parameters={"repository": root, "phase": "scanner"},
            )
        )
        from .git_integration import GitError

        raise GitError(
            "No se pudo completar la observación Git del árbol.",
            command=tuple(diagnostic.command),
            stdout=diagnostic.stdout,
            stderr=diagnostic.stderr,
            returncode=diagnostic.returncode,
            code=failure.code if failure is not None else "GIT_COMMAND_FAILED",
            diagnostic=diagnostic,
        )
    return dict(result.entries)


def git_state_for_absent(repo: str, path: str) -> str:
    """Estado B de una ruta ausente en el repo: ignored si coincide con
    .gitignore, untracked en caso contrario. Un fallo no se convierte en
    untracked: se propaga como GitError."""
    return "ignored" if path in git_ignored_paths(repo, [path]) else "untracked"


def git_states_for_absent(repo: str, paths: list[str]) -> dict[str, str]:
    ignored = git_ignored_paths(repo, paths)
    return {p: ("ignored" if p in ignored else "untracked") for p in paths}


def symlink_scope(dev_root: str, rel: str, entry: Entry) -> str:
    """'internal' si el destino resuelto queda dentro de dev_root, 'external'
    si sale, 'none' si no es symlink (spec §7.8)."""
    if not entry.is_symlink:
        return "none"
    dev_root = os.path.abspath(dev_root)
    resolved = os.path.normpath(os.path.join(dev_root, os.path.dirname(rel), entry.link_target))
    if resolved == dev_root or resolved.startswith(dev_root + os.sep):
        return "internal"
    return "external"
