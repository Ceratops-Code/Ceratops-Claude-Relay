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
the rule and shortcuts. Keep the relay window open while using the app.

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

## Build and test

The Ceratops SDLC declares the build order and prerequisites. The Windows
installer consumes the signed Android APK produced by the Android build.

- Build on Windows x64 with uv and Inno Setup 6 on PATH. The installer
  packages Python and the relay's locked dependencies.
- Use JDK 17, Android SDK platform 36 and build tools 36.0.0. Set
  `ANDROID_HOME` to the SDK directory. Use ADB and the Android emulator
  for Android UI checks.
- The release builder needs the project's Android signing credentials in
  Windows Credential Manager. Build tooling materializes the keystore in the
  allocated build directory during signing and deletes it afterward.
- Run `uv run --project installer --locked python -B scripts/run-tests.py` for
  the complete PC relay test suite. The tests use temporary credentials.
  The model API fixture runs in Python on loopback. It sends scripted
  responses to the real Claude Code process without a Claude account,
  external model service, Android device or APK.

The SDLC owns accepted artifacts and build receipts. The Python builders
remove packaging and Android compiler intermediates from the allocated
temporary directory. The relay loads Windows TLS credentials through a
temporary directory in the user's app data and removes the PEM files
after the HTTPS server has loaded them.

## License

The relay and Android app use the [MIT License](LICENSE). The distribution
includes the license terms and notices for its bundled third-party code.
