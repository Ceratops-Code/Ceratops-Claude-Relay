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
from typing import Any
from urllib.request import urlopen

from manage_updates import RelayUpdates
from record_trace import RelayTrace

APP_NAME = "Ceratops Claude Relay"
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{F9EAC467-6C0B-4573-9AE9-45AF64BFBBF0}_is1"


def toggle_trace(icon: Any, item: Any = None, *, trace: RelayTrace) -> bool:
    if item is None:
        return trace.enabled
    try:
        trace.set_enabled(not trace.enabled)
    except OSError as error:
        trace.failure("trace.setting.failed", error)
        icon.notify("Windows could not save the tracing setting.")
    return trace.enabled


def open_trace_folder(icon: Any, _item: Any, trace: RelayTrace) -> None:
    if trace.directory is not None and trace.directory.is_dir():
        os.startfile(trace.directory)
    else:
        icon.notify("Enable tracing to create the trace folder.")


def exit_relay(_icon: Any, _item: Any, stop: threading.Event) -> None:
    stop.set()


def start_tray(trace: RelayTrace, stop: threading.Event, updates: RelayUpdates) -> Any:
    from functools import partial

    import pystray
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 61, 61), radius=12, fill="#5536a4")
    draw.line((16, 24, 47, 24), fill="white", width=5)
    draw.line((16, 40, 47, 40), fill="white", width=5)
    draw.polygon(((39, 15), (49, 24), (39, 33)), fill="white")
    draw.polygon(((24, 31), (14, 40), (24, 49)), fill="white")
    menu = pystray.Menu(
        pystray.MenuItem(f"Version {updates.version}", None, enabled=False),
        pystray.MenuItem("Check for updates", updates.check),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Diagnostic tracing", partial(toggle_trace, trace=trace),
            checked=partial(toggle_trace, trace=trace),
        ),
        pystray.MenuItem("Open trace folder", partial(open_trace_folder, trace=trace)),
        pystray.MenuItem("Exit relay", partial(exit_relay, stop=stop)),
    )
    icon = pystray.Icon("CeratopsClaudeRelay", image, APP_NAME, menu)
    threading.Thread(target=icon.run, name="relay-tray", daemon=True).start()
    threading.Thread(target=updates.run, args=(icon,), name="relay-updates", daemon=True).start()
    return icon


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
