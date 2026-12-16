"""Compact Git controls for a single physical reference header.

The widget is reusable by both profile reference tabs and the main comparison
page.  All Git commands run in a QProcess; the Qt event loop is never blocked.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import replace

from PySide6.QtCore import QCoreApplication, QEvent, QProcess, QProcessEnvironment, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gipler.gui import icons
from gipler.gui.styles import make_context_icon_button, make_context_label
from gipler.gui.ssh_support import configure_askpass

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)
from gipler.git_presentation import (
    GitPresentation,
    present_git_observation,
    present_git_operation,
)
from gipler.git_integration import (
    AUTHENTICATION_ERROR_CODES,
    DEFAULT_TIMEOUT,
    DETECT_TIMEOUT,
    STATUS_TIMEOUT,
    GitOperationResult,
    classify_git_failure,
    friendly_error,
    friendly_error_info,
    parse_remotes,
    parse_status,
    parse_status_files,
)


def _git_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Git", source)


class ElidedLabel(QLabel):
    """QLabel that paints an ellipsis without losing its full text."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str, tooltip: str | None = None) -> None:  # type: ignore[override]
        self._full_text = str(text or "")
        super().setText(self._full_text)
        self.setToolTip(self._full_text if tooltip is None else tooltip)
        self.update()

    def full_text(self) -> str:
        return self._full_text

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def sizeHint(self) -> QSize:  # type: ignore[override]
        hint = super().sizeHint()
        return QSize(0, hint.height())

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        metrics = self.fontMetrics()
        available = max(0, self.width() - 2)
        text = metrics.elidedText(self._full_text, Qt.ElideRight, available)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(
            self.rect(),
            int(self.alignment() | Qt.AlignVCenter),
            text,
        )


class GitProcessController(QProcess):
    """Run Git commands asynchronously and report plain results."""

    status_ready = Signal(object)  # GitStatus | None
    snapshot_ready = Signal(object, object, str)  # GitStatus, files, error
    observation_ready = Signal(object)  # GitObservationResult
    operation_finished = Signal(object)  # GitOperationResult
    busy_changed = Signal(bool)

    def __init__(self, repository: str, parent=None):
        super().__init__(parent)
        self.repository = repository
        self._purpose = ""
        self._kind = ""
        self._message = ""
        self._timed_out = False
        self._timeout = DEFAULT_TIMEOUT
        self._pending_status = None
        self._pending_status_output = ""
        self._pending_status_diagnostic: GitDiagnostic | None = None
        self._pending_tracked: tuple[str, ...] = ()
        self._pending_untracked: tuple[str, ...] = ()
        self._pending_ignored: tuple[str, ...] = ()
        self._pending_paths: tuple[str, ...] = ()
        self._last_command: tuple[str, ...] = ()
        self._refresh_pending = False
        self._pipeline_active = False
        self._closing = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self.finished.connect(self._on_finished)
        self.errorOccurred.connect(self._on_error)
        self.setProcessChannelMode(QProcess.SeparateChannels)

    @property
    def last_command(self) -> tuple[str, ...]:
        return self._last_command

    @property
    def busy(self) -> bool:
        return self._pipeline_active or self.state() != QProcess.NotRunning

    @property
    def status_in_progress(self) -> bool:
        return self.busy and self._purpose in (
            "detect",
            "status",
            "files_tracked",
            "files_untracked",
            "files_ignored",
            "remotes",
        )

    @property
    def operation_in_progress(self) -> bool:
        return self.busy and self._purpose in ("operation", "check_staged")

    def set_repository(self, repository: str) -> None:
        if repository == self.repository:
            return
        self.shutdown()
        self.repository = repository
        self._pending_status = None

    def refresh_status(self) -> None:
        if self.busy:
            self._refresh_pending = True
            return
        self._refresh_pending = False
        self._reset_snapshot()
        self._start(
            "detect",
            ["rev-parse", "--show-toplevel"],
            timeout=DETECT_TIMEOUT,
            optional_locks=True,
        )

    def fetch(self) -> None:
        self._start_operation("fetch", ["fetch"])

    def pull(self) -> None:
        self._start_operation("pull", ["pull", "--ff-only"])

    def push(self) -> None:
        self._start_operation("push", ["push"])

    def stage_paths(self, paths: list[str] | tuple[str, ...]) -> None:
        clean = tuple(str(path) for path in paths or () if str(path))
        if not clean:
            self.operation_finished.emit(
                GitOperationResult(
                    kind="stage",
                    repository=self.repository,
                    ok=False,
                    message="No hay archivos seleccionados para preparar.",
                )
            )
            return
        if self.busy:
            self.operation_finished.emit(
                GitOperationResult(
                    kind="stage",
                    repository=self.repository,
                    ok=False,
                    message="Hay una operación Git en curso. Espere a que termine.",
                )
            )
            return
        self._pending_paths = clean
        self._start(
            "stage_check_unmerged",
            ["ls-files", "-u", "-z"],
            kind="stage",
            timeout=STATUS_TIMEOUT,
            optional_locks=True,
            no_prompt=True,
        )

    def unstage_paths(self, paths: list[str] | tuple[str, ...]) -> None:
        clean = tuple(str(path) for path in paths or () if str(path))
        if not clean:
            self.operation_finished.emit(
                GitOperationResult(
                    kind="unstage",
                    repository=self.repository,
                    ok=False,
                    message="No hay archivos seleccionados para retirar del staging.",
                )
            )
            return
        if self.busy:
            self.operation_finished.emit(
                GitOperationResult(
                    kind="unstage",
                    repository=self.repository,
                    ok=False,
                    message="Hay una operación Git en curso. Espere a que termine.",
                )
            )
            return
        self._pending_paths = clean
        self._start(
            "unstage",
            ["--literal-pathspecs", "restore", "--staged", "--", *clean],
            kind="unstage",
            timeout=DEFAULT_TIMEOUT,
            no_prompt=True,
        )

    def commit(self, message: str) -> None:
        clean = (message or "").strip()
        if not clean:
            self.operation_finished.emit(
                GitOperationResult(
                    kind="commit",
                    repository=self.repository,
                    ok=False,
                    message="El mensaje del commit no puede estar vacío.",
                )
            )
            return
        if self.busy:
            self.operation_finished.emit(
                GitOperationResult(
                    kind="commit",
                    repository=self.repository,
                    ok=False,
                    message="Hay una operación Git en curso. Espere a que termine.",
                )
            )
            return
        self._start(
            "check_staged",
            ["diff", "--cached", "--name-only", "-z"],
            kind="commit",
            message=clean,
            timeout=STATUS_TIMEOUT,
            optional_locks=True,
        )

    def shutdown(self) -> None:
        self._timer.stop()
        self._closing = True
        try:
            if self.state() != QProcess.NotRunning:
                self.kill()
                self.waitForFinished(1000)
        finally:
            self._purpose = ""
            self._kind = ""
            self._message = ""
            self._timed_out = False
            self._pending_paths: tuple[str, ...] = ()
            self._refresh_pending = False
            self._pipeline_active = False
            self._reset_snapshot()

    def _start_operation(self, kind: str, args: list[str]) -> None:
        if self.busy:
            self.operation_finished.emit(
                GitOperationResult(
                    kind=kind,
                    repository=self.repository,
                    ok=False,
                    message="Hay una operación Git en curso. Espere a que termine.",
                )
            )
            return
        self._start("operation", args, kind=kind, timeout=DEFAULT_TIMEOUT, no_prompt=True)

    def _start(
        self,
        purpose: str,
        args: list[str],
        *,
        kind: str = "",
        message: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        optional_locks: bool = False,
        no_prompt: bool = False,
    ) -> None:
        git = shutil.which("git")
        if git is None:
            self._refresh_pending = False
            self._emit_unavailable(purpose, kind)
            self._refresh_pending = False
            self._finish_chain()
            return
        was_active = self._pipeline_active
        self._last_command = tuple([git, "-C", self.repository, *args])
        self._closing = False
        self._purpose = purpose
        self._kind = kind
        self._message = message
        self._timed_out = False
        self._timeout = timeout
        self._pipeline_active = True
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LC_ALL", "C")
        if optional_locks:
            env.insert("GIT_OPTIONAL_LOCKS", "0")
        if no_prompt:
            env.insert("GIT_TERMINAL_PROMPT", "0")
            ssh_env = configure_askpass(dict(os.environ))
            for key in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE"):
                if ssh_env.get(key):
                    env.insert(key, ssh_env[key])
        self.setProcessEnvironment(env)
        self.setProgram(git)
        self.setArguments(["-C", self.repository, *args])
        self._timer.start(timeout * 1000)
        self.start()
        if not was_active:
            self.busy_changed.emit(True)

    def _reset_snapshot(self) -> None:
        self._pending_status = None
        self._pending_status_output = ""
        self._pending_status_diagnostic = None
        self._pending_tracked = ()
        self._pending_untracked = ()
        self._pending_ignored = ()

    def _finish_chain(self) -> None:
        if not self._closing and self._refresh_pending:
            self._refresh_pending = False
            self._reset_snapshot()
            self._start(
                "detect",
                ["rev-parse", "--show-toplevel"],
                timeout=DETECT_TIMEOUT,
                optional_locks=True,
            )
            return
        was_active = self._pipeline_active
        self._pipeline_active = False
        if was_active:
            self.busy_changed.emit(False)

    def _complete_snapshot(
        self,
        status,
        files,
        error: str = "",
        *,
        observation: GitObservationResult | None = None,
        legacy_status=None,
        legacy_files=None,
    ) -> None:
        self._reset_snapshot()
        if observation is None:
            observation = GitObservationResult(
                repository=self.repository,
                status=status,
                files=tuple(files or ()),
                severity=GitSeverity.INFO,
                complete=True,
            )
        old_status = status if legacy_status is None else legacy_status
        old_files = files if legacy_files is None else legacy_files
        self.status_ready.emit(old_status)
        self.snapshot_ready.emit(old_status, old_files, error)
        self.observation_ready.emit(observation)

    def _fail_snapshot(
        self,
        error: str,
        *,
        code: str = "GIT_COMMAND_FAILED",
        diagnostic: GitDiagnostic | None = None,
        status=None,
        files=(),
        complete: bool = False,
        operation: str = "status",
        legacy_status=None,
        legacy_files=None,
    ) -> None:
        if diagnostic is None:
            diagnostic = GitDiagnostic(
                command=self._last_command,
                phase=operation,
                started=False,
                parameters={"repository": self.repository, "phase": operation},
            )
        failure = GitFailure(
            code=code,
            operation=operation,
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"repository": self.repository, "phase": operation},
        )
        observation = GitObservationResult(
            repository=self.repository,
            status=status,
            files=tuple(files or ()),
            failure=failure,
            diagnostic=diagnostic,
            severity=GitSeverity.ERROR,
            complete=complete,
        )
        self._complete_snapshot(
            None,
            None,
            error,
            observation=observation,
            legacy_status=legacy_status,
            legacy_files=legacy_files,
        )
        self._refresh_pending = False

    def _diagnostic(
        self,
        purpose: str,
        exit_code: int,
        stdout: str,
        stderr: str,
        *,
        started: bool = True,
        timed_out: bool = False,
    ) -> GitDiagnostic:
        return GitDiagnostic(
            command=self._last_command,
            returncode=exit_code if started else None,
            stdout=stdout,
            stderr=stderr,
            phase=purpose,
            parameters={"repository": self.repository, "phase": purpose},
            started=started,
            timed_out=timed_out,
        )

    @staticmethod
    def _split_paths(output: str) -> tuple[str, ...]:
        return tuple(part for part in output.split("\0") if part)

    def _emit_unavailable(self, purpose: str, kind: str) -> None:
        message = "No se encontró el ejecutable Git en el sistema."
        if purpose in (
            "detect",
            "status",
            "files_tracked",
            "files_untracked",
            "files_ignored",
            "remotes",
        ):
            diagnostic = GitDiagnostic(
                command=self._last_command,
                phase=purpose,
                started=False,
                parameters={"repository": self.repository, "phase": purpose},
            )
            self._fail_snapshot(
                message,
                code="GIT_EXECUTABLE_MISSING",
                diagnostic=diagnostic,
                operation=purpose,
            )
        else:
            if purpose in (
                "stage",
                "stage_check_unmerged",
                "stage_recheck_unmerged",
            ):
                kind = "stage"
                self._pending_paths = ()
            elif purpose == "unstage":
                kind = "unstage"
                self._pending_paths = ()
            diagnostic = GitDiagnostic(
                command=self._last_command,
                phase=purpose,
                started=False,
                parameters={"repository": self.repository, "operation": kind or "git"},
            )
            failure = GitFailure(
                code="GIT_EXECUTABLE_MISSING",
                operation=kind or "git",
                severity=GitSeverity.ERROR,
                diagnostic=diagnostic,
                parameters={"repository": self.repository, "phase": purpose},
            )
            self.operation_finished.emit(
                GitOperationResult(
                    kind=kind or "git",
                    repository=self.repository,
                    ok=False,
                    message=message,
                    code=failure.code,
                    diagnostic=diagnostic,
                    severity=GitSeverity.ERROR,
                    parameters=dict(failure.parameters),
                    failure=failure,
                )
            )

    def _on_finished(self, exit_code: int, _exit_status) -> None:
        self._timer.stop()
        if self._closing:
            was_active = self._pipeline_active
            self._purpose = ""
            self._kind = ""
            self._message = ""
            self._timed_out = False
            self._pipeline_active = False
            self._reset_snapshot()
            if was_active:
                self.busy_changed.emit(False)
            return
        stdout = os.fsdecode(bytes(self.readAllStandardOutput()))
        stderr = bytes(self.readAllStandardError()).decode("utf-8", "replace")
        timed_out = self._timed_out
        purpose, kind, message = self._purpose, self._kind, self._message
        self._purpose = ""
        self._kind = ""
        self._message = ""
        self._timed_out = False

        if timed_out:
            self._emit_timeout(purpose, kind)
            self._finish_chain()
            return
        if purpose == "detect":
            if exit_code == 0 and self._is_top_level(stdout):
                self._start(
                    "status",
                    [
                        "status",
                        "--porcelain=v2",
                        "--branch",
                        "--untracked-files=normal",
                        "-z",
                    ],
                    timeout=STATUS_TIMEOUT,
                    optional_locks=True,
                )
            else:
                diagnostic = self._diagnostic("detect", exit_code, stdout, stderr)
                if exit_code != 0:
                    failure = classify_git_failure(
                        "status", diagnostic, repository=self.repository
                    )
                    error = friendly_error("status", stderr, stdout, exit_code)
                    code = failure.code
                else:
                    error = ""
                    code = "NOT_A_GIT_REPOSITORY"
                self._fail_snapshot(
                    error,
                    code=code,
                    diagnostic=diagnostic,
                    operation="detect",
                )
                self._finish_chain()
            return
        if purpose == "status":
            diagnostic = self._diagnostic("status", exit_code, stdout, stderr)
            if exit_code != 0:
                failure = classify_git_failure(
                    "status", diagnostic, repository=self.repository
                )
                self._fail_snapshot(
                    friendly_error("status", stderr, stdout, exit_code),
                    code=failure.code,
                    diagnostic=diagnostic,
                    operation="status",
                )
                self._finish_chain()
                return
            self._pending_status = parse_status(self.repository, stdout)
            self._pending_status_output = stdout
            self._pending_status_diagnostic = diagnostic
            self._start(
                "files_tracked",
                ["ls-files", "-z"],
                timeout=STATUS_TIMEOUT,
                optional_locks=True,
            )
            return
        if purpose == "files_tracked":
            if exit_code != 0:
                diagnostic = self._diagnostic("files_tracked", exit_code, stdout, stderr)
                self._fail_snapshot(
                    friendly_error("status", stderr, stdout, exit_code),
                    code="GIT_COMMAND_FAILED",
                    diagnostic=diagnostic,
                    status=self._pending_status,
                    operation="files_tracked",
                )
                self._finish_chain()
                return
            self._pending_tracked = self._split_paths(stdout)
            self._start(
                "files_untracked",
                ["ls-files", "--others", "--exclude-standard", "-z"],
                timeout=STATUS_TIMEOUT,
                optional_locks=True,
            )
            return
        if purpose == "files_untracked":
            if exit_code != 0:
                diagnostic = self._diagnostic("files_untracked", exit_code, stdout, stderr)
                self._fail_snapshot(
                    friendly_error("status", stderr, stdout, exit_code),
                    code="GIT_COMMAND_FAILED",
                    diagnostic=diagnostic,
                    status=self._pending_status,
                    operation="files_untracked",
                )
                self._finish_chain()
                return
            self._pending_untracked = self._split_paths(stdout)
            self._start(
                "files_ignored",
                [
                    "ls-files",
                    "--others",
                    "--ignored",
                    "--exclude-standard",
                    "-z",
                ],
                timeout=STATUS_TIMEOUT,
                optional_locks=True,
            )
            return
        if purpose == "files_ignored":
            if exit_code != 0:
                diagnostic = self._diagnostic("files_ignored", exit_code, stdout, stderr)
                self._fail_snapshot(
                    friendly_error("status", stderr, stdout, exit_code),
                    code="GIT_COMMAND_FAILED",
                    diagnostic=diagnostic,
                    status=self._pending_status,
                    operation="files_ignored",
                )
                self._finish_chain()
                return
            self._pending_ignored = self._split_paths(stdout)
            self._start(
                "remotes",
                ["remote", "-v"],
                timeout=STATUS_TIMEOUT,
                optional_locks=True,
            )
            return
        if purpose == "remotes":
            pending = self._pending_status
            diagnostic = self._diagnostic("remotes", exit_code, stdout, stderr)
            if pending is None:
                self._fail_snapshot(
                    "",
                    code="GIT_COMMAND_FAILED",
                    diagnostic=diagnostic,
                    operation="remotes",
                )
                self._finish_chain()
                return
            remote_failed = exit_code != 0
            if not remote_failed:
                names, urls = parse_remotes(stdout)
                pending = replace(pending, remotes=names, remote_urls=urls)
            try:
                files = parse_status_files(
                    self.repository,
                    self._pending_status_output,
                    self._pending_tracked,
                    self._pending_untracked,
                    self._pending_ignored,
                )
            except Exception as exc:
                self._fail_snapshot(
                    f"No se pudo leer la lista de archivos Git: {exc}",
                    code="GIT_COMMAND_FAILED",
                    diagnostic=diagnostic,
                    status=pending,
                    operation="remotes",
                )
                self._finish_chain()
                return
            if remote_failed:
                self._fail_snapshot(
                    "",
                    code="GIT_REMOTE_QUERY_FAILED",
                    diagnostic=diagnostic,
                    status=pending,
                    files=tuple(files),
                    operation="remotes",
                    legacy_status=pending,
                    legacy_files=files,
                )
                self._finish_chain()
                return
            observation = GitObservationResult(
                repository=self.repository,
                status=pending,
                files=tuple(files),
                diagnostic=self._pending_status_diagnostic or diagnostic,
                severity=GitSeverity.INFO,
                complete=True,
            )
            self._complete_snapshot(pending, files, observation=observation)
            self._finish_chain()
            return
        if purpose == "check_staged":
            if exit_code != 0:
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="commit",
                        repository=self.repository,
                        ok=False,
                        message=friendly_error("commit", stderr, stdout, exit_code),
                        stdout=stdout,
                        stderr=stderr,
                        returncode=exit_code,
                    )
                )
                self._finish_chain()
                return
            if not stdout.replace("\0", "").strip():
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="commit",
                        repository=self.repository,
                        ok=False,
                        message=(
                            "No hay archivos preparados para el commit. "
                            "Prepare archivos en el índice Git antes de confirmar."
                        ),
                    )
                )
                self._finish_chain()
                return
            self._start(
                "operation",
                ["commit", "-m", message],
                kind="commit",
                timeout=DEFAULT_TIMEOUT,
                no_prompt=True,
            )
            return
        if purpose == "stage_check_unmerged":
            if exit_code != 0:
                self._pending_paths = ()
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="stage",
                        repository=self.repository,
                        ok=False,
                        message=friendly_error("stage", stderr, stdout, exit_code),
                        stdout=stdout,
                        stderr=stderr,
                        returncode=exit_code,
                    )
                )
                self._finish_chain()
                return
            if stdout.replace("\0", "").strip():
                self._pending_paths = ()
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="stage",
                        repository=self.repository,
                        ok=False,
                        message=(
                            "Stage bloqueado: hay conflictos sin resolver. "
                            "Resuelva los conflictos antes de preparar archivos."
                        ),
                    )
                )
                self._finish_chain()
                return
            if not self._pending_paths:
                self._finish_chain()
                return
            self._start(
                "stage",
                ["--literal-pathspecs", "add", "--", *self._pending_paths],
                kind="stage",
                timeout=DEFAULT_TIMEOUT,
                no_prompt=True,
            )
            return
        if purpose == "stage":
            if exit_code != 0:
                self._pending_paths = ()
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="stage",
                        repository=self.repository,
                        ok=False,
                        message=friendly_error("stage", stderr, stdout, exit_code),
                        stdout=stdout,
                        stderr=stderr,
                        returncode=exit_code,
                    )
                )
                self._finish_chain()
                return
            self._start(
                "stage_recheck_unmerged",
                ["ls-files", "-u", "-z"],
                kind="stage",
                timeout=STATUS_TIMEOUT,
                optional_locks=True,
                no_prompt=True,
            )
            return
        if purpose == "stage_recheck_unmerged":
            if exit_code != 0:
                self._pending_paths = ()
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="stage",
                        repository=self.repository,
                        ok=False,
                        message=friendly_error("stage", stderr, stdout, exit_code),
                        stdout=stdout,
                        stderr=stderr,
                        returncode=exit_code,
                    )
                )
                self._finish_chain()
                return
            if stdout.replace("\0", "").strip():
                self._pending_paths = ()
                self.operation_finished.emit(
                    GitOperationResult(
                        kind="stage",
                        repository=self.repository,
                        ok=False,
                        message=(
                            "Stage detenido: aparecieron conflictos sin resolver. "
                            "No se preparó ningún archivo adicional."
                        ),
                    )
                )
                self._finish_chain()
                return
            self._pending_paths = ()
            self.operation_finished.emit(
                GitOperationResult(
                    kind="stage",
                    repository=self.repository,
                    ok=True,
                    message="Archivos preparados.",
                )
            )
            self._finish_chain()
            return
        if purpose == "unstage":
            self._pending_paths = ()
            ok = exit_code == 0
            self.operation_finished.emit(
                GitOperationResult(
                    kind="unstage",
                    repository=self.repository,
                    ok=ok,
                    message=(
                        "Archivos retirados del staging."
                        if ok
                        else friendly_error("unstage", stderr, stdout, exit_code)
                    ),
                    stdout=stdout,
                    stderr=stderr,
                    returncode=exit_code,
                )
            )
            self._finish_chain()
            return
        if purpose == "operation":
            ok = exit_code == 0
            if ok:
                code = ""
                text = {
                    "fetch": "Fetch completado.",
                    "pull": "Pull completado.",
                    "commit": "Commit creado.",
                    "push": "Push completado.",
                }.get(kind, "Operación completada.")
            else:
                code, text = friendly_error_info(
                    kind, stderr, stdout, exit_code
                )
                text = _git_text(text)
            self.operation_finished.emit(
                GitOperationResult(
                    kind=kind,
                    repository=self.repository,
                    ok=ok,
                    message=text,
                    code=code,
                    stdout=stdout,
                    stderr=stderr,
                    returncode=exit_code,
                    refresh_comparison=ok and kind in ("pull", "commit"),
                )
            )
            self._finish_chain()
            return
        self._finish_chain()

    def _is_top_level(self, stdout: str) -> bool:
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        if not lines:
            return False
        try:
            return os.path.normcase(os.path.realpath(lines[-1])) == os.path.normcase(
                os.path.realpath(self.repository)
            )
        except OSError:
            return False

    def _emit_timeout(self, purpose: str, kind: str) -> None:
        message = (
            f"Git no respondió en {self._timeout} segundos. "
            "La operación se detuvo sin descartar cambios."
        )
        if purpose in (
            "detect",
            "status",
            "files_tracked",
            "files_untracked",
            "files_ignored",
            "remotes",
        ):
            diagnostic = GitDiagnostic(
                command=self._last_command,
                phase=purpose,
                started=True,
                timed_out=True,
                parameters={"repository": self.repository, "phase": purpose},
            )
            status = self._pending_status
            files = ()
            if status is not None and purpose in (
                "files_tracked",
                "files_untracked",
                "files_ignored",
                "remotes",
            ):
                try:
                    files = tuple(
                        parse_status_files(
                            self.repository,
                            self._pending_status_output,
                            self._pending_tracked,
                            self._pending_untracked,
                            self._pending_ignored,
                        )
                    )
                except Exception:
                    files = ()
            self._fail_snapshot(
                message,
                code="GIT_TIMEOUT",
                diagnostic=diagnostic,
                status=status,
                files=files,
                operation=purpose,
            )
        else:
            if purpose in (
                "stage",
                "stage_check_unmerged",
                "stage_recheck_unmerged",
            ):
                kind = "stage"
                self._pending_paths = ()
            elif purpose == "unstage":
                kind = "unstage"
                self._pending_paths = ()
            diagnostic = GitDiagnostic(
                command=self._last_command,
                phase=purpose,
                started=True,
                timed_out=True,
                parameters={"repository": self.repository, "operation": kind or "git"},
            )
            failure = GitFailure(
                code="GIT_TIMEOUT",
                operation=kind or "git",
                severity=GitSeverity.ERROR,
                diagnostic=diagnostic,
                parameters={"repository": self.repository, "phase": purpose},
            )
            self.operation_finished.emit(
                GitOperationResult(
                    kind=kind or "git",
                    repository=self.repository,
                    ok=False,
                    message=message,
                    code=failure.code,
                    diagnostic=diagnostic,
                    severity=GitSeverity.ERROR,
                    parameters=dict(failure.parameters),
                    failure=failure,
                )
            )

    def _on_timeout(self) -> None:
        if self.state() != QProcess.NotRunning:
            self._timed_out = True
            self.kill()

    def _on_error(self, error) -> None:
        if self._closing or error != QProcess.FailedToStart:
            return
        self._timer.stop()
        purpose, kind = self._purpose, self._kind
        self._purpose = ""
        self._kind = ""
        self._message = ""
        self._emit_unavailable(purpose, kind)
        self._refresh_pending = False
        self._finish_chain()


class CommitMessageEdit(QLineEdit):
    """Commit message field that closes composition with Escape."""

    cancel_requested = Signal()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.cancel_requested.emit()
            return
        super().keyPressEvent(event)


class GitBar(QWidget):
    """Header controls with branch/status and fetch/pull/commit/push actions."""

    message = Signal(str)
    repository_changed = Signal(str)
    status_changed = Signal(object)
    context_changed = Signal(str, str)
    files_ready = Signal(object, object, str)
    stage_requested = Signal()
    unstage_requested = Signal()

    def __init__(self, repository: str, parent=None, context_label=None):
        super().__init__(parent)
        self.repository = os.path.abspath(os.path.expanduser(repository)) if repository else ""
        self._status = None
        self._files = None
        self._files_error = ""
        self._observation = None
        self._observation_presentation: GitPresentation | None = None
        self._last_presentation: GitPresentation | None = None
        self._available = False
        self._status_checked = False
        self._active = False
        self._stage_selection_available = False
        self._unstage_selection_available = False
        self._commit_composing = False
        self._owns_context = context_label is None
        self.context_label = context_label or make_context_label(_git_text("Git · No disponible"))
        self._context_text = self.context_label.text()
        self._context_tooltip = ""
        self.controller = GitProcessController(self.repository, self)
        self.controller.status_ready.connect(self._on_status)
        self.controller.snapshot_ready.connect(self._on_snapshot)
        self.controller.observation_ready.connect(self._on_observation)
        self.controller.operation_finished.connect(self._on_operation_finished)
        self.controller.busy_changed.connect(self._on_busy)
        self._last_icon_color = icons.current_color()
        self._icon_refresh_pending = False
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(15000)
        self._refresh_timer.timeout.connect(self._auto_refresh)
        self._refresh_after_operation = QTimer(self)
        self._refresh_after_operation.setSingleShot(True)
        self._refresh_after_operation.timeout.connect(self.refresh_status)
        self._build_ui()
        self.setVisible(False)

    # -- construction --------------------------------------------------
    def _build_ui(self) -> None:
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self.fetch_button = self._action_button(
            "fetch",
            _git_text("Fetch: actualizar referencias remotas sin integrar cambios"),
            self.fetch,
            icon_size=18,
        )
        self.pull_button = self._action_button(
            "pull",
            _git_text("Pull --ff-only: integrar sólo si es fast-forward"),
            self.pull,
            icon_size=18,
        )
        self.push_button = self._action_button(
            "push",
            _git_text("Push: enviar los commits locales al remoto"),
            self.push,
            icon_size=18,
        )
        self.stage_button = self._action_button(
            "stage",
            _git_text("Stage: preparar los archivos seleccionados"),
            self._request_stage,
            icon_size=18,
        )
        self.unstage_button = self._action_button(
            "unstage",
            _git_text("Unstage: retirar del staging los archivos seleccionados"),
            self._request_unstage,
            icon_size=18,
        )
        self.commit_button = self._action_button(
            "commit",
            _git_text("Commit: escribir el mensaje y confirmar el índice preparado"),
            self._begin_commit,
            icon_size=18,
        )
        self.refresh_button = self._action_button(
            "refresh",
            _git_text("Refresh: actualizar el estado Git del repositorio"),
            self.refresh_status,
            icon_size=18,
        )
        self.action_buttons = [
            self.fetch_button,
            self.pull_button,
            self.push_button,
            self.stage_button,
            self.unstage_button,
            self.commit_button,
            self.refresh_button,
        ]
        self._base_tooltips = {
            button: button.toolTip() for button in self.action_buttons
        }
        if self._owns_context:
            # Sigue existiendo como soporte interno (texto/tooltip), pero se
            # presenta en el pie de página, no junto a los controles.
            self.context_label.setParent(self)
            self.context_label.setVisible(False)
        row.addWidget(self.fetch_button)
        row.addWidget(self.pull_button)
        row.addWidget(self.push_button)
        row.addWidget(self.stage_button)
        row.addWidget(self.unstage_button)
        row.addWidget(self.commit_button)
        row.addWidget(self.refresh_button)

        self.commit_compose = QWidget(self)
        self.commit_compose.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        # El campo de texto mide 34 px por su estilo (borde + padding): el
        # contenedor debe dejar ver su borde inferior completo.
        self.commit_compose.setFixedHeight(34)
        self.commit_compose.setFixedWidth(300)
        compose_layout = QHBoxLayout(self.commit_compose)
        compose_layout.setContentsMargins(0, 0, 0, 0)
        compose_layout.setSpacing(4)
        self.commit_edit = CommitMessageEdit(self.commit_compose)
        self.commit_edit.setPlaceholderText(_git_text("Mensaje del commit…"))
        self.commit_edit.setAccessibleName(_git_text("Mensaje del commit"))
        self.commit_edit.setFixedWidth(236)
        self.commit_edit.setToolTip(
            _git_text("Escriba el mensaje y pulse Enter para confirmar; Escape cancela.")
        )
        self.commit_edit.returnPressed.connect(self._confirm_commit)
        self.commit_edit.textChanged.connect(self._clear_commit_error)
        self.commit_edit.cancel_requested.connect(self.cancel_commit)
        self.commit_accept = self._action_button(
            "check",
            _git_text("Confirmar el commit preparado"),
            self._confirm_commit,
        )
        self.commit_cancel = self._action_button(
            "cancel",
            _git_text("Cancelar el commit sin modificar el índice"),
            self.cancel_commit,
        )
        compose_layout.addWidget(self.commit_edit)
        compose_layout.addWidget(self.commit_accept)
        compose_layout.addWidget(self.commit_cancel)
        row.addWidget(self.commit_compose)
        self.commit_compose.setVisible(False)
        outer.addLayout(row)
        self._update_controls()

    def _refresh_icons(self, *, force: bool = False) -> None:
        color = icons.current_color()
        if not force and color == self._last_icon_color:
            return
        self._last_icon_color = color
        for button, name in (
            (self.fetch_button, "fetch"),
            (self.pull_button, "pull"),
            (self.push_button, "push"),
            (self.stage_button, "stage"),
            (self.unstage_button, "unstage"),
            (self.commit_button, "commit"),
            (self.refresh_button, "refresh"),
            (self.commit_accept, "check"),
            (self.commit_cancel, "cancel"),
        ):
            button.setIcon(icons.icon(name))

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            if self._icon_refresh_pending:
                return
            self._icon_refresh_pending = True
            QTimer.singleShot(0, self._refresh_icons_deferred)

    def _refresh_icons_deferred(self) -> None:
        self._icon_refresh_pending = False
        self._refresh_icons()

    def _action_button(
        self, icon_name: str, tooltip: str, slot, icon_size: int = 18
    ) -> QToolButton:
        button = make_context_icon_button(
            icon_name,
            tooltip,
            self,
            icon_size=icon_size,
        )
        button.clicked.connect(slot)
        return button

    # -- lifecycle -----------------------------------------------------
    @property
    def available(self) -> bool:
        return self._available

    @property
    def status(self):
        return self._status

    @property
    def status_checked(self) -> bool:
        return self._status_checked

    @property
    def files(self):
        return self._files

    @property
    def files_error(self) -> str:
        return self._files_error

    def set_repository(self, repository: str) -> None:
        new_path = os.path.abspath(os.path.expanduser(repository)) if repository else ""
        if new_path == self.repository:
            return
        self.controller.shutdown()
        self.repository = new_path
        self.controller.set_repository(new_path)
        self._status = None
        self._files = None
        self._files_error = ""
        self._observation = None
        self._observation_presentation = None
        self._last_presentation = None
        self._available = False
        self._status_checked = False
        self.set_stage_available(False)
        self.set_unstage_available(False)
        self.cancel_commit()
        self.setVisible(False)
        self._update_controls()
        self.files_ready.emit(None, None, "")
        if self._active:
            self.refresh_status()

    def activate(self) -> None:
        if self._active:
            return
        self._active = True
        self._refresh_timer.start()
        self.refresh_status()

    def deactivate(self) -> None:
        self._active = False
        self._refresh_timer.stop()
        self.set_stage_available(False)
        self.set_unstage_available(False)
        self.cancel_commit()

    def refresh_status(self) -> None:
        self._observation = None
        self._observation_presentation = None
        if not self.repository:
            self._on_status(None)
            self._on_snapshot(None, None, "")
            return
        self.controller.refresh_status()

    def _auto_refresh(self) -> None:
        if (
            self._active
            and self.isVisible()
            and self._available
            and not self.controller.busy
        ):
            self.refresh_status()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._active:
            self._refresh_timer.start()

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._refresh_timer.stop()
        self._refresh_after_operation.stop()
        self.controller.shutdown()
        super().closeEvent(event)

    @property
    def observation(self):
        """Last structured observation received by this bar."""
        return self._observation

    @property
    def observation_presentation(self):
        """Localized presentation of the last observation, if any."""
        return self._observation_presentation

    @property
    def last_presentation(self):
        """Localized presentation of the last operation result."""
        return self._last_presentation

    # -- status --------------------------------------------------------
    def _on_observation(self, observation) -> None:
        self._observation = observation
        presentation = present_git_observation(observation)
        self._observation_presentation = presentation
        notifications: list[str] = []
        if presentation.code:
            notifications.append(presentation.message)
        else:
            notifications.extend(
                warning.message
                for warning in presentation.warnings
                if warning.message
            )
        if presentation.code and self._status is not None:
            self._show_repository_status(self._status)
        for text in notifications:
            if text:
                self.message.emit(text)

    def _observation_remote_failure_detail(self) -> str:
        presentation = self._observation_presentation
        if presentation is None:
            return ""
        if presentation.code != "GIT_REMOTE_QUERY_FAILED":
            return ""
        return presentation.message

    def _on_snapshot(self, status, files, error: str) -> None:
        self._files_error = str(error or "")
        self._files = None if files is None else tuple(files)
        self.files_ready.emit(status, self._files, self._files_error)

    def _on_status(self, status) -> None:
        previous = self._status
        self._status = status
        self._status_checked = True
        self._available = status is not None
        if status is None:
            self._set_context(_git_text("Git · No disponible"))
            self.setVisible(False)
            self.set_stage_available(False)
            self.set_unstage_available(False)
            self.cancel_commit()
            self._update_controls()
            if previous is not None:
                self.status_changed.emit(None)
            return
        if status == previous:
            self.setVisible(self.isEnabled())
            self._update_controls()
            return
        self._show_repository_status(status)
        self.setVisible(self.isEnabled())
        self.status_changed.emit(status)
        self._update_controls()

    def _status_tooltip(self, status) -> str:
        upstream = status.upstream or (
            _git_text("sin remoto configurado") if not status.has_remote else _git_text("sin upstream")
        )
        urls = ", ".join(status.remote_urls) if status.remote_urls else _git_text("sin URL")
        return _git_text(
            "Repositorio: %1\nRama: %2\nUpstream: %3\nRemotos: %4\n"
            "Preparados: %5 · Modificados: %6 · Sin seguimiento: %7 · Conflictos: %8"
        ).replace("%1", status.repository).replace(
            "%2", status.branch or (_git_text("HEAD desprendida") if status.detached else _git_text("sin rama"))
        ).replace("%3", upstream).replace("%4", urls).replace(
            "%5", str(status.staged)
        ).replace("%6", str(status.modified)).replace(
            "%7", str(status.untracked)
        ).replace("%8", str(status.unmerged))

    def _show_repository_status(self, status) -> None:
        text = status.summary
        tooltip = self._status_tooltip(status)
        detail = self._observation_remote_failure_detail()
        if detail:
            no_remote = _git_text("sin remoto")
            if no_remote and no_remote in text:
                text = text.replace(no_remote, detail, 1)
            else:
                text = f"{text} · {detail}"
            tooltip = f"{tooltip}\n{detail}"
            presentation = self._observation_presentation
            if presentation is not None and presentation.detail:
                tooltip = f"{tooltip}\n\n{presentation.detail}"
        self._set_context(text, tooltip)

    def _set_context(self, text: str, tooltip: str | None = None) -> None:
        self._context_text = str(text or "")
        self._context_tooltip = (
            self._context_text if tooltip is None else tooltip
        )
        if self._owns_context or self._active:
            self.context_label.setText(self._context_text)
            self.context_label.setToolTip(self._context_tooltip)
            self.context_changed.emit(
                self._context_text, self._context_tooltip
            )

    def refresh_context(self) -> None:
        """Aplica el texto almacenado al bloque contextual compartido."""
        self._set_context(self._context_text, self._context_tooltip)

    def _on_busy(self, busy: bool) -> None:
        if busy:
            self._refresh_timer.stop()
        elif self._active and self.isVisible():
            self._refresh_timer.start()
        if not busy:
            if self._status is not None:
                self._show_repository_status(self._status)
            else:
                self._set_context(_git_text("Git · No disponible"))
        self._update_controls()
        if busy and self.controller.operation_in_progress:
            tooltip = (
                self._status_tooltip(self._status)
                if self._status is not None
                else _git_text("Operación Git en curso.")
            )
            self._set_context(_git_text("Operación en curso…"), tooltip)

    def _set_tooltip(self, button: QToolButton, reason: str = "") -> None:
        text = self._base_tooltips[button]
        if reason:
            text = f"{text}\n{reason}"
        button.setToolTip(text)
        button.setAccessibleName(text)

    def _can_fetch(self) -> bool:
        return (
            self._available
            and self.isEnabled()
            and not self.controller.busy
            and self._status is not None
            and self._status.has_remote
        )

    def _can_pull(self) -> bool:
        return (
            self._can_fetch()
            and bool(self._status and self._status.upstream)
            and not (self._status and self._status.unmerged)
        )

    def _can_push(self) -> bool:
        return self._can_pull()

    def _can_commit(self) -> bool:
        return (
            self._available
            and self.isEnabled()
            and not self.controller.busy
            and self._status is not None
            and self._status.staged > 0
            and self._status.unmerged == 0
        )

    def _update_controls(self) -> None:
        status = self._status
        ready = self._available and not self.controller.busy and self.isEnabled()
        has_remote = bool(status and status.has_remote)
        has_upstream = bool(status and status.upstream and status.has_remote)
        conflicts = bool(status and status.unmerged)
        staged = bool(status and status.staged)
        fetch_enabled = ready and has_remote
        pull_enabled = ready and has_upstream and not conflicts
        push_enabled = pull_enabled
        commit_enabled = ready and not conflicts and staged
        stage_enabled = ready and not conflicts and self._stage_selection_available
        unstage_enabled = ready and not conflicts and self._unstage_selection_available

        self.fetch_button.setEnabled(fetch_enabled)
        self.pull_button.setEnabled(pull_enabled)
        self.push_button.setEnabled(push_enabled)
        self.stage_button.setEnabled(stage_enabled)
        self.unstage_button.setEnabled(unstage_enabled)
        self.commit_button.setEnabled(commit_enabled)
        # El refresco se puede encolar aunque haya una consulta en curso:
        # nunca se descarta una petición del usuario.
        self.refresh_button.setEnabled(
            self._available and self.isEnabled()
        )
        self.commit_edit.setEnabled(ready)
        self.commit_accept.setEnabled(commit_enabled)
        self.commit_cancel.setEnabled(ready)

        busy_reason = (
            _git_text("Operación Git en curso.") if self.controller.busy else ""
        )
        if not status:
            unavailable = _git_text("Git no disponible en esta referencia.")
        else:
            unavailable = ""
        self._set_tooltip(
            self.fetch_button,
            busy_reason
            or unavailable
            or (_git_text("No hay remoto configurado.") if not has_remote else ""),
        )
        self._set_tooltip(
            self.pull_button,
            busy_reason
            or unavailable
            or (
                _git_text("Pull bloqueado: hay conflictos sin resolver.")
                if conflicts
                else _git_text("La rama actual no tiene upstream.")
                if not has_upstream
                else ""
            ),
        )
        self._set_tooltip(
            self.stage_button,
            busy_reason
            or unavailable
            or (
                _git_text("Stage bloqueado: hay conflictos sin resolver.")
                if conflicts
                else _git_text("Seleccione archivos modificados o nuevos para preparar.")
                if not self._stage_selection_available
                else ""
            ),
        )
        self._set_tooltip(
            self.unstage_button,
            busy_reason
            or unavailable
            or (
                _git_text("Unstage bloqueado: hay conflictos sin resolver.")
                if conflicts
                else _git_text("Seleccione archivos preparados para retirar del staging.")
                if not self._unstage_selection_available
                else ""
            ),
        )
        self._set_tooltip(
            self.commit_button,
            busy_reason
            or unavailable
            or (
                _git_text("Commit bloqueado: hay conflictos sin resolver.")
                if conflicts
                else _git_text("No hay archivos preparados; use Stage antes de confirmar.")
                if not staged
                else ""
            ),
        )
        self._set_tooltip(
            self.push_button,
            busy_reason
            or unavailable
            or (
                _git_text("Push bloqueado: hay conflictos sin resolver.")
                if conflicts
                else _git_text("La rama actual no tiene upstream.")
                if not has_upstream
                else ""
            ),
        )

    # -- operations ----------------------------------------------------
    def fetch(self) -> None:
        if not self._can_fetch():
            return
        self.message.emit(_git_text("Ejecutando git fetch…"))
        self.controller.fetch()

    def pull(self) -> None:
        if not self._can_pull():
            return
        answer = QMessageBox.question(
            self,
            _git_text("Pull"),
            _git_text(
                "¿Ejecutar git pull --ff-only en\n%1?\n\n"
                "No se harán merges automáticos ni se descartarán cambios locales."
            ).replace("%1", self.repository),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.message.emit(_git_text("Ejecutando git pull --ff-only…"))
        self.controller.pull()

    def push(self) -> None:
        if not self._can_push():
            return
        answer = QMessageBox.question(
            self,
            _git_text("Push"),
            _git_text(
                "¿Ejecutar git push en\n%1?\n\n"
                "No se hará rebase, merge ni reset si el remoto ha divergido."
            ).replace("%1", self.repository),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.message.emit(_git_text("Ejecutando git push…"))
        self.controller.push()

    def set_stage_available(self, available: bool) -> None:
        self._stage_selection_available = bool(available)
        self._update_controls()

    def set_unstage_available(self, available: bool) -> None:
        self._unstage_selection_available = bool(available)
        self._update_controls()

    def _request_stage(self) -> None:
        if self._stage_selection_available:
            self.stage_requested.emit()

    def _request_unstage(self) -> None:
        if self._unstage_selection_available:
            self.unstage_requested.emit()

    def _begin_commit(self) -> None:
        if self._commit_composing:
            return
        if not self._can_commit():
            status = self._status
            if status is not None and status.unmerged:
                reason = _git_text("Commit bloqueado: hay conflictos sin resolver.")
            elif status is not None and not status.staged:
                reason = _git_text("No hay archivos preparados; use Stage antes de confirmar.")
            else:
                reason = _git_text("Commit no disponible en este momento.")
            self.message.emit(reason)
            return
        self._commit_composing = True
        self.commit_edit.clear()
        self._clear_commit_error()
        for button in self.action_buttons:
            button.setVisible(False)
        self.commit_compose.setVisible(True)
        self.commit_edit.setFocus()
        self._update_controls()

    def cancel_commit(self) -> None:
        self._commit_composing = False
        self.commit_edit.clear()
        self._clear_commit_error()
        self.commit_compose.setVisible(False)
        for button in self.action_buttons:
            button.setVisible(True)
        self._update_controls()

    def _confirm_commit(self) -> None:
        if not self._commit_composing or self.controller.busy:
            return
        message = self.commit_edit.text().strip()
        if not message:
            self._show_commit_error(
                _git_text("El mensaje del commit no puede estar vacío.")
            )
            self.commit_edit.setFocus()
            return
        if not self._can_commit():
            status = self._status
            if status is not None and status.unmerged:
                reason = _git_text("Commit bloqueado: hay conflictos sin resolver.")
            elif status is not None and not status.staged:
                reason = _git_text("No hay archivos preparados; use Stage antes de confirmar.")
            else:
                reason = _git_text("Commit no disponible en este momento.")
            self._show_commit_error(reason)
            return
        self._clear_commit_error()
        self.controller.commit(message)
        self._update_controls()

    def _show_commit_error(self, text: str, detail: str = "") -> None:
        message = str(text or "")
        tooltip = message
        if detail:
            tooltip = f"{message}\n\n{detail}"
        self.commit_edit.setToolTip(tooltip)
        self.commit_edit.setStyleSheet(
            "QLineEdit { border: 1px solid #C0504D; }"
        )
        self.message.emit(_git_text("Commit no realizado: %1").replace("%1", message))

    def _clear_commit_error(self) -> None:
        self.commit_edit.setStyleSheet("")
        self.commit_edit.setToolTip(
            _git_text("Escriba el mensaje y pulse Enter para confirmar; Escape cancela.")
        )

    def _diagnostic_for_result(self, result: GitOperationResult) -> GitDiagnostic:
        started = bool(
            result.ok
            or result.returncode is not None
            or result.stdout
            or result.stderr
        )
        status = self._status
        parameters = {
            "repository": self.repository,
            "operation": result.kind,
            "unmerged": getattr(status, "unmerged", None),
            "has_upstream": (
                bool(getattr(status, "upstream", ""))
                if status is not None else None
            ),
            "has_remote": (
                bool(
                    getattr(status, "remotes", ())
                    or getattr(status, "remote_urls", ())
                )
                if status is not None else None
            ),
        }
        return GitDiagnostic(
            command=self.controller.last_command,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            phase=result.kind or "operation",
            parameters=parameters,
            started=started,
        )

    def _failure_for_result(
        self,
        result: GitOperationResult,
        diagnostic: GitDiagnostic,
    ) -> GitFailure:
        status = self._status
        if not diagnostic.started:
            operation = result.kind or "git"
            if (
                status is not None
                and getattr(status, "unmerged", 0)
                and operation in {"stage", "commit"}
            ):
                code = "GIT_CONFLICT"
            else:
                code = "GIT_PRECONDITION_FAILED"
            failure = GitFailure(
                code=code,
                operation=operation,
                severity=GitSeverity.ERROR,
                diagnostic=diagnostic,
                parameters={"repository": self.repository, "phase": result.kind},
            )
        else:
            failure = classify_git_failure(
                result.kind or "git",
                diagnostic,
                repository=self.repository,
                remote_urls=(
                    getattr(status, "remote_urls", ())
                    if status is not None else None
                ),
                upstream=(
                    getattr(status, "upstream", "")
                    if status is not None else None
                ),
                unmerged=(
                    getattr(status, "unmerged", None)
                    if status is not None else None
                ),
            )
        if result.code and result.code != failure.code:
            failure = replace(failure, code=result.code)
        return failure

    def _enrich_operation_result(
        self, result: GitOperationResult
    ) -> GitOperationResult:
        if result.diagnostic is not None:
            return result
        diagnostic = self._diagnostic_for_result(result)
        if result.failure is not None:
            return replace(result, diagnostic=diagnostic)
        if result.ok:
            return replace(
                result,
                diagnostic=diagnostic,
                severity=GitSeverity.INFO,
            )
        failure = self._failure_for_result(result, diagnostic)
        return replace(
            result,
            diagnostic=diagnostic,
            severity=GitSeverity.ERROR,
            parameters=dict(failure.parameters),
            failure=failure,
            code=result.code or failure.code,
        )

    def _on_operation_finished(self, result: GitOperationResult) -> None:
        result = self._enrich_operation_result(result)
        presentation = present_git_operation(result)
        message = presentation.message
        status = self._status
        if (
            not result.ok
            and status is not None
            and status.uses_https_remote
            and presentation.code in AUTHENTICATION_ERROR_CODES
        ):
            message = (
                _git_text(
                    "%1\nEl remoto usa HTTPS: configure un credential "
                    "helper o un token de acceso; el agente SSH no interviene."
                ).replace("%1", message)
            )
            presentation = replace(presentation, message=message)
        self._last_presentation = presentation

        if result.kind == "commit":
            if result.ok:
                self.cancel_commit()
                self.message.emit(message)
                if result.refresh_comparison:
                    self.repository_changed.emit(self.repository)
                self._refresh_after_operation.start(0)
            else:
                detail = presentation.detail
                if result.message and result.message not in message:
                    detail = f"{detail}\nlegacy_message={result.message}".strip()
                self._show_commit_error(message, detail)
                self._update_controls()
            return
        if result.kind in ("stage", "unstage"):
            self.message.emit(message)
            self.refresh_status()
            return
        if result.ok:
            self.message.emit(message)
            if result.refresh_comparison:
                self.repository_changed.emit(self.repository)
            self._refresh_after_operation.start(0)
        else:
            self.message.emit(message)
            QMessageBox.warning(self, presentation.title or _git_text("Git"), message)
            self.refresh_status()
