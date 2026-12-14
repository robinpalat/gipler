"""GUI orchestration for explicit Reference scope initialization."""
from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QDialog, QMessageBox

from gipler_engine.contracts.commands import AcceptReferenceSnapshot
from gipler_engine.contracts.dto import InitialScopeDTO
from gipler_engine.contracts.queries import ReferenceSnapshotQuery

from .scope_initialization_dialog import ScopeReviewDialog


def _profile_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Profile", source, None, n)


class ReferenceScopeInitializer:
    """Accept a snapshot, review both path directions and persist the scope."""

    def __init__(self, window, adapter, facade) -> None:
        self.window = window
        self.adapter = adapter
        self.facade = facade

    def run(
        self,
        workspace_id: str,
        reference_id: str,
        reference_name: str,
        *,
        accept_snapshot: bool = True,
    ) -> bool:
        view = self.adapter.view or self.adapter.refresh()
        reference = next(
            (item for item in view.references
             if item.reference_id == reference_id),
            None,
        )
        if reference is None:
            self._error("Reference no disponible", "La Reference ya no existe.")
            return False
        if accept_snapshot:
            if not self._confirm_integrity(
                reference_name, reference.analysis_root
            ):
                return False
            try:
                self.facade.accept_reference_snapshot(AcceptReferenceSnapshot(
                    workspace_id,
                    reference_id,
                    view.revision_id,
                ))
            except Exception as exc:
                self._error(
                    "No se pudo aceptar el snapshot",
                    f"{error_code(exc)}: {error_detail(exc)}",
                )
                return False
        view = self.adapter.refresh()
        proposal_revision = view.revision_id
        reference = next(
            (item for item in view.references
             if item.reference_id == reference_id),
            None,
        )
        if reference is None or reference.initial_scope is None:
            # The workspace may have no scope object yet; the proposal still
            # works from the active snapshot.
            pass
        try:
            proposal = self.facade.get_reference_scope_initialization(
                workspace_id, reference_id
            )
        except Exception as exc:
            self._error(
                "No se pudo preparar la revisión del ámbito",
                f"{error_code(exc)}: {error_detail(exc)}",
            )
            return False

        master_only = ()
        if proposal.master_only_nodes:
            dialog = ScopeReviewDialog(
                "Elementos fuera del ámbito",
                "Los elementos de Master que no aparecen en el snapshot están "
                "marcados como fuera del ámbito inicial. Desmarque los que "
                "deban participar como nuevos ordinarios. La decisión se "
                "aplicará solo a las rutas existentes revisadas.",
                proposal.master_only_nodes,
                accept_text="Continuar",
                parent=self.window,
            )
            if dialog.exec() != QDialog.Accepted:
                return False
            master_only = dialog.selected_paths()

        snapshot_only = ()
        if proposal.snapshot_only_nodes:
            dialog = ScopeReviewDialog(
                "Elementos ausentes en Master",
                "Rutas registradas en el snapshot que no existen actualmente "
                "en Master. Seleccione las que desee excluir del ámbito "
                "operativo mediante E_R. No se generará ninguna regla I_R.",
                proposal.snapshot_only_nodes,
                accept_text="Aplicar selección",
                parent=self.window,
            )
            if dialog.exec() != QDialog.Accepted:
                return False
            snapshot_only = dialog.selected_paths()

        try:
            current_view = self.adapter.refresh()
        except Exception as exc:
            self._error(
                "No se pudo revalidar el workspace",
                f"{error_code(exc)}: {error_detail(exc)}",
            )
            return False
        if current_view.revision_id != proposal_revision:
            self._error(
                "Configuración modificada",
                "El workspace cambió durante la revisión del ámbito. "
                "Vuelva a intentarlo.",
            )
            return False
        current_state = self.facade.get_reference_snapshot_state(
            ReferenceSnapshotQuery(workspace_id, reference_id)
        )
        if (
            current_state.active is None
            or current_state.active.snapshot_id != proposal.snapshot_id
            or current_state.active.manifest_digest
            != proposal.snapshot_manifest_digest
        ):
            self._error(
                "Snapshot modificado",
                "El snapshot aceptado cambió durante la revisión del ámbito. "
                "Vuelva a intentarlo.",
            )
            return False
        scope = InitialScopeDTO(
            state="COMPLETE",
            snapshot_id=proposal.snapshot_id,
            manifest_digest=proposal.snapshot_manifest_digest,
            root_path=proposal.snapshot_root_path,
            root_device=0,
            root_inode=0,
            excluded_master_paths=tuple(sorted(master_only)),
            initialized_at=datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            ),
        )
        # The public snapshot view now carries root device/inode when available.
        state = self.facade.get_reference_snapshot_state(
            ReferenceSnapshotQuery(workspace_id, reference_id)
        )
        if state.active is not None:
            scope = InitialScopeDTO(
                state=scope.state,
                snapshot_id=scope.snapshot_id,
                manifest_digest=scope.manifest_digest,
                root_path=scope.root_path,
                root_device=state.active.root_device,
                root_inode=state.active.root_inode,
                excluded_master_paths=scope.excluded_master_paths,
                initialized_at=scope.initialized_at,
            )
        try:
            self.adapter.update_reference_scope(
                reference_id, scope, None, tuple(snapshot_only)
            )
        except Exception as exc:
            self._error(
                "No se pudo guardar el ámbito",
                f"{error_code(exc)}: {error_detail(exc)}",
            )
            return False
        return True

    def _confirm_integrity(self, name: str, root: str) -> bool:
        box = QMessageBox(self.window)
        box.setWindowTitle(_profile_text("Inicializar ámbito de Reference"))
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            f"Antes de aceptar el snapshot de «{name}», confirme que el "
            "directorio Reference está completo."
        )
        box.setInformativeText(
            f"Reference:\n{root}\n\n"
            "Debe incorporar primero todos los archivos y directorios que "
            "desee incluir en la Reference. Gipler no puede comprobar por sí "
            "solo que no falte ningún elemento relevante.\n\n"
            "La aceptación establece las rutas del ámbito inicial que se "
            "usará para la comparación."
        )
        cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        accept = box.addButton(
            _profile_text("Aceptar y revisar"), QMessageBox.ButtonRole.AcceptRole
        )
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is accept

    def _error(self, title: str, message: str) -> None:
        QMessageBox.warning(self.window, title, message)
