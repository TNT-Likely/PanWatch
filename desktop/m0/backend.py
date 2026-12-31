"""Entry point for the internal, frozen desktop candidate."""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import socket
import sys
from xml.sax.saxutils import escape


def configure_resources(bundle: Path, data_dir: Path, resources: ExitStack) -> None:
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundle / "browsers")
    if sys.platform == "darwin":
        os.environ["PANWATCH_CHROMIUM_SOFTWARE_RENDERING"] = "1"
    native_dir = bundle / "native"
    if sys.platform == "win32" and native_dir.is_dir():
        resources.enter_context(os.add_dll_directory(str(native_dir)))
    fonts = bundle / "fonts"
    if fonts.is_dir():
        cache = data_dir / "font-cache"
        cache.mkdir(exist_ok=True)
        config = data_dir / "fontconfig.xml"
        config.write_text(
            '<?xml version="1.0"?>\n<fontconfig>\n'
            f"<dir>{escape(fonts.as_posix())}</dir>\n"
            f"<cachedir>{escape(cache.as_posix())}</cachedir>\n"
            "</fontconfig>\n",
            encoding="utf-8",
        )
        os.environ["FONTCONFIG_FILE"] = str(config)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--self-test", type=Path)
    parser.add_argument("--remote-origin")
    parser.add_argument("--static-dir", type=Path)
    parser.add_argument("--controlled-shutdown", action="store_true")
    parser.add_argument("--offline-fixture", action="store_true")
    options = parser.parse_args()
    frozen = getattr(sys, "frozen", False)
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
            lambda port: create_remote_app(static_dir.resolve(), options.remote_origin, local_port=port),
            port=options.port,
            controlled_shutdown=options.controlled_shutdown,
        )

    data_dir = options.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ.setdefault("APP_VERSION", "0.27.0-m0")
    os.environ["PLAYWRIGHT_SKIP_BROWSER_INSTALL"] = "1"

    with ExitStack() as resources:
        if frozen:
            configure_resources(Path(sys._MEIPASS), data_dir, resources)

        if options.self_test:
            from m0_native import main as test_native

            return test_native(["--evidence-dir", str(options.self_test.resolve())])

        if options.offline_fixture:
            from m0_http import offline_socket_guard

            sys.addaudithook(offline_socket_guard)

        from server import app

        return serve_candidate(
            lambda _port: app,
            port=options.port,
            controlled_shutdown=options.controlled_shutdown or options.offline_fixture,
        )


def serve_candidate(create_app, *, port: int, controlled_shutdown: bool) -> int:
    import threading
    import uvicorn

    with socket.socket() as listener:
        if sys.platform != "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        bound_port = listener.getsockname()[1]
        configuration = uvicorn.Config(create_app(bound_port), timeout_graceful_shutdown=5)
        server = uvicorn.Server(configuration)

        def stop_fixture() -> None:
            if sys.stdin.readline().strip() == "stop":
                server.should_exit = True

        if controlled_shutdown:
            threading.Thread(target=stop_fixture, daemon=True).start()
        print(f"M0_LISTENER={bound_port}", flush=True)
        server.run(sockets=[listener])
        return 0 if server.started else 1


if __name__ == "__main__":
    raise SystemExit(main())
