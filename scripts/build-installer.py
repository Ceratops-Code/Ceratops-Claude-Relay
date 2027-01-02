#!/usr/bin/env python3
"""Freeze the Python relay and package it with the accepted APK using Inno Setup."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "installer"
APP_NAME = "Ceratops-Claude-Relay"


def package_relay(scratch: pathlib.Path) -> pathlib.Path:
    """Build a one-folder executable so the installed runtime has a stable path."""
    output = scratch / "frozen"
    icon = INSTALLER / "relay.ico"
    command = [
        sys.executable, "-m", "PyInstaller", "--onedir", "--noconfirm",
        "--icon", str(icon), "--add-data", f"{icon}:.",
        "--name", APP_NAME, "--distpath", str(output), "--workpath", str(scratch / "work"),
        "--specpath", str(scratch), "--hidden-import", "uvicorn.loops.asyncio",
        "--hidden-import", "uvicorn.protocols.http.h11_impl",
        "--hidden-import", "uvicorn.lifespan.off",
        # win32cred imports this through its native extension when reading entries.
        "--hidden-import", "win32timezone",
        "--recursive-copy-metadata", "claude-agent-sdk",
        "--copy-metadata", "cryptography",
        "--copy-metadata", "lightpytray",
        "--copy-metadata", "pywin32",
        "--copy-metadata", "qrcode",
        "--copy-metadata", "uvicorn",
        "--copy-metadata", "pyinstaller",
        str(INSTALLER / "start_relay.py"),
    ]
    result = subprocess.run(
        command, cwd=INSTALLER,
        env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(scratch / "cache")},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        raise RuntimeError(
            f"{command!r} exited {result.returncode}.\n"
            f"stdout:\n{result.stdout or '[empty]'}\nstderr:\n{result.stderr or '[empty]'}"
        )
    bundle = output / APP_NAME
    shutil.copyfile(pathlib.Path(sys.base_prefix) / "LICENSE.txt", bundle / "Python-LICENSE.txt")
    return bundle


def build_installer(args: argparse.Namespace) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        raise ValueError(f"Invalid installer version {args.version!r}.")
    android = [
        pathlib.Path(path) for path in json.loads(args.artifacts).get("deliverables.packages.android-apk", [])
        if path.endswith(".apk")
    ]
    if len(android) != 1 or not android[0].is_file():
        raise ValueError("The SDLC must supply the accepted Android APK.")
    compiler = shutil.which("ISCC.exe") or str(
        pathlib.Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Inno Setup 6" / "ISCC.exe"
    )
    if not pathlib.Path(compiler).is_file():
        raise RuntimeError("Install Inno Setup 6.")
    args.temporary_root.mkdir(parents=True, exist_ok=True)
    args.artifact_directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="_win-build-", dir=args.temporary_root) as work:
        bundle = package_relay(pathlib.Path(work))
        command = [
            compiler, f"/DRelayBundle={bundle}",
            f"/DAndroidApk={android[0]}", f"/O{args.artifact_directory}",
            str(INSTALLER / "Install-Relay.iss"),
        ]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError(
                f"{command!r} exited {result.returncode}.\n"
                f"stdout:\n{result.stdout or '[empty]'}\nstderr:\n{result.stderr or '[empty]'}"
            )

    filename = f"{APP_NAME}-Setup-{args.version}.exe"
    args.build_receipt.write_text(json.dumps({
        "schema": "ceratops-builder-output", "status": "passed",
        "installationArtifactPath": filename, "artifacts": [{"path": filename, "type": "windows-installer"}],
    }), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--artifact-directory", required=True, type=pathlib.Path)
    parser.add_argument("--temporary-root", required=True, type=pathlib.Path)
    parser.add_argument("--build-receipt", required=True, type=pathlib.Path)
    parser.add_argument("--artifacts", required=True)
    build_installer(parser.parse_args())
