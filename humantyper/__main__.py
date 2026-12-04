import ctypes
import logging
import os
import threading
from pathlib import Path

from . import __version__
from .single_instance import ActivationSignal, SingleInstance, show_already_running

log = logging.getLogger("humantyper.startup")
STARTUP_TIMEOUT = 45


def _startup_error(message: str, log_path: Path | None) -> None:
    if log_path:
        message += f"\n\nStartup log:\n{log_path}"
    ctypes.windll.user32.MessageBoxW(None, message, "Human Typer — Startup error",
                                    0x00010010)  # MB_SETFOREGROUND | MB_ICONERROR


def _run_desktop(activation: ActivationSignal) -> int:
    log_path = None
    handler = None
    try:
        directory = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "HumanTyper"
        directory.mkdir(parents=True, exist_ok=True)
        log_path = directory / "startup.log"
        handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        for logger in (log, logging.getLogger("pywebview"), logging.getLogger("humantyper.tray")):
            logger.setLevel(logging.INFO)
            logger.addHandler(handler)
    except OSError:
        log_path = None

    finished = threading.Event()

    def watch_startup() -> None:
        if finished.wait(STARTUP_TIMEOUT):
            return
        log.error("The interface did not finish loading in %s seconds", STARTUP_TIMEOUT)
        _startup_error("Human Typer's window did not finish loading. Check that the Microsoft "
                       "Edge WebView2 Runtime is installed and up to date, then reopen Human Typer.",
                       log_path)
        # The UI thread can be stuck inside WebView2 and unable to close normally.
        if not finished.is_set():
            os._exit(1)

    threading.Thread(target=watch_startup, daemon=True, name="startup-watchdog").start()
    try:
        log.info("Starting Human Typer %s", __version__)
        from .app import run

        run(finished, activation.requested)
        return 0
    except Exception as exc:
        finished.set()
        log.exception("Human Typer could not start or run")
        _startup_error(f"Human Typer could not open.\n\n{exc}", log_path)
        return 1
    finally:
        finished.set()
        if handler:
            for logger in (log, logging.getLogger("pywebview"), logging.getLogger("humantyper.tray")):
                logger.removeHandler(handler)
            handler.close()


def main() -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # sharp UI on scaled displays
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HumanTyper.App")
    except (AttributeError, OSError):
        pass

    instance = SingleInstance.acquire()
    if instance is None:
        if not ActivationSignal.request_show():
            show_already_running()
        return 0

    with instance:
        activation = ActivationSignal()
        try:
            return _run_desktop(activation)
        finally:
            activation.close()


if __name__ == "__main__":
    raise SystemExit(main())
