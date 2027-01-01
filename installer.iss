#define MyAppName "Oniflow"
#define MyAppVersion "0.9.41-beta"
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
Name: "{group}\Oniflow"; Filename: "{app}\{#MyAppExeName}"; AppUserModelID: "Oniven.Oniflow"
Name: "{autodesktop}\Oniflow"; Filename: "{app}\{#MyAppExeName}"; AppUserModelID: "Oniven.Oniflow"; Tasks: desktopicon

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

// Cards none of them fits (other AMD, Intel) get 'vulkan': no PyTorch, only the RIFE
// Vulkan model that Setup itself carries.
// PyTorch comes in three builds (see build_download_packs.py): 'modern' for GTX 16 /
// RTX 20-series and newer, 'legacy' that still runs on GTX 10-series cards, and 'amd'
// (ROCm) for Radeon RX 9000-series cards.
var
  BuildChecked, TorchChecked, TorchReset: Boolean;
  ChosenBuild: String;

// From the first NVIDIA card's compute capability (nvidia-smi), else from the names of
// the graphics adapters. No supported card counts as 'modern': Oniflow then explains
// what is missing when it runs.
function TorchBuild: String;
var
  Output, Name: String;
  Lines: TArrayOfString;
  ResultCode, Dot, Major, Minor, I: Integer;
  Nvidia: Boolean;
begin
  if not BuildChecked then
  begin
    BuildChecked := True;
    ChosenBuild := 'modern';
    Output := ExpandConstant('{tmp}\oniflow-gpu.txt');
    // /TORCH=current, /TORCH=legacy, /TORCH=amd or /TORCH=vulkan on the command line overrides the check.
    Name := Lowercase(ExpandConstant('{param:TORCH|}'));
    if (Name = 'legacy') or (Name = 'amd') or (Name = 'vulkan') then
      ChosenBuild := Name
    else if Name = 'current' then
      ChosenBuild := 'modern'
    else if Exec(ExpandConstant('{cmd}'), '/c nvidia-smi --query-gpu=compute_cap --format=csv,noheader > "' + Output + '" 2>nul',
            '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0)
       and LoadStringsFromFile(Output, Lines) and (GetArrayLength(Lines) > 0) then
    begin
      Dot := Pos('.', Lines[0]);
      if Dot > 0 then
      begin
        Major := StrToIntDef(Trim(Copy(Lines[0], 1, Dot - 1)), 99);
        Minor := StrToIntDef(Trim(Copy(Lines[0], Dot + 1, 9)), 99);
        if (Major < 7) or ((Major = 7) and (Minor < 5)) then ChosenBuild := 'legacy';
      end;
    end
    else if Exec(ExpandConstant('{cmd}'), '/c powershell -NoProfile -Command "(Get-CimInstance Win32_VideoController).Name" > "' + Output + '" 2>nul',
            '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and LoadStringsFromFile(Output, Lines) then
    begin
      Nvidia := False;
      for I := 0 to GetArrayLength(Lines) - 1 do
      begin
        Log('Graphics adapter: ' + Lines[I]);
        Name := Uppercase(Lines[I]);
        if Pos('NVIDIA', Name) > 0 then Nvidia := True;
        if (ChosenBuild = 'modern') and ((Pos('RADEON', Name) > 0) or (Pos('AMD', Name) > 0) or (Pos('INTEL', Name) > 0)) then
          ChosenBuild := 'vulkan';
        // Radeon RX 9060 / 9070 (gfx120X), the chips AMD's build for Oniflow covers.
        if Pos('RADEON RX 90', Name) > 0 then ChosenBuild := 'amd';
      end;
      // An NVIDIA card whose driver is missing or broken still gets its own build.
      if Nvidia and (ChosenBuild = 'vulkan') then ChosenBuild := 'modern';
    end;
    Log('PyTorch build for this PC: ' + ChosenBuild);
  end;
  Result := ChosenBuild;
end;

function SplitList(Text: String): TArrayOfString;
var
  Comma: Integer;
begin
  SetArrayLength(Result, 0);
  while Text <> '' do
  begin
    Comma := Pos(',', Text);
    if Comma = 0 then Comma := Length(Text) + 1;
    SetArrayLength(Result, GetArrayLength(Result) + 1);
    Result[GetArrayLength(Result) - 1] := Copy(Text, 1, Comma - 1);
    Delete(Text, 1, Comma);
  end;
end;

// Install the chosen PyTorch build unless all of its packs are already in place.
function NeedTorch: Boolean;
var
  Names: TArrayOfString;
  I: Integer;
begin
  if not TorchChecked then
  begin
    TorchChecked := True;
    if TorchBuild = 'legacy' then Names := SplitList('{#TorchPacks_legacy}')
    else if TorchBuild = 'amd' then Names := SplitList('{#TorchPacks_amd}')
    else if TorchBuild = 'modern' then Names := SplitList('{#TorchPacks_modern}');
    // Without a build to install, one left from another card still has to go.
    TorchReset := (TorchBuild = 'vulkan') and DirExists(ExpandConstant('{app}\work\python-runtime\Lib\site-packages\torch'));
    for I := 0 to GetArrayLength(Names) - 1 do
      if PackMissing(Names[I]) then TorchReset := True;
  end;
  Result := TorchReset;
end;

function TorchPack(Name: String; Build: String): Boolean;
begin
  Result := (TorchBuild = Build) and NeedTorch;
end;

// Take away the links After Effects uses to find the effect (made in Settings > Application).
// RemoveDir deletes a link, or an empty folder, but never a folder with files in it.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Versions: TArrayOfString;
  Folder: String;
  I: Integer;
begin
  if (CurUninstallStep = usUninstall) and RegGetSubkeyNames(HKLM64, 'SOFTWARE\Adobe\After Effects', Versions) then
    for I := 0 to GetArrayLength(Versions) - 1 do
      if RegQueryStringValue(HKLM64, 'SOFTWARE\Adobe\After Effects\' + Versions[I], 'PluginInstallPath', Folder) then
        RemoveDir(AddBackslash(Folder) + 'Oniflow');
end;

// Before a PyTorch build goes in, remove whichever build is there, so they never mix.
procedure CurStepChanged(CurStep: TSetupStep);
var
  Names: TArrayOfString;
  I: Integer;
begin
  if (CurStep = ssInstall) and NeedTorch then
  begin
    Names := SplitList('{#TorchTops}');
    for I := 0 to GetArrayLength(Names) - 1 do
    begin
      DelTree(ExpandConstant('{app}\work\python-runtime\Lib\site-packages\') + Names[I], True, True, True);
      DeleteFile(ExpandConstant('{app}\work\python-runtime\Lib\site-packages\') + Names[I]);
    end;
    Names := SplitList('{#TorchPacks_modern},{#TorchPacks_legacy},{#TorchPacks_amd}');
    for I := 0 to GetArrayLength(Names) - 1 do
      DeleteFile(ExpandConstant('{app}\work\packs\') + Names[I]);
  end;
end;
