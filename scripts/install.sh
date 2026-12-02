#!/bin/bash
# ==============================================================================
# Foreign Trade Assistant — 一键安装脚本 (macOS / Linux / WSL2)
# ==============================================================================
# 使用方式:
#   curl -fsSL https://raw.githubusercontent.com/chefroger/smart-trade-ai/main/scripts/install.sh | bash
#
# 全程使用 venv，不碰系统 Python site-packages，兼容 Homebrew PEP 668。
# ==============================================================================

set -e

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[0;33m'
CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
log_info()  { echo -e "${CYAN}→${NC} $*"; }
log_ok()    { echo -e "${GREEN}✓${NC} $*"; }
log_warn()  { echo -e "${YELLOW}⚠${NC} $*"; }
log_err()   { echo -e "${RED}✗${NC} $*"; }
log_step()  { echo -e "\n${BOLD}════════════════════════════════════════${NC}"; echo -e "${BOLD}$*${NC}"; }

# 克隆或更新一个 git 仓库（失败返回 1，由调用方决定是否中止）。
#
# 为什么要这些判断（都是实测踩出来的）：
#   1. 只有目录**是有效的 git 仓库**（.git 且 HEAD 可解析）才算「已安装」。
#      克隆被网络中断时 git 会留下空目录，旧逻辑 `[ -d ... ]` 会把它当成已装，
#      随后 `git pull` 静默失败、`pip install -e .` 在残缺树里报出误导性错误，
#      而且**重试永远无法恢复**，用户只能手动删目录。
#   2. 用浅克隆 `--depth 1`：全历史克隆在弱网下最慢、最易失败（README 本身就提醒
#      用户要有稳定网络）。跟 main 时本地没有 tag，版本推导会退化为「未知」，
#      Trade 会打印警告并继续启动，不影响使用。
#   3. 不吞 git 的 stderr：README 让用户按网络问题排查，看不到真实报错就没法排查。
#   注：本脚本只克隆 Trade 自身（默认 ref 为 stable，可通过 TRADE_UPDATE_BRANCH 覆盖）。
#       Hermes 由官方安装器独立安装，不克隆进 Trade venv。
_clone_or_update() {
    local name="$1" repo="$2" dest="$3" ref="${4:-main}"
    # 目录存在且是有效仓库 → 拉取更新
    if [ -d "$dest/.git" ] && git -C "$dest" rev-parse --verify HEAD >/dev/null 2>&1; then
        # 指定了固定 tag（非 main/stable 分支）：不 pull，避免把检出拖到上游分支尖端。
        # 当前脚本不再对 Hermes 用这条路径，保留是为了以后需要临时固定某个 ref。
        if [ "$ref" != "main" ] && [ "$ref" != "stable" ]; then
            log_info "已有 $name 检出，保持现状（固定版本 ${ref}，不跟随上游分支）"
            return 0
        fi
        local cur_branch
        cur_branch="$(git -C "$dest" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
        if [ "$cur_branch" = "$ref" ]; then
            log_info "更新已有仓库（${ref}）..."
            git -C "$dest" pull --ff-only origin "$ref" || log_warn "git pull 失败，继续使用现有代码"
        else
            # 旧安装可能停在 main 分支，切换到目标分支（如 stable）时需先浅拉取再切换
            log_info "切换已有仓库到 ${ref} 分支..."
            if git -C "$dest" fetch --depth 1 origin "$ref" && git -C "$dest" checkout -B "$ref" FETCH_HEAD; then
                :
            else
                log_warn "切换到 ${ref} 分支失败，继续使用现有代码"
            fi
        fi
        return 0
    fi
    # 目录存在但不是有效仓库 → 多为上次克隆的残留，重克隆（否则重试永远失败）
    if [ -e "$dest" ]; then
        log_warn "已存在的目录不是有效的代码仓库（上次克隆中断的残留），重新克隆：$dest"
        rm -rf "$dest"
    fi
    mkdir -p "$(dirname "$dest")"
    git clone --depth 1 --branch "$ref" "$repo" "$dest" || {
        log_err "无法克隆 ${name}（git 的报错见上）。请确认网络/VPN 后重新运行本脚本。"
        return 1
    }
    return 0
}

echo ""
echo -e "${BOLD}${CYAN}  Foreign Trade Assistant — 安装向导${NC}"
echo ""

# ─────────────────────────────────────────────────────────────────────────────
# Step 1: 检查 Python（若未装 Hermes，先调用官方安装器一并装好 Hermes 与 3.14）
# ─────────────────────────────────────────────────────────────────────────────
log_step "Step 1/5: 检查 Python 环境"

# Trade 必须跑在 **Python 3.14** 上：Hermes 从 v0.21.6 起只提供 3.14 的依赖集
# （requires-python 里那个 `>=3.11` 只是留给旧安装「跑完自己的升级步骤」的过渡桥），
# 而 Trade 是**进程内**嵌 Hermes 的，解释器必须与 Hermes 的托管环境同 ABI。
# 在 3.11~3.13 上会变成「装得上、起不来」，所以这里不再接受 3.11~3.13。
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
HERMES_INSTALL_URL="https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh"

_has_hermes() {
    command -v hermes &>/dev/null || [ -x "$HOME/.local/bin/hermes" ]
}

_auto_install_hermes() {
    local tmp_script
    log_info "未检测到 Hermes Agent，正在调用官方安装器自动安装（含 Python 3.14）..."
    tmp_script="$(mktemp)"
    if ! curl -fsSL "$HERMES_INSTALL_URL" -o "$tmp_script"; then
        rm -f "$tmp_script"
        log_err "无法下载 Hermes 官方安装脚本，请检查网络/代理后重试，或手动执行："
        echo "    curl -fsSL ${HERMES_INSTALL_URL} | bash"
        return 1
    fi
    if ! bash "$tmp_script" --non-interactive; then
        rm -f "$tmp_script"
        log_err "Hermes 自动安装失败（报错见上）。请排查网络/环境后手动执行："
        echo "    curl -fsSL ${HERMES_INSTALL_URL} | bash"
        return 1
    fi
    rm -f "$tmp_script"
    export PATH="$HOME/.local/bin:$PATH"
    log_ok "Hermes Agent 官方安装完成"
    return 0
}

# 干净机器首次安装时，先用官方安装器装好 Hermes（它自带 Python 3.14），
# 机器上仍然只保留官方唯一一份 Hermes，不克隆进 Trade 的 venv。
if ! _has_hermes; then
    _auto_install_hermes || exit 1
fi

# 判据：这个解释器的版本号**正好**是 3.14（不是「>= 3.11」那种下限写法）
_is_py314() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 14) else 1)' 2>/dev/null
}

_find_python314() {
    local cmd cand
    # 1) PATH 上的解释器（版本号必须正好是 3.14）
    for cmd in python3.14 python3; do
        if command -v "$cmd" &>/dev/null && _is_py314 "$(command -v "$cmd")"; then
            command -v "$cmd"
            return 0
        fi
    done

    # 2) Hermes 自带的托管解释器 —— 优先用它：与 Hermes 的运行时 ABI 完全一致。
    #
    # **刻意不写死布局**。2026-10-15 用户实测：我按代码推断出来的单一 glob
    # （installs/*/environments/*/bin/python）在真机上一个都匹配不到 —— 真实布局有两棵
    # 代际树，且代际里还套一层 venv/（权威来源 pm/operations.py:152/210
    # `generation / "venv"`、pm/install_states.py:72 的两棵树）。
    # 写死布局的 glob 一旦猜错就是「静默找不到」，而且我无法在本机观测真实布局。
    # 所以改成**递归找 + 按版本号验**：对布局变化免疫，多找到的由 _is_py314 兜住。
    # 任一份 3.14 都能用来建 Trade 的 venv（同为 cp314 ABI），无需挑特定的那一份。
    #
    # maxdepth 6 刚好到 <tree>/<gen>/venv/bin/python：再深就进 site-packages 了（慢且无益）。
    # 先按「名字就带 3.14」找（无歧义），再按通用名 python/python3 找并逐个验版本。
    # heredoc 而非 `for x in $(...)`：两者都保证在 sh 下能跑，但 heredoc 还保住了
    # 路径里的空格（`$( )` 会按空白拆词，Windows/Git-Bash 下很容易踩）
    while IFS= read -r cand; do
        if [ -x "$cand" ] && _is_py314 "$cand"; then
            echo "$cand"
            return 0
        fi
    done <<EOF
$(find "$HERMES_HOME/installs" "$HERMES_HOME/tools" -maxdepth 6 \
      \( -type f -o -type l \) -name "python3.14" 2>/dev/null | head -400)
EOF
    while IFS= read -r cand; do
        if [ -x "$cand" ] && _is_py314 "$cand"; then
            echo "$cand"
            return 0
        fi
    done <<EOF
$(find "$HERMES_HOME/installs" "$HERMES_HOME/tools" -maxdepth 6 \
      \( -type f -o -type l \) \( -name "python" -o -name "python3" \) 2>/dev/null | head -400)
EOF

    # 3) Homebrew 常见位置（Intel / Apple Silicon）
    for cand in /opt/homebrew/bin/python3.14 /usr/local/bin/python3.14; do
        if [ -x "$cand" ] && _is_py314 "$cand"; then
            echo "$cand"
            return 0
        fi
    done
    return 1
}

PYTHON="$(_find_python314 || true)"

if [ -z "$PYTHON" ]; then
    log_err "需要 Python 3.14，但未找到。"
    echo ""
    echo "  Trade 必须与 Hermes 用同一个 Python 大版本（3.14）。任选一种方式："
    echo ""
    echo "  1) 让 Hermes 自带（推荐）—— 先安装 Hermes，它会自带 3.14，本脚本能自动找到："
    echo "       curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh | bash"
    echo ""
    echo "  2) 自己装 3.14："
    echo "       macOS:  brew install python@3.14"
    echo "       Ubuntu: sudo apt install python3.14 python3.14-venv"
    exit 1
fi
log_ok "Python $("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')（${PYTHON}）"

# ── 架构检测 + 自动修正（Apple Silicon 兼容性）────────────────────────────
ARCH=$(uname -m)
PY_ARCH=$("$PYTHON" -c "import platform; print(platform.machine())")
if [ "$ARCH" = "arm64" ] && [ "$PY_ARCH" = "x86_64" ]; then
    log_warn "检测到 CPU 是 arm64 (Apple Silicon)，但 Python 是 x86_64 (Rosetta)。"
    log_info "正在搜索原生 arm64 Python ..."

    # 主动搜索原生 arm64 Python 3.14（必须仍为 3.14，不能回退到 3.11~3.13）
    NATIVE_PYTHON=""
    for candidate in /opt/homebrew/bin/python3.14; do
        if [ -x "$candidate" ] && _is_py314 "$candidate"; then
            _arch=$("$candidate" -c "import platform; print(platform.machine())" 2>/dev/null)
            if [ "$_arch" = "arm64" ]; then
                NATIVE_PYTHON="$candidate"
                break
            fi
        fi
    done

    if [ -n "$NATIVE_PYTHON" ]; then
        log_ok "找到原生 arm64 Python: $NATIVE_PYTHON ($("$NATIVE_PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"))"
        PYTHON="$NATIVE_PYTHON"
    else
        log_err "未找到原生 arm64 Python 3.14。Rosetta Python 会导致 Hermes 不可用。"
        echo ""
        echo "  修复方法："
        echo "    1. 安装原生 Homebrew（如果当前是 Rosetta 版）："
        echo "       /bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\""
        echo "    2. 安装原生 Python 3.14："
        echo "       brew install python@3.14"
        echo "    3. 重新运行此安装脚本："
        echo "       curl -fsSL https://raw.githubusercontent.com/chefroger/smart-trade-ai/main/scripts/install.sh | bash"
        exit 1
    fi
fi

# 反向检查：Intel CPU + arm64 Python（极罕见）
if [ "$ARCH" = "x86_64" ] && [ "$PY_ARCH" = "arm64" ]; then
    log_err "架构不匹配：CPU 是 x86_64 (Intel)，但 Python 是 arm64。"
    echo "  请安装与 CPU 匹配的 Python 版本。"
    exit 1
fi

# ─────────────────────────────────────────────────────────────────────────────
# 创建 venv（所有后续安装都在 venv 内，不碰系统 Python）
# ─────────────────────────────────────────────────────────────────────────────
_VENV_REAL="$HOME/.trade/venv"
VENV_DIR="$_VENV_REAL"
# 非空 = 旧环境还在原地、新环境建在 .new 里、依赖装完才切换（切换点见 Step 3 末尾）
_VENV_OLD=""

# 已有 venv 但解释器**不是 3.14** → 必须重建。旧装机器就地升级 trade 时，代码与依赖
# 都换了、venv 的解释器还是旧的（`trade update` 只更新代码与依赖，不重建 venv），
# 于是 Hermes 的 pm 激活会把 cp314 的包塞进旧解释器 → 聊天只报「AI Agent 模块未加载」。
# **重建不会丢任何用户数据**：数据在 $TRADE_HOME 下（数据库、公司目录），不在 venv 里。
if [ -f "$VENV_DIR/bin/python" ] && ! _is_py314 "$VENV_DIR/bin/python"; then
    # 用 % 格式化而不是 f-string：这里跑的是**即将被替换的老解释器**，可能是 3.11
    # （f-string 在 3.12 之前不允许内层用同类引号），写 f-string 会 SyntaxError，
    # 于是这行永远显示「未知」—— 信息白白丢掉。
    _old_ver=$("$VENV_DIR/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "未知")
    log_warn "已有的运行环境是 Python ${_old_ver}，需要 3.14 —— 正在重建（不会动你的数据）..."
    # 换掉之前留一份已装包清单：venv 里可能有用户手动 pip install 的东西，
    # 这份清单是事后唯一的追查线索。失败不影响安装（best-effort）。
    _dump_dir="${TRADE_HOME:-$HOME/.trade}"
    mkdir -p "$_dump_dir" 2>/dev/null
    "$VENV_DIR/bin/pip" freeze > "$_dump_dir/venv-packages-before-rebuild.txt" 2>/dev/null \
        && log_info "已把重建前的包清单留档：$_dump_dir/venv-packages-before-rebuild.txt"
    # **不在原地重建**（2026-10-16 改）。原实现是 `rm -rf "$VENV_DIR"` 后立刻重建，于是
    # 中间任何一步失败（断网 / 磁盘满 / 找不到 3.14 / 依赖装不上）都会留下
    # 「旧的已经删了、新的没建成」——用户软件直接打不开，而客群是电脑小白，无力自救。
    # 改为把新环境建到 .new、依赖全部装成功后才切换，失败时旧环境原样可用。
    _VENV_OLD="$VENV_DIR"
    VENV_DIR="${_VENV_REAL}.new"
    # 只清上一次失败残留的 .new —— 它从来不是用户数据，删了不影响任何人
    rm -rf "$VENV_DIR"
fi
if [ ! -f "$VENV_DIR/bin/python" ]; then
    log_info "创建虚拟环境..."
    "$PYTHON" -m venv "$VENV_DIR"
fi
PIP="$VENV_DIR/bin/pip"
PY="$VENV_DIR/bin/python"
log_ok "虚拟环境就绪 ($VENV_DIR)"

# ─────────────────────────────────────────────────────────────────────────────
# Step 2: 检查 Hermes Agent
# ─────────────────────────────────────────────────────────────────────────────
log_step "Step 2/5: 检查 Hermes Agent"

# **不再把 Hermes 克隆/安装进 Trade 的 venv**（旧的固定 tag 方案已废除）。
# 现在机器上只有**一份** Hermes：用户自己装的那份。Trade 通过 sys.path 指向它，
# 并让它的 pm 托管环境提供 Hermes 的依赖（见 trade/bootstrap.py 与 COMPATIBILITY.md）。
#
# 这样做的理由（两条都是实测出来的）：
#   1. 上游从 v0.21.6 起把核心依赖标成 `python_version >= '3.14'`，Hermes 与它的
#      依赖是一个 3.14 的整体；Trade 进程必须是 3.14 才能加载它（Step 1 已保证）。
#   2. 旧方案把 Hermes 装进 Trade 的 venv，会和用户自己那份抢同一个 checkout 目录，
#      导致「pin 失效 + 把用户的 Hermes 降级」—— 见 COMPATIBILITY.md 的跟进记录。
#
# 版本是否够新由 Trade 启动时判定；过旧会在界面里自动升级（trade/hermes_upgrade.py），
# 所以这里只确认它存在，不在这里改动用户的 Hermes。
if command -v hermes &>/dev/null; then
    log_ok "已找到 hermes 命令（$(command -v hermes)）"
elif [ -x "$HOME/.local/bin/hermes" ]; then
    log_ok "已找到 hermes 命令（$HOME/.local/bin/hermes）"
else
    log_err "未找到 hermes 命令 —— 请先安装 Hermes Agent。"
    echo ""
    echo "  复制下面这一行，粘贴到终端后回车："
    echo "    curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh | bash"
    echo ""
    echo "  装好后重新运行本安装脚本。"
    exit 1
fi

# ─────────────────────────────────────────────────────────────────────────────
# Step 3: 安装 foreign-trade-assistant + 全部依赖
# ─────────────────────────────────────────────────────────────────────────────
log_step "Step 3/5: 安装 Foreign Trade Assistant"

TRADE_REPO="https://github.com/chefroger/smart-trade-ai.git"
TRADE_DIR="$HOME/.trade/foreign-trade-assistant"

# 记录回滚点（2026-10-16 加）。重建场景下依赖若装不上，代码必须能退回升级前 ——
# 否则「新代码 + 旧 venv」照样起不来，等于把「重建失败」升级成「彻底打不开」。
# 新装用户这里是空的（目录还不存在），_rollback_code 自然什么都不做。
_TRADE_HEAD_BEFORE=""
if [ -d "$TRADE_DIR/.git" ] && git -C "$TRADE_DIR" rev-parse --verify HEAD >/dev/null 2>&1; then
    _TRADE_HEAD_BEFORE=$(git -C "$TRADE_DIR" rev-parse HEAD)
fi

_rollback_code() {
    [ -z "$_TRADE_HEAD_BEFORE" ] && return 0
    log_warn "正在把代码回退到升级前的版本（${_TRADE_HEAD_BEFORE:0:8}）..."
    git -C "$TRADE_DIR" reset --hard "$_TRADE_HEAD_BEFORE" 2>/dev/null \
        && log_ok "代码已回退，旧版本仍可正常使用" \
        || log_err "代码回退失败 —— 请把上面的输出发给技术支持"
    # 丢弃半成品的新环境；旧环境（$_VENV_OLD）始终没被动过
    [ -n "$_VENV_OLD" ] && rm -rf "$VENV_DIR"
    return 0
}

_clone_or_update "foreign-trade-assistant" "$TRADE_REPO" "$TRADE_DIR" "${TRADE_UPDATE_BRANCH:-stable}" || exit 1

cd "$TRADE_DIR"
# 装依赖（不含 hermes-agent，它在 Step 2 已装进 venv）+ trade 自身
# 用 if 而非裸命令：`set -e` 会让失败直接退出，跳过代码回滚，机器就卡在
# 「新代码 + 旧依赖」的半吊子状态；加 --no-user 避免全局 pip.conf 配了 user=true 报错。
if ! "$PIP" install --no-user -r requirements.txt; then
    log_err "依赖安装失败（多为网络或磁盘问题）。"
    _rollback_code
    exit 1
fi
if ! "$PIP" install --no-user -e "." --no-deps; then
    log_err "Trade 自身安装失败。"
    _rollback_code
    exit 1
fi

# 客户语义检索（sqlite-vec）**默认关闭**，安装器不再默认安装它。
# 需要时由用户显式开启：pip install sqlite-vec，并设 TRADE_SEMANTIC=on。
# 这样安装链路少一个原生扩展依赖，也与「默认不干预」的可用性要求一致。
log_info "客户语义检索默认关闭（opt-in）；如需启用：pip install sqlite-vec 并设 TRADE_SEMANTIC=on"

cd - >/dev/null

# ─────────────────────────────────────────────────────────────────────────────
# 依赖全部装成功后，才把新运行环境切换到位（对应 Step 1 的 .new 方案）
#
# 为什么把切换放在这里而不是建 venv 时：切换是**唯一不可逆的一步**，把它压到
# 所有可能失败的动作（建 venv、git pull、pip install）之后，失败面就只剩「两个
# 目录改名」——那是本地文件操作，几乎不会失败；即便失败，下面也保留了 .old 供恢复。
# ─────────────────────────────────────────────────────────────────────────────
if [ -n "$_VENV_OLD" ]; then
    log_info "新运行环境已就绪，正在切换..."
    rm -rf "${_VENV_OLD}.old"
    if mv "$_VENV_OLD" "${_VENV_OLD}.old" 2>/dev/null && mv "$VENV_DIR" "$_VENV_OLD" 2>/dev/null; then
        rm -rf "${_VENV_OLD}.old"
        VENV_DIR="$_VENV_OLD"
        PIP="$VENV_DIR/bin/pip"
        PY="$VENV_DIR/bin/python"
        log_ok "已切换到 Python 3.14 运行环境"
    else
        # 把旧环境挪回来（.old 是刚才那一步改的名），丢弃半成品
        log_err "切换运行环境失败，正在恢复原环境..."
        [ -d "${_VENV_OLD}.old" ] && mv "${_VENV_OLD}.old" "$_VENV_OLD" 2>/dev/null
        rm -rf "${_VENV_REAL}.new"
        _rollback_code
        exit 1
    fi
fi

log_ok "Foreign Trade Assistant 安装完成"

# ─────────────────────────────────────────────────────────────────────────────
# Step 4: 安装 B2B skills
# ─────────────────────────────────────────────────────────────────────────────
log_step "Step 4/5: 安装 B2B skills"

# 必须用真实存在的入口：此前写的是 `python -m trade.post_install install`，
# 但该包**没有 __main__.py** → 这一步从未生效过（报错被 2>/dev/null 吞掉，
# 只打印下面那句警告）。实测新装后 ~/.hermes/skills 里 0 个 skill。
if "$PY" -c "from trade.post_install import install_skills; install_skills()"; then
    log_ok "B2B skills 安装完成"
else
    log_warn "B2B skills 安装可能不完整（首次启动时会自动同步）"
fi

# chat-memory 插件：trade 自带的工具（让 LLM 能用 trade.conversations 表查历史对话）。
# setup() 也会兜底同步 + 写 config.yaml，这里做一次显式的初始安装，避免用户装完
# 还没启动 trade 之前就看不到工具（虽然通常不实际发生，但稳）。
if "$PY" -c "from trade.bootstrap import sync_chat_memory_plugin, ensure_chat_memory_plugin_enabled; sync_chat_memory_plugin(); ensure_chat_memory_plugin_enabled()"; then
    log_ok "chat-memory 插件已部署到 ~/.hermes/plugins/chat-memory"
else
    log_warn "chat-memory 插件部署失败（首次启动时会自动重试）"
fi

# ─────────────────────────────────────────────────────────────────────────────
# Step 5: 初始化数据目录
# ─────────────────────────────────────────────────────────────────────────────
log_step "Step 5/5: 初始化数据目录"

TRADE_HOME="${TRADE_HOME:-$HOME/.trade}"
mkdir -p "$TRADE_HOME/data"
mkdir -p "$TRADE_HOME/companies"

"$PY" -c "from trade.database import init_db; init_db()" 2>/dev/null && \
    log_ok "数据库初始化完成 ($TRADE_HOME/data/trade.db)" || \
    log_info "数据库将在首次启动时自动初始化"

# ─────────────────────────────────────────────────────────────────────────────
# 导出 trade 命令到 ~/.local/bin（放 PATH 里）
# ─────────────────────────────────────────────────────────────────────────────
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/trade" << LAUNCHER
#!/bin/bash
export HERMES_HOME="\${HERMES_HOME:-$HOME/.hermes}"
# 禁用 Hermes 懒加载重启：否则 agent 创建时会被 exec 到 Hermes 自带的 store python
# （那里没有 trade 包），agent 线程以 RelaunchExit(SystemExit) 静默死亡，
# 前端只会看到「Agent 未返回有效回复」。bootstrap.py 里也设了一处，这里是双保险。
export HERMES_DISABLE_LAZY_INSTALLS="1"
exec "$VENV_DIR/bin/python" "$TRADE_DIR/server.py" "\$@"
LAUNCHER
chmod +x "$HOME/.local/bin/trade"

# ─────────────────────────────────────────────────────────────────────────────
# macOS：生成 ~/Applications/Trade.app（双击即用，不弹终端）
#
# 2026-11-21 审计 P2-11：此前 Mac 用户装完只被告知「在终端输入 trade」，
# 而 launchd 又在后台自启 —— 用户不知道该打开哪个地址，也找不到入口。
# ─────────────────────────────────────────────────────────────────────────────
if [[ "$(uname -s)" == "Darwin" ]]; then
    APP_DIR="$HOME/Applications/Trade.app"
    mkdir -p "$APP_DIR/Contents/MacOS"
    # 版本号取 pyproject（审计 O-22）：写死 1.0 会让机器的「关于」永远是 1.0
    APP_VERSION="$(grep -m1 '^version' "$TRADE_DIR/pyproject.toml" 2>/dev/null | sed 's/.*"\(.*\)".*/\1/')"
    APP_VERSION="${APP_VERSION:-1.0}"
    cat > "$APP_DIR/Contents/Info.plist" << 'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>Trade</string>
    <key>CFBundleDisplayName</key><string>Trade</string>
    <key>CFBundleIdentifier</key><string>com.foreign-trade.trade</string>
    <key>CFBundleVersion</key><string>1.0</string>
    <key>CFBundleShortVersionString</key><string>1.0</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleExecutable</key><string>Trade</string>
    <key>LSMinimumSystemVersion</key><string>11.0</string>
</dict>
</plist>
PLIST
    # heredoc 里只能写占位，这里用 PlistBuddy 写入真实版本号
    if [ -x /usr/libexec/PlistBuddy ]; then
        /usr/libexec/PlistBuddy \
            -c "Set :CFBundleVersion ${APP_VERSION}" \
            -c "Set :CFBundleShortVersionString ${APP_VERSION}" \
            "$APP_DIR/Contents/Info.plist" >/dev/null 2>&1 || true
    fi
    cat > "$APP_DIR/Contents/MacOS/Trade" << 'APPEXEC'
#!/bin/bash
# 双击启动 Trade：已在运行就只打开页面（不重复起服务）；否则后台起服务，
# server.py 会自己用默认浏览器打开 /trade —— 全程不弹终端窗口。
URL="http://127.0.0.1:9119/trade"
if curl -sf -o /dev/null --max-time 2 "$URL"; then
    open "$URL"
    exit 0
fi
exec "$HOME/.local/bin/trade"
APPEXEC
    chmod +x "$APP_DIR/Contents/MacOS/Trade"
    # 图标：仓库里带了 .icns 就复用；否则用自带的 PNG 现场生成（审计 O-22：
    # static/icon.icns 从未入库，此前图标永远缺失）。生成失败不影响启动。
    ICON_SRC="$TRADE_DIR/static/icon.icns"
    ICON_PNG="$TRADE_DIR/static/trade-icon.png"
    if [ -f "$ICON_SRC" ]; then
        mkdir -p "$APP_DIR/Contents/Resources"
        cp "$ICON_SRC" "$APP_DIR/Contents/Resources/icon.icns"
        /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string icon.icns" \
            "$APP_DIR/Contents/Info.plist" >/dev/null 2>&1 || true
    elif [ -f "$ICON_PNG" ] && command -v iconutil >/dev/null 2>&1; then
        ICONSET_TMP="$(mktemp -d)"
        ICONSET="$ICONSET_TMP/trade.iconset"
        mkdir -p "$ICONSET"
        for size in 16 32 128 256 512; do
            sips -z "$size" "$size" "$ICON_PNG" \
                --out "$ICONSET/icon_${size}x${size}.png" >/dev/null 2>&1 || true
            sips -z $((size * 2)) $((size * 2)) "$ICON_PNG" \
                --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null 2>&1 || true
        done
        mkdir -p "$APP_DIR/Contents/Resources"
        if iconutil -c icns -o "$APP_DIR/Contents/Resources/icon.icns" "$ICONSET" 2>/dev/null; then
            /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string icon.icns" \
                "$APP_DIR/Contents/Info.plist" >/dev/null 2>&1 || true
        fi
        rm -rf "$ICONSET_TMP"
    fi
    # 变量名必须加花括号：macOS 自带 bash 3.2 会把紧跟其后的全角括号误当变量名的一部分
    log_ok "已创建桌面应用：${APP_DIR}（双击即可打开，不需要终端）"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 检查 PATH 中是否有 ~/.local/bin
# ─────────────────────────────────────────────────────────────────────────────
if ! echo "$PATH" | tr ':' '\n' | grep -qxF "$HOME/.local/bin"; then
    SHELL_NAME=$(basename "${SHELL:-$SHELL}")
    case "$SHELL_NAME" in
        zsh)  RC_FILE="$HOME/.zshrc" ;;
        bash) RC_FILE="$HOME/.bashrc" ;;
        *)    RC_FILE="$HOME/.profile" ;;
    esac

    if ! grep -qF 'export PATH="$HOME/.local/bin:$PATH"' "$RC_FILE" 2>/dev/null; then
        echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$RC_FILE"
    fi
    export PATH="$HOME/.local/bin:$PATH"
fi

# ─────────────────────────────────────────────────────────────────────────────
# 安装后自检（快检：零 token，不发真实请求）
#
# 端到端验活（真发一次对话 / 一张图 / 一次搜索）在**首次启动时**跑 —— 那时服务与
# 配置都已就位，结果会落盘并在界面提示。这里只做能立刻发现「装坏了」的快检，
# 避免安装因为网络波动误报失败而挡住用户。
# ─────────────────────────────────────────────────────────────────────────────
# 两处都必须在调 doctor 之前处理：
#   1. `prepare_hermes_import_paths()` —— Hermes 不再装进 Trade 的 venv，不先准备
#      sys.path 就直接 import doctor 会报 `No module named 'run_agent'`（干净机器实测）。
#   2. doctor 自己会 import Hermes，会触发 pm 激活剥离 venv 的 site-packages；
#      那一步的恢复也在这个函数里，漏了会让后面 holehe/sqlite-vec 误报「未安装」。
# 「Hermes 版本」这一项刻意不计入致命项：版本过旧不需要在这里解决 —— Trade 启动后
# 会在界面里自动升级 Hermes（见 trade/hermes_upgrade.py）。若这里判失败并 exit 1，
# 用户就永远看不到那个升级界面了。
if ! "$PY" -c "import sys; from trade.bootstrap import prepare_hermes_import_paths; prepare_hermes_import_paths(); from trade.doctor import run_doctor, format_report, has_fatal_failure; r = run_doctor(deep=False); print(format_report(r)); sys.exit(1 if has_fatal_failure(r, ignore_names=('Hermes 版本',)) else 0)"; then
    log_err "自检发现致命问题，安装不完整。请把上面的输出发给技术支持。"
    exit 1
fi

# ─────────────────────────────────────────────────────────────────────────────
# 完成
# ─────────────────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}${GREEN}══ 安装完成 ══${NC}"
echo ""
echo -e "  启动方式:"
# macOS 上双击应用即可，不再要求用户开终端
if [[ "$(uname -s)" == "Darwin" ]]; then
    echo -e "    双击: ${BOLD}$HOME/Applications/Trade.app${NC}（推荐，不需要终端）"
fi
echo -e "    新终端: ${BOLD}trade${NC}"
echo -e "    当前终端: ${BOLD}$HOME/.local/bin/trade${NC}"
echo ""
echo -e "  启动后打开: ${CYAN}http://127.0.0.1:9119/trade${NC}"
echo ""
echo -e "  数据位置:"
echo -e "    用户数据: ${CYAN}$TRADE_HOME/${NC}"
echo -e "    Hermes 配置: ${CYAN}$HERMES_HOME/${NC}"
echo ""
echo -e "  帮助: ${CYAN}trade --help${NC}"
echo ""

# ─────────────────────────────────────────────────────────────────────────────
# 配置 macOS 开机自启动（launchd，后台静默运行，无终端窗口）
# ─────────────────────────────────────────────────────────────────────────────
if [[ "$(uname -s)" == "Darwin" ]]; then
    PLIST_DIR="$HOME/Library/LaunchAgents"
    PLIST_FILE="$PLIST_DIR/com.trade.assistant.plist"
    mkdir -p "$PLIST_DIR"

    if [ ! -f "$PLIST_FILE" ]; then
        cat > "$PLIST_FILE" << PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.trade.assistant</string>
    <key>ProgramArguments</key>
    <array>
        <string>$HOME/.local/bin/trade</string>
        <string>--no-browser</string>
        <string>--start-reason</string>
        <string>launchd</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$TRADE_HOME/logs/trade-launchd.log</string>
    <key>StandardErrorPath</key>
    <string>$TRADE_HOME/logs/trade-launchd.log</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HERMES_HOME</key>
        <string>$HERMES_HOME</string>
        <key>TRADE_HOME</key>
        <string>$TRADE_HOME</string>
        <key>PATH</key>
        <string>$VENV_DIR/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string>
    </dict>
</dict>
</plist>
PLIST
        # 确保日志目录存在
        mkdir -p "$TRADE_HOME/logs"
        # 加载到当前会话（用户级，无需 sudo）
        launchctl bootstrap gui/$(id -u) "$PLIST_FILE" 2>/dev/null || \
        launchctl load "$PLIST_FILE" 2>/dev/null || true
        echo -e "  ${GREEN}✓${NC} macOS 开机自启动已配置（后台运行，无终端窗口）"
        echo -e "    管理命令:"
        echo -e "      停止:  ${CYAN}launchctl bootout gui/\$(id -u)/com.trade.assistant${NC}"
        echo -e "      重启:  ${CYAN}launchctl kickstart -k gui/\$(id -u)/com.trade.assistant${NC}"
        echo -e "      查看日志: ${CYAN}tail -f $TRADE_HOME/logs/trade-launchd.log${NC}"
    else
        echo -e "  ${GREEN}✓${NC} macOS 开机自启动已配置"
    fi

# ─────────────────────────────────────────────────────────────────────────────
# 配置 Linux 开机自启动（systemd user unit）
# ─────────────────────────────────────────────────────────────────────────────
elif [[ "$(uname -s)" == "Linux" ]]; then
    UNIT_DIR="$HOME/.config/systemd/user"
    UNIT_FILE="$UNIT_DIR/trade.service"
    mkdir -p "$UNIT_DIR"

    if [ ! -f "$UNIT_FILE" ]; then
        cat > "$UNIT_FILE" << UNIT
[Unit]
Description=Smart Trade AI
After=network.target

[Service]
Type=simple
ExecStart=$HOME/.local/bin/trade --no-browser
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
UNIT
        systemctl --user daemon-reload
        systemctl --user enable trade.service
        systemctl --user start trade.service
        echo -e "  ${GREEN}✓${NC} Linux 开机自启动已配置（systemd user unit）"
    else
        echo -e "  ${GREEN}✓${NC} Linux 开机自启动已配置"
    fi
fi
echo ""
