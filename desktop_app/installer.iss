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

[Icons]
Name: "{autoprograms}\VoiceFlow"; Filename: "{app}\VoiceFlow.exe"
Name: "{autodesktop}\VoiceFlow"; Filename: "{app}\VoiceFlow.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\VoiceFlow.exe"; Description: "Open VoiceFlow now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C reg delete HKCU\Software\Microsoft\Windows\CurrentVersion\Run /v VoiceFlow /f"; Flags: runhidden; RunOnceId: "RemoveAutostart"
