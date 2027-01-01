#!/usr/bin/env python3
"""Build the native Android UI and sign it with the existing Windows credential."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import zipfile
from subprocess import run
from urllib.request import urlopen

ROOT = pathlib.Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android"
ASSET_BASE = "Ceratops-Claude-Relay"
ZXING_VERSION = "3.5.4"
ZXING_SHA256 = "71de5d89341b5fcf5dd89da7f44e84d825d0e084cdf3ec77c9abe26b0f0ceb13"


def sign_apk(source: pathlib.Path, output: pathlib.Path, tools: pathlib.Path, scratch: pathlib.Path) -> None:
    sys.path.insert(0, str(ROOT / "installer"))
    from credentials import read_credential

    signing_password = read_credential("android-signing-password")
    parts = [read_credential(f"android-signing-key-{index}") for index in range(3)]
    if signing_password is None or not all(parts):
        raise RuntimeError("Import the Android signing key into Windows Credential Manager before building.")
    key_file = scratch / "signing.p12"
    try:
        key_file.write_bytes(base64.b64decode(b"".join(part for part in parts if part is not None), validate=True))
        command = [
            "java", "-jar", str(tools / "lib" / "apksigner.jar"), "sign",
            "--ks", str(key_file), "--ks-key-alias", "relay",
            "--ks-pass", "env:CERATOPS_ANDROID_STORE_PASSWORD",
            "--v4-signing-enabled", "false", "--out", str(output), str(source),
        ]
        result = run(
            command,
            env={**os.environ, "CERATOPS_ANDROID_STORE_PASSWORD": signing_password.decode()},
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if result.returncode:
            raise RuntimeError(
                f"{command!r} exited {result.returncode}.\n"
                f"stdout:\n{result.stdout or '[empty]'}\nstderr:\n{result.stderr or '[empty]'}"
            )
    finally:
        key_file.unlink(missing_ok=True)


def build_apk(args: argparse.Namespace) -> None:
    sdk_home = os.environ.get("ANDROID_HOME")
    if not sdk_home:
        raise RuntimeError("Set ANDROID_HOME to the Android SDK directory.")
    sdk = pathlib.Path(sdk_home)
    android_jar = sdk / "platforms" / "android-36" / "android.jar"
    tools = sdk / "build-tools" / "36.0.0"
    if not android_jar.is_file() or not (tools / "lib" / "apksigner.jar").is_file():
        raise RuntimeError("Install Android SDK platform 36 and build tools 36.0.0.")
    parts = [int(part) for part in args.version.split(".")]
    if len(parts) != 3 or not all(0 <= part <= 999 for part in parts):
        raise ValueError(f"Invalid Android version {args.version!r}.")
    version_code = parts[0] * 1_000_000 + parts[1] * 1000 + parts[2]
    filename = f"{ASSET_BASE}-{args.version}.apk"

    args.temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="_android-build-", dir=args.temporary_root) as directory:
        scratch = pathlib.Path(directory)
        zxing_jar = scratch / "zxing.jar"
        zxing_url = f"https://repo.maven.apache.org/maven2/com/google/zxing/core/{ZXING_VERSION}/core-{ZXING_VERSION}.jar"
        with urlopen(zxing_url, timeout=45) as response:
            jar = response.read()
        if hashlib.sha256(jar).hexdigest() != ZXING_SHA256:
            raise RuntimeError("The ZXing JAR differs from the pinned checksum.")
        zxing_jar.write_bytes(jar)
        notices = {}
        for name in ("LICENSE", "NOTICE"):
            with urlopen(f"https://raw.githubusercontent.com/zxing/zxing/zxing-{ZXING_VERSION}/{name}", timeout=30) as response:
                notices[f"ZXing-{name}.txt"] = response.read()
        classes = scratch / "classes"
        classes.mkdir()
        app_jar = scratch / "app.jar"
        compiled_resources = scratch / "resources.zip"
        base = scratch / "base.apk"
        aligned = scratch / "aligned.apk"
        signed = scratch / filename
        aapt = str(tools / "aapt2.exe")
        commands = [
            ["javac", "--release", "8", "-encoding", "UTF-8",
             "-cp", os.pathsep.join((str(android_jar), str(zxing_jar))),
             "-d", str(classes), *(str(source) for source in sorted(ANDROID.glob("*.java")))],
            ["jar", "cf", str(app_jar), "-C", str(classes), "."],
            ["java", "-cp", str(tools / "lib" / "d8.jar"), "com.android.tools.r8.D8",
             "--min-api", "26", "--lib", str(android_jar), "--output", str(scratch),
             str(app_jar), str(zxing_jar)],
            [aapt, "compile", "--dir", str(ANDROID / "res"), "-o", str(compiled_resources)],
            [aapt, "link", "-I", str(android_jar),
             "--manifest", str(ANDROID / "AndroidManifest.xml"), "--version-name", args.version,
             "--version-code", str(version_code), "-o", str(base), str(compiled_resources)],
        ]
        for command in commands:
            result = run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if result.returncode:
                raise RuntimeError(
                    f"{command!r} exited {result.returncode}.\n"
                    f"stdout:\n{result.stdout or '[empty]'}\nstderr:\n{result.stderr or '[empty]'}"
                )
        with zipfile.ZipFile(base, "a", compression=zipfile.ZIP_DEFLATED) as package:
            package.write(scratch / "classes.dex", "classes.dex")
            package.write(ROOT / "LICENSE", "LICENSE")
            for name, contents in notices.items():
                package.writestr(name, contents)
        command = [str(tools / "zipalign.exe"), "-f", "4", str(base), str(aligned)]
        result = run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError(
                f"{command!r} exited {result.returncode}.\n"
                f"stdout:\n{result.stdout or '[empty]'}\nstderr:\n{result.stderr or '[empty]'}"
            )
        sign_apk(aligned, signed, tools, scratch)
        args.artifact_directory.mkdir(parents=True, exist_ok=True)
        signed.replace(args.artifact_directory / filename)

    args.build_receipt.write_text(json.dumps({
        "schema": "ceratops-builder-output", "status": "passed",
        "installationArtifactPath": filename, "artifacts": [{"path": filename, "type": "android-apk"}],
    }), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--artifact-directory", required=True, type=pathlib.Path)
    parser.add_argument("--temporary-root", required=True, type=pathlib.Path)
    parser.add_argument("--build-receipt", required=True, type=pathlib.Path)
    build_apk(parser.parse_args())
