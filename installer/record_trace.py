"""Record relay diagnostics without saving credentials or conversation data."""

from __future__ import annotations

import ipaddress
import json
import logging
import pathlib
import sys
import threading
import traceback
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler

if sys.platform == "win32":
    import winreg

SETTINGS_KEY = r"Software\Ceratops Claude Relay"
MAX_TRACE_SIZE = 4 * 1024 * 1024


class RelayTrace(logging.Handler):
    """Own the current trace and its two rotated predecessors."""

    def __init__(self, directory: pathlib.Path | None, *, persist: bool = False) -> None:
        super().__init__(logging.WARNING)
        self.directory = directory
        self.persist = persist
        self.trace_lock = threading.RLock()
        self.enabled = False
        self.writer: RotatingFileHandler | None = None
        if persist:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SETTINGS_KEY) as key:
                    enabled, kind = winreg.QueryValueEx(key, "TraceEnabled")
            except FileNotFoundError:
                return
            self.enabled = kind == winreg.REG_DWORD and enabled == 1

    def set_enabled(self, enabled: bool) -> None:
        with self.trace_lock:
            if self.persist:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SETTINGS_KEY) as key:
                    winreg.SetValueEx(key, "TraceEnabled", 0, winreg.REG_DWORD, int(enabled))
            self.enabled = enabled
            if not enabled and self.writer is not None:
                self.writer.close()
                self.writer = None
            if enabled:
                self.event("trace.enabled")

    def event(self, name: str, **fields: int | float | bool | ipaddress.IPv4Address | None) -> None:
        """Write a fixed event name and typed metadata, never caller-supplied text."""
        with self.trace_lock:
            if not self.enabled or self.directory is None:
                return
            try:
                if self.writer is None:
                    self.directory.mkdir(parents=True, exist_ok=True)
                    self.writer = RotatingFileHandler(
                        self.directory / "relay.log", maxBytes=MAX_TRACE_SIZE,
                        backupCount=2, encoding="utf-8", delay=True,
                    )
                metadata = {
                    key: str(value) if isinstance(value, ipaddress.IPv4Address) else value
                    for key, value in fields.items()
                    if value is None or isinstance(value, (int, float, bool, ipaddress.IPv4Address))
                }
                entry = dict(time=datetime.now(UTC).isoformat(timespec="milliseconds"), event=name, **metadata)
                self.writer.handle(logging.LogRecord(
                    __name__, logging.INFO, "", 0, json.dumps(entry, separators=(",", ":")), (), None,
                ))
            except OSError as error:
                print(f"Could not write relay trace ({type(error).__name__}).", file=sys.stderr)

    def failure(self, name: str, error: BaseException, **fields: int | float | bool | None) -> None:
        if not self.enabled:
            return
        frames = traceback.extract_tb(error.__traceback__, limit=-8)
        stack = ">".join(f"{pathlib.Path(frame.filename).name}:{frame.lineno}" for frame in frames)
        self.event(
            f"{name}.{type(error).__name__}@{stack}",
            errno=getattr(error, "errno", None), winerror=getattr(error, "winerror", None),
            exit_code=getattr(error, "exit_code", getattr(error, "returncode", None)), **fields,
        )

    def emit(self, record: logging.LogRecord) -> None:
        name = f"server.{record.levelname}.{pathlib.Path(record.pathname).name}:{record.lineno}"
        if record.exc_info and record.exc_info[1] is not None:
            self.failure(name, record.exc_info[1])
        else:
            self.event(name)

    def close(self) -> None:
        with self.trace_lock:
            self.enabled = False
            if self.writer is not None:
                self.writer.close()
                self.writer = None
        super().close()
