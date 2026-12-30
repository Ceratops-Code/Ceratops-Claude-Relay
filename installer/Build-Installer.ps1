param(
    [Parameter(Mandatory)][string] $Version,
    [Parameter(Mandatory)][string] $ArtifactDirectory,
    [Parameter(Mandatory)][string] $Artifacts,
    [Parameter(Mandatory)][string] $TemporaryRoot,
    [Parameter(Mandatory)][string] $BuildReceipt
)

$ErrorActionPreference = 'Stop'
$TemporaryRoot = Join-Path $TemporaryRoot 'installer'
$androidArtifacts = ($Artifacts | ConvertFrom-Json).'deliverables.packages.android-apk'
$AndroidApk = $androidArtifacts | Where-Object { $_ -like '*\Ceratops-Claude-Relay.apk' } | Select-Object -First 1
if (!$AndroidApk) { throw 'The SDLC did not supply the accepted Android APK.' }
$nodeVersion = '26.13.1'
$nodeDigest = 'f5109dc868ec38703ad8f305e0aceece717cb60d4889873f434017af4e96cccb'
$compiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
$compilerPath = if ($compiler) { $compiler.Source } else {
    Join-Path $env:LOCALAPPDATA 'Programs/Inno Setup 6/ISCC.exe'
}

# The SDLC supplies its already accepted APK. Compile only from the locked app dependencies.
function Build-Installer {
    if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "Invalid installer version $Version." }
    if (!(Test-Path -LiteralPath $compilerPath -PathType Leaf)) { throw 'Install Inno Setup 6.' }
    if (!(Test-Path -LiteralPath $AndroidApk -PathType Leaf)) { throw 'Build the Android APK first.' }
    $node = Join-Path $TemporaryRoot 'node.exe'
    $license = Join-Path $TemporaryRoot 'Node-LICENSE.txt'
    New-Item -ItemType Directory -Force -Path $TemporaryRoot, $ArtifactDirectory | Out-Null
    try {
        & curl.exe -fsS "https://nodejs.org/dist/v$nodeVersion/win-x64/node.exe" -o $node
        if ($LASTEXITCODE) { throw "Downloading the pinned Node.js runtime failed with exit $LASTEXITCODE." }
        $actualDigest = & node -e "const fs=require('node:fs');const crypto=require('node:crypto');console.log(crypto.createHash('sha256').update(fs.readFileSync(process.argv[1])).digest('hex'))" $node
        if ($LASTEXITCODE -or $actualDigest -ne $nodeDigest) {
            throw "Node.js $nodeVersion differs from the official Windows x64 checksum."
        }
        & curl.exe -fsS "https://raw.githubusercontent.com/nodejs/node/v$nodeVersion/LICENSE" -o $license
        if ($LASTEXITCODE) { throw "Downloading the Node.js license failed with exit $LASTEXITCODE." }
        $arguments = @("/DBuildVersion=$Version", "/DNodeBinary=$node", "/DNodeLicense=$license",
            "/DAndroidApk=$AndroidApk", "/O$ArtifactDirectory", (Join-Path $PSScriptRoot 'Install-Relay.iss'))
        & $compilerPath @arguments
        if ($LASTEXITCODE) { throw "$compilerPath $($arguments -join ' ') exited $LASTEXITCODE." }
        $output = 'Ceratops-Claude-Relay-Setup.exe'
        @{
            schema = 'ceratops-builder-output'
            status = 'passed'
            installationArtifactPath = $output
            artifacts = @(@{type = 'windows-installer'; path = $output})
        } | ConvertTo-Json -Compress | ForEach-Object {
            [IO.File]::WriteAllText($BuildReceipt, $_, [Text.UTF8Encoding]::new($false))
        }
        'OK'
    } finally {
        foreach ($ownedFile in @($node, $license)) {
            if (Test-Path -LiteralPath $ownedFile) { Remove-Item -LiteralPath $ownedFile }
        }
        if (!(Get-ChildItem -LiteralPath $TemporaryRoot -Force)) {
            Remove-Item -LiteralPath $TemporaryRoot
        }
    }
}

Build-Installer
