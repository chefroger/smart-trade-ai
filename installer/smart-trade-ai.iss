; ==============================================================================
; Smart Trade AI — Windows Inno Setup 安装器脚本（工单 20261203 批二）
;
; 编译方式（由 scripts/build.ps1 自动调用）：
;   ISCC.exe /DAppVersion=0.9.71 /DSourceDir=..\dist\SmartTradeAI installer\smart-trade-ai.iss
;
; 核心约束：
;   - 固定安装目录，全程离线安装（不联网、不下载任何组件）
;   - 桌面与开始菜单快捷方式指向 GUI 入口 SmartTradeAI.exe（console=False，无终端窗口）
;   - 覆盖安装保留所有用户数据目录（~/.trade、%LOCALAPPDATA%\trade、~/.hermes、%LOCALAPPDATA%\hermes）
;   - 卸载默认保留全部用户数据，仅在交互卸载且用户显式确认时才清理
; ==============================================================================

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

#ifndef SourceDir
  #define SourceDir "..\dist\SmartTradeAI"
#endif

#define AppName "Smart Trade AI"
#define AppPublisher "Smart Trade AI"
#define AppExeName "SmartTradeAI.exe"
#define AppId "{{E4B6C7D1-8F29-4C4B-9D6A-7E8F9A0B1C2D}"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
; 固定安装目录：用户级目录免 UAC 提权，且覆盖安装稳定复用同一目录
DefaultDirName={localappdata}\Programs\Smart Trade AI
DisableDirPage=yes
UsePreviousAppDir=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=SmartTradeAI-Setup-{#AppVersion}-win64
; PyInstaller 侧已关 UPX，此处用标准 LZMA2 压缩安装包
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExeName}
InfoAfterFile=INSTALL_README.txt
#ifexist "..\static\icon.ico"
SetupIconFile=..\static\icon.ico
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式（Create a desktop shortcut）"; GroupDescription: "附加任务（Additional icons）:"

[Files]
; PyInstaller onedir 全部产物（含内置裁剪版 Hermes 快照与 HERMES_VERSION）
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 安装说明与未签名/Smart App Control 处理指引随包落地
Source: "INSTALL_README.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; 开始菜单入口：直接指向 GUI 主程序，不经过 cmd/powershell，杜绝终端黑框
Name: "{autoprograms}\{#AppName}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{autoprograms}\{#AppName}\安装说明与常见问题"; Filename: "{app}\INSTALL_README.txt"
Name: "{autoprograms}\{#AppName}\卸载 {#AppName}"; Filename: "{uninstallexe}"
; 桌面快捷方式（默认勾选）
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "立即启动 {#AppName}（Launch {#AppName}）"; Flags: nowait postinstall skipifsilent

[Code]
// 卸载后默认完整保留用户数据目录（~/.trade、%LOCALAPPDATA%\trade、~/.hermes、%LOCALAPPDATA%\hermes）。
// 仅在非静默卸载、且用户于二次确认框中明确点击「是」时才删除用户数据；默认按钮为「否（保留）」。
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserProfileDir: String;
  LocalAppDataDir: String;
  TradeDotDir: String;
  TradeLocalDir: String;
  HermesDotDir: String;
  HermesLocalDir: String;
  HasAnyData: Boolean;
  PromptText: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;

  // 静默卸载一律保留用户数据，绝不自动删除
  if UninstallSilent then
    Exit;

  UserProfileDir := GetEnv('USERPROFILE');
  LocalAppDataDir := ExpandConstant('{localappdata}');

  TradeDotDir := AddBackslash(UserProfileDir) + '.trade';
  TradeLocalDir := AddBackslash(LocalAppDataDir) + 'trade';
  HermesDotDir := AddBackslash(UserProfileDir) + '.hermes';
  HermesLocalDir := AddBackslash(LocalAppDataDir) + 'hermes';

  HasAnyData :=
    DirExists(TradeDotDir) or DirExists(TradeLocalDir) or
    DirExists(HermesDotDir) or DirExists(HermesLocalDir);

  if not HasAnyData then
    Exit;

  PromptText :=
    '卸载程序已默认保留您的客户数据、聊天记忆与模型配置：' + #13#10 +
    '  - ' + TradeDotDir + #13#10 +
    '  - ' + TradeLocalDir + #13#10 +
    '  - ' + HermesDotDir + #13#10 +
    '  - ' + HermesLocalDir + #13#10 + #13#10 +
    '是否要一并删除上述全部个人数据？（推荐选「否」以保留数据，重装或升级后可直接继续使用）';

  if MsgBox(PromptText, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    if DirExists(TradeDotDir) then DelTree(TradeDotDir, True, True, True);
    if DirExists(TradeLocalDir) then DelTree(TradeLocalDir, True, True, True);
    if DirExists(HermesDotDir) then DelTree(HermesDotDir, True, True, True);
    if DirExists(HermesLocalDir) then DelTree(HermesLocalDir, True, True, True);
  end;
end;
