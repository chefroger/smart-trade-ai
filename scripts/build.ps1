# ==============================================================================
# Smart Trade AI — Windows 一键构建与 Inno Setup 出包脚本（工单 20261203 批二）
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts/build.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/build.ps1 -HermesSource C:\path\to\hermes-agent
#   powershell -ExecutionPolicy Bypass -File scripts/build.ps1 -SkipInstaller
#
# 流程：
#   1. 准备 Python 3.14 独立构建虚拟环境（build\.build-venv）
#   2. 裁剪内置 Hermes 冻结快照（scripts\prepare_hermes_snapshot.py）
#   3. 安装 Hermes 运行时依赖 + Trade 依赖 + PyWebView + PyInstaller
#   4. PyInstaller onedir（关 UPX、无控制台）打包为 dist\SmartTradeAI\
#   5. Inno Setup（ISCC.exe）生成带版本号的离线安装器 dist\installer\SmartTradeAI-Setup-<ver>-win64.exe
#   6. 输出 A6 实测体积、SHA-256 与构建耗时（并写入 build-metrics.json）
# ==============================================================================

[CmdletBinding()]
param(
    [string]$PythonExe = "",
    [string]$HermesSource = "",
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
# Windows 英文环境默认 cp1252，强制所有 Python 子进程统一 UTF-8 I/O
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$BuildStopwatch = [System.Diagnostics.Stopwatch]::StartNew()

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "==> $Msg" -ForegroundColor Cyan
}

function Get-DirectorySizeMB([string]$DirPath) {
    if (-not (Test-Path $DirPath)) { return 0.0 }
    $sum = (Get-ChildItem -Path $DirPath -Recurse -File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    if (-not $sum) { return 0.0 }
    return [Math]::Round($sum / 1MB, 2)
}

function Resolve-Python314([string]$Explicit) {
    if ($Explicit -and (Test-Path $Explicit)) {
        return $Explicit
    }
    $candidates = @("py -3.14", "python3.14", "python")
    foreach ($cmd in $candidates) {
        try {
            if ($cmd -eq "py -3.14") {
                $exe = & py -3.14 -c "import sys; print(sys.executable)" 2>$null
            } else {
                $exe = & $cmd -c "import sys; print(sys.executable)" 2>$null
            }
            if ($LASTEXITCODE -eq 0 -and $exe) {
                $ver = & $exe.Trim() -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
                if ($ver -and $ver.Trim() -eq "3.14") {
                    return $exe.Trim()
                }
            }
        } catch {
            continue
        }
    }
    throw "未找到 Python 3.14 解释器。请先安装 Python 3.14 或通过 -PythonExe 指定路径。"
}

function Resolve-Iscc {
    $fromPath = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
    if ($fromPath) { return $fromPath.Source }
    $candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    return $null
}

# ── 1. 读取 Trade 版本号 & 定位 Python 3.14 ─────────────────────────────────
Write-Step "1/6 检查 Python 3.14 与读取版本号"
$BasePython = Resolve-Python314 $PythonExe
$AppVersion = (& $BasePython -c "import tomllib, pathlib; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version'])").Trim()
if (-not $AppVersion) {
    throw "无法从 pyproject.toml 解析 project.version"
}
Write-Host "  Python:  $BasePython"
Write-Host "  Version: $AppVersion"

# ── 2. 准备裁剪版 Hermes 冻结快照 ───────────────────────────────────────────
Write-Step "2/6 准备内置 Hermes 冻结快照"
$SnapshotDir = Join-Path $RepoRoot "build\hermes-snapshot"
$SnapArgs = @("scripts\prepare_hermes_snapshot.py", "--output", $SnapshotDir)
if ($HermesSource) {
    $SnapArgs += @("--source", $HermesSource)
} else {
    $SnapArgs += "--fetch"
}
& $BasePython @SnapArgs
if ($LASTEXITCODE -ne 0) {
    throw "准备 Hermes 快照失败（退出码 $LASTEXITCODE）"
}
$HermesVersionFile = Join-Path $SnapshotDir "HERMES_VERSION"
if (-not (Test-Path $HermesVersionFile)) {
    throw "快照目录缺少 HERMES_VERSION：$HermesVersionFile"
}
$HermesMeta = Get-Content $HermesVersionFile -Raw -Encoding UTF8 | ConvertFrom-Json

# ── 3. 创建隔离构建 venv 并安装合并后的运行时依赖 ───────────────────────────
Write-Step "3/6 准备构建虚拟环境并安装依赖"
$BuildVenv = Join-Path $RepoRoot "build\.build-venv"
if (-not (Test-Path (Join-Path $BuildVenv "Scripts\python.exe"))) {
    & $BasePython -m venv $BuildVenv
}
$VenvPython = Join-Path $BuildVenv "Scripts\python.exe"
& $VenvPython -m pip install --upgrade pip wheel setuptools uv
if ($LASTEXITCODE -ne 0) { throw "升级 pip/uv 失败" }

# 先安装 Hermes 冻结快照声明的 Python 3.14 运行时依赖与 [tool.uv] override-dependencies
# （例如 browser-harness 0.1.13 锁 pillow==12.3.0，Hermes 靠 uv override 统一为 Pillow==13.0.0）
$HermesDepsFile = Join-Path $RepoRoot "build\hermes-deps.txt"
$HermesOverridesFile = Join-Path $RepoRoot "build\hermes-overrides.txt"
$ExtractDepsPy = @"
import pathlib, tomllib
data = tomllib.loads(pathlib.Path(r'$SnapshotDir\pyproject.toml').read_text(encoding='utf-8'))
deps = data.get('project', {}).get('dependencies', [])
overrides = data.get('tool', {}).get('uv', {}).get('override-dependencies', [])
pathlib.Path(r'$HermesDepsFile').write_text('\n'.join(deps) + '\n', encoding='utf-8')
pathlib.Path(r'$HermesOverridesFile').write_text('\n'.join(overrides) + '\n', encoding='utf-8')
"@
& $VenvPython -c $ExtractDepsPy
if ($LASTEXITCODE -ne 0) { throw "解析 Hermes 依赖列表失败" }
& $VenvPython -m uv pip install --python $VenvPython --override $HermesOverridesFile -r $HermesDepsFile
if ($LASTEXITCODE -ne 0) { throw "安装 Hermes 依赖失败" }

# 安装 Trade 自身运行依赖（剔除与 Hermes 冲突的 openai/anthropic pin，沿用 Hermes override）
$TradeDepsFile = Join-Path $RepoRoot "build\trade-deps.txt"
$ExtractTradeDepsPy = @"
import pathlib, tomllib
data = tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))
skip = ('openai', 'anthropic')
deps = [d for d in data.get('project', {}).get('dependencies', []) if not d.lower().startswith(skip)]
desktop = data.get('project', {}).get('optional-dependencies', {}).get('desktop', [])
docs = data.get('project', {}).get('optional-dependencies', {}).get('docs', [])
pathlib.Path(r'$TradeDepsFile').write_text('\n'.join(deps + desktop + docs) + '\n', encoding='utf-8')
"@
& $VenvPython -c $ExtractTradeDepsPy
if ($LASTEXITCODE -ne 0) { throw "解析 Trade 依赖列表失败" }
& $VenvPython -m uv pip install --python $VenvPython --override $HermesOverridesFile -r $TradeDepsFile
if ($LASTEXITCODE -ne 0) { throw "安装 Trade 依赖失败" }

# 安装 Trade 包本体（--no-deps）与构建期依赖 PyInstaller
& $VenvPython -m uv pip install --python $VenvPython --no-deps -e .
if ($LASTEXITCODE -ne 0) { throw "安装 Trade 本体失败" }
& $VenvPython -m uv pip install --python $VenvPython "pyinstaller>=6.10,<7"
if ($LASTEXITCODE -ne 0) { throw "安装 PyInstaller 失败" }

# ── 4. PyInstaller onedir 打包（关 UPX、无终端窗口）─────────────────────────
Write-Step "4/6 执行 PyInstaller onedir 打包（关 UPX）"
$env:TRADE_HERMES_SNAPSHOT_DIR = $SnapshotDir
$env:TRADE_REQUIRE_HERMES_SNAPSHOT = "1"
& $VenvPython -m PyInstaller --clean --noconfirm pyinstaller.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败（退出码 $LASTEXITCODE）"
}

$OnedirPath = Join-Path $RepoRoot "dist\SmartTradeAI"
$MainExe = Join-Path $OnedirPath "SmartTradeAI.exe"
$BundledVersionFile = Join-Path $OnedirPath "_internal\hermes-agent\HERMES_VERSION"
if (-not (Test-Path $MainExe)) {
    throw "打包产物缺少主程序：$MainExe"
}
if (-not (Test-Path $BundledVersionFile)) {
    throw "打包产物缺少内置 HERMES_VERSION：$BundledVersionFile"
}
# 冻结包真实导入冒烟：验证包内 from run_agent import AIAgent 不缺任何依赖
$SelfTestLog = Join-Path $RepoRoot "build\self-test-imports.txt"
if (Test-Path $SelfTestLog) { Remove-Item $SelfTestLog -Force }
$SelfTestProc = Start-Process -FilePath $MainExe -ArgumentList @("--self-test-imports", $SelfTestLog) -Wait -PassThru -NoNewWindow
if (Test-Path $SelfTestLog) {
    Get-Content $SelfTestLog -Encoding UTF8 | ForEach-Object { Write-Host "  [self-test] $_" }
}
if ($SelfTestProc.ExitCode -ne 0) {
    throw "冻结包导入自检失败（退出码 $($SelfTestProc.ExitCode)），禁止继续产出有缺依赖的安装包。"
}
# 独立诊断必须自带运行时，主程序及 _internal 损坏时仍可启动。
& $VenvPython -m PyInstaller --clean --noconfirm --onefile --windowed --noupx --name SmartTradeDiagnostics --add-data "$RepoRoot\pyproject.toml;." --paths $RepoRoot --specpath "$RepoRoot\build" --exclude-module fastapi --exclude-module uvicorn --exclude-module hermes_cli --exclude-module trade.app --exclude-module trade.post_install "$RepoRoot\trade\diagnostics.py"
if ($LASTEXITCODE -ne 0) { throw "独立诊断打包失败" }
$DiagExe = Join-Path $RepoRoot "dist\SmartTradeDiagnostics.exe"
$DiagHome = Join-Path $RepoRoot ("build\diagnosis-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $DiagHome | Out-Null
$DiagReport = Join-Path $DiagHome "report.json"
$PrevTradeHome = $env:TRADE_HOME
$PrevHermesHome = $env:HERMES_HOME
try {
    $env:TRADE_HOME = $DiagHome
    $env:HERMES_HOME = $DiagHome
    # 在隔离目录植入模拟敏感字段，只允许固定的异常类型通过。
    $DiagLogs = Join-Path $DiagHome "logs"
    New-Item -ItemType Directory -Path $DiagLogs | Out-Null
    [IO.File]::WriteAllText((Join-Path $DiagLogs "events.jsonl"), '{"event":"main_error","error":"ValueError","message":"PRIVATE_SMOKE","frames":[["PRIVATE_SMOKE",42]]}')
    $DiagProc = Start-Process -FilePath $DiagExe -WorkingDirectory $DiagHome -ArgumentList @("--check-ui", "--output", "report.json") -PassThru
    if (-not $DiagProc.WaitForExit(45000) -or $DiagProc.ExitCode -ne 0) { throw "诊断自检失败" }
    $ReportText = Get-Content -Raw -Encoding UTF8 $DiagReport
    $Report = $ReportText | ConvertFrom-Json
    if ($ReportText.Contains("PRIVATE_SMOKE") -or $Report.errors[0].error -ne "ValueError") { throw "诊断脱敏自检失败" }
    if ($Report.quick_check -ne "missing" -or $Report.api -ne "skipped") { throw "离线诊断结果异常" }
} finally {
    $env:TRADE_HOME = $PrevTradeHome
    $env:HERMES_HOME = $PrevHermesHome
}
Copy-Item $DiagExe -Destination $OnedirPath -Force
$OnedirMB = Get-DirectorySizeMB $OnedirPath
Write-Host "  onedir 目录体积: $OnedirMB MB"
# 打印 _internal 体积 Top 15 子项，便于持续追踪安装包体积构成
$InternalDir = Join-Path $OnedirPath "_internal"
if (Test-Path $InternalDir) {
    Write-Host "  _internal 体积 Top 15:"
    Get-ChildItem -Path $InternalDir -ErrorAction SilentlyContinue | ForEach-Object {
        $sz = if ($_.PSIsContainer) { Get-DirectorySizeMB $_.FullName } else { [Math]::Round($_.Length / 1MB, 2) }
        [PSCustomObject]@{ Name = $_.Name; MB = $sz }
    } | Sort-Object -Property MB -Descending | Select-Object -First 15 | ForEach-Object {
        Write-Host ("    {0,-32} {1,7:N2} MB" -f $_.Name, $_.MB)
    }
}

# ── 5. Inno Setup 编译安装器 ────────────────────────────────────────────────
$InstallerExe = ""
$InstallerMB = 0.0
$InstallerSha256 = ""

if (-not $SkipInstaller) {
    Write-Step "5/6 编译 Inno Setup 离线安装包"
    $Iscc = Resolve-Iscc
    if (-not $Iscc) {
        throw "未找到 Inno Setup 6（ISCC.exe）。请安装 Inno Setup 6 或使用 -SkipInstaller 仅验证 PyInstaller onedir。"
    }
    & $Iscc "/DAppVersion=$AppVersion" "/DSourceDir=$OnedirPath" (Join-Path $RepoRoot "installer\smart-trade-ai.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup 编译失败（退出码 $LASTEXITCODE）"
    }
    $InstallerExe = Join-Path $RepoRoot "dist\installer\SmartTradeAI-Setup-$AppVersion-win64.exe"
    if (-not (Test-Path $InstallerExe)) {
        throw "未生成预期安装包：$InstallerExe"
    }
    $InstallerMB = [Math]::Round((Get-Item $InstallerExe).Length / 1MB, 2)
    $InstallerSha256 = (Get-FileHash -Path $InstallerExe -Algorithm SHA256).Hash.ToLower()
} else {
    Write-Step "5/6 已跳过 Inno Setup（-SkipInstaller）"
}

# ── 6. 汇总构建指标（A6） ───────────────────────────────────────────────────
Write-Step "6/6 输出构建摘要"
$BuildStopwatch.Stop()
$HermesBeforeMB = [Math]::Round($HermesMeta.bytes_before / 1MB, 2)
$HermesAfterMB = [Math]::Round($HermesMeta.bytes_after / 1MB, 2)

$Metrics = [ordered]@{
    trade_version       = $AppVersion
    hermes_version      = $HermesMeta.version
    hermes_commit       = $HermesMeta.commit
    hermes_before_mb    = $HermesBeforeMB
    hermes_after_mb     = $HermesAfterMB
    onedir_mb           = $OnedirMB
    installer_exe       = $(if ($InstallerExe) { Split-Path -Leaf $InstallerExe } else { "" })
    installer_mb        = $InstallerMB
    installer_sha256    = $InstallerSha256
    build_seconds       = [Math]::Round($BuildStopwatch.Elapsed.TotalSeconds, 1)
}

$MetricsDir = Join-Path $RepoRoot "dist\installer"
New-Item -ItemType Directory -Force -Path $MetricsDir | Out-Null
$MetricsPath = Join-Path $MetricsDir "build-metrics.json"
$Metrics | ConvertTo-Json -Depth 4 | Set-Content -Path $MetricsPath -Encoding UTF8

Write-Host ""
Write-Host "================ Smart Trade AI Windows 构建完成 ================" -ForegroundColor Green
Write-Host "  Trade 版本:       v$AppVersion"
Write-Host "  内置 Hermes:      v$($HermesMeta.version) ($($HermesMeta.commit.Substring(0, 10)))"
Write-Host "  Hermes 裁剪前/后: $HermesBeforeMB MB -> $HermesAfterMB MB"
Write-Host "  PyInstaller 目录: $OnedirMB MB"
if ($InstallerExe) {
    Write-Host "  安装包路径:       $InstallerExe"
    Write-Host "  安装包体积:       $InstallerMB MB"
    Write-Host "  SHA-256:          $InstallerSha256"
}
Write-Host "  构建耗时:         $($Metrics.build_seconds)s"
Write-Host "  指标文件:         $MetricsPath"
Write-Host "=================================================================" -ForegroundColor Green
