# Ceratops Claude Relay

Continue local Claude Code sessions on Android while Claude runs on your PC.
Both devices need access to the same local network. The PC also needs internet
access for Claude model requests.

## Install and pair

1. Run `Ceratops-Claude-Relay-Setup-<version>.exe` on Windows x64. It installs
   the Python relay and the Android APK under Program Files. The installer
   downloads Claude Code from Anthropic if needed.
2. Sign in to Claude Code on the PC with `claude auth login`.
3. Open **Ceratops Claude Relay** from the desktop. It selects the LAN address
   and finds the folders from your existing local sessions.
4. Install `Ceratops-Claude-Relay.apk` on Android 8 or later. Find the file
   via **Android APK** in the Windows Start menu group.
5. Grant camera access in the Android app and scan the QR code on the PC.
   Restart the relay to refresh an unused code after five minutes.

The installer registers an inbound firewall rule for the installed relay
executable on TCP 8443, limited to the local subnet. The uninstaller removes
the rule and shortcuts. The relay runs under your Windows account while its
window is open. You can stop it from the system tray.

## Sessions and credentials

The phone checks the certificate fingerprint in the QR code before pairing.
A paired phone can ask Claude to edit files and run commands under your Windows
account. Claude Code settings control which tool calls require approval.
Select a local session or start a conversation in a discovered project.
**Stop** cancels the turn. Reopen a conversation after a disconnect to see
what happened before sending another message.

The relay stores its TLS identity and the paired device's token hash in
Windows Credential Manager for the Windows user running the relay. The app
stores the token in Android private app storage. **Unpair** revokes the token.
If the phone is lost, stop the relay and remove its paired-device entry in
Windows Credential Manager. Restart the relay to get a new QR code. The
relay replaces its certificate and pairing if the PC's IP address changes.

## Diagnose a connection problem

Right-click Ceratops Claude Relay in the Windows system tray and turn on
**Enable diagnostic tracing**. This starts tracing immediately and saves the
setting for your next launch. Enable it before reproducing a startup issue.
Select **Open trace folder** to find the logs and **Disable diagnostic tracing**
when done.

The relay owns the `relay.log` group under
`%LOCALAPPDATA%\Ceratops Claude Relay\trace`. It creates the folder on the
first traced event. It retains three files of up to 4 MiB each, rotating
and retiring the oldest as it writes. Turning tracing off preserves the
existing files for review. The files include the selected LAN address,
operation timings and results. They omit prompts, replies, tool inputs,
project paths and credentials. Connections dropped before the relay receives
them can leave no entry.

## Update the Windows relay

The tray menu shows the installed version. **Check for updates** checks GitHub
immediately. The relay also checks when it starts and hourly while it runs.
The update window shows both versions and the direct download URL, which you
can open or copy. **Decline** skips that version until the relay restarts or
you check manually. **Install** downloads the official installer, checks its
SHA-256 checksum, and opens Windows Setup. Setup can ask for administrator
approval and starts the relay again after installation.

The updater owns the staged installer and interrupted download in
`%LOCALAPPDATA%\Ceratops Claude Relay\updates`. It removes stale downloads
on startup and before each check. The APK is a separate download on the
same GitHub release and keeps its own Android version.

## Build and test

The Ceratops SDLC declares the build order and prerequisites. The Windows
installer consumes the signed Android APK produced by the Android build.

- Build on Windows x64 with uv and Inno Setup 6 on PATH. The installer
  packages Python and the relay's locked dependencies.
- Use JDK 17, Android SDK platform 36 and build tools 36.0.0. Set
  `ANDROID_HOME` to the SDK directory. Put ADB, the emulator and Android
  command-line tools on PATH. Install `system-images;android-36;default;x86_64`
  and enable hardware acceleration for the emulator.
- The release builder needs the project's Android signing credentials in
  Windows Credential Manager. Build tooling materializes the keystore in the
  allocated build directory during signing and deletes it afterward.
- Run `uv run --project installer --locked python -B scripts/run-tests.py` for
  the complete PC relay test suite. The tests use temporary credentials.
  The model API fixture runs in Python on loopback. It sends scripted
  responses to the real Claude Code process without a Claude account,
  external model service, Android device or APK.
- The APK build runs `scripts/test-android-apk.py` through its SDLC
  post-build gate. The test uses the signed APK on a fresh emulator and
  checks QR pairing, session continuation, and a real Claude Code approval
  through the loopback model fixture. The build receipt records the result.
  The test owns its AVD, camera frame, and fixture data under
  the SDLC temporary root and removes them after stopping the emulator.

The SDLC owns accepted artifacts and build receipts. The Python builders
remove packaging and Android compiler intermediates from the allocated
temporary directory. The Android builder compiles the launcher artwork
into `resources.zip` there. The Windows builder embeds `installer/relay.ico`
in the relay executable and stages a copy in `_internal` for the tray.
Setup owns the installed copy and removes it on uninstall.

The relay loads Windows TLS credentials through a
temporary directory in the user's app data and removes the PEM files
after the HTTPS server has loaded them.

Before running the SDLC Windows deployment, exit the existing relay from its
tray menu. The deployment checks that the relay has exited before starting
Setup and waits up to five minutes for Setup to finish.

## Publish a release

After the release source reaches GitHub `main`, stage the accepted Windows
installer and signed Android APK in a GitHub draft for the Windows version.
Confirm **Enable release immutability** in the repository settings and use
the exact source commit as the draft target. Run **Release** from
`main` with that commit and version. The workflow checks the repository
on Ubuntu, requires the APK's passing emulator result, and matches both
staged files to their build receipts before it
publishes the release with the Ceratops check summary. It reuses final checks
when the tracked source, workflow, and measured Ubuntu toolchain match, then
checks the immutable release attestation after publishing.

## License

The relay and Android app use the [MIT License](LICENSE). The distribution
includes the license terms and notices for its bundled third-party code.
