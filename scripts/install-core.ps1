#Requires -Version 5.1
# ==============================================================================
# Foreign Trade Assistant — 一键安装脚本 (Windows PowerShell)
# ==============================================================================
# 使用方式:
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# 全程使用 venv，不碰系统 Python site-packages。
# ==============================================================================

$ErrorActionPreference = "Stop"

# 全局兜底：任何未预料的异常都要说清「哪一行、什么错」再退出。
#
# 为什么必须有（2026-10-30 实测）：用户用 `irm ... | iex` 跑，报错只甩一行红字，
# 既不知道停在哪一步，也没法复述给技术支持 —— 而上游 `iex` 不会像 `-File` 那样
# 打印脚本行号。装不上已经够糟，连原因都看不到就是彻底无从下手。
trap {
    Write-Host ""
    Write-Host "  ✗ 安装中断：$($_.Exception.Message)" -ForegroundColor Red
    $line = $_.InvocationInfo.ScriptLineNumber
    if ($line) { Write-Host "    出错位置：第 $line 行" -ForegroundColor Red }
    Write-Host "    请把上面这两行发给技术支持。" -ForegroundColor Yellow
    throw "安装中止"
}

# 控制台输出用 UTF-8 —— 否则中文提示在默认 GBK 代码页下是乱码，
# 用户群是电脑小白，乱码等于「看不懂 = 不敢用」。
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

# 子进程 Python 也强制 UTF-8：Python 在 Windows 上默认按 ANSI 代码页处理
# 控制台 I/O，中文用户名/路径被捕获回来会变成 ??????，既难排查又难看懂。
# 只影响本次安装进程及其子进程，不写入系统设置。
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

# ── PS 5.1 兼容：原生命令的 stderr 重定向 ─────────────────────────────────
#
# Windows PowerShell 5.1 在 `$ErrorActionPreference = "Stop"` 下，只要把**原生命令**
# （python.exe / pip.exe / git）的 stderr 重定向（`2>$null`、`2>&1`、`*> $null`），
# 那条 stderr 就会被包成 ErrorRecord 并**终止脚本** —— 哪怕我们本来就打算丢掉它。
# PS 7 不会。客户机只有 5.1，所以 2026-10-29 的实测表现是：装到 `import sqlite_vec`
# 那一步（没装 sqlite-vec → Python 往 stderr 打 traceback）整脚本直接中断。
#
# 这个 helper 只在**执行这一条命令**期间把 EAP 放宽为 Continue，finally 恢复：
#   - 5.1 下不再抛 NativeCommandError；
#   - 7 下行为不变（那条 stderr 本来就被丢弃）；
#   - `$LASTEXITCODE` 是引擎维护的自动变量，函数返回后调用方照常判断。
function Invoke-NativeQuiet {
    param([scriptblock]$Block)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Block } finally { $ErrorActionPreference = $prev }
}

Write-Host ""
Write-Host "  Foreign Trade Assistant — 安装向导" -ForegroundColor Cyan
Write-Host ""

# ─────────────────────────────────────────────────────────────────────────────
# Step 1: 检查 Python
# ─────────────────────────────────────────────────────────────────────────────
Write-Host "Step 1/5: 检查 Python 环境" -ForegroundColor White

# Trade 必须跑在 **Python 3.14** 上：Hermes 从 v0.21.6 起只提供 3.14 的依赖集
# （requires-python 里那个 `>=3.11` 只是留给旧安装「跑完自己的升级步骤」的过渡桥），
# 而 Trade 是**进程内**嵌 Hermes 的，解释器必须与 Hermes 的托管环境同 ABI。
# 在 3.11~3.13 上会变成「装得上、起不来」，所以这里不再接受 3.11~3.13。
$PythonCmd = $null
# `py -3.14` 需要额外参数；**必须与命令分开存**，不能塞进 $PythonCmd。
# 2026-11-03 客户机实测：`$PythonCmd = @("...\py.exe", "-3.14")` 再用 `& $PythonCmd`
# 会把数组拼成一个字符串当命令名，报「无法将 "...py.exe -3.14" 项识别为 cmdlet」。
$PyArgs = @()
$HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { "$env:LOCALAPPDATA\hermes" }

# ── 系统代理转进程环境变量（git / pip 不会读 Windows 系统代理）──────────────
#
# 客户机实测（2026-11-04）：`irm` 能下载（走 WinINET 系统代理），但 `git clone`
# 直连 github.com 超时 21s —— 表现为「浏览器能上网，安装器却连不上」。
# git 和 pip 只认 HTTP(S)_PROXY 环境变量，不读 IE/系统代理设置。
# 这里**只设置当前进程的环境变量**（子进程 git/pip 继承），不碰全局 git config。
# 用户已经显式设置过代理时不覆盖。
if (-not $env:HTTPS_PROXY -and -not $env:HTTP_PROXY) {
    try {
        $ieProxy = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction Stop
        if ($ieProxy.ProxyEnable -eq 1 -and $ieProxy.ProxyServer) {
            $proxyServer = [string]$ieProxy.ProxyServer
            $proxyUrl = $proxyServer
            # 兼容 "http=127.0.0.1:7890;https=127.0.0.1:7890" 这种按协议分开的写法
            if ($proxyServer -match 'https=([^;]+)') { $proxyUrl = $Matches[1] }
            elseif ($proxyServer -match 'http=([^;]+)') { $proxyUrl = $Matches[1] }
            if ($proxyUrl -notmatch '^[A-Za-z]+://') { $proxyUrl = "http://$proxyUrl" }
            $env:HTTPS_PROXY = $proxyUrl
            $env:HTTP_PROXY  = $proxyUrl
            Write-Host "  → 检测到系统代理，git/pip 将使用：$proxyUrl" -ForegroundColor Cyan
        }
    } catch {}
}

# 查找已安装的 hermes 命令（不写死单一布局，避免上游目录结构调整导致静默找不到）
function Find-HermesCommand {
    param([string]$HomeDir)
    foreach ($candidate in @("$HomeDir\hermes-agent\.hermes\bin\hermes.cmd",
                             "$env:LOCALAPPDATA\hermes\hermes-agent\.hermes\bin\hermes.cmd",
                             "$env:USERPROFILE\.local\bin\hermes.cmd",
                             "$env:USERPROFILE\.local\bin\hermes.exe")) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    $onPath = Get-Command hermes -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    if (Test-Path -LiteralPath $HomeDir) {
        # 用 -Filter 而不是 -Include：后者在 -Recurse 下要求路径以 \* 结尾，
        # 否则过滤条件会被整体忽略。
        $found = Get-ChildItem -LiteralPath $HomeDir -Filter "hermes.*" `
            -Recurse -Depth 4 -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -eq ".cmd" -or $_.Extension -eq ".exe" } |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

# 干净机器首次安装时，调用 Hermes 官方安装器（自动带上 Python 3.14，且只保留官方唯一一份 Hermes）。
# 兼容中文用户名：下载后以 UTF-8(BOM) 落盘并用子进程 -File -NonInteractive 执行，
# 避免 PowerShell 5.1 下 GBK 解码错或 irm|iex 污染当前会话变量。
function Install-HermesOfficial {
    $hermesUrl = "https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.ps1"
    Write-Host "  → 未检测到 Hermes Agent，正在调用官方安装器自动安装（含 Python 3.14）..." -ForegroundColor Cyan
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
    $hermesTmp = Join-Path ([System.IO.Path]::GetTempPath()) ("hermes-install-" + [guid]::NewGuid().ToString("N") + ".ps1")
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri $hermesUrl
        # 优先从 RawContentStream 按 UTF-8 解码，避免 PS 5.1 对 text/plain 按 ISO-8859-1 错解码
        if ($resp.RawContentStream -and $resp.RawContentStream.Length -gt 0) {
            $text = [System.Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray())
        } else {
            $body = $resp.Content
            $text = if ($body -is [byte[]]) { [System.Text.Encoding]::UTF8.GetString($body) } else { [string]$body }
        }
        $text = $text.TrimStart([char]0xFEFF)
        $utf8Bom = New-Object System.Text.UTF8Encoding($true)
        [System.IO.File]::WriteAllText($hermesTmp, $text, $utf8Bom)

        $psArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $hermesTmp, "-NonInteractive")
        if ($env:HERMES_HOME) { $psArgs += @("-HermesHome", $env:HERMES_HOME) }
        & powershell @psArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Host "  ✗ Hermes 自动安装失败（报错见上）。请排查网络/代理后手动执行：" -ForegroundColor Red
            Write-Host "    irm $hermesUrl | iex"
            throw "安装中止"
        }
    } finally {
        if (Test-Path -LiteralPath $hermesTmp) {
            Remove-Item -LiteralPath $hermesTmp -Force -ErrorAction SilentlyContinue
        }
    }
    # 刷新当前进程的 PATH（Unicode 注册表 API，支持中文用户名），让刚装好的 hermes 与 git 立即生效
    $mPath = [Environment]::GetEnvironmentVariable("PATH", "Machine")
    $uPath = [Environment]::GetEnvironmentVariable("PATH", "User")
    $env:PATH = (@($uPath, $mPath, $env:PATH) | Where-Object { $_ }) -join ";"
    Write-Host "  ✓ Hermes Agent 官方安装完成" -ForegroundColor Green
}

if (-not (Find-HermesCommand $HermesHome)) {
    Install-HermesOfficial
}

# 判据：解释器正好是 3.14（不是「>= 3.11」下限）
$IsPython314 = { param($cmd) Invoke-NativeQuiet { & $cmd -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 14) else 1)" 2>$null }; $LASTEXITCODE -eq 0 }

# Microsoft Store 的「应用执行别名」是空壳：调它不会返回版本，
# 而是**弹开 Microsoft Store**（安装器会像卡死一样停在那里）。
# 所以 PATH 上的候选必须先排除 WindowsApps 目录下的别名。
function Test-NotStoreAlias {
    param([string]$Path)
    if (-not $Path) { return $true }
    return ($Path -notlike "*\Microsoft\WindowsApps\*")
}

foreach ($cmd in @("python3.14", "python3", "python")) {
    try {
        $resolved = $cmd
        $onPath = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($onPath) { $resolved = $onPath.Source }
        # 跳过 Store 别名（会弹商店）
        if (-not (Test-NotStoreAlias $resolved)) { continue }
        if (& $IsPython314 $cmd) {
            $PythonCmd = $cmd
            $pyPath = Invoke-NativeQuiet { & $cmd -c "import sys; print(sys.executable)" 2>$null }
            Write-Host "  ✓ Python 3.14 ($pyPath)" -ForegroundColor Green
            break
        }
    } catch {}
}

# Windows 自带的 `py` 启动器可以**显式指定版本**（`py -3.14`）。
# PATH 上的 `python` 常指向 3.11/3.13（用户装过多个版本），
# 而 `py -3.14` 能精确命中 —— 这是 Windows 独有、PATH 探测覆盖不到的入口。
if (-not $PythonCmd) {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        Invoke-NativeQuiet { & $pyLauncher.Source -3.14 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 14) else 1)" 2>$null }
        if ($LASTEXITCODE -eq 0) {
            # 命令与参数分开：调用方用 `& $PythonCmd @PyArgs` 展开，
            # 不能把两者塞进同一个变量（数组会被拼成一条命令名）。
            $PythonCmd = $pyLauncher.Source
            $PyArgs = @("-3.14")
            $pyPath = Invoke-NativeQuiet { & $pyLauncher.Source -3.14 -c "import sys; print(sys.executable)" 2>$null }
            Write-Host "  ✓ Python 3.14 ($pyPath)" -ForegroundColor Green
        }
    }
}

# 退路：Hermes 自带的托管解释器 —— 优先用它：与 Hermes 的运行时 ABI 完全一致。
#
# **刻意不写死布局**。2026-10-15 用户实测（Linux 侧同源问题）：按代码推断出来的单一
# glob 在真机上一个都匹配不到 —— 真实布局有两棵代际树，且代际里还套一层 venv/
# （权威来源 pm/operations.py:152/210 `generation / "venv"`、
#   pm/install_states.py:72 的两棵树）。写死布局一旦猜错就是「静默找不到」。
# 所以改成**递归找 + 按版本号验**：对布局变化免疫，多找到的由 $IsPython314 兜住
# （任一份 3.14 都能建 Trade 的 venv，同为 cp314 ABI）。
# -Depth 6 刚好到 <tree>\<gen>\venv\Scripts\python.exe，再深就进 Lib\site-packages 了。
if (-not $PythonCmd) {
    $candidates = Get-ChildItem -Path "$HermesHome\installs", "$HermesHome\tools" `
        -Filter "python*.exe" -Recurse -Depth 6 -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^python(3\.14)?\.exe$' }
    foreach ($cand in $candidates) {
        try {
            if (& $IsPython314 $cand.FullName) {
                $PythonCmd = $cand.FullName
                Write-Host "  ✓ 使用 Hermes 自带的 Python 3.14 ($PythonCmd)" -ForegroundColor Green
                break
            }
        } catch {}
    }
}

if (-not $PythonCmd) {
    Write-Host "  ✗ 需要 Python 3.14，但未找到。" -ForegroundColor Red
    Write-Host ""
    Write-Host "  Trade 必须与 Hermes 用同一个 Python 大版本（3.14）。任选一种方式：" -ForegroundColor White
    Write-Host ""
    Write-Host "  1) 让 Hermes 自带（推荐）—— 先安装 Hermes，它会自带 3.14，本脚本能自动找到：" -ForegroundColor White
    Write-Host "       irm https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.ps1 | iex"
    Write-Host ""
    Write-Host "  2) 自己装 3.14：" -ForegroundColor White
    Write-Host "       winget install Python.Python.3.14"
    throw "安装中止"
}

# ─────────────────────────────────────────────────────────────────────────────
# 创建 venv
# ─────────────────────────────────────────────────────────────────────────────
$TradeHome = if ($env:TRADE_HOME) { $env:TRADE_HOME } else { "$env:LOCALAPPDATA\trade" }
$VenvReal = "$TradeHome\venv"
$VenvDir  = $VenvReal
# 非空 = 旧环境还在原地、新环境建在 .new 里、依赖装完才切换（切换点见 Step 3 末尾）
$VenvOld  = $null

# 已有 venv 但解释器**不是 3.14** → 必须重建。旧装机器就地升级 trade 时，代码与依赖
# 都换了、venv 的解释器还是旧的（`trade update` 只更新代码与依赖，不重建 venv），
# 于是 Hermes 的 pm 激活会把 cp314 的包塞进旧解释器 → 聊天只报「AI Agent 模块未加载」。
# **重建不会丢任何用户数据**：数据在 $TradeHome 下（数据库、公司目录），不在 venv 里。
if ((Test-Path "$VenvDir\Scripts\python.exe") -and -not (& $IsPython314 "$VenvDir\Scripts\python.exe")) {
    # 先把旧版本号取出来写进提示 —— 用户需要知道「现在跑的是几」才能判断要不要处理
    $oldVer = Invoke-NativeQuiet { & "$VenvDir\Scripts\python.exe" -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null }
    if (-not $oldVer) { $oldVer = "未知" }
    Write-Host "  ! 已有的运行环境是 Python $oldVer，需要 3.14 —— 正在重建（不会动你的数据）..." -ForegroundColor Yellow
    # 换掉之前留一份已装包清单：venv 里可能有用户手动 pip install 的东西，
    # 这份清单是事后唯一的追查线索。失败不影响安装（best-effort）。
    try {
        if (-not (Test-Path $TradeHome)) { New-Item -ItemType Directory -Path $TradeHome -Force | Out-Null }
        Invoke-NativeQuiet { & "$VenvDir\Scripts\pip.exe" freeze 2>$null } |
            Out-File -FilePath "$TradeHome\venv-packages-before-rebuild.txt" -Encoding utf8
        Write-Host "  → 已把重建前的包清单留档：$TradeHome\venv-packages-before-rebuild.txt" -ForegroundColor Cyan
    } catch {}
    # **不在原地重建**（2026-10-16 改，与 install.sh 同步）。原实现是 Remove-Item 后立刻重建，
    # 中间任何一步失败（断网 / 磁盘满 / 找不到 3.14 / 依赖装不上）都会留下
    # 「旧的已经删了、新的没建成」——用户软件直接打不开，而客群是电脑小白，无力自救。
    # 改为把新环境建到 .new、依赖全部装成功后才切换，失败时旧环境原样可用。
    $VenvOld = $VenvDir
    $VenvDir = "$VenvReal.new"
    # 只清上一次失败残留的 .new —— 它从来不是用户数据，删了不影响任何人
    if (Test-Path $VenvDir) { Remove-Item -Recurse -Force $VenvDir }
}
if (-not (Test-Path "$VenvDir\Scripts\python.exe")) {
    Write-Host "  → 创建虚拟环境..."
    & $PythonCmd @PyArgs -m venv $VenvDir
    # 原生命令非零退出**不会抛异常**（本文件后面有多处踩坑记录）——
    # 不查就是「venv 没建成」却继续往下走，用户最后只看到一句
    # ModuleNotFoundError，而真正的原因是这里。
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path "$VenvDir\Scripts\python.exe")) {
        Write-Host "  ✗ 虚拟环境创建失败（上面的报错见上）。请检查磁盘空间与路径权限后重试。" -ForegroundColor Red
        throw "安装中止"
    }
}
$PipCmd = "$VenvDir\Scripts\pip.exe"
$PyCmd  = "$VenvDir\Scripts\python.exe"
Write-Host "  ✓ 虚拟环境就绪 ($VenvDir)" -ForegroundColor Green

# 克隆或更新一个 git 仓库；失败返回 $false，由调用方决定是否中止。
#
# 为什么要这些判断（与 install.sh 同步，都是实测踩出来的）：
#   1. 只有目录**是有效 git 仓库**（.git 且 HEAD 可解析）才算「已安装」。克隆被中断时
#      git 会留下空目录，旧逻辑 Test-Path 会把它当成已装 → 之后 pull 静默失败、
#      pip 在残缺树里报出误导性错误，且**重试永远无法恢复**。
#   2. 浅克隆 --depth 1：全历史克隆在弱网下最慢、最易失败。跟 main 时本地没有 tag，
#      Hermes 版本推导会退化为「未知」（Trade 警告后继续启动）；固定版本模式
#      （--branch <tag>）会把该 tag 一并带上，版本可正常解出。
#   3. 不吞 git 的 stderr：用户要靠它排查网络问题。
function Invoke-CloneOrUpdate {
    param([string]$Name, [string]$Repo, [string]$Dest, [string]$Ref = "main")

    $isRepo = $false
    if (Test-Path "$Dest\.git") {
        Invoke-NativeQuiet { git -C $Dest rev-parse --verify HEAD 2>&1 } | Out-Null
        if ($LASTEXITCODE -eq 0) { $isRepo = $true }
    }

    if ($isRepo) {
        # 固定版本模式（非 main/stable 分支）：不 pull —— 在 tag 检出上 pull 会把它拖到分支尖端。
        if ($Ref -ne "main" -and $Ref -ne "stable") {
            Write-Host "  → 已有 $Name 检出，保持现状（固定版本 $Ref，不跟随上游分支）" -ForegroundColor Cyan
            return $true
        }
        $curBranch = (Invoke-NativeQuiet { git -C $Dest rev-parse --abbrev-ref HEAD 2>$null })
        if ($LASTEXITCODE -eq 0 -and "$curBranch".Trim() -eq $Ref) {
            Write-Host "  → 更新已有仓库（$Ref）..." -ForegroundColor Cyan
            git -C $Dest pull --ff-only origin $Ref
            if ($LASTEXITCODE -ne 0) {
                Write-Host "  ✗ git pull 失败，中止安装以避免残留旧版代码" -ForegroundColor Red
                return $false
            }
        } else {
            # 旧安装可能停在 main 分支，切换到目标分支（如 stable）时先浅拉取再切换
            Write-Host "  → 切换已有仓库到 $Ref 分支..." -ForegroundColor Cyan
            git -C $Dest fetch --depth 1 origin $Ref
            if ($LASTEXITCODE -eq 0) {
                git -C $Dest checkout -B $Ref FETCH_HEAD
                if ($LASTEXITCODE -ne 0) {
                    Write-Host "  ✗ 切换到 $Ref 分支失败，中止安装" -ForegroundColor Red
                    return $false
                }
            } else {
                Write-Host "  ✗ 拉取 $Ref 分支失败，中止安装" -ForegroundColor Red
                return $false
            }
        }
        return $true
    }

    if (Test-Path $Dest) {
        Write-Host "  ⚠ 已存在的目录不是有效的代码仓库（上次克隆中断的残留），重新克隆：$Dest" -ForegroundColor Yellow
        Remove-Item -Recurse -Force $Dest
    }

    New-Item -ItemType Directory -Path (Split-Path $Dest -Parent) -Force | Out-Null
    git clone --depth 1 --branch $Ref $Repo $Dest
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  ✗ 无法克隆 $Name（git 的报错见上）。请确认网络后重新运行本脚本。" -ForegroundColor Red
        Write-Host "    如果浏览器能上网、这里却连不上，多半是 git 没走代理。先设置再重跑：" -ForegroundColor Yellow
        Write-Host "      `$env:HTTPS_PROXY = 'http://127.0.0.1:你的代理端口'" -ForegroundColor Yellow
        Write-Host "      `$env:HTTP_PROXY  = `$env:HTTPS_PROXY" -ForegroundColor Yellow
        return $false
    }
    return $true
}

# ─────────────────────────────────────────────────────────────────────────────
# Step 2: 安装 hermes-agent
# ─────────────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Step 2/5: 检查 Hermes Agent" -ForegroundColor White

# **不再把 Hermes 克隆/安装进 Trade 的 venv**（旧的固定 tag 方案已废除）。
# 现在机器上只有**一份** Hermes：用户自己装的那份。Trade 通过 sys.path 指向它，
# 并让它的 pm 托管环境提供 Hermes 的依赖（见 trade/bootstrap.py 与 COMPATIBILITY.md）。
#
# 旧方案把 Hermes 装进 Trade 的 venv，并与用户那份抢同一个 checkout 目录，
# 结果是「pin 静默失效 + 把用户的 Hermes 降级」（见 COMPATIBILITY.md 跟进记录）。
#
# 版本是否够新由 Trade 启动时判定；过旧会在界面里自动升级（trade/hermes_upgrade.py），
# 所以这里只确认它存在，不在这里改动用户的 Hermes。
$hermesCmd = Find-HermesCommand $HermesHome

if ($hermesCmd) {
    Write-Host "  ✓ 已找到 hermes 命令（$hermesCmd）" -ForegroundColor Green
} else {
    Write-Host "  ✗ 未找到 hermes 命令 —— 请先安装 Hermes Agent。" -ForegroundColor Red
    Write-Host ""
    Write-Host "  复制下面这一行，粘贴到 PowerShell 后回车：" -ForegroundColor White
    Write-Host "    irm https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.ps1 | iex"
    Write-Host ""
    Write-Host "  装好后重新运行本安装脚本。" -ForegroundColor White
    throw "安装中止"
}

# ─────────────────────────────────────────────────────────────────────────────
# Step 3: 安装 foreign-trade-assistant
# ─────────────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Step 3/5: 安装 Foreign Trade Assistant" -ForegroundColor White

$TradeRepo = "https://github.com/chefroger/smart-trade-ai.git"
$TradeDir = "$TradeHome\foreign-trade-assistant"

# ── 前置检查：git 与长路径 ────────────────────────────────────────────────
# git 是下载代码的硬前提。缺了它，用户看到的是 git 自己的英文报错
# （'git' 不是内部或外部命令），小白完全无从下手 —— 这里直接给出安装命令。
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "  ✗ 未找到 git —— 无法下载 Trade 代码。" -ForegroundColor Red
    Write-Host ""
    Write-Host "  请先安装 Git（任选一种；装完**重开** PowerShell 再运行本脚本）：" -ForegroundColor White
    Write-Host "    winget install Git.Git"
    Write-Host "    或手动下载：https://git-scm.com/download/win"
    throw "安装中止"
}

# 长路径（MAX_PATH）：Windows 默认 260 字符上限，venv 里的 site-packages
# 路径很深，撞上限时报的是 'Filename too long'。这不是致命问题 ——
# 能装成就装成，装不成下面这行命令能救，所以只提示、不阻断。
try {
    $longPaths = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" `
        -Name LongPathsEnabled -ErrorAction Stop).LongPathsEnabled
} catch {
    $longPaths = 0
}
if ($longPaths -ne 1) {
    Write-Host "  ⚠ 系统未开启长路径支持（Windows 默认 260 字符上限）。" -ForegroundColor Yellow
    Write-Host "    若安装中途报 'Filename too long'，用**管理员** PowerShell 执行下面这行后重试：" -ForegroundColor Yellow
    Write-Host "      New-ItemProperty -Path `"HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem`" -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force"
}

# 记录回滚点（2026-10-16 加，与 install.sh 同步）。重建场景下依赖若装不上，代码必须能
# 退回升级前 —— 否则「新代码 + 旧 venv」照样起不来，等于把「重建失败」升级成「彻底打不开」。
# 新装用户这里是空的，Invoke-RollbackCode 自然什么都不做。
$TradeHeadBefore = $null
if (Test-Path "$TradeDir\.git") {
    $sha = Invoke-NativeQuiet { git -C $TradeDir rev-parse HEAD 2>$null }
    if ($LASTEXITCODE -eq 0 -and $sha) { $TradeHeadBefore = "$sha".Trim() }
}

function Invoke-RollbackCode {
    if (-not $TradeHeadBefore) { return }
    Write-Host "  ⚠ 正在把代码回退到升级前的版本（$($TradeHeadBefore.Substring(0,8))）..." -ForegroundColor Yellow
    Invoke-NativeQuiet { git -C $TradeDir reset --hard $TradeHeadBefore 2>&1 } | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  ✓ 代码已回退，旧版本仍可正常使用" -ForegroundColor Green
    } else {
        Write-Host "  ✗ 代码回退失败 —— 请把上面的输出发给技术支持" -ForegroundColor Red
    }
    # 丢弃半成品的新环境；旧环境（$VenvOld）始终没被动过
    if ($VenvOld -and (Test-Path $VenvDir)) { Remove-Item -Recurse -Force $VenvDir }
}

$TradeBranch = if ($env:TRADE_UPDATE_BRANCH) { $env:TRADE_UPDATE_BRANCH } else { "stable" }
if (-not (Invoke-CloneOrUpdate "foreign-trade-assistant" $TradeRepo $TradeDir $TradeBranch)) { throw "安装中止" }

Push-Location $TradeDir
# 装依赖 + trade 自身（加 --no-user 避免全局 pip.conf 配了 user=true 报错）。
# 每个 pip 后都必须查 $LASTEXITCODE —— 原生命令非零退出不抛异常（见本文件前面的说明），
# 不查就会在弱网/磁盘满时把失败当成成功，用户之后运行 trade 只得到
# ModuleNotFoundError，且开机自启任务每次登录静默失败。
& $PipCmd install --no-user -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ✗ 依赖安装失败（pip 的报错见上）。请检查网络后重新运行本脚本。" -ForegroundColor Red
    Invoke-RollbackCode
    Pop-Location
    throw "安装中止"
}
& $PipCmd install --no-user -e "." --no-deps
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ✗ Foreign Trade Assistant 安装失败（pip 的报错见上）。" -ForegroundColor Red
    Invoke-RollbackCode
    Pop-Location
    throw "安装中止"
}

# 客户语义检索（sqlite-vec）**默认关闭**，安装器不再默认安装它。
# 需要时由用户显式开启：pip install sqlite-vec，并设 TRADE_SEMANTIC=on。
# 这样安装链路少一个原生扩展依赖，也与「默认不干预」的可用性要求一致。
Write-Host "  → 客户语义检索默认关闭（opt-in）；如需启用：pip install sqlite-vec 并设 TRADE_SEMANTIC=on" -ForegroundColor Cyan

Pop-Location

# 真实探针：确认装完确实能导入（与 Step 2 的 `import hermes_cli` 对齐）。
# 只看 pip 退出码还不够 —— editable 安装可能"成功"但路径不对。
& $PyCmd -c "import trade.app"
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ✗ Foreign Trade Assistant 装好了但无法导入，安装不完整。" -ForegroundColor Red
    Invoke-RollbackCode
    throw "安装中止"
}

# ─────────────────────────────────────────────────────────────────────────────
# 新运行环境验证通过后，才切换到位（对应前面的 .new 方案）
#
# 为什么压到这么后面：切换是**唯一不可逆的一步**。把它放在「建 venv / git pull /
# pip install / import 探针」全部成功之后，失败面就只剩两个目录改名 —— 本地文件
# 操作，几乎不会失败；即便失败，下面也保留了 .old 供恢复。
# ─────────────────────────────────────────────────────────────────────────────
if ($VenvOld) {
    Write-Host "  → 新运行环境已就绪，正在切换..." -ForegroundColor Cyan
    $VenvOldBak = "$VenvOld.old"
    if (Test-Path $VenvOldBak) { Remove-Item -Recurse -Force $VenvOldBak }
    $swapOk = $false
    try {
        Move-Item -Path $VenvOld -Destination $VenvOldBak -Force
        Move-Item -Path $VenvDir -Destination $VenvOld -Force
        $swapOk = $true
    } catch {}
    if ($swapOk) {
        if (Test-Path $VenvOldBak) { Remove-Item -Recurse -Force $VenvOldBak }
        $VenvDir = $VenvOld
        $PipCmd  = "$VenvDir\Scripts\pip.exe"
        $PyCmd   = "$VenvDir\Scripts\python.exe"
        Write-Host "  ✓ 已切换到 Python 3.14 运行环境" -ForegroundColor Green
    } else {
        # 把旧环境挪回来，丢弃半成品
        Write-Host "  ✗ 切换运行环境失败，正在恢复原环境..." -ForegroundColor Red
        if (Test-Path $VenvOldBak) { Move-Item -Path $VenvOldBak -Destination $VenvOld -Force }
        if (Test-Path "$VenvReal.new") { Remove-Item -Recurse -Force "$VenvReal.new" }
        Invoke-RollbackCode
        throw "安装中止"
    }
}

Write-Host "  ✓ Foreign Trade Assistant 安装完成" -ForegroundColor Green

# ─────────────────────────────────────────────────────────────────────────────
# Step 4: 安装 B2B skills
# ─────────────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Step 4/5: 安装 B2B skills" -ForegroundColor White

# 必须用真实存在的入口：此前写的是 `python -m trade.post_install install`，而该包
# **没有 __main__.py** → 从未生效过；再加上原生命令失败不抛异常，旧代码会在失败时
# 照样打印「✓ 完成」（虚假成功）。实测新装后 skills 数为 0。
& $PyCmd -c "from trade.post_install import install_skills; install_skills()"
if ($LASTEXITCODE -eq 0) {
    Write-Host "  ✓ B2B skills 安装完成" -ForegroundColor Green
} else {
    Write-Host "  ⚠ B2B skills 安装可能不完整（首次启动时会自动同步）" -ForegroundColor Yellow
}

# chat-memory 插件：trade 自带的工具（让 LLM 能查 conversations 表的历史对话）。
# setup() 会兜底同步 + 写 config.yaml；这里做一次显式的初始安装，幂等。
& $PyCmd -c "from trade.bootstrap import sync_chat_memory_plugin, ensure_chat_memory_plugin_enabled; sync_chat_memory_plugin(); ensure_chat_memory_plugin_enabled()"
if ($LASTEXITCODE -eq 0) {
    Write-Host "  ✓ chat-memory 插件已部署到 ~/.hermes\plugins\chat-memory" -ForegroundColor Green
} else {
    Write-Host "  ⚠ chat-memory 插件部署失败（首次启动时会自动重试）" -ForegroundColor Yellow
}

# ─────────────────────────────────────────────────────────────────────────────
# Step 5: 初始化数据目录
# ─────────────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "Step 5/5: 初始化数据目录" -ForegroundColor White

$DataDir = "$TradeHome\data"
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
New-Item -ItemType Directory -Path "$TradeHome\companies" -Force | Out-Null

# 原生命令非零退出**不会抛异常**（见文件前文），必须查退出码 ——
# 否则 init_db 失败也打印「✓ 完成」，用户拿到的是假成功。
$dbOk = $false
try {
    Invoke-NativeQuiet { & $PyCmd -c "from trade.database import init_db; init_db()" 2>$null }
    $dbOk = ($LASTEXITCODE -eq 0) -and (Test-Path "$DataDir\trade.db")
} catch {
    $dbOk = $false
}
if ($dbOk) {
    Write-Host "  ✓ 数据库初始化完成 ($DataDir\trade.db)" -ForegroundColor Green
} else {
    # 不是致命项：服务启动时 app.py 会再跑一次 init_db，这里只如实说明
    Write-Host "  → 数据库初始化未完成，将在首次启动时自动重建" -ForegroundColor Cyan
}

# ─────────────────────────────────────────────────────────────────────────────
# 导出 trade 命令
# ─────────────────────────────────────────────────────────────────────────────
$LocalBin = "$env:LOCALAPPDATA\local\bin"
New-Item -ItemType Directory -Path $LocalBin -Force | Out-Null

# 把用户目录前缀换成环境变量引用，让写进 .cmd 的内容保持**纯 ASCII**。
#
# 与 trade/post_install/win_setup.py 的 to_batch_path 同构：cmd.exe 按系统 OEM
# 代码页读 .bat，中文用户名（C:\Users\张伟\...）直接写进去，在**英文**系统上
# 会被替换成 '?'（且不报错）——于是表现为「后台能跑、命令坏了」，最难排查。
# 用 %LOCALAPPDATA% / %USERPROFILE% 在运行时展开，就完全绕开了编码问题。
function ConvertTo-BatchPath {
    param([string]$Path)
    if (-not $Path) { return $Path }
    foreach ($envName in @("LOCALAPPDATA", "USERPROFILE")) {
        $prefix = [Environment]::GetEnvironmentVariable($envName)
        if ($prefix -and $Path.ToLower().StartsWith($prefix.ToLower())) {
            return "%$envName%" + $Path.Substring($prefix.Length)
        }
    }
    return $Path
}

$BatchHermesHome = ConvertTo-BatchPath $HermesHome
$BatchTradeHome  = ConvertTo-BatchPath $TradeHome
$BatchPyCmd      = ConvertTo-BatchPath $PyCmd
$BatchServerPy   = ConvertTo-BatchPath "$TradeDir\server.py"

# 中文用户名本身已经被 ConvertTo-BatchPath 处理掉（默认路径 → %LOCALAPPDATA%），
# 启动器保持纯 ASCII。只有**自定义 TRADE_HOME 落在用户目录之外且含中文**时，
# 才会留下非 ASCII 字符；那种情况下 .cmd 的 OEM 编码在英文 Windows 上会写成 '?'。
# 检测结果决定生成哪种启动器（见下方）。
function Test-AsciiBatchPath {
    param([string]$Value)
    if (-not $Value) { return $true }
    return ($Value -notmatch '[^\x00-\x7F]')
}

$unsafeBatch = @()
foreach ($pair in @(
    @("TRADE_HOME",  $BatchTradeHome),
    @("HERMES_HOME", $BatchHermesHome),
    @("Python",      $BatchPyCmd),
    @("server.py",   $BatchServerPy)
)) {
    if (-not (Test-AsciiBatchPath $pair[1])) { $unsafeBatch += "$($pair[0]) = $($pair[1])" }
}

if ($unsafeBatch.Count -eq 0) {
    # 常规路径（含中文用户名）：启动器内容全 ASCII，OEM 编码无风险。
    @"
@echo off
set HERMES_HOME=$BatchHermesHome
REM Keep TRADE_HOME: a custom data dir must survive the launcher, otherwise the
REM service reads a different directory than the one the installer populated.
set TRADE_HOME=$BatchTradeHome
REM Disable Hermes lazy-install restart: without it the agent thread is re-exec'd
REM into Hermes' own store python (no trade package there) and dies silently.
REM bootstrap.py sets it too; this is the belt-and-braces copy.
set HERMES_DISABLE_LAZY_INSTALLS=1
"$BatchPyCmd" "$BatchServerPy" %*
"@ | Out-File -FilePath "$LocalBin\trade.cmd" -Encoding OEM
} else {
    # 自定义路径含非 ASCII：改成 ASCII 的 .cmd + UTF-8(BOM) 的 PowerShell 启动器。
    # PowerShell 读 BOM 文件不受系统代码页影响，路径怎么写都不会变成 '?'。
    # 用户不需要改路径，安装照常完成。
    Write-Host "  → 检测到非 ASCII 安装路径，已改用 PowerShell 启动器（自动处理编码）" -ForegroundColor Cyan

    # 单引号字符串里路径中的 ' 要写成 ''（极少见，但路径可能来自用户输入）
    $psHermesHome = $HermesHome.Replace("'", "''")
    $psTradeHome  = $TradeHome.Replace("'", "''")
    $psPyCmd      = $PyCmd.Replace("'", "''")
    $psServerPy   = "$TradeDir\server.py".Replace("'", "''")

    $launcherPs1 = "$LocalBin\trade-launcher.ps1"
    $ps1Content = @"
`$env:HERMES_HOME = '$psHermesHome'
`$env:TRADE_HOME = '$psTradeHome'
`$env:HERMES_DISABLE_LAZY_INSTALLS = '1'
`$env:PYTHONUTF8 = '1'
`$env:PYTHONIOENCODING = 'utf-8'
& '$psPyCmd' '$psServerPy' @args
exit `$LASTEXITCODE
"@
    $utf8Bom = New-Object System.Text.UTF8Encoding($true)
    [System.IO.File]::WriteAllText($launcherPs1, $ps1Content, $utf8Bom)

    @"
@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0trade-launcher.ps1" %*
"@ | Out-File -FilePath "$LocalBin\trade.cmd" -Encoding OEM
}

# 检测 PATH 中是否已包含 $LocalBin
$currentPath = [Environment]::GetEnvironmentVariable("PATH", "User")
if ($currentPath -notlike "*$LocalBin*") {
    [Environment]::SetEnvironmentVariable("PATH", "$LocalBin;$currentPath", "User")
    Write-Host "  ✓ 已将 trade 命令加入 PATH（新终端生效）" -ForegroundColor Green
}

# ─────────────────────────────────────────────────────────────────────────────
# 开机自启动（隐藏窗口）+ 桌面快捷方式
#
# 委托给 trade.post_install.win_setup —— 那是唯一实现，服务启动时也会幂等调用。
# 以前这里用 Register-ScheduledTask 直接跑 python.exe，是控制台程序 → 登录必弹
# 终端窗口；而且只在这一处配，走「让 Hermes 装 Trade」流程的用户根本拿不到。
# ─────────────────────────────────────────────────────────────────────────────
& $PyCmd -c "from trade.post_install.win_setup import ensure_windows_setup, trade_dir_from_module; [print('  ' + m) for m in ensure_windows_setup(trade_dir_from_module())]"
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ⚠ 开机自启动/桌面快捷方式设置失败（不影响 Trade 使用，可稍后重试）" -ForegroundColor Yellow
}

# ─────────────────────────────────────────────────────────────────────────────
# 安装后自检（快检：零 token，不发真实请求）
#
# 端到端验活（真发一次对话 / 一张图 / 一次搜索）在**首次启动时**跑 ——
# 那时服务与配置都已就位，且结果会落盘、在界面提示。这里只做能立刻发现
# "装坏了"的快检，避免安装脚本因为网络波动误报失败而挡住用户。
# ─────────────────────────────────────────────────────────────────────────────
# 两处都必须在调 doctor 之前处理：
#   1. `prepare_hermes_import_paths()` —— Hermes 不再装进 Trade 的 venv，不先准备
#      sys.path 就直接 import doctor 会报 `No module named 'run_agent'`（干净机器实测）。
#   2. doctor 自己会 import Hermes，会触发 pm 激活剥离 venv 的 site-packages；
#      那一步的恢复也在这个函数里，漏了会让后面 holehe/sqlite-vec 误报「未安装」。
# 「Hermes 版本」这一项刻意不计入致命项：版本过旧不需要在这里解决 —— Trade 启动后
# 会在界面里自动升级 Hermes（见 trade/hermes_upgrade.py）。若这里判失败并退出，
# 用户就永远看不到那个升级界面了。
& $PyCmd -c "import sys; from trade.bootstrap import prepare_hermes_import_paths; prepare_hermes_import_paths(); from trade.doctor import run_doctor, format_report, has_fatal_failure; r = run_doctor(deep=False); print(format_report(r)); sys.exit(1 if has_fatal_failure(r, ignore_names=('Hermes 版本',)) else 0)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ✗ 自检发现致命问题，安装不完整。请把上面的输出发给技术支持。" -ForegroundColor Red
    throw "安装中止"
}

Write-Host ""
Write-Host "══ 安装完成 ══" -ForegroundColor Green
Write-Host ""
Write-Host "  启动方式:"
Write-Host "    新终端: trade"
Write-Host "    或: $PyCmd $TradeDir\server.py"
Write-Host "    Trade 将在每次开机后自动启动（后台静默运行）"
Write-Host ""
Write-Host "  启动后打开: http://127.0.0.1:9119/trade"
Write-Host ""
Write-Host "  数据位置:"
Write-Host "    用户数据: $TradeHome\"
Write-Host "    Hermes 配置: $HermesHome\"
Write-Host ""
