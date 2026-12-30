# Ceratops Claude Relay

Use a paired Android phone to read and continue local Claude Code sessions on a Windows PC. The relay uses the installed Claude Code executable and the Claude Agent SDK. Claude runs tools on the PC and needs internet access for model requests. The app handles text messages and permissions surfaced by the SDK.

## Start the PC relay

Use Node.js 22 or newer, Git for Windows and Claude Code installed at `%USERPROFILE%\.local\bin\claude.exe`. Run `claude auth login` on the PC before sending messages. From the checkout containing this README, run these PowerShell commands.

```powershell
npm.cmd ci
node relay.mjs 192.168.5.186 '.'
```

Replace the example IP with the PC's current private IPv4 address on your trusted LAN. The dot selects this checkout. Supply other project folders as separate quoted arguments. The relay lists sessions for those exact folders. It listens only on the supplied address, on TCP port 8443. Use `127.0.0.1` for PC-only testing.

A paired phone can ask Claude to run commands and edit files with your Windows account's permissions. The folder list limits session discovery and starting directories. Claude Code's own tool permissions govern access beyond those folders. Review your Claude settings before pairing. Avoid concurrently writing to a session from another Claude Code process.

Keep the terminal open. Stop the relay with Ctrl+C. If the phone cannot connect, check the address, Wi-Fi client isolation and Windows Firewall. Only permit inbound TCP 8443 from your trusted local subnet on a private network. The relay does not change firewall rules.

## Pair the phone

Install the signed APK on Android 8 or later. Open Ceratops Claude Relay, grant camera access, and scan the QR code directly from the PC screen. Treat it as a password. It expires after five minutes or one use. Restart the relay for a new code if it expires.

The phone checks the relay certificate against the SHA-256 fingerprint in the QR code before sending the pairing secret. One phone can pair at a time. The phone keeps the address, fingerprint and device token in private app storage. The PC retains only a hash of the token. Restarting on the same IP preserves pairing.

Use **Unpair phone** and **Unpair** while connected to revoke the token. Restart the relay for a new code. **Forget on phone** clears only the local copy. If the phone is lost, stop the relay and remove `.keys\relay\device.sha256` on the PC before restarting. A changed IP or expired certificate causes the relay to replace its identity and revoke the old token. Forget the prior pairing on the phone and scan the new code.

## Conversations

Select a local session or start a new conversation under a listed project. The relay streams text as it arrives. Approve or deny permission requests individually. Pending requests time out after two minutes. **Stop** cancels the current turn. If a connection drops, reopen the session to check the history before sending anything again. A disconnected request may have already run a tool.

## Build and test

Build with JDK 17, Android SDK platform 36 and build tools 36.0.0. Set `ANDROID_HOME` to the SDK path. Run `npm.cmd run build`. The build downloads ZXing core 3.5.4 from Maven Central and checks its SHA-256 digest. It signs the app and checks the APK signature before replacing `.dist\Ceratops-Claude-Relay.apk`.

Keep `.keys\android.p12` and `.keys\android.pass` private and backed up together. The build creates these once and reuses them for future updates. The relay owns `.keys\relay\identity.json` and `.keys\relay\device.sha256`. The build uses `.tmp` for intermediate files and removes them on success. These local outputs and installed npm packages are excluded from Git.

The npm installer owns `node_modules` and replaces it on `npm.cmd ci`. Node requires that directory name for package resolution. The Android build tools require conventional names for the files inside the private build directory.

Run `npm.cmd test` for the loopback HTTPS tests. They use temporary identities and simulated Claude turns. They do not require an account or an Android device.
