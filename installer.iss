#define MyAppName "Oniflow"
#define MyAppVersion "0.9.21-beta"
#define MyAppPublisher "Oniven"
#define MyAppExeName "Oniflow.exe"
#define MyAppURL "https://www.instagram.com/oniven.tt/"
; Setup itself carries only the app. The Python runtime, ffmpeg and the models are
; downloaded during installation from the packs attached to this version's release
; (built by build_download_packs.py). Override with /DPackBaseUrl=... to test locally.
#ifndef PackBaseUrl
  #define PackBaseUrl "https://github.com/ngetehhh/oniflow/releases/download/v" + MyAppVersion + "/"
#endif
#include "installer-output\packs.iss"

[Setup]
AppId={{B12F8238-E924-4FE2-AC37-01F10A000001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={autopf64}\Oniflow
DefaultGroupName=Oniflow
DisableProgramGroupPage=yes
OutputDir=installer-output
OutputBaseFilename=Oniflow-Setup-{#MyAppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
#ifdef TestInstall
PrivilegesRequired=lowest
#else
PrivilegesRequired=admin
#endif
ArchitecturesInstallIn64BitMode=x64compatible
Uninstallable=yes
CreateUninstallRegKey=yes
UninstallDisplayName={#MyAppName}
LicenseFile=EULA.md
SetupIconFile=assets\oniflow.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64compatible
MinVersion=10.0
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
; Zip support for the download packs.
ArchiveExtraction=full
; The packs unpack to several times their download size.
ExtraDiskSpaceRequired={#PackRawBytes}

[Files]
Source: "release\Oniflow\*"; DestDir: "{app}"; Excludes: "\work\python-runtime,\tools,\work\GMFSS_Fortuna\train_log*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Oniflow"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\Oniflow"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch Oniflow"; Flags: nowait postinstall skipifsilent

[Code]
// A pack leaves a marker in work\packs, so reinstalling the same version (or a full
// update whose packs did not change) does not download them again.
function PackMissing(Name: String): Boolean;
begin
  Result := not FileExists(ExpandConstant('{app}\work\packs\' + Name));
end;
