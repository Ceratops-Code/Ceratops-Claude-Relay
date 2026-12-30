"""Start the installed Windows relay and own its tray controls."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack
from functools import partial
from typing import Any
from urllib.request import urlopen

from manage_updates import RelayUpdates
from record_trace import RelayTrace

APP_NAME = "Ceratops Claude Relay"
TRACE_MENU_LABEL = "Diagnostic tracing"
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{F9EAC467-6C0B-4573-9AE9-45AF64BFBBF0}_is1"


def toggle_trace(tray: Any, *, trace: RelayTrace) -> None:
    try:
        trace.set_enabled(not trace.enabled)
    except OSError as error:
        trace.failure("trace.setting.failed", error)
        tray.show_balloon(APP_NAME, "Windows could not save the tracing setting.", no_sound=True)
    tray.set_menu_item_state(TRACE_MENU_LABEL, checked=trace.enabled)


def open_trace_folder(tray: Any, trace: RelayTrace) -> None:
    if trace.directory is not None and trace.directory.is_dir():
        os.startfile(trace.directory)
    else:
        tray.show_balloon(APP_NAME, "Enable tracing to create the trace folder.", no_sound=True)


def start_tray(trace: RelayTrace, stop: threading.Event, updates: RelayUpdates) -> Any:
    from lightpytray import LightPyTray

    tray = LightPyTray(tooltip=APP_NAME, quit_button=(None, None))
    notify = partial(tray.show_balloon, APP_NAME, no_sound=True)
    tray.start()
    version = f"Version {updates.version}"
    menu = [
        (version, None),
        ("Check for updates", updates.check),
        (None, None),
        (TRACE_MENU_LABEL, partial(toggle_trace, tray, trace=trace)),
        ("Open trace folder", partial(open_trace_folder, tray, trace)),
        ("Exit relay", stop.set),
    ]
    # The tray library creates its Windows window on a separate message thread.
    for _ in range(40):
        try:
            tray.update_menu(menu)
            tray.set_menu_item_state(version, enabled=False)
            tray.set_menu_item_state(TRACE_MENU_LABEL, checked=trace.enabled)
        except RuntimeError:
            stop.wait(0.025)
        else:
            break
    else:
        tray.stop()
        raise RuntimeError("The Windows tray icon could not start.")
    threading.Thread(target=updates.run, args=(notify,), name="relay-updates", daemon=True).start()
    return tray


def main() -> None:
    import winreg

    import win32api
    import win32event

    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    with ExitStack() as resources:
        trace: RelayTrace | None = None
        try:
            if sys.argv[1:] == ["--install-claude"]:
                cli = pathlib.Path.home() / ".local" / "bin" / "claude.exe"
                if not cli.is_file():
                    with tempfile.TemporaryDirectory(prefix="ceratops-claude-") as temporary:
                        installer = pathlib.Path(temporary) / "install.cmd"
                        with urlopen("https://claude.ai/install.cmd", timeout=60) as response:
                            installer.write_bytes(response.read())
                        subprocess.run(["cmd.exe", "/d", "/c", str(installer)], check=True)
                return

            mutex = win32event.CreateMutex(None, True, "Local\\CeratopsClaudeRelay")
            already_running = win32api.GetLastError() == 183
            resources.callback(mutex.Close)
            if already_running:
                raise RuntimeError("Ceratops Claude Relay is already running.")
            directory = pathlib.Path(os.environ["LOCALAPPDATA"]) / APP_NAME / "trace"
            trace = RelayTrace(directory, persist=True)
            resources.callback(trace.close)
            trace.event("relay.launch", pid=os.getpid())

            from relay import start_relay

            trace.event("relay.imported")
            stop = threading.Event()
            resources.callback(stop.set)
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                    installed_version = str(winreg.QueryValueEx(key, "DisplayVersion")[0])
            except OSError as error:
                trace.failure("relay.version.unavailable", error)
                installed_version = "unavailable"
            updates = RelayUpdates(installed_version, directory.parent / "updates", trace, stop)
            icon = start_tray(trace, stop, updates)
            resources.callback(icon.stop)
            trace.event("tray.started")
            logger = logging.getLogger("uvicorn.error")
            logger.addHandler(trace)
            resources.callback(logger.removeHandler, trace)
            asyncio.run(start_relay(trace=trace, stop=stop))
        except KeyboardInterrupt:
            if trace is not None:
                trace.event("relay.interrupted")
        except Exception as error:
            if trace is not None:
                trace.failure("relay.failed", error)
            raise SystemExit(f"{APP_NAME}: {error}") from error


if __name__ == "__main__":
    main()
