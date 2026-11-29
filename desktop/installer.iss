; Inno Setup script for the Windows installer, built by CI after PyInstaller:
;
;   ISCC.exe /DAppVersion=0.2.0 desktop\installer.iss
;
; Installs for the current user only, so no administrator password is needed.
; Data lives in the data folder chosen on first start (by default
; %LOCALAPPDATA%\BusinessSuite) and is never touched by installing, updating
; or uninstalling.

#define AppName "Orvel"
#define AppFile "Orvel"
#ifndef AppVersion
  #define AppVersion "0.2.0"
#endif

[Setup]
; Identifies the app to Windows across versions. Never change it once released.
AppId={{CCD93AA6-41C3-41A7-B26F-B4A9BE1100DF}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Orvel contributors
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename={#AppFile}-Setup-{#AppVersion}-windows
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=icons\business-suite.ico
UninstallDisplayIcon={app}\{#AppName}.exe
UninstallDisplayName={#AppName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\{#AppName}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; Remove files of an older version that the new one no longer has.
Type: filesandordirs; Name: "{app}\_internal"
; Before 0.3.0 the app was called Business Suite: remove its program and shortcuts.
Type: files; Name: "{app}\Business Suite.exe"
Type: files; Name: "{autoprograms}\Business Suite.lnk"
Type: files; Name: "{autodesktop}\Business Suite.lnk"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppName}.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
