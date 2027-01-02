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
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{F9EAC467-6C0B-4573-9AE9-45AF64BFBBF0}_is1"


def set_diagnostic_tracing(trace: RelayTrace, enabled: bool) -> None:
    import win32api

    try:
        if trace.enabled != enabled:
            trace.set_enabled(enabled)
    except OSError as error:
        trace.failure("trace.setting.failed", error)
        win32api.MessageBox(0, "Windows could not save the tracing setting.", APP_NAME)
    else:
        state = "on" if trace.enabled else "off"
        win32api.MessageBox(0, f"Diagnostic tracing is {state}.", APP_NAME)


def open_trace_folder(trace: RelayTrace) -> None:
    import win32api

    if trace.directory is not None and trace.directory.is_dir():
        os.startfile(trace.directory)
    else:
        win32api.MessageBox(0, "Enable tracing to create the trace folder.", APP_NAME)


def start_tray(trace: RelayTrace, stop: threading.Event, updates: RelayUpdates) -> Any:
    from lightpytray import LightPyTray

    menu = [
        (f"Version {updates.version}", None),
        ("Check for updates", updates.check),
        (None, None),
        ("Enable diagnostic tracing", partial(set_diagnostic_tracing, trace, True)),
        ("Disable diagnostic tracing", partial(set_diagnostic_tracing, trace, False)),
        ("Open trace folder", partial(open_trace_folder, trace)),
        ("Exit relay", stop.set),
    ]
    # The native window and menu are both created by the library's tray thread.
    tray = LightPyTray(
        icon_path=str(pathlib.Path(__file__).with_name("relay.ico")),
        tooltip=APP_NAME,
        menu_items=menu,
        quit_button=(None, None),
    )
    notify = partial(tray.show_balloon, APP_NAME, no_sound=True)
    tray.start()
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
