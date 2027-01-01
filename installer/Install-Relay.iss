#define BuildVersion "0.2.7"
#ifndef RelayBundle
  #error RelayBundle is required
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
SetupIconFile=relay.ico
UninstallDisplayIcon={app}\Ceratops-Claude-Relay.exe

[Files]
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#AndroidApk}"; DestDir: "{app}"; DestName: "Ceratops-Claude-Relay.apk"; Flags: ignoreversion
Source: "{#RelayBundle}\*"; DestDir: "{app}"; Excludes: "*\claude_agent_sdk\_bundled\*"; Flags: ignoreversion recursesubdirs

[InstallDelete]
Type: files; Name: "{app}\relay.mjs"
Type: files; Name: "{app}\local.mjs"
Type: files; Name: "{app}\credentials.mjs"
Type: files; Name: "{app}\Node-LICENSE.txt"
Type: filesandordirs; Name: "{app}\node_modules"

[Icons]
Name: "{commondesktop}\{#AppName}"; Filename: "{sys}\cmd.exe"; Parameters: "/d /k """"{app}\Ceratops-Claude-Relay.exe"""""; WorkingDir: "{userdocs}"; IconFilename: "{app}\Ceratops-Claude-Relay.exe"
Name: "{commonprograms}\{#AppName}\{#AppName}"; Filename: "{sys}\cmd.exe"; Parameters: "/d /k """"{app}\Ceratops-Claude-Relay.exe"""""; WorkingDir: "{userdocs}"; IconFilename: "{app}\Ceratops-Claude-Relay.exe"
Name: "{commonprograms}\{#AppName}\Android APK"; Filename: "{win}\explorer.exe"; Parameters: "/select,""{app}\Ceratops-Claude-Relay.apk"""

[Run]
Filename: "{app}\Ceratops-Claude-Relay.exe"; Parameters: "--install-claude"; StatusMsg: "Checking Claude Code"; Flags: runasoriginaluser
Filename: "{app}\Ceratops-Claude-Relay.exe"; WorkingDir: "{userdocs}"; Flags: nowait runasoriginaluser; Check: RestartRelayRequested

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#AppName}"" dir=in program=""{app}\Ceratops-Claude-Relay.exe"""; Flags: runhidden; RunOnceId: "{#RuleName}"

[Code]
function RestartRelayRequested: Boolean;
var
  Index: Integer;
begin
  Result := False;
  for Index := 1 to ParamCount do
    if CompareText(ParamStr(Index), '/RESTARTRELAY') = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  Netsh, Match, Rule: String;
begin
  if CurStep <> ssPostInstall then
    Exit;
  Netsh := ExpandConstant('{sys}\netsh.exe');
  Match := 'name="{#AppName}" dir=in program="' +
    ExpandConstant('{app}\Ceratops-Claude-Relay.exe') + '"';
  Rule := ' action=allow protocol=TCP localport=8443 localip=any remoteip=localsubnet profile=any enable=yes';
  if not Exec(Netsh, 'advfirewall firewall set rule ' + Match + ' new' + Rule,
    '', SW_HIDE, ewWaitUntilTerminated, Code) then
    RaiseException('Windows Firewall could not start.');
  if Code <> 0 then
    if not Exec(Netsh, 'advfirewall firewall add rule ' + Match + Rule,
      '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
      RaiseException('Windows Firewall could not configure the relay.');
end;
