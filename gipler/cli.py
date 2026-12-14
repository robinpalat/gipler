"""CLI de Gipler (basada exclusivamente en perfiles).

Uso:
  python -m gipler.cli [--lang system|es|en|C] analyze-profile PROFILE_ID [--out INFORME]
  python -m gipler.cli [--lang system|es|en|C] profile-list
  python -m gipler.cli [--lang system|es|en|C] tui --profile PROFILE_ID [--demo]
  python -m gipler.cli [--lang system|es|en|C] desktop [--uninstall] [--exec ORDEN] [--data-home DIR]
"""
from __future__ import annotations

import argparse
import os
import sys

from PySide6.QtCore import QCoreApplication

EXIT_OK = 0
EXIT_PROFILE_ERROR = 1
EXIT_PARTIAL_PROFILES = EXIT_PROFILE_ERROR
EXIT_NO_VALID_PROFILES = 2
EXIT_PROFILE_ROOT_ERROR = 3
EXIT_AUTHORITY_ERROR = 4


def _cli_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.CLI", source)


def _write_profile_errors(report: list[tuple[str, str]]) -> None:
    for profile_id, error in report:
        label = profile_id or _cli_text("raíz de perfiles")
        sys.stderr.write(f"  {label}: {error}\n")


def _engine_config_directory(value: str | None) -> str:
    if value:
        return os.path.abspath(os.path.expanduser(value))
    from .profile import engine_config_root

    return engine_config_root()


def _source_text(source: str) -> str:
    return {
        "config": _cli_text("configuración de la instalación"),
        "environment": _cli_text("variable de entorno"),
        "explicit": _cli_text("inicio explícito"),
        "environment+config": _cli_text("entorno y configuración"),
        "explicit+config": _cli_text("inicio explícito y configuración"),
        "runtime": _cli_text("compartida con otra instancia activa"),
    }.get(source, source or _cli_text("desconocido"))


def _integrity_text(integrity: str) -> str:
    return {
        "ok": _cli_text("correcta"),
        "missing": _cli_text("aún no inicializada"),
        "incompatible": _cli_text("incompatible"),
        "corrupted": _cli_text("dañada"),
        "unreadable": _cli_text("no accesible"),
        "disabled": _cli_text("no aplica"),
    }.get(integrity, integrity)


def _authority_status_text(status) -> str:
    if not status.enabled:
        lines = [_cli_text("Coordinación duradera: desactivada")]
        if status.config_path:
            lines.append(f"  {_cli_text('Configuración')}: {status.config_path}")
        running = [
            instance for instance in status.runtime_instances
            if instance.alive is not False
        ]
        if running:
            lines.append(
                "  " + _cli_text(
                    "Otra instancia está usando la coordinación duradera:"
                )
            )
            for instance in running:
                lines.append(
                    f"    PID {instance.process_id} · {instance.host} · "
                    f"{instance.database_path}"
                )
        if status.runtime_error:
            lines.append(
                f"  {_cli_text('Diagnóstico')}: {status.runtime_error}"
            )
        return "\n".join(lines) + "\n"
    lines = [
        _cli_text("Coordinación duradera: activa")
        + f" ({_source_text(status.source)})",
        f"  {_cli_text('Base de datos')}: {status.database_path}",
        f"  {_cli_text('Bloqueos')}: {status.lock_directory}",
        f"  {_cli_text('Esquema')}: v{status.schema_version}",
        f"  {_cli_text('Integridad')}: {_integrity_text(status.integrity)}",
    ]
    if status.integrity == "missing":
        lines.append(
            f"  {_cli_text('Diagnóstico')}: "
            + _cli_text(
                "la base de datos aún no se ha inicializado; se creará "
                "al abrir operaciones"
            )
        )
    elif status.error:
        lines.append(f"  {_cli_text('Diagnóstico')}: {status.error}")
    if status.runtime_instances:
        running = sum(
            1 for instance in status.runtime_instances
            if instance.alive is not False
        )
        lines.append(
            f"  {_cli_text('Procesos con coordinación')}: {running}"
        )
    if status.runtime_error:
        lines.append(
            f"  {_cli_text('Diagnóstico de instancias')}: "
            f"{status.runtime_error}"
        )
    if status.acquisition_counts:
        rendered = ", ".join(
            f"{key}={value}"
            for key, value in sorted(status.acquisition_counts.items())
        )
        lines.append(f"  {_cli_text('Adquisiciones')}: {rendered}")
    if not status.pending:
        lines.append(f"  {_cli_text('Pendientes')}: 0")
        return "\n".join(lines) + "\n"
    lines.append(
        f"  {_cli_text('Pendientes')}: {len(status.pending)}"
    )
    for item in status.pending:
        lines.append(
            f"  - {item.acquisition_id} [{item.state}] "
            f"{_cli_text('ejecución')}={item.execution_id or '-'}"
        )
        if item.creation_state not in {"LINKED", "B_CREATED"}:
            lines.append(
                f"    {_cli_text('Fase de creación')}: "
                f"{item.creation_state}"
            )
        if item.recovery_reason:
            lines.append(f"    {_cli_text('Motivo')}: {item.recovery_reason}")
        if item.owner_alive is not None:
            lines.append(
                f"    {_cli_text('Propietario vivo')}: "
                f"{'sí' if item.owner_alive else 'no'}"
            )
        for lease in item.leases:
            lines.append(
                f"    {lease.kind} {lease.path} "
                f"({lease.mode}, {lease.state})"
            )
    return "\n".join(lines) + "\n"


def _run_authority_command(args) -> int:
    from gipler_engine.authority.config import (
        DEFAULT_DATABASE_NAME,
        DEFAULT_NAMESPACE,
        AuthorityConfigError,
        read_authority_config,
        resolve_authority_config,
        write_authority_config,
    )
    from gipler_engine.authority.diagnostics import inspect_authority

    config_root = _engine_config_directory(args.engine_config)
    try:
        if args.command == "authority-enable":
            existing = read_authority_config(config_root) or {}
            selected = (
                (args.database or "").strip()
                or str(existing.get("database") or "").strip()
                or DEFAULT_DATABASE_NAME
            )
            namespace = (
                args.namespace or str(
                    existing.get("namespace_id") or ""
                ) or DEFAULT_NAMESPACE
            )
            resolved = os.path.abspath(os.path.expanduser(
                os.path.join(config_root, selected)
            ))
            try:
                from gipler_engine.authority.runtime import (
                    active_runtime_instances,
                )

                runtime = active_runtime_instances(config_root)
            except Exception as exc:  # noqa: BLE001 - fail closed
                sys.stderr.write(
                    _cli_text(
                        "No se puede activar: el estado de instancias de "
                        "coordinación no es válido. %1"
                    ).replace("%1", str(exc)) + "\n"
                )
                return EXIT_AUTHORITY_ERROR
            live = tuple(
                instance for instance in runtime
                if instance.alive is not False
            )
            live_databases = {
                instance.database_path for instance in live
                if instance.database_path
            }
            if len(live_databases) > 1 or (
                live_databases and resolved not in live_databases
            ):
                sys.stderr.write(
                    _cli_text(
                        "No se puede activar: otra instancia activa usa una "
                        "base de autoridad distinta. Deténgala o elija la "
                        "misma base."
                    ) + "\n"
                )
                return EXIT_AUTHORITY_ERROR
            probe = resolve_authority_config(
                config_root="",
                explicit_path=resolved,
                environ={},
            )
            existing = inspect_authority(probe)
            if existing.blocking:
                sys.stderr.write(
                    _cli_text(
                        "No se puede activar: la base de autoridad indicada "
                        "no es válida o no puede verificarse. %1"
                    ).replace("%1", existing.error) + "\n"
                )
                return EXIT_AUTHORITY_ERROR
            write_authority_config(
                config_root,
                enabled=True,
                database=selected,
                namespace_id=namespace,
            )
            config = resolve_authority_config(config_root=config_root)
            status = inspect_authority(config)
            sys.stdout.write(_authority_status_text(status))
            return EXIT_AUTHORITY_ERROR if status.blocking else EXIT_OK
        if args.command == "authority-disable":
            current = resolve_authority_config(config_root=config_root)
            existing = read_authority_config(config_root) or {}
            status = inspect_authority(current)
            if status.runtime_error:
                sys.stderr.write(
                    _cli_text(
                        "No se puede desactivar: no puede verificarse si "
                        "otra instancia usa la coordinación duradera. %1"
                    ).replace("%1", status.runtime_error) + "\n"
                )
                return EXIT_AUTHORITY_ERROR
            if any(
                instance.alive is not False
                for instance in status.runtime_instances
            ):
                sys.stderr.write(
                    _cli_text(
                        "No se puede desactivar: otra instancia sigue usando "
                        "la coordinación duradera. Deténgala antes de "
                        "desactivar."
                    ) + "\n"
                )
                return EXIT_AUTHORITY_ERROR
            if current.enabled:
                if status.blocking:
                    sys.stderr.write(
                        _cli_text(
                            "No se puede desactivar: la base de autoridad "
                            "no es válida o no puede verificarse. %1"
                        ).replace("%1", status.error) + "\n"
                    )
                    return EXIT_AUTHORITY_ERROR
                if status.pending:
                    sys.stderr.write(
                        _cli_text(
                            "No se puede desactivar: hay operaciones "
                            "pendientes o instancias que aún usan la "
                            "coordinación duradera. Deténgalas o reconozca "
                            "el estado antes de desactivar."
                        ) + "\n"
                    )
                    return EXIT_AUTHORITY_ERROR
            write_authority_config(
                config_root,
                enabled=False,
                database=str(existing.get("database") or ""),
                namespace_id=str(existing.get("namespace_id") or ""),
            )
            sys.stdout.write(
                _cli_text(
                    "Coordinación duradera desactivada. "
                    "La base de datos existente se conserva."
                ) + "\n"
            )
            return EXIT_OK
        config = resolve_authority_config(config_root=config_root)
        status = inspect_authority(config)
        if args.json:
            import dataclasses
            import json

            sys.stdout.write(
                json.dumps(
                    dataclasses.asdict(status),
                    indent=2,
                    sort_keys=True,
                    ensure_ascii=False,
                ) + "\n"
            )
        else:
            sys.stdout.write(_authority_status_text(status))
        if status.blocking:
            return EXIT_AUTHORITY_ERROR
        return EXIT_OK
    except AuthorityConfigError as exc:
        sys.stderr.write(
            _cli_text("Configuración de coordinación inválida: %1").replace(
                "%1", str(exc)
            ) + "\n"
        )
        return EXIT_AUTHORITY_ERROR
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        sys.stderr.write(
            _cli_text("No se pudo consultar la coordinación: %1").replace(
                "%1", f"{type(exc).__name__}: {exc}"
            ) + "\n"
        )
        return EXIT_AUTHORITY_ERROR


def main(argv: list[str] | None = None) -> int:
    from .i18n import remove_i18n
    from .i18n.cli import bootstrap_cli

    bootstrap_cli(argv)
    try:
        return _main(argv)
    finally:
        remove_i18n()


def _main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gipler-cli")
    p.add_argument(
        "--lang",
        choices=("system", "es", "en", "C"),
        default=None,
        help=_cli_text("Idioma de la interfaz (system/es/en/C)"),
    )
    p.add_argument(
        "--engine-config",
        default=None,
        help=_cli_text("Directorio de configuración del motor"),
    )
    sub = p.add_subparsers(dest="command", required=True)

    pa = sub.add_parser("analyze-profile", help=_cli_text("Informe de análisis comparativo de un perfil"))
    pa.add_argument("profile_id")
    pa.add_argument("--out", default="")

    sub.add_parser("profile-list", help=_cli_text("Listar perfiles persistidos"))

    t = sub.add_parser("tui", help=_cli_text("Interfaz curses de un perfil"))
    t.add_argument("--profile", required=True, help=_cli_text("ID del perfil persistido"))
    t.add_argument("--demo", action="store_true", help=_cli_text("Snapshot no interactivo"))

    d = sub.add_parser("desktop", help=_cli_text("Instalar/eliminar lanzador .desktop e iconos hicolor"))
    d.add_argument("--uninstall", action="store_true", help=_cli_text("Retira lo instalado"))
    d.add_argument("--exec", dest="exec_cmd", default=None, help=_cli_text("Orden Exec del lanzador"))
    d.add_argument("--data-home", default=None, help=_cli_text("Directorio XDG_DATA_HOME a usar"))

    status_parser = sub.add_parser(
        "authority-status",
        help=_cli_text("Estado de la coordinación duradera"),
    )
    status_parser.add_argument("--json", action="store_true")

    enable = sub.add_parser(
        "authority-enable",
        help=_cli_text("Activar la coordinación duradera para esta instalación"),
    )
    enable.add_argument("--database", default="")
    enable.add_argument("--namespace", default="")

    sub.add_parser(
        "authority-disable",
        help=_cli_text("Desactivar la coordinación duradera sin borrar datos"),
    )

    args = p.parse_args(argv)

    if args.command in {
        "authority-status", "authority-enable", "authority-disable",
    }:
        return _run_authority_command(args)

    if args.command == "desktop":
        from . import resources

        if args.uninstall:
            removed = resources.uninstall_desktop(home=args.data_home)
            sys.stdout.write(
                _cli_text("Retirado:\n") + "".join(
                    f"  {p}\n" for p in removed or [_cli_text("(nada)")]
                )
            )
            return 0
        written = resources.install_desktop(exec_cmd=args.exec_cmd, home=args.data_home)
        sys.stdout.write("Instalado:\n" + "".join(f"  {p}\n" for p in written))
        return 0

    if args.command == "profile-list":
        from .profile import ProfileError, list_profiles

        report: list[tuple[str, str]] = []
        try:
            profiles = list_profiles(report=report)
        except (ProfileError, OSError) as exc:
            sys.stderr.write(
                _cli_text("No se pudo acceder a la raíz de perfiles: %1").replace("%1", str(exc)) + "\n"
            )
            return EXIT_PROFILE_ROOT_ERROR
        root_error = next(
            (error for profile_id, error in report if not profile_id),
            "",
        )
        if root_error:
            sys.stderr.write(
                _cli_text("No se pudo acceder a la raíz de perfiles:\n  %1\n").replace("%1", root_error)
            )
            return EXIT_PROFILE_ROOT_ERROR
        profile_errors = [
            (profile_id, error)
            for profile_id, error in report
            if profile_id
        ]
        for profile in profiles:
            sys.stdout.write(f"{profile.id}\t{profile.name}\t{profile.work_dir}\n")
        if not profiles:
            if profile_errors:
                sys.stderr.write(_cli_text("No se pudo cargar ningún perfil.") + "\n")
                _write_profile_errors(profile_errors)
                return EXIT_NO_VALID_PROFILES
            sys.stdout.write(_cli_text("No hay perfiles.") + "\n")
            return EXIT_OK
        if profile_errors:
            sys.stderr.write(
                _cli_text("Advertencia: algunos perfiles no se pudieron cargar:\n")
            )
            _write_profile_errors(profile_errors)
            return EXIT_PARTIAL_PROFILES
        return EXIT_OK

    if args.command == "analyze-profile":
        from .profile import ProfileError, load_profile
        from .profile_analysis import analyze_profile
        from .report import render_profile

        try:
            profile = load_profile(args.profile_id)
            result = analyze_profile(profile)
            source_names = {
                source.id: source.name
                for source in sorted(profile.sources, key=lambda item: item.order)
                if source.enabled
            }
            text = render_profile(
                profile.name,
                result.work_dir,
                source_names,
                result.rows_by_source,
            )
            inventory_lines = ["## " + _cli_text("Inventario físico (Inicio)")]
            for entry in result.entries:
                inventory_lines.append(
                    f"{entry.path}\t{entry.kind}\t{entry.membership.state.value}\t"
                    f"{','.join(entry.membership.source_ids) or 'sin reconocimiento'}"
                )
            inventory_lines.extend(["", "## " + _cli_text("Excluidos")])
            if not result.inventory.excluded:
                inventory_lines.append(_cli_text("Ningún archivo excluido"))
            for entry in result.inventory.excluded:
                inherited = " (" + _cli_text("heredada") + ")" if entry.exclusion_inherited else ""
                inventory_lines.append(
                    f"{entry.path}\t{entry.exclusion_rule}{inherited}"
                )
            inventory_lines.extend(["", "## " + _cli_text("Indeterminados")])
            if not result.indeterminate:
                inventory_lines.append(_cli_text("Ningún archivo indeterminado"))
            for entry in result.indeterminate:
                inventory_lines.append(
                    f"{entry.path}\t{entry.membership.state.value}\t"
                    f"{','.join(entry.membership.reasons)}"
                )
            text += "\n".join(inventory_lines) + "\n"
        except (ProfileError, OSError) as exc:
            sys.stderr.write(
                _cli_text("No se pudo analizar el perfil %1: %2").replace(
                    "%1", args.profile_id
                ).replace("%2", str(exc)) + "\n"
            )
            return EXIT_PROFILE_ERROR
        if args.out:
            try:
                with open(args.out, "w", encoding="utf-8") as file:
                    file.write(text)
            except OSError as exc:
                sys.stderr.write(
                    _cli_text("No se pudo escribir el informe %1: %2").replace(
                        "%1", args.out
                    ).replace("%2", str(exc)) + "\n"
                )
                return EXIT_PROFILE_ERROR
        else:
            sys.stdout.write(text)
        return EXIT_OK

    from .profile import ProfileError
    from .tui import make_profile_state, run_profile_curses

    try:
        state = make_profile_state(args.profile)
    except (ProfileError, OSError) as exc:
        sys.stderr.write(
            _cli_text("No se pudo cargar el perfil %1: %2").replace(
                "%1", args.profile
            ).replace("%2", str(exc)) + "\n"
        )
        return EXIT_PROFILE_ERROR
    if args.demo:
        for view in state.views:
            state.active_view = view
            print(state.render_list())
            print(state.render_detail())
        return 0
    if not run_profile_curses(state):
        print(_cli_text("Sin terminal interactiva. Use --demo para inspeccionar."))
        for view in state.views:
            state.active_view = view
            print(state.render_list())
        print(state.render_detail())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
