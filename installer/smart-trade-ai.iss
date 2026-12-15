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
; 固定安装目录：归入 Trade 既有 %LOCALAPPDATA%\trade\app（程序在 app\，数据在 data\，互不干扰）
DefaultDirName={localappdata}\trade\app
DisableDirPage=yes
UsePreviousAppDir=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=SmartTradeAI-Setup-{#AppVersion}-win64
; PyInstaller 侧已关 UPX，此处用 LZMA2 ultra64 极致压缩以显著减小安装包体积
Compression=lzma2/ultra64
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
Name: "{autoprograms}\{#AppName}\Smart Trade AI 故障诊断"; Filename: "{app}\SmartTradeDiagnostics.exe"; WorkingDir: "{app}"
; 开始菜单入口：直接指向 GUI 主程序，不经过 cmd/powershell，杜绝终端黑框
Name: "{autoprograms}\{#AppName}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{autoprograms}\{#AppName}\安装说明与常见问题"; Filename: "{app}\INSTALL_README.txt"
Name: "{autoprograms}\{#AppName}\卸载 {#AppName}"; Filename: "{uninstallexe}"
; 桌面快捷方式（默认勾选）
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "立即启动 {#AppName}（Launch {#AppName}）"; Flags: nowait postinstall skipifsilent

[Code]
var
  ApiKeyPage: TInputQueryWizardPage;

// 安装向导新增 API Key 配置页（DeepSeek + Tavily，可留空跳过；填写后自动写入 ~/.hermes/.env）
procedure InitializeWizard();
begin
  ApiKeyPage := CreateInputQueryPage(
    wpWelcome,
    '配置 AI 模型与搜索 API Key（可选）',
    '填写后首次启动即可直接对话；如果暂时没有，也可以留空跳过稍后再配。',
    '密钥仅保存在本机 %USERPROFILE%\.hermes\.env 中，不会上传至第三方服务器。'
  );
  ApiKeyPage.Add('DeepSeek API Key（用于 AI 对话与分析，推荐填写）:', False);
  ApiKeyPage.Add('Tavily API Key（用于联网搜索与 LinkedIn 核验，可选）:', False);
end;

// 幂等更新 .env 中的单个键值（保留老用户已有其余配置行）
procedure UpsertEnvKey(const FilePath, KeyName, KeyValue: String);
var
  Lines: TArrayOfString;
  OutLines: TArrayOfString;
  I: Integer;
  Prefix: String;
  Found: Boolean;
begin
  Prefix := KeyName + '=';
  Found := False;
  if FileExists(FilePath) and LoadStringsFromFile(FilePath, Lines) then
  begin
    SetArrayLength(OutLines, GetArrayLength(Lines));
    for I := 0 to GetArrayLength(Lines) - 1 do
    begin
      if Pos(Prefix, Trim(Lines[I])) = 1 then
      begin
        OutLines[I] := Prefix + KeyValue;
        Found := True;
      end
      else
        OutLines[I] := Lines[I];
    end;
    if not Found then
    begin
      SetArrayLength(OutLines, GetArrayLength(OutLines) + 1);
      OutLines[GetArrayLength(OutLines) - 1] := Prefix + KeyValue;
    end;
    SaveStringsToUTF8File(FilePath, OutLines, False);
  end
  else
  begin
    SetArrayLength(OutLines, 1);
    OutLines[0] := Prefix + KeyValue;
    SaveStringsToUTF8File(FilePath, OutLines, False);
  end;
end;

procedure WriteKeysToHermesDir(const HermesDir, DeepSeekKey, TavilyKey: String);
var
  EnvPath: String;
  ConfigPath: String;
  DefaultConfig: TArrayOfString;
begin
  ForceDirectories(HermesDir);
  EnvPath := AddBackslash(HermesDir) + '.env';

  if DeepSeekKey <> '' then
    UpsertEnvKey(EnvPath, 'DEEPSEEK_API_KEY', DeepSeekKey);
  if TavilyKey <> '' then
    UpsertEnvKey(EnvPath, 'TAVILY_API_KEY', TavilyKey);

  // 若首次安装尚无 config.yaml 且已填 DeepSeek Key，自动写入默认模型配置以便首启直接可聊
  ConfigPath := AddBackslash(HermesDir) + 'config.yaml';
  if (DeepSeekKey <> '') and (not FileExists(ConfigPath)) then
  begin
    SetArrayLength(DefaultConfig, 3);
    DefaultConfig[0] := 'model:';
    DefaultConfig[1] := '  provider: deepseek';
    DefaultConfig[2] := '  default: deepseek-chat';
    SaveStringsToUTF8File(ConfigPath, DefaultConfig, False);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  DeepSeekKey: String;
  TavilyKey: String;
  CustomHome: String;
begin
  if CurStep <> ssPostInstall then
    Exit;

  if ApiKeyPage = nil then
    Exit;

  DeepSeekKey := Trim(ApiKeyPage.Values[0]);
  TavilyKey := Trim(ApiKeyPage.Values[1]);
  if (DeepSeekKey = '') and (TavilyKey = '') then
    Exit;

  CustomHome := Trim(GetEnv('HERMES_HOME'));
  if CustomHome <> '' then
  begin
    WriteKeysToHermesDir(CustomHome, DeepSeekKey, TavilyKey);
    Exit;
  end;

  // Windows 下同时兼容 %LOCALAPPDATA%\hermes（Trade 默认）与 %USERPROFILE%\.hermes（上游默认）
  WriteKeysToHermesDir(AddBackslash(ExpandConstant('{localappdata}')) + 'hermes', DeepSeekKey, TavilyKey);
  WriteKeysToHermesDir(AddBackslash(GetEnv('USERPROFILE')) + '.hermes', DeepSeekKey, TavilyKey);
end;

// 卸载后默认完整保留用户数据目录（~/.trade、%LOCALAPPDATA%\trade、~/.hermes、%LOCALAPPDATA%\hermes）。
// 仅在非静默卸载、且用户于二次确认框中明确点击「是」时才删除全部用户数据（含 trade.db、license.json、公司目录与 Hermes 配置）；
// 默认按钮为「否（保留）」。
// 复审任务 3：校验自定义 TRADE_HOME / HERMES_HOME 是否允许卸载删除
// 拒绝盘符根、用户主目录、系统目录等宽目录，并要求存在对应特征文件/子目录
function IsSafeCustomDataDir(const DirPath, Kind: String): Boolean;
var
  Norm, Blocked: String;
  I, SlashCount: Integer;
begin
  Result := False;
  Norm := RemoveBackslashUnlessRoot(Trim(DirPath));
  if (Norm = '') or (not DirExists(Norm)) then
    Exit;

  // 拒绝盘符根（如 C:\ / D:）
  if (Length(Norm) <= 3) and (Length(Norm) >= 2) and (Norm[2] = ':') then
    Exit;

  // 拒绝 UNC 根（\\server 或 \\server\share）
  if (Length(Norm) >= 2) and (Norm[1] = '\') and (Norm[2] = '\') then
  begin
    SlashCount := 0;
    for I := 3 to Length(Norm) do
      if Norm[I] = '\' then
        SlashCount := SlashCount + 1;
    if SlashCount < 2 then
      Exit;
  end;

  // 拒绝常见宽目录：用户主目录、AppData、Program Files、Windows、Temp、桌面、文档
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('USERPROFILE')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(ExpandConstant('{localappdata}'));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(ExpandConstant('{userappdata}'));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('PROGRAMFILES')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('PROGRAMFILES(X86)')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('SYSTEMROOT')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('WINDIR')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('TEMP')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(Trim(GetEnv('TMP')));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(ExpandConstant('{userdesktop}'));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(ExpandConstant('{commondesktop}'));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;
  Blocked := RemoveBackslashUnlessRoot(ExpandConstant('{userdocs}'));
  if (Blocked <> '') and (CompareText(Norm, Blocked) = 0) then Exit;

  // 必须包含 Trade / Hermes 特征文件或子目录才允许删除
  if Kind = 'trade' then
  begin
    Result :=
      FileExists(AddBackslash(Norm) + 'data\trade.db') or
      FileExists(AddBackslash(Norm) + 'data\license.json') or
      DirExists(AddBackslash(Norm) + 'companies') or
      DirExists(AddBackslash(Norm) + 'backups');
  end
  else if Kind = 'hermes' then
  begin
    Result :=
      FileExists(AddBackslash(Norm) + '.env') or
      FileExists(AddBackslash(Norm) + 'config.yaml') or
      DirExists(AddBackslash(Norm) + 'skills') or
      DirExists(AddBackslash(Norm) + 'memories');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
// 卸载后无条件清理旧版自启计划任务与 Trade.lnk，并询问是否删除全部用户数据（审计 P1-8 & P2-24 & 复审任务 3）
var
  UserProfileDir, LocalAppDataDir: String;
  TradeDotDir, TradeLocalDir, HermesDotDir, HermesLocalDir: String;
  CustomTradeHome, CustomHermesHome: String;
  SafeCustomTrade, SafeCustomHermes: Boolean;
  SkippedText: String;
  UserDesktopLnk, CommonDesktopLnk: String;
  ResultCode: Integer;
  PromptText: String;
  HasAnyData: Boolean;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;

  // 审计 P1-8：无论是否保留用户数据、是否静默卸载，卸载程序时都必须清理开机自启任务与桌面 Trade.lnk
  Exec('schtasks.exe', '/delete /tn "SmartTradeAI" /f', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  UserDesktopLnk := ExpandConstant('{userdesktop}\Trade.lnk');
  if FileExists(UserDesktopLnk) then
    DeleteFile(UserDesktopLnk);
  CommonDesktopLnk := ExpandConstant('{commondesktop}\Trade.lnk');
  if FileExists(CommonDesktopLnk) then
    DeleteFile(CommonDesktopLnk);

  // 静默卸载一律保留用户数据，绝不自动删除
  if UninstallSilent then
    Exit;

  UserProfileDir := GetEnv('USERPROFILE');
  LocalAppDataDir := ExpandConstant('{localappdata}');

  TradeDotDir := AddBackslash(UserProfileDir) + '.trade';
  // 指向 %LOCALAPPDATA%\trade 整根，避免漏删 data\ 兄弟位置的公司目录 {slug}\
  TradeLocalDir := AddBackslash(LocalAppDataDir) + 'trade';
  HermesDotDir := AddBackslash(UserProfileDir) + '.hermes';
  HermesLocalDir := AddBackslash(LocalAppDataDir) + 'hermes';

  // 审计 P2-24 & 复审任务 3：动态读取自定义 TRADE_HOME / HERMES_HOME 并通过宽目录护栏校验
  CustomTradeHome := RemoveBackslashUnlessRoot(Trim(GetEnv('TRADE_HOME')));
  if (CompareText(CustomTradeHome, RemoveBackslashUnlessRoot(TradeDotDir)) = 0) or
     (CompareText(CustomTradeHome, RemoveBackslashUnlessRoot(TradeLocalDir)) = 0) then
    CustomTradeHome := '';

  CustomHermesHome := RemoveBackslashUnlessRoot(Trim(GetEnv('HERMES_HOME')));
  if (CompareText(CustomHermesHome, RemoveBackslashUnlessRoot(HermesDotDir)) = 0) or
     (CompareText(CustomHermesHome, RemoveBackslashUnlessRoot(HermesLocalDir)) = 0) then
    CustomHermesHome := '';

  SafeCustomTrade := (CustomTradeHome <> '') and IsSafeCustomDataDir(CustomTradeHome, 'trade');
  SafeCustomHermes := (CustomHermesHome <> '') and IsSafeCustomDataDir(CustomHermesHome, 'hermes');

  SkippedText := '';
  if (CustomTradeHome <> '') and DirExists(CustomTradeHome) and (not SafeCustomTrade) then
    SkippedText := SkippedText + '  - ' + CustomTradeHome + ' (TRADE_HOME，未删除)' + #13#10;
  if (CustomHermesHome <> '') and DirExists(CustomHermesHome) and (not SafeCustomHermes) then
    SkippedText := SkippedText + '  - ' + CustomHermesHome + ' (HERMES_HOME，未删除)' + #13#10;

  HasAnyData :=
    DirExists(TradeDotDir) or DirExists(TradeLocalDir) or
    DirExists(HermesDotDir) or DirExists(HermesLocalDir) or
    SafeCustomTrade or SafeCustomHermes;

  if not HasAnyData then
    Exit;

  PromptText :=
    '卸载程序已默认保留您的客户数据、公司目录、聊天记忆与模型配置：' + #13#10 +
    '  - ' + TradeDotDir + #13#10 +
    '  - ' + TradeLocalDir + #13#10 +
    '  - ' + HermesDotDir + #13#10 +
    '  - ' + HermesLocalDir + #13#10;
  if SafeCustomTrade then
    PromptText := PromptText + '  - ' + CustomTradeHome + ' (TRADE_HOME)' + #13#10;
  if SafeCustomHermes then
    PromptText := PromptText + '  - ' + CustomHermesHome + ' (HERMES_HOME)' + #13#10;
  if SkippedText <> '' then
    PromptText := PromptText + #13#10 +
      '以下自定义目录未通过安全校验（宽目录或缺少特征文件），已跳过、未删除：' + #13#10 +
      SkippedText;
  PromptText := PromptText + #13#10 +
    '是否要一并删除上述全部个人数据？（推荐选「否」以保留数据，重装或升级后可直接继续使用）';

  if MsgBox(PromptText, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    if DirExists(TradeDotDir) then DelTree(TradeDotDir, True, True, True);
    if DirExists(TradeLocalDir) then DelTree(TradeLocalDir, True, True, True);
    if DirExists(HermesDotDir) then DelTree(HermesDotDir, True, True, True);
    if DirExists(HermesLocalDir) then DelTree(HermesLocalDir, True, True, True);
    if SafeCustomTrade then DelTree(CustomTradeHome, True, True, True);
    if SafeCustomHermes then DelTree(CustomHermesHome, True, True, True);
  end;
end;
