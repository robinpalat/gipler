"""Motor de copia (Etapa 2 spec §7.6-7.9, solo tras autorización).

Recibe filas ya clasificadas de análisis, vuelve a verificar origen y
destino contra la huella del análisis (snapshot) y solo ejecuta lo
explícitamente autorizado. Sin transacciones, journals ni backups.
Nunca ejecuta comandos Git.

Protección del destino:
- Los directorios padre se abren con O_DIRECTORY|O_NOFOLLOW un componente
  a la vez con dir_fd, de modo que un symlink intermedio o una sustitución
  de directorio los rechaza (fijación del directorio real).
- El contenido se escribe en un temporal exclusivo del mismo directorio y
  se publica con os.replace(): la sustitución es atómica y, si el destino
  tenía hard links, los demás nombres conservan el contenido anterior
  (nunca se escribe en sitio sobre un inode compartido).
- Un destino que era un symlink se rechaza (S_ISLNK) y los no regulares
  (FIFO/socket/device) se bloquean con S_ISREG.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import stat as stat_module

try:
    import fcntl
except ImportError:  # pragma: no cover - plataformas sin flock POSIX
    fcntl = None

from .selection import selection_key_for
from .copy_policy import (
    BLOCKING_INCIDENCES,
    describe_blockers,
    reverse_row_blockers,
    static_row_blockers,
)

BAD_INCIDENCES = BLOCKING_INCIDENCES


class PathEscape(OSError):
    pass


class _PublicationConflict(Exception):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def _published_result(o: "Op", durability: str, detail: str = "") -> dict:
    result = {
        "path": o.path,
        "status": "copiada",
        "durability": durability,
    }
    if detail:
        result["detail"] = detail
    return result


class Op:
    def __init__(
        self,
        row,
        dev: str,
        repos: dict[str, str],
        status: str,
        blockers: list[str],
        *,
        src_root: str | None = None,
        dst_root: str | None = None,
        destination_label: str | None = None,
    ):
        self.path = row.path
        self.destination = destination_label or row.destination
        self.axis_a = row.axis_a
        self.axis_b = row.axis_b
        self.owner = row.owner
        self.status = status  # copiable | bloqueada | identica
        self.blockers = blockers
        source_root = dev if src_root is None else src_root
        target_root = (
            repos.get(row.destination, "") if dst_root is None else dst_root
        )
        self.src = os.path.join(source_root, row.path)
        self.dst = os.path.join(target_root, row.path) if target_root else ""
        self.dev_root = source_root
        self.repo_root = target_root
        self.src_root = source_root
        self.dst_root = target_root
        self.src_mode = 0
        self.src_size = 0
        self.is_link = False
        self.src_hash: str | None = None
        self.snap_repo_hash: str | None = None  # None = destino ausente en el análisis

    def __repr__(self):
        return f"Op({self.path} -> {self.destination} {self.status})"


def _sha(path: str) -> str:
    if os.path.islink(path):
        return hashlib.sha256(("symlink:" + os.readlink(path)).encode()).hexdigest()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside(root: str, target: str) -> bool:
    root = os.path.abspath(root)
    target = os.path.abspath(target)
    return os.path.commonpath([root]) == os.path.commonpath([root, target])


def _real_inside(root: str, target: str) -> bool:
    return _inside(os.path.realpath(root), os.path.realpath(target))


def build_operations(
    rows,
    selection: set[tuple[str, str]],
    dev: str,
    repos: dict[str, str],
    snapshot: dict,
    *,
    direction: str = "to_reference",
    destination_label: str | None = None,
) -> list[Op]:
    """Verifica cada (referencia, path) seleccionado contra la huella.

    ``to_reference`` copia Dev → referencia; ``to_dev`` copia
    referencia → Dev usando el mismo motor y las mismas revalidaciones.
    """
    reverse = direction == "to_dev"
    target_label = destination_label
    if reverse and not target_label:
        target_label = os.path.basename(os.path.normpath(dev)) or "Dev"
    ops: list[Op] = []
    # The selection key is authoritative for the copy target. A row may come
    # from a mapped source whose ``destination`` differs from the selected
    # target reference.
    by_key = {}
    for row in rows:
        key = selection_key_for(row)
        if key is None:
            key = (row.destination, row.path)
        by_key.setdefault(key, row)
    for key in sorted(selection):
        r = by_key.get(key)
        if r is None:
            continue
        target = key[0] if isinstance(key, tuple) and key else r.destination
        op_destination_label = target_label or target
        blockers: list[str] = []
        if target not in repos or not repos[target]:
            blockers.append("sin_destino_o_propiedad")
            ops.append(
                Op(
                    r,
                    dev,
                    repos,
                    "bloqueada",
                    blockers,
                    destination_label=op_destination_label,
                )
            )
            continue
        src_root = repos[target] if reverse else dev
        dst_root = dev if reverse else repos[target]
        if not _inside(dst_root, os.path.join(dst_root, r.path)):
            blockers.append("ruta_fuera_del_repo")
        if not _inside(src_root, os.path.join(src_root, r.path)):
            blockers.append("ruta_fuera_del_repo")
        if r.axis_a == "identical":
            ops.append(
                Op(
                    r,
                    dev,
                    repos,
                    "identica",
                    ["sin_cambios"],
                    src_root=src_root,
                    dst_root=dst_root,
                    destination_label=op_destination_label,
                )
            )
            continue
        if reverse:
            if r.axis_a == "new_in_dev":
                ops.append(
                    Op(
                        r,
                        dev,
                        repos,
                        "bloqueada",
                        ["missing_in_reference"],
                        src_root=src_root,
                        dst_root=dst_root,
                        destination_label=op_destination_label,
                    )
                )
                continue
            blockers.extend(reverse_row_blockers(r))
            snap_src = (
                (snapshot.get("repos") or {})
                .get(target, {})
                .get(r.path)
            )
            snap_dst = (snapshot.get("dev") or {}).get(r.path)
        else:
            if r.axis_a == "missing_in_dev":
                ops.append(
                    Op(
                        r,
                        dev,
                        repos,
                        "bloqueada",
                        ["missing_in_dev"],
                        src_root=src_root,
                        dst_root=dst_root,
                        destination_label=op_destination_label,
                    )
                )
                continue
            blockers.extend(static_row_blockers(r))
            snap_src = (snapshot.get("dev") or {}).get(r.path)
            snap_dst = (
                (snapshot.get("repos") or {})
                .get(target, {})
                .get(r.path)
            )
        src = os.path.join(src_root, r.path)
        dst = os.path.join(dst_root, r.path)
        if not os.path.lexists(src):
            blockers.append("origen_ya_no_existe")
        elif snap_src is None:
            blockers.append("origen_no_existe_en_analisis")
        elif _sha(src) != snap_src:
            blockers.append("origen_cambio_desde_analisis")
        if os.path.islink(src):
            resolved = os.path.normpath(
                os.path.join(src_root, os.path.dirname(r.path), os.readlink(src))
            )
            if not _inside(src_root, resolved) or not _real_inside(src_root, resolved):
                blockers.append("symlink_externo_rechazado")
        if os.path.lexists(dst):
            if snap_dst is None or _sha(dst) != snap_dst:
                blockers.append("destino_cambio_desde_analisis")
        elif snap_dst is not None:
            blockers.append("destino_desaparecio")
        blockers = list(dict.fromkeys(blockers))
        src_mode = os.lstat(src).st_mode & 0o777 if os.path.lexists(src) else 0
        op = Op(
            r,
            dev,
            repos,
            "bloqueada" if blockers else "copiable",
            blockers,
            src_root=src_root,
            dst_root=dst_root,
            destination_label=op_destination_label,
        )
        op.src_mode = src_mode
        op.src_size = os.lstat(src).st_size if os.path.lexists(src) else 0
        op.is_link = os.path.islink(src) if os.path.lexists(src) else False
        op.src_hash = _sha(src) if os.path.lexists(src) else None
        op.snap_repo_hash = snap_dst
        ops.append(op)
    return ops


def _tui_text(source: str) -> str:
    try:
        from PySide6.QtCore import QCoreApplication
    except ImportError:
        return source
    return QCoreApplication.translate("Gipler.TUI", source)


def preview(ops: list[Op]) -> str:
    lines = [_tui_text("Vista previa de operaciones (sin ejecutar):")]
    for o in ops:
        lines.append(
            f"  {o.path} -> {o.destination}: {o.status}"
            + (
                _tui_text(" (bloqueos: %1)").replace(
                    "%1", "; ".join(describe_blockers(o.blockers))
                )
                if o.blockers
                else ""
            )
        )
    if not ops:
        lines.append(_tui_text("  (sin operaciones seleccionadas — nada ejecutado)"))
    return "\n".join(lines)


def _sha_fd(fd: int) -> str:
    h = hashlib.sha256()
    offset = 0
    while True:
        chunk = os.pread(fd, 65536, offset)
        if not chunk:
            break
        h.update(chunk)
        offset += len(chunk)
    return h.hexdigest()


def _write_all(fd: int, data: bytes) -> None:
    """Escribe todos los bytes en fd gestionando escrituras parciales.

    Lanza OSError si una escritura no avanza o falla, de modo que nunca se
    informe una copia como completa cuando no lo es.
    """
    view = memoryview(data)
    total = len(view)
    written = 0
    while written < total:
        count = os.write(fd, view[written:])
        if count <= 0:
            raise OSError("la escritura no avanzó")
        written += count


def _temp_marker_name(token: str) -> str:
    return f".gipler-tmp-owner-{token}.json"


def _write_temp_marker(
    parent_fd: int, marker_name: str, token: str, temp_name: str, temp_fd: int
) -> None:
    stat_data = os.fstat(temp_fd)
    payload = json.dumps(
        {
            "version": 1,
            "token": token,
            "temp": temp_name,
            "device": stat_data.st_dev,
            "inode": stat_data.st_ino,
            "pid": os.getpid(),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    marker_fd = os.open(
        marker_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=parent_fd,
    )
    try:
        _write_all(marker_fd, payload)
    finally:
        os.close(marker_fd)


def _remove_temp_marker(parent_fd: int, marker_name: str) -> None:
    if not marker_name:
        return
    try:
        os.unlink(marker_name, dir_fd=parent_fd)
    except OSError:
        pass


def _read_temp_marker(parent_fd: int, marker_name: str) -> dict | None:
    fd = -1
    try:
        fd = os.open(
            marker_name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=parent_fd,
        )
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        data = json.loads(b"".join(chunks).decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _validate_temp_owner(
    parent_fd: int, temp_name: str, marker_name: str
) -> bool:
    """Valida marcador e identidad sin seguir symlinks ni borrar nada."""
    info = _read_temp_marker(parent_fd, marker_name)
    if info is None or info.get("version") != 1:
        return False
    token = info.get("token")
    if not isinstance(token, str) or not token:
        return False
    if info.get("temp") != temp_name or marker_name != _temp_marker_name(token):
        return False
    temp_fd = -1
    try:
        temp_fd = os.open(
            temp_name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=parent_fd,
        )
        temp_stat = os.fstat(temp_fd)
        if not stat_module.S_ISREG(temp_stat.st_mode):
            return False
        return (
            info.get("device") == temp_stat.st_dev
            and info.get("inode") == temp_stat.st_ino
        )
    except OSError:
        return False
    finally:
        if temp_fd >= 0:
            try:
                os.close(temp_fd)
            except OSError:
                pass


def _open_parents(repo_root: str, rel: str) -> tuple[int, str, list[int]]:
    """Abre la raíz y cada directorio padre con O_NOFOLLOW.
    Devuelve (fd_parent, nombre_final, fds_para_cerrar).
    Rechaza symlinks y componentes que no sean directorios."""
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise PathEscape("ruta escapes rechazada: " + rel)
    fds: list[int] = []
    try:
        current = os.open(repo_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        for f in fds:
            os.close(f)
        raise PathEscape(f"raíz no directorio: {e}") from e
    fds.append(current)
    for part in parts[:-1]:
        try:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
        except FileNotFoundError:
            try:
                os.mkdir(part, dir_fd=current)
            except FileExistsError:
                for f in fds:
                    os.close(f)
                raise PathEscape(f"padre no directorio o symlink: {part}") from None
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
        except OSError as e:
            for f in fds:
                os.close(f)
            raise PathEscape(f"padre no es directorio real: {part} ({e})") from e
        fds.append(nxt)
        current = nxt
    return current, parts[-1], fds


def legacy_authority_block_reason() -> str:
    """Return why legacy effects are blocked, or "" when they are allowed.

    The resolver is shared with the engine so an installation configured via
    the persisted file is detected even when the legacy process did not receive
    the environment variable. Invalid or contradictory configuration also
    blocks effects: a legacy route must never run while the durable space is
    ambiguous.
    """
    from gipler.profile import engine_config_root
    from gipler_engine.authority.config import (
        AuthorityConfigError,
        resolve_authority_config,
    )
    from gipler_engine.authority.runtime import active_runtime_instances

    config_root = engine_config_root()
    try:
        config = resolve_authority_config(config_root=config_root)
    except AuthorityConfigError as exc:
        return (
            "durable authority configuration is invalid; legacy copy is "
            f"disabled: {exc}"
        )
    if config.enabled:
        return (
            "authority is active; legacy copy is disabled to avoid bypassing "
            "durable exclusivity"
        )
    try:
        instances = active_runtime_instances(config_root)
    except Exception as exc:  # noqa: BLE001 - fail closed on invalid state
        return (
            "durable authority runtime state is invalid; legacy copy is "
            f"disabled: {exc}"
        )
    if any(instance.alive is not False for instance in instances):
        return (
            "another Gipler instance is using durable authority; legacy copy "
            "is disabled to avoid bypassing durable exclusivity"
        )
    return ""


def legacy_copy_blocked_by_authority() -> bool:
    """True when durable Authority is active (or invalid) in this installation."""
    return bool(legacy_authority_block_reason())


def execute_operations(ops: list[Op], authorized: bool) -> list[dict]:
    """Ejecuta SOLO las ops copiables cuando authorized=True.

    La publicación regular protege contra destinos concurrentes mediante
    temporal del mismo directorio, revalidación final, flock cooperativo y
    publicación sin reemplazo cuando el destino estaba ausente.

    When durable Authority is active this legacy path is refused: it does not
    acquire Authority leases and could bypass cross-process exclusivity.
    """
    authority_reason = legacy_authority_block_reason()
    if authority_reason:
        return [
            {
                "path": getattr(o, "path", ""),
                "status": "bloqueada",
                "detail": authority_reason,
            }
            for o in ops
        ]
    results: list[dict] = []
    for o in ops:
        if o.status == "identica":
            results.append({"path": o.path, "status": "omitida_identica"})
            continue
        if o.status != "copiable":
            results.append({"path": o.path, "status": "bloqueada", "detail": "; ".join(o.blockers)})
            continue
        if not authorized:
            results.append({"path": o.path, "status": "cancelada"})
            continue
        results.append(_execute_one(o))
    return results


def _execute_one(o: Op) -> dict:
    fds: list[int] = []
    name = ""
    parent_fd = -1
    try:
        # Validación previa: symlink interno; escape de la raíz ya filtrado en build.
        parent_fd, name, fds = _open_parents(o.repo_root, o.path)
        if o.is_link:
            target = os.readlink(o.src)
            resolved = os.path.normpath(os.path.join(o.dev_root, os.path.dirname(o.path), target))
            if not _inside(o.dev_root, resolved) or not _real_inside(o.dev_root, resolved):
                return {"path": o.path, "status": "bloqueada", "detail": "symlink_externo_rechazado"}
            try:
                os.symlink(target, name, dir_fd=parent_fd)
            except FileExistsError:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_aparecio"}
            try:
                os.fsync(parent_fd)
            except OSError as exc:
                return _published_result(
                    o,
                    "unconfirmed",
                    "enlace publicado; no se pudo confirmar la durabilidad "
                    f"del directorio: {exc}",
                )
            return _published_result(o, "confirmed")
        # Archivo regular: re-verificar origen.
        if not os.path.lexists(o.src):
            return {"path": o.path, "status": "bloqueada", "detail": "origen_ya_no_existe"}
        if o.src_hash is not None and _sha(o.src) != o.src_hash:
            return {"path": o.path, "status": "bloqueada", "detail": "origen_cambio_desde_analisis"}
        dst_fd = -1
        dst_identity: tuple[int, int] | None = None
        if o.snap_repo_hash is None:
            try:
                os.lstat(name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            except OSError:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_aparecio"}
            else:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_aparecio"}
        else:
            try:
                dst_lstat = os.lstat(name, dir_fd=parent_fd)
            except FileNotFoundError:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_desaparecio"}
            except OSError:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_es_symlink_o_no_regular"}
            if stat_module.S_ISLNK(dst_lstat.st_mode):
                return {"path": o.path, "status": "bloqueada", "detail": "destino_es_symlink_o_no_regular"}
            if not stat_module.S_ISREG(dst_lstat.st_mode):
                return {"path": o.path, "status": "bloqueada", "detail": "destino_no_regular"}
            try:
                dst_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
            except OSError:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_es_symlink_o_no_regular"}
            fds.append(dst_fd)
            if fcntl is None:
                return {"path": o.path, "status": "bloqueada", "detail": "bloqueo_no_disponible"}
            try:
                fcntl.flock(dst_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_en_uso"}
            if _sha_fd(dst_fd) != o.snap_repo_hash:
                return {"path": o.path, "status": "bloqueada", "detail": "destino_cambio_desde_analisis"}
            dst_identity = (dst_lstat.st_dev, dst_lstat.st_ino)
        with open(o.src, "rb") as src_f:
            data = src_f.read()
        # Escritura en temporal exclusivo + publicación atómica. Si falla
        # cualquier etapa, el destino anterior permanece intacto. Al no
        # escribir en sitio, los hard links del destino conservan el
        # contenido anterior (no se modifica el inode compartido).
        if fcntl is None:
            return {"path": o.path, "status": "bloqueada", "detail": "bloqueo_temporal_no_disponible"}
        token = secrets.token_hex(16)
        tmp_name = f".gipler-tmp-{os.getpid()}-{token}"
        marker_name = _temp_marker_name(token)
        fd = -1
        published = False
        try:
            fd = os.open(
                tmp_name,
                os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o666,
                dir_fd=parent_fd,
            )
            fds.append(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise OSError(f"no se pudo bloquear el temporal: {exc}") from exc
            _write_temp_marker(parent_fd, marker_name, token, tmp_name, fd)
            _write_all(fd, data)
            os.fchmod(fd, o.src_mode)
            os.fsync(fd)
            if os.fstat(fd).st_size != len(data):
                raise OSError("el tamaño final no coincide con el origen")
            if o.src_hash is not None and _sha_fd(fd) != o.src_hash:
                raise OSError("el contenido final no coincide con el origen")
            if o.snap_repo_hash is None:
                # Publicación sin reemplazo: si el destino aparece, link falla
                # y nunca se sobrescribe el objeto concurrente.
                try:
                    os.link(
                        tmp_name,
                        name,
                        src_dir_fd=parent_fd,
                        dst_dir_fd=parent_fd,
                        follow_symlinks=False,
                    )
                except FileExistsError as exc:
                    raise _PublicationConflict("destino_aparecio") from exc
                try:
                    os.unlink(tmp_name, dir_fd=parent_fd)
                except OSError:
                    # El destino ya está publicado; el temporal queda huérfano
                    # sólo si el sistema de archivos impide desenlazarlo.
                    pass
                published = True
            else:
                # Revalidar identidad y contenido inmediatamente antes de
                # publicar. El flock impide la cooperación entre instancias
                # Gipler; escritores externos que lo ignoren siguen siendo una
                # limitación del sistema de archivos.
                try:
                    final_lstat = os.lstat(name, dir_fd=parent_fd)
                except FileNotFoundError as exc:
                    raise _PublicationConflict("destino_desaparecio") from exc
                except OSError as exc:
                    raise _PublicationConflict(
                        "destino_es_symlink_o_no_regular"
                    ) from exc
                if stat_module.S_ISLNK(final_lstat.st_mode):
                    raise _PublicationConflict("destino_es_symlink_o_no_regular")
                if not stat_module.S_ISREG(final_lstat.st_mode):
                    raise _PublicationConflict("destino_no_regular")
                if dst_identity != (final_lstat.st_dev, final_lstat.st_ino):
                    raise _PublicationConflict("destino_cambio_desde_analisis")
                if _sha_fd(dst_fd) != o.snap_repo_hash:
                    raise _PublicationConflict("destino_cambio_desde_analisis")
                os.replace(tmp_name, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                published = True
            _remove_temp_marker(parent_fd, marker_name)
        except _PublicationConflict as exc:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                fd = -1
            if not published:
                try:
                    os.unlink(tmp_name, dir_fd=parent_fd)
                except OSError:
                    pass
            _remove_temp_marker(parent_fd, marker_name)
            return {"path": o.path, "status": "bloqueada", "detail": exc.detail}
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                fd = -1
            if not published:
                try:
                    os.unlink(tmp_name, dir_fd=parent_fd)
                except OSError:
                    pass
            _remove_temp_marker(parent_fd, marker_name)
            raise
        try:
            os.fsync(parent_fd)
        except OSError as exc:
            return _published_result(
                o,
                "unconfirmed",
                "archivo publicado; no se pudo confirmar la durabilidad "
                f"del directorio: {exc}",
            )
        return _published_result(o, "confirmed")
    except PathEscape as e:
        return {"path": o.path, "status": "bloqueada", "detail": f"ruta_fuera_del_repo: {e}"}
    except OSError as e:
        if e.errno == errno.ELOOP:
            return {"path": o.path, "status": "bloqueada", "detail": "destino_es_symlink"}
        return {"path": o.path, "status": "error", "detail": str(e)}
    finally:
        for f in fds:
            try:
                os.close(f)
            except OSError:
                pass
