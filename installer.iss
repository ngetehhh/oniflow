#define MyAppName "Oniflow"
#define MyAppVersion "0.9.23-beta"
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

// PyTorch comes in two builds (see build_download_packs.py): the current one for GTX 16 /
// RTX 20-series and newer, and an older one that still runs on GTX 900 / 10-series cards.
var
  GpuChecked, LegacyGpu, TorchChecked, TorchReset: Boolean;

// The first NVIDIA card's compute capability, from nvidia-smi. No card or no driver
// counts as a current card: Oniflow then explains what is missing when it runs.
function IsLegacyGpu: Boolean;
var
  Output: String;
  Lines: TArrayOfString;
  ResultCode, Dot, Major, Minor: Integer;
begin
  if not GpuChecked then
  begin
    GpuChecked := True;
    LegacyGpu := False;
    Output := ExpandConstant('{tmp}\oniflow-gpu.txt');
    // /TORCH=legacy or /TORCH=current on the command line overrides the check.
    if CompareText(ExpandConstant('{param:TORCH|}'), 'legacy') = 0 then
      LegacyGpu := True
    else if CompareText(ExpandConstant('{param:TORCH|}'), 'current') = 0 then
      LegacyGpu := False
    else if Exec(ExpandConstant('{cmd}'), '/c nvidia-smi --query-gpu=compute_cap --format=csv,noheader > "' + Output + '" 2>nul',
            '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0)
       and LoadStringsFromFile(Output, Lines) and (GetArrayLength(Lines) > 0) then
    begin
      Dot := Pos('.', Lines[0]);
      if Dot > 0 then
      begin
        Major := StrToIntDef(Trim(Copy(Lines[0], 1, Dot - 1)), 99);
        Minor := StrToIntDef(Trim(Copy(Lines[0], Dot + 1, 9)), 99);
        LegacyGpu := (Major < 7) or ((Major = 7) and (Minor < 5));
      end;
    end;
    Log('NVIDIA compute capability check: legacy PyTorch build = ' + IntToStr(Ord(LegacyGpu)));
  end;
  Result := LegacyGpu;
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
    if IsLegacyGpu then Names := SplitList('{#LegacyTorchPacks}') else Names := SplitList('{#ModernTorchPacks}');
    TorchReset := False;
    for I := 0 to GetArrayLength(Names) - 1 do
      if PackMissing(Names[I]) then TorchReset := True;
  end;
  Result := TorchReset;
end;

function TorchPack(Name: String; Legacy: Boolean): Boolean;
begin
  Result := (IsLegacyGpu = Legacy) and NeedTorch;
end;

// Before a PyTorch build goes in, remove whichever build is there, so the two never mix.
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
    Names := SplitList('{#ModernTorchPacks},{#LegacyTorchPacks}');
    for I := 0 to GetArrayLength(Names) - 1 do
      DeleteFile(ExpandConstant('{app}\work\packs\') + Names[I]);
  end;
end;
