"""Entry point for the frozen desktop business service and remote gateway."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import sys


def configure_resources(bundle: Path, data_dir: Path, resources: ExitStack):
    from chart_runtime import configure_chart_runtime
    from pdf_resources import configure_pdf_resources

    if sys.platform == "darwin":
        os.environ["PANWATCH_CHROMIUM_SOFTWARE_RENDERING"] = "1"
    native_dir = bundle / "native"
    if sys.platform == "win32" and native_dir.is_dir():
        resources.enter_context(os.add_dll_directory(str(native_dir)))
    configure_pdf_resources(bundle, data_dir)
    return configure_chart_runtime(data_dir)


def resolve_frontend(directory: Path, executable: Path | None) -> Path:
    frontend = directory.resolve(strict=True)
    if executable is not None:
        resources = executable.resolve(strict=True).parent.parent
        installed = resources / "static"
        # Windows can spell the very same directory differently when launched
        # by the desktop host. Compare filesystem identity, including its
        # parent, so an alias cannot redirect the UI outside the installation.
        if not frontend.parent.samefile(resources) or not frontend.samefile(installed):
            raise ValueError("The frozen runtime must use its installed frontend")
        frontend = installed.resolve(strict=True)
    if not (frontend / "index.html").is_file():
        raise ValueError("The desktop frontend is unavailable")
    return frontend


def maintenance(options) -> int:
    import sqlite3
    from data_backup import (
        BackupError,
        create_backup,
        create_upgrade_checkpoint,
        inspect_backup,
        restore_backup,
        restore_upgrade_checkpoint,
    )

    try:
        if options.export_backup:
            result = create_backup(options.data_dir, options.export_backup)
        elif options.inspect_backup:
            result = inspect_backup(options.inspect_backup, scratch_dir=options.data_dir.parent)
        elif options.restore_backup:
            result = restore_backup(options.data_dir, options.restore_backup)
        elif options.restore_checkpoint:
            result = restore_upgrade_checkpoint(options.data_dir, options.restore_checkpoint)
        else:
            result = create_upgrade_checkpoint(options.data_dir)
    except (BackupError, OSError, sqlite3.Error) as exc:
        message = str(exc) if isinstance(exc, BackupError) else "The backup file or data directory could not be used."
        if isinstance(exc, FileExistsError):
            message = "A file with that name already exists. Choose a new backup filename."
        print(json.dumps({"message": message}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--self-test", type=Path)
    parser.add_argument("--skip-chart", action="store_true", help="Probe only the dependencies bundled for offline use")
    parser.add_argument("--remote-origin")
    parser.add_argument("--static-dir", type=Path)
    parser.add_argument("--controlled-shutdown", action="store_true")
    parser.add_argument("--offline-fixture", action="store_true")
    backup = parser.add_mutually_exclusive_group()
    backup.add_argument("--export-backup", type=Path)
    backup.add_argument("--inspect-backup", type=Path)
    backup.add_argument("--restore-backup", type=Path)
    backup.add_argument("--checkpoint", action="store_true")
    backup.add_argument("--restore-checkpoint", type=Path)
    options = parser.parse_args()
    if options.skip_chart and not options.self_test:
        parser.error("--skip-chart requires --self-test")
    if options.export_backup or options.inspect_backup or options.restore_backup or options.checkpoint or options.restore_checkpoint:
        if options.remote_origin or options.self_test:
            parser.error("Backup maintenance requires the local workspace.")
        return maintenance(options)
    frozen = getattr(sys, "frozen", False)
    production = os.environ.get("PANWATCH_DESKTOP_RUNTIME") == "1"
    session = os.environ.pop("PANWATCH_DESKTOP_SESSION", None) if production else None
    if production and not session:
        parser.error("The desktop host must provide a workspace session.")
    app_version = os.environ.setdefault("APP_VERSION", "0.27.0-m0")

    if options.remote_origin:
        if options.self_test:
            parser.error("--self-test requires the bundled business runtime")
        if frozen and options.static_dir:
            parser.error("The frozen gateway always uses its bundled frontend")
        static_dir = Path(sys._MEIPASS) / "static" if frozen else options.static_dir
        if static_dir is None:
            parser.error("--static-dir is required for the source gateway probe")
        from remote_gateway import create_remote_app

        return serve_candidate(
            lambda port: create_remote_app(
                static_dir.resolve(), options.remote_origin, local_port=port, session=session, app_version=app_version,
                server_compatibility_version=os.environ.get("PANWATCH_DESKTOP_SERVER_VERSION"),
            ),
            port=options.port,
            controlled_shutdown=options.controlled_shutdown,
            exit_on_pipe_close=production,
        )

    static = None
    if options.static_dir is not None:
        try:
            static = resolve_frontend(options.static_dir, Path(sys.executable) if frozen else None)
        except OSError:
            parser.error("The desktop frontend is unavailable")
        except ValueError as error:
            parser.error(str(error))

    data_dir = options.data_dir.absolute()
    os.environ["PLAYWRIGHT_SKIP_BROWSER_INSTALL"] = "1"

    with ExitStack() as resources:
        if production:
            from data_backup import recover_interrupted_restore, workspace_lock

            data_dir.parent.mkdir(parents=True, exist_ok=True)
            resources.enter_context(workspace_lock(data_dir))
            recover_interrupted_restore(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["DATA_DIR"] = str(data_dir)
        charts = configure_resources(Path(sys._MEIPASS), data_dir, resources) if frozen else None

        if options.self_test:
            from m0_native import CHECKS, main as test_native

            checks = ["--evidence-dir", str(options.self_test.resolve())]
            if options.skip_chart:
                for name in CHECKS:
                    if name != "chart":
                        checks.extend(["--check", name])
            return test_native(checks)

        if options.offline_fixture:
            from m0_http import offline_socket_guard

            sys.addaudithook(offline_socket_guard)

        if frozen and sys.platform == "win32":
            # Finish NumPy's native initialization before AkShare can load it
            # on a catalog worker while the HTTP thread pool starts.
            import numpy  # noqa: F401

        from server import app

        if static is not None:
            from server import register_spa_routes
            register_spa_routes(app, static)

        def local_workspace(port):
            if not production:
                return app
            from starlette.responses import JSONResponse
            from workspace import LoopbackWorkspace

            async def health():
                return JSONResponse(
                    {"status": "ok", "serviceVersion": app_version}, headers={"Cache-Control": "no-store"},
                )

            return LoopbackWorkspace(
                app, port, session=session, health=health, chart_status=charts.status if charts else None,
            )

        return serve_candidate(
            local_workspace,
            port=options.port,
            controlled_shutdown=options.controlled_shutdown or options.offline_fixture,
            exit_on_pipe_close=production,
        )


def serve_candidate(create_app, *, port: int, controlled_shutdown: bool, exit_on_pipe_close: bool = False) -> int:
    import threading
    import uvicorn

    with socket.socket() as listener:
        if sys.platform != "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        bound_port = listener.getsockname()[1]
        configuration = uvicorn.Config(create_app(bound_port), timeout_graceful_shutdown=5, proxy_headers=False)
        server = uvicorn.Server(configuration)

        def stop_backend() -> None:
            command = sys.stdin.readline()
            if command.strip() == "stop" or (not command and exit_on_pipe_close):
                server.should_exit = True

        if controlled_shutdown or exit_on_pipe_close:
            threading.Thread(target=stop_backend, daemon=True).start()
        print(f"M0_LISTENER={bound_port}", flush=True)
        server.run(sockets=[listener])
        return 0 if server.started else 1


if __name__ == "__main__":
    raise SystemExit(main())
