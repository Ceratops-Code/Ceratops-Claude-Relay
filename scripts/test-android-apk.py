#!/usr/bin/env python3
"""Exercise a signed APK with the real relay, model fixture, and emulator.

The emulator and relay own only temporary test state. ADB reverse exposes the
relay's ephemeral host port as 8443 inside this emulator. The APK must scan
the QR code, resume a session, and allow a real Claude Code Write request.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import runpy
import socket
import struct
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from collections import deque
from collections.abc import Mapping

import qrcode

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = "com.ceratops.clauderelay"
ANDROID_IMAGE = "system-images;android-36;default;x86_64"


def run_android_command(
    command: list[str], environment: Mapping[str, str], *,
    timeout: float = 30, input_text: str | None = None, check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run one SDK command with bounded output and a deadline."""
    try:
        result = subprocess.run(
            command, env=environment, input=input_text, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else error.stdout
        stderr = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else error.stderr
        raise RuntimeError(
            f"{command!r} exceeded {timeout:g} seconds. "
            f"stdout: {stdout or '[none]'}; stderr: {stderr or '[none]'}",
        ) from error
    if check and result.returncode:
        raise RuntimeError(
            f"{command!r} exited {result.returncode}.\n"
            f"stdout: {result.stdout[-3000:] or '[none]'}\nstderr: {result.stderr[-3000:] or '[none]'}",
        )
    return result


def make_camera_frame(path: pathlib.Path, pairing: dict[str, str]) -> None:
    """Place the QR in the visible central area of the virtual back camera."""
    code = qrcode.QRCode()
    code.add_data(json.dumps({**pairing, "address": "https://127.0.0.1:8443"}, separators=(",", ":")))
    matrix = code.get_matrix()
    width, height = 1280, 720
    scale = 330 // len(matrix)
    left, top = 350 - len(matrix) * scale // 2, 360 - len(matrix) * scale // 2
    pixels = [bytearray(b"\xff" * width) for _ in range(height)]
    for index, modules in enumerate(matrix):
        row = b"".join((b"\0" if dark else b"\xff") * scale for dark in modules)
        for offset in range(scale):
            pixels[top + index * scale + offset][left:left + len(row)] = row
    image = bytearray(b"\x89PNG\r\n\x1a\n")
    for kind, data in (
        (b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)),
        (b"IDAT", zlib.compress(b"".join(b"\0" + row for row in pixels))),
        (b"IEND", b""),
    ):
        image.extend(struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data)))
    path.write_bytes(image)


def wait_for_emulator(
    adb: list[str], name: str, emulator: subprocess.Popen[bytes], environment: Mapping[str, str],
) -> None:
    """Wait for the fresh AVD to boot, rejecting any other device on its port."""
    deadline = time.monotonic() + 130
    while time.monotonic() < deadline and emulator.poll() is None:
        result = run_android_command([*adb, "emu", "avd", "name"], environment, timeout=6, check=False)
        if result.returncode == 0 and result.stdout.strip():
            if result.stdout.splitlines()[0].strip() != name:
                raise RuntimeError("ADB found a different AVD on the selected emulator port.")
            boot = run_android_command(
                [*adb, "shell", "getprop", "sys.boot_completed"], environment, timeout=6, check=False,
            )
            if boot.returncode == 0 and boot.stdout.strip() == "1":
                return
        time.sleep(1)
    raise RuntimeError(f"Emulator {name} did not finish booting. Exit status: {emulator.poll()}.")


def read_screen(adb: list[str], environment: Mapping[str, str], expected: str, *, timeout: int = 40) -> ET.Element:
    """Return the accessibility node for a visible test label."""
    deadline = time.monotonic() + timeout
    seen = []
    screen = "/data/local/tmp/ceratops-window.xml"
    while time.monotonic() < deadline:
        dump = run_android_command([*adb, "shell", "uiautomator", "dump", screen], environment, timeout=12)
        if "dumped to" not in dump.stdout:
            time.sleep(0.25)
            continue
        result = run_android_command([*adb, "shell", "cat", screen], environment, timeout=8)
        nodes = ET.fromstring(result.stdout).iter("node")
        labels = [node for node in nodes if node.get("text") and node.get("enabled") == "true"]
        match = next((node for node in labels if node.attrib["text"].casefold() == expected.casefold()), None)
        if match is not None:
            return match
        seen = [node.attrib["text"] for node in labels]
        time.sleep(0.25)
    raise RuntimeError(f"Android did not show {expected!r}. Visible labels: {seen!r}")


def tap_control(adb: list[str], environment: Mapping[str, str], text: str) -> None:
    """Tap the center of the observed control instead of fixed screen coordinates."""
    control = read_screen(adb, environment, text)
    bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", control.attrib["bounds"])
    if bounds is None:
        raise RuntimeError(f"Android returned invalid screen bounds for {text!r}.")
    left, top, right, bottom = map(int, bounds.groups())
    run_android_command([*adb, "shell", "input", "tap", str((left + right) // 2), str((top + bottom) // 2)], environment)


def test_android_apk(apk: pathlib.Path, temporary_root: pathlib.Path) -> None:
    """Run pairing, session continuation, and allow-once before accepting the APK."""
    sdk_root = os.environ.get("ANDROID_HOME")
    if not sdk_root:
        raise RuntimeError("Set ANDROID_HOME to the Android SDK directory.")
    sdk = pathlib.Path(sdk_root)
    image = sdk.joinpath(*ANDROID_IMAGE.split(";"), "system.img")
    adb_executable = sdk / "platform-tools" / "adb.exe"
    emulator_executable = sdk / "emulator" / "emulator.exe"
    avdmanager = sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager.bat"
    for prerequisite in (apk, image, adb_executable, emulator_executable, avdmanager):
        if not prerequisite.is_file():
            raise RuntimeError(f"Required Android emulator test input is missing: {prerequisite}")
    temporary_root.mkdir(parents=True, exist_ok=True)
    relay_tests = runpy.run_path(str(ROOT / "scripts" / "run-tests.py"))
    with tempfile.TemporaryDirectory(prefix="_apk-emulator-", dir=temporary_root) as directory:
        scratch = pathlib.Path(directory).resolve()
        home = scratch / "_avd"
        home.mkdir()
        environment = {**os.environ, "ANDROID_AVD_HOME": str(home)}
        name = f"CeratopsRelay-{scratch.name}"
        run_android_command(
            [str(avdmanager), "create", "avd", "-n", name, "-k", ANDROID_IMAGE,
             "-d", "pixel_2", "-p", str(home / f"{name}.avd")],
            environment, timeout=45, input_text="no\n",
        )
        # A fresh, named AVD and its own transport keep commands away from the user's devices.
        devices = run_android_command([str(adb_executable), "devices"], environment).stdout
        for port in range(5564, 5683, 2):
            if f"emulator-{port}\t" in devices:
                continue
            with socket.socket() as console, socket.socket() as transport:
                try:
                    console.bind(("127.0.0.1", port))
                    transport.bind(("127.0.0.1", port + 1))
                except OSError:
                    continue
            break
        else:
            raise RuntimeError("No free Android emulator port is available.")
        adb = [str(adb_executable), "-s", f"emulator-{port}"]

        with relay_tests["start_test_relay"](scratch / "_relay", provision=False, approval=True) as (
            _, _, _, fixture,
        ):
            camera = scratch / "_camera.png"
            make_camera_frame(camera, fixture["pairing"])
            command = [
                str(emulator_executable), "-avd", name, "-port", str(port), "-no-window",
                "-no-audio", "-no-boot-anim", "-no-snapshot", "-gpu", "swiftshader",
                "-camera-front", "none", "-camera-back", f"imagefile:{camera}",
            ]
            diagnostics: deque[bytes] = deque(maxlen=80)
            try:
                emulator = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                assert emulator.stdout is not None
                # Emulator helpers can outlive the launcher briefly. A pipe keeps
                # their inherited diagnostic handle out of the temporary directory.
                drain = threading.Thread(
                    target=diagnostics.extend, args=(iter(emulator.stdout.readline, b""),), daemon=True,
                )
                drain.start()
                owned = False
                try:
                    wait_for_emulator(adb, name, emulator, environment)
                    owned = True
                    run_android_command([*adb, "reverse", "tcp:8443", f"tcp:{fixture['port']}"], environment)
                    run_android_command([*adb, "install", "-g", str(apk)], environment, timeout=45)
                    run_android_command([*adb, "shell", "am", "start", "-n", f"{APP}/.MainActivity"], environment)
                    tap_control(adb, environment, "Scan QR code")
                    tap_control(adb, environment, "New conversation")
                    for prompt in (relay_tests["APPROVAL_SEED"], relay_tests["APPROVAL_FOLLOWUP"]):
                        tap_control(adb, environment, "Message Claude")
                        run_android_command([*adb, "shell", "input", "text", prompt.replace(" ", "%s")], environment)
                        tap_control(adb, environment, "Send")
                        if prompt == relay_tests["APPROVAL_SEED"]:
                            read_screen(adb, environment, relay_tests["REPLY"])
                            tap_control(adb, environment, "Sessions")
                            tap_control(adb, environment, prompt)
                            read_screen(adb, environment, relay_tests["REPLY"])
                    read_screen(adb, environment, "Allow Write?")
                    approval_file = fixture["approval_file"]
                    if not fixture.get("continued") or approval_file.exists():
                        raise RuntimeError("The fixture did not resume the seeded turn or wrote before approval.")
                    tap_control(adb, environment, "Allow once")
                    read_screen(adb, environment, relay_tests["APPROVAL_REPLY"])
                    if approval_file.read_text(encoding="utf-8") != relay_tests["APPROVAL_MARKER"]:
                        raise RuntimeError("The approved tool did not write the expected result.")
                finally:
                    if not owned and emulator.poll() is None:
                        names = run_android_command([*adb, "emu", "avd", "name"], environment, timeout=6, check=False)
                        owned = names.returncode == 0 and names.stdout.splitlines()[:1] == [name]
                    if owned:
                        run_android_command([*adb, "emu", "kill"], environment, timeout=8, check=False)
                    else:
                        emulator.terminate()
                    try:
                        emulator.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        emulator.kill()
                        emulator.wait(timeout=10)
                    if owned:
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            state = run_android_command([*adb, "get-state"], environment, timeout=6, check=False)
                            if state.returncode != 0:
                                break
                            time.sleep(0.5)
                        else:
                            raise RuntimeError("The test emulator did not disconnect after shutdown.")
                    drain.join(timeout=2)
                    if not drain.is_alive():
                        emulator.stdout.close()
            except (OSError, RuntimeError, ET.ParseError) as error:
                details = b"".join(tuple(diagnostics)).decode("utf-8", "replace")[-3500:] or "[none]"
                raise RuntimeError(f"APK emulator test failed: {error}\n{command!r}\nEmulator stdout and stderr: {details}") from error
    print("PASS: Signed APK QR pairing, session continuation, and approve-once with real Claude Code.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, help="SDLC-selected Android package artifacts")
    parser.add_argument("--temporary-root", required=True, type=pathlib.Path)
    arguments = parser.parse_args()
    files = [pathlib.Path(value) for value in json.loads(arguments.artifacts).get("deliverables.packages.android-apk", ())]
    apks = [path for path in files if path.suffix.lower() == ".apk"]
    if len(apks) != 1:
        parser.error("The SDLC must supply exactly one signed APK.")
    test_android_apk(apks[0], arguments.temporary_root)
