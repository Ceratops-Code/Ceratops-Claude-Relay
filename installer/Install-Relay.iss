#ifndef BuildVersion
  #error BuildVersion is required
#endif
#ifndef NodeBinary
  #error NodeBinary is required
#endif
#ifndef NodeLicense
  #error NodeLicense is required
#endif
#ifndef AndroidApk
  #error AndroidApk is required
#endif

#define AppName "Ceratops Claude Relay"
#define RuleName "Ceratops-Claude-Relay-Inbound"

[Setup]
AppId={{F9EAC467-6C0B-4573-9AE9-45AF64BFBBF0}
AppName={#AppName}
AppVersion={#BuildVersion}
AppPublisher=Ceratops Code
AppPublisherURL=https://github.com/Ceratops-Code/Ceratops-Claude-Relay
DefaultDirName={autopf}\{#AppName}
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=Ceratops-Claude-Relay-Setup-{#BuildVersion}
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\Ceratops-Claude-Relay.exe

[Files]
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#NodeBinary}"; DestDir: "{app}"; DestName: "Ceratops-Claude-Relay.exe"; Flags: ignoreversion
Source: "{#NodeLicense}"; DestDir: "{app}"; DestName: "Node-LICENSE.txt"; Flags: ignoreversion
Source: "{#AndroidApk}"; DestDir: "{app}"; DestName: "Ceratops-Claude-Relay.apk"; Flags: ignoreversion
Source: "relay.mjs"; DestDir: "{app}"; Flags: ignoreversion
Source: "local.mjs"; DestDir: "{app}"; Flags: ignoreversion
Source: "credentials.mjs"; DestDir: "{app}"; Flags: ignoreversion
Source: "node_modules\*"; DestDir: "{app}\node_modules"; Excludes: "*\.bin\*,*\claude-agent-sdk-win32-x64\*,*\claude-agent-sdk-win32-arm64\*"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{commondesktop}\{#AppName}"; Filename: "{sys}\cmd.exe"; Parameters: "/d /k """"{app}\Ceratops-Claude-Relay.exe"" ""{app}\relay.mjs"""""; WorkingDir: "{userdocs}"
Name: "{commonprograms}\{#AppName}\{#AppName}"; Filename: "{sys}\cmd.exe"; Parameters: "/d /k """"{app}\Ceratops-Claude-Relay.exe"" ""{app}\relay.mjs"""""; WorkingDir: "{userdocs}"
Name: "{commonprograms}\{#AppName}\Android APK"; Filename: "{win}\explorer.exe"; Parameters: "/select,""{app}\Ceratops-Claude-Relay.apk"""

[Run]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -Command ""$ErrorActionPreference='Stop'; $r=Get-NetFirewallRule -Name '{#RuleName}' -ErrorAction SilentlyContinue; if (!$r) {{ New-NetFirewallRule -Name '{#RuleName}' -DisplayName '{#AppName}' -Direction Inbound -Action Allow -Program '{app}\Ceratops-Claude-Relay.exe' -Protocol TCP -LocalPort 8443 -LocalAddress Any -RemoteAddress LocalSubnet -Profile Any | Out-Null }"""; StatusMsg: "Configuring access from your local network"; Flags: runhidden
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -Command ""$ErrorActionPreference='Stop'; if (!(Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.local\bin\claude.exe'))) {{ irm https://claude.ai/install.ps1 | iex }"""; StatusMsg: "Checking Claude Code"; Flags: runasoriginaluser

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -Command ""Get-NetFirewallRule -Name '{#RuleName}' -ErrorAction SilentlyContinue | Remove-NetFirewallRule"""; Flags: runhidden; RunOnceId: "{#RuleName}"
