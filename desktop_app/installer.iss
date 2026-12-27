; Windows installer for VoiceFlow (built by GitHub Actions with Inno Setup)
#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif

[Setup]
AppId={{6F7C1E2A-5B3D-4C8E-9A1F-3D2C1B0A9E87}
AppName=VoiceFlow
AppVersion={#AppVersion}
AppPublisher=VoiceFlow
DefaultDirName={localappdata}\Programs\VoiceFlow
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=VoiceFlow-Setup
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\VoiceFlow.exe
CloseApplications=force
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "..\dist\VoiceFlow\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Shows VoiceFlow's window. Part of Windows 11; some Windows 10 computers don't have it yet.
Source: "..\build\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall skipifsourcedoesntexist; Check: NeedsWebView2

[Icons]
Name: "{autoprograms}\VoiceFlow"; Filename: "{app}\VoiceFlow.exe"
Name: "{autodesktop}\VoiceFlow"; Filename: "{app}\VoiceFlow.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Adding a Windows component VoiceFlow needs..."; Flags: waituntilterminated skipifdoesntexist; Check: NeedsWebView2
Filename: "{app}\VoiceFlow.exe"; Description: "Open VoiceFlow now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C reg delete HKCU\Software\Microsoft\Windows\CurrentVersion\Run /v VoiceFlow /f"; Flags: runhidden; RunOnceId: "RemoveAutostart"

[Code]
const
  WebView2 = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasWebView2(Root: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Root, WebView2, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0');
end;

function NeedsWebView2: Boolean;
begin
  Result := not (HasWebView2(HKLM32) or HasWebView2(HKCU));
end;
