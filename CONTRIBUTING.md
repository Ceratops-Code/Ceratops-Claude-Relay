# Contributing

Open an issue before a substantial change so maintainers can discuss the
expected behavior. Describe the user-visible change and relevant checks in
your pull request. Target the `integ` branch.

Run the complete suite with the Python test runner described in the
[build guide](README.md). Report whether you tested pairing on an Android
device if your change affects the phone connection.

Keep application data, pairing credentials and signing keys out of commits.

## Emulator camera pairing

When generating a camera image from a fresh pairing record, keep the
entire QR code and its white border inside the emulator's visible crop.
For the tested Android Emulator 37.3.10 setup with Android 36 x86_64
and a 1280 × 720 camera preview, use a white 1280 × 720 PNG. Center the
QR code at pixel (350, 360) and keep its overall side at or below 330 pixels.
The emulator rotates and crops the image supplied by `-camera-back imagefile:`.

For a relay listening on Windows loopback, use
`adb reverse tcp:8443 tcp:8443` on the test device. Open the signed APK
with a fresh app profile, scan the image and send a message through the
relay. Pairing and the reply should both succeed with the local model fixture.
