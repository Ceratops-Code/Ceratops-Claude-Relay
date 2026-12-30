"""Offer stable Windows relay updates from the project's GitHub releases."""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import threading
import time
import webbrowser
from collections.abc import Callable
from functools import partial
from typing import TypedDict
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from record_trace import RelayTrace

REPOSITORY = "Ceratops-Code/Ceratops-Claude-Relay"
LATEST_RELEASE = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
DOWNLOAD_ROOT = f"https://github.com/{REPOSITORY}/releases/download"
RELEASE_VERSION = r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}"
INSTALLER_NAME = "Ceratops-Claude-Relay-Setup"
CHECK_INTERVAL = 3600
MAX_ASSET_SIZE = 256 * 1024 * 1024


class ReleaseInstaller(TypedDict):
    version: str
    name: str
    url: str
    sha256: str
    size: int


class RelayUpdates:
    """Serialize checks, prompts and installer launches in one tray worker."""

    def __init__(
        self, version: str, directory: pathlib.Path, trace: RelayTrace, stop: threading.Event,
    ) -> None:
        self.version = version
        self.directory = directory
        self.trace = trace
        self.stop = stop
        self.requested = threading.Event()
        self.declined: str | None = None

    def run(self, notify: Callable[[str], None]) -> None:
        manual = False
        while not self.stop.is_set():
            consented = False
            try:
                self.clean_downloads()
                self.trace.event("update.check", manual=manual)
                if not re.fullmatch(RELEASE_VERSION, self.version):
                    raise ValueError("The installed version could not be read.")
                try:
                    with urlopen(Request(LATEST_RELEASE, headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "Ceratops-Claude-Relay",
                    }), timeout=15) as response:
                        if response.geturl() != LATEST_RELEASE:
                            raise ValueError("GitHub redirected the release metadata request.")
                        release = json.loads(response.read(2 * 1024 * 1024))
                except HTTPError as error:
                    if error.code != 404:
                        raise
                    release = None
                    error.close()
                update = self.find_update(release)
                if update is None:
                    self.trace.event("update.current")
                    if manual:
                        notify(f"Ceratops Claude Relay {self.version} is up to date.")
                elif manual or self.declined != update["version"]:
                    self.trace.event("update.offered", manual=manual)
                    consented = not self.stop.is_set() and self.show_update(update)
                    if consented:
                        self.trace.event("update.accepted")
                        notify(f"Downloading Windows relay {update['version']}.")
                        path = self.download_installer(update)
                        self.launch_installer(path)
                        return
                    self.declined = update["version"]
                    self.trace.event("update.declined")
            except Exception as error:
                self.trace.failure("update.failed", error)
                if manual or consented:
                    notify("The update could not be completed. Try Check for updates again.")
            manual = self.requested.wait(CHECK_INTERVAL)
            self.requested.clear()

    def check(self) -> None:
        self.requested.set()

    def find_update(self, release: object) -> ReleaseInstaller | None:
        if release is None:
            return None
        if not isinstance(release, dict):
            raise ValueError("GitHub returned an invalid release.")
        tag = release.get("tag_name")
        if (release.get("draft") is not False or release.get("prerelease") is not False
                or not isinstance(tag, str) or not re.fullmatch(f"v{RELEASE_VERSION}", tag)):
            return None
        version = tag[1:]
        if tuple(map(int, version.split("."))) <= tuple(map(int, self.version.split("."))):
            return None
        if release.get("immutable") is not True:
            raise ValueError("GitHub did not mark the release immutable.")
        name = f"{INSTALLER_NAME}-{version}.exe"
        url = f"{DOWNLOAD_ROOT}/{tag}/{name}"
        assets = release.get("assets")
        if not isinstance(assets, list):
            raise ValueError("GitHub did not return the release assets.")
        matching = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name]
        if len(matching) != 1:
            raise ValueError("The release must have exactly one matching Windows installer.")
        asset = matching[0]
        digest = asset.get("digest")
        size = asset.get("size")
        if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != url
                or not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
                or type(size) is not int or not 0 < size <= MAX_ASSET_SIZE):
            raise ValueError("The installer has invalid GitHub download metadata.")
        return ReleaseInstaller(version=version, name=name, url=url, sha256=digest[7:], size=size)

    def show_update(self, update: ReleaseInstaller) -> bool:
        import tkinter as tk
        from tkinter import ttk

        window = tk.Tk()
        try:
            window.title("Ceratops Claude Relay Update")
            window.attributes("-topmost", True)
            window.minsize(670, 0)
            panel = ttk.Frame(window, padding=20)
            panel.pack(fill="both", expand=True)
            ttk.Label(panel, text=f"Update {self.version} to {update['version']}?").pack(anchor="w")
            ttk.Label(panel, text="Setup will restart the Windows relay after installation.").pack(anchor="w", pady=(4, 16))
            url = tk.StringVar(window, value=update["url"])
            link = ttk.Entry(panel, textvariable=url, state="readonly", exportselection=False)
            link.pack(fill="x")
            link.selection_range(0, tk.END)
            actions = ttk.Frame(panel)
            actions.pack(fill="x", pady=(12, 0))
            ttk.Button(actions, text="Open download link", command=partial(webbrowser.open, update["url"])).pack(side="left")
            ttk.Button(actions, text="Copy link", command=partial(link.event_generate, "<<Copy>>")).pack(side="left", padx=6)
            accepted = tk.BooleanVar(window, value=False)
            window.protocol("WM_DELETE_WINDOW", partial(accepted.set, False))
            ttk.Button(actions, text="Install", command=partial(accepted.set, True)).pack(side="right")
            decline = ttk.Button(actions, text="Decline", command=partial(accepted.set, False))
            decline.pack(side="right", padx=6)
            decline.focus_set()
            window.wait_variable(accepted)
            return accepted.get()
        finally:
            window.destroy()

    def download_installer(self, update: ReleaseInstaller) -> pathlib.Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.is_symlink() or self.directory.is_junction():
            raise OSError("The update directory cannot be a link.")
        target = self.directory / update["name"]
        partial_file = target.with_suffix(".exe.partial")
        partial_file.unlink(missing_ok=True)
        digest = hashlib.sha256()
        received = 0
        deadline = time.monotonic() + 180
        try:
            with urlopen(update["url"], timeout=15) as response:
                destination = urlsplit(response.geturl())
                if destination.scheme != "https" or destination.hostname not in (
                    "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
                ):
                    raise ValueError("GitHub redirected the installer to an unexpected host.")
                with partial_file.open("xb") as output:
                    for chunk in iter(partial(response.read, 256 * 1024), b""):
                        received += len(chunk)
                        if received > update["size"] or time.monotonic() >= deadline or self.stop.is_set():
                            raise OSError("The installer download stopped before completion.")
                        digest.update(chunk)
                        output.write(chunk)
            if received != update["size"] or digest.hexdigest() != update["sha256"]:
                raise ValueError("The downloaded installer does not match the release checksum.")
            partial_file.replace(target)
        finally:
            partial_file.unlink(missing_ok=True)
        self.trace.event("update.downloaded", bytes_received=received)
        return target

    def launch_installer(self, path: pathlib.Path) -> None:
        import pythoncom
        from win32com.shell import shell, shellcon

        if self.stop.is_set():
            path.unlink(missing_ok=True)
            return
        try:
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            try:
                shell.ShellExecuteEx(
                    fMask=shellcon.SEE_MASK_FLAG_DDEWAIT, lpVerb="open", lpFile=str(path),
                    lpParameters="/RESTARTRELAY /SILENT /NORESTART /SP-", nShow=1,
                )
            finally:
                pythoncom.CoUninitialize()
        except Exception:
            path.unlink(missing_ok=True)
            raise
        self.trace.event("update.setup.started")
        self.stop.set()

    def clean_downloads(self) -> None:
        if self.directory.is_symlink() or self.directory.is_junction():
            raise OSError("The update directory cannot be a link.")
        if not self.directory.is_dir():
            return
        for path in self.directory.iterdir():
            if re.fullmatch(rf"{INSTALLER_NAME}-{RELEASE_VERSION}\.exe(?:\.partial)?", path.name):
                try:
                    path.unlink(missing_ok=True)
                except PermissionError as error:
                    self.trace.failure("update.cleanup.deferred", error)
