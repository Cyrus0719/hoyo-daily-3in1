#ifndef AppVersion
  #error AppVersion must be provided by the build script
#endif
#ifndef BundleDir
  #error BundleDir must be provided by the build script
#endif
#ifndef OutputDir
  #error OutputDir must be provided by the build script
#endif
#ifndef ChineseMessages
  #error ChineseMessages must be provided by the build script
#endif

[Setup]
AppId={{467B478E-3181-4B78-907B-7498C731A1B3}
AppName=HoYoDaily 三游每日助手
AppVersion={#AppVersion}
AppPublisher=Cyrus0719
AppPublisherURL=https://github.com/Cyrus0719/hoyo-daily-3in1
AppSupportURL=https://github.com/Cyrus0719/hoyo-daily-3in1/issues
DefaultDirName={localappdata}\HoYoDaily
DefaultGroupName=HoYoDaily
DisableProgramGroupPage=yes
DisableDirPage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
Compression=lzma2/normal
SolidCompression=yes
OutputDir={#OutputDir}
#ifdef SmokeTest
OutputBaseFilename=HoYoDaily-{#AppVersion}-Smoke-Setup-x64
Uninstallable=no
CreateUninstallRegKey=no
UsePreviousAppDir=no
UsePreviousTasks=no
UsePreviousLanguage=no
#else
OutputBaseFilename=HoYoDaily-{#AppVersion}-Setup-x64
#endif
SetupIconFile={#BundleDir}\config_center\web\favicon.ico
UninstallDisplayIcon={app}\HoYoDaily.exe
CloseApplications=yes
RestartApplications=no
LicenseFile={#BundleDir}\LICENSE
SetupLogging=yes

[Languages]
Name: "chinesesimp"; MessagesFile: "{#ChineseMessages}"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："

[Files]
; Only the clean bundle is installed. User config, downloaded engines, logs and
; PAUSED are never included, overwritten, or recursively removed by Setup.
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
#ifndef SmokeTest
Name: "{userprograms}\HoYoDaily"; Filename: "{app}\HoYoDaily.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\HoYoDaily"; Filename: "{app}\HoYoDaily.exe"; WorkingDir: "{app}"; Tasks: desktopicon
#endif

[Run]
#ifndef SmokeTest
Filename: "{app}\HoYoDaily.exe"; Description: "打开 HoYoDaily，开始首次使用引导"; Flags: nowait postinstall skipifsilent
#endif

[Code]
var
  RuntimeDirectory: String;
  RuntimeBackup: String;
  RuntimeMoved: Boolean;
  InstallFinished: Boolean;

function RuntimePathOwned(const Path: String): Boolean;
var
  Root: String;
  FullPath: String;
begin
  Root := AddBackslash(ExpandFileName(ExpandConstant('{app}')));
  FullPath := ExpandFileName(Path);
  Result := (Length(Root) > 3) and
    (CompareText(Copy(FullPath, 1, Length(Root)), Root) = 0) and
    ((CompareText(FullPath, Root + '.runtime') = 0) or
     (CompareText(Copy(FullPath, 1, Length(Root + '.runtime.previous-')),
       Root + '.runtime.previous-') = 0));
end;

function NoRuntimeLinks(const Directory: String): Boolean;
var
  Entry: TFindRec;
begin
  Result := False;
  if not FindFirst(Directory, Entry) then exit;
  try
    if (Entry.Attributes and $400) <> 0 then exit;
  finally
    FindClose(Entry);
  end;
  Result := True;
  if FindFirst(AddBackslash(Directory) + '*', Entry) then
  begin
    try
      repeat
        if (Entry.Name <> '.') and (Entry.Name <> '..') then
        begin
          if (Entry.Attributes and $400) <> 0 then
          begin
            Result := False;
            exit;
          end;
          if (Entry.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
            if not NoRuntimeLinks(AddBackslash(Directory) + Entry.Name) then
            begin
              Result := False;
              exit;
            end;
        end;
      until not FindNext(Entry);
    finally
      FindClose(Entry);
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    RuntimeDirectory := AddBackslash(ExpandConstant('{app}')) + '.runtime';
    if DirExists(RuntimeDirectory) then
    begin
      if not RuntimePathOwned(RuntimeDirectory) or not NoRuntimeLinks(RuntimeDirectory) then
        RaiseException('运行环境目录包含链接或路径不安全，请保留用户配置并重新选择安装位置。');
      RuntimeBackup := RuntimeDirectory + '.previous-' + GetDateTimeString('yyyymmddhhnnss', '-', ':');
      while DirExists(RuntimeBackup) do RuntimeBackup := RuntimeBackup + '_';
      if not RuntimePathOwned(RuntimeBackup) or not RenameFile(RuntimeDirectory, RuntimeBackup) then
        RaiseException('无法更新运行环境，请先退出 HoYoDaily 后重试。账号配置和工具未被删除。');
      RuntimeMoved := True;
#ifdef SmokeTest
      if ExpandConstant('{param:FAILAFTERSWAP|0}') = '1' then
      begin
        Log('HOYODAILY_SMOKE_SWAP_COMPLETE');
        Abort;
      end;
#endif
    end;
  end;
  if CurStep = ssDone then
  begin
    InstallFinished := True;
    if RuntimeMoved and RuntimePathOwned(RuntimeBackup) and NoRuntimeLinks(RuntimeBackup) then
      if not DelTree(RuntimeBackup, True, True, True) then
        Log('Previous private runtime retained at: ' + RuntimeBackup);
    RuntimeMoved := False;
  end;
end;

procedure DeinitializeSetup;
begin
  if RuntimeMoved and not InstallFinished and RuntimePathOwned(RuntimeDirectory) and
    RuntimePathOwned(RuntimeBackup) then
  begin
    if DirExists(RuntimeDirectory) and NoRuntimeLinks(RuntimeDirectory) then
      DelTree(RuntimeDirectory, True, True, True);
    if not DirExists(RuntimeDirectory) then
      if not RenameFile(RuntimeBackup, RuntimeDirectory) then
        Log('Could not restore previous private runtime: ' + RuntimeBackup);
  end;
end;

procedure InitializeWizard;
begin
  WizardForm.SelectDirLabel.Caption := '请选择可写的安装目录。上游一条龙组件建议使用英文、无空格的路径；若 Windows 用户名包含中文或空格，可在这里选择兼容的位置。更新会保留已有账号配置、工具和暂停状态。';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Directory: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    Directory := RemoveBackslash(ExpandFileName(WizardDirValue));
    if Length(Directory) < 4 then
    begin
      MsgBox('请选择 HoYoDaily 专用文件夹，不要直接选择磁盘根目录。', mbError, MB_OK);
      Result := False;
    end;
  end;
end;
