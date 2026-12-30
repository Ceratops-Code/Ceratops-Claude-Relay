param(
    [Parameter(Mandatory)][string] $UnsignedApk,
    [Parameter(Mandatory)][string] $SignedApk,
    [Parameter(Mandatory)][string] $ApkSigner,
    [Parameter(Mandatory)][string] $TemporaryRoot
)

$ErrorActionPreference = 'Stop'
$credentialModule = Join-Path $PSScriptRoot '../installer/credentials.mjs'

# The caller supplies an isolated build directory. Secrets are never command arguments or console output.
function Sign-Apk {
    $keyFile = Join-Path $TemporaryRoot 'signing.p12'
    $program = @'
import { pathToFileURL } from 'node:url';
import { writeFileSync } from 'node:fs';
const [url, destination] = process.argv.slice(1);
const { readCredential } = await import(pathToFileURL(url));
const password = readCredential('android-signing-password');
if (!password) throw Error('Import the Android signing key into Windows Credential Manager.');
const parts = [0, 1, 2].map(index => readCredential('android-signing-key-' + index));
if (parts.some(value => value === null)) throw Error('The Android signing credential is incomplete.');
writeFileSync(destination, Buffer.from(parts.join(''), 'base64'), { flag: 'wx' });
process.stdout.write(password);
'@
    try {
        $env:CERATOPS_ANDROID_STORE_PASSWORD = & node --input-type=module -e $program $credentialModule $keyFile
        if ($LASTEXITCODE) { throw 'Node could not load the APK signing credential.' }
        & $ApkSigner sign --ks $keyFile --ks-key-alias relay --ks-pass env:CERATOPS_ANDROID_STORE_PASSWORD --v4-signing-enabled false --out $SignedApk $UnsignedApk
        if ($LASTEXITCODE) { throw "apksigner sign exited $LASTEXITCODE for $UnsignedApk." }
    } finally {
        Remove-Item Env:CERATOPS_ANDROID_STORE_PASSWORD -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $keyFile) { Remove-Item -LiteralPath $keyFile }
    }
}

Sign-Apk
