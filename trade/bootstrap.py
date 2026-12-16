"""
Trade AI Assistant — 启动引导模块。

负责：日志过滤、sys.path 调整、子命令分发、Hermes 版本检查、
.env 加载、YOLO 模式设置、Skills 同步。
"""

import hashlib
import logging as _logging
import os
import shutil
import sys
import time
import warnings as _warnings
from pathlib import Path


# ── 日志噪声过滤 ────────────────────────────────────────────────────────────
# 在任何 Hermes import 之前安装日志过滤器，
# 确保 Hermes 启动时的可选工具缺失警告被正确屏蔽
class _ToolImportNoiseFilter(_logging.Filter):
    """过滤 Hermes 启动时无关的可选工具缺失警告。"""
    _NOISE = ("Could not import tool module", "No module named 'hermes_cli.tools'")
    def filter(self, record: _logging.LogRecord) -> bool:
        return not any(p in record.getMessage() for p in self._NOISE)


_logging.getLogger().addFilter(_ToolImportNoiseFilter())
_warnings.filterwarnings("ignore", message=r".*Could not import tool module.*")
_warnings.filterwarnings("ignore", message=r".*No module named 'hermes_cli\.tools'.*")


# ── sys.path 调整：Trade 包优先于 Hermes ──────────────────────────────────
# Hermes 也有 `trade/` 包；我们的 `trade/` 必须优先。
# NOTE: 当 hermes-agent 作为独立 pip 包发布后，此块可移除。
def _resolve_hermes_checkout() -> str:
    r"""解析 Hermes 源码目录（含 `hermes_cli` 包的那个目录）；找不到返回空串。

    候选顺序：
      1. `HERMES_HOME` —— 注意它是**数据根目录**（~/.hermes），checkout 在其下的
         `hermes-agent/`；若 HERMES_HOME 本身就指向 checkout 也接受
      2. 平台默认路径（macOS/Linux: `~/.hermes/hermes-agent`，
         Windows: `%LOCALAPPDATA%\hermes\hermes-agent`）
      3. 与 Trade 平级的 `trade_ai_assistant` 开发目录

    每个候选都必须真的含 `hermes_cli` 目录才采用 —— 否则会把不含包的路径插进
    sys.path（历史 bug：`trade` 包装脚本会 export HERMES_HOME=~/.hermes，
    于是插进去的是数据根目录，`import hermes_cli` 直接失败）。
    """
    def _is_checkout(path: Path) -> bool:
        """是否为可用的 Hermes checkout（含 hermes_cli 包）。"""
        return (path / "hermes_cli").is_dir()

    # 打包态（PyInstaller onedir 安装包）：只使用安装包内随附的冻结 Hermes 快照，
    # 绝不读取机器上另装的 Hermes，避免两份代码/依赖混用导致版本冲突。
    from trade.packaged import bundled_hermes_dir, is_packaged

    if is_packaged():
        bundled = bundled_hermes_dir()
        return str(bundled) if bundled is not None else ""

    candidates: list[Path] = []
    _hermes_home = os.environ.get("HERMES_HOME", "").strip()
    if _hermes_home:
        _root = Path(_hermes_home)
        candidates.append(_root)                 # HERMES_HOME 本身即 checkout
        candidates.append(_root / "hermes-agent")  # 数据根目录下的 checkout
    if os.name == "nt":
        _local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
        candidates.append(Path(_local) / "hermes" / "hermes-agent")
    else:
        candidates.append(Path.home() / ".hermes" / "hermes-agent")
    candidates.append(Path(__file__).resolve().parent.parent.parent / "trade_ai_assistant")

    for candidate in candidates:
        if _is_checkout(candidate):
            return str(candidate)
    return ""


def _adjust_sys_path():
    # 打包态（PyInstaller onedir）：Hermes 冻结快照已随包内置在 _MEIPASS/hermes-agent，
    # 只需把包内快照加入 sys.path；绝不把 HERMES_HOME 改指到只读安装目录——
    # 用户配置/记忆必须继续沿用用户目录 ~/.hermes（老用户数据零迁移、不覆盖）。
    from trade.packaged import is_packaged

    if getattr(sys, "frozen", False) or is_packaged():
        _hermes_checkout = _resolve_hermes_checkout()
        if _hermes_checkout and _hermes_checkout not in sys.path:
            sys.path.insert(0, _hermes_checkout)
        return
    _trade_root = str(Path(__file__).resolve().parent.parent)
    if _trade_root not in sys.path:
        sys.path.insert(0, _trade_root)

    _hermes_checkout = _resolve_hermes_checkout()
    if _hermes_checkout and _hermes_checkout not in sys.path:
        # Hermes 放在第 1 位，Trade 仍在第 0 位（避免 trade/ 包名冲突）
        sys.path.insert(1, _hermes_checkout)

    # 如果 HERMES_HOME 未设置但我们找到了 Hermes 路径，注入环境变量
    # 防止 hermes_constants.get_hermes_home() 在 Windows 上回退到
    # Path.home() / ".hermes"（Path.home() 在 SYSTEM 用户下指向 System32）
    if not os.environ.get("HERMES_HOME") and _hermes_checkout:
        _hermes_home_dir = str(Path(_hermes_checkout).parent)
        os.environ["HERMES_HOME"] = _hermes_home_dir


# ── 子命令分发 ────────────────────────────────────────────────────────────
# Hermes 与当前 Python 共存的**最低版本**：v0.21.6 起上游才把 Python 支持上界抬到
# 3.14（也是 `pm` 托管运行时的起点）；上一代硬性要求 <3.14，两侧互斥（实测 3.14 下
# 装 0.19.0 直接 `requires a different Python`）。**已无上限** —— 新版 Hermes 我们
# 都要跟，卡上限只会把自己锁死。
# 权威判据在 trade.hermes_compat.hermes_python_compat()（读 checkout 元数据，不导入
# Hermes）；这里的常量供 doctor / pre_install_check / 测试引用，两处由测试钉住一致。
_MIN_HERMES_VERSION = "0.21.6"


def dispatch_subcommands() -> bool:
    """处理子命令（update/backup/skills-update/open/doctor/company/osint/vec/copilot），无需启动服务器。

    `open` 是桌面快捷方式的目标：确保服务在跑，然后打开界面。
    `doctor` 是安装后自检：验 Hermes 运行环境 / vision / Tavily / Trade 自身。
    `company` 是公司管理（作者用的隐藏功能，不写进用户文档）：见 trade.company_admin。
    `osint` 是 6 层背调的机器判定入口（skill 提示词也指向同一个命令，
    等价的跨平台写法是 `python -m trade.osint <目标>`）：见 trade.osint.cli。
    `vec` 是客户语义检索索引维护（默认关闭，TRADE_SEMANTIC=on 启用）：见 trade.vec_cli。
    `copilot` 是聊天副驾独立进程（默认关闭；设置页开启后才启动）：见 trade.copilot_main。

    Returns True 表示已处理子命令并应退出进程。
    """
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd not in ("update", "backup", "skills-update", "open", "doctor", "company", "osint", "vec", "copilot"):
        return False

    if cmd == "update":
        from trade.post_install import update_trade
        update_trade()
    elif cmd == "backup":
        from trade.post_install import backup_trade
        print(backup_trade())
    elif cmd == "open":
        from trade.opener import open_trade
        print(open_trade())
    elif cmd == "company":
        from trade.company_admin import main as company_main
        sys.exit(company_main(sys.argv[2:]))
    elif cmd == "osint":
        from trade.osint.cli import main as osint_main
        sys.exit(osint_main(sys.argv[2:]))
    elif cmd == "vec":
        from trade.vec_cli import main as vec_main
        sys.exit(vec_main(sys.argv[2:]))
    elif cmd == "copilot":
        from trade.copilot_main import main as copilot_main

        sys.exit(copilot_main(sys.argv[2:]))
    elif cmd == "doctor":
        from trade.doctor import format_report, has_fatal_failure, run_doctor, save_doctor_result

        # 默认端到端验活；--quick 只查配置与工具表（零 token，安装脚本用）
        deep = "--quick" not in sys.argv[2:]
        results = run_doctor(deep=deep)
        save_doctor_result(results, deep=deep)
        print(format_report(results))
        # 致命项失败 → 非零退出，让安装脚本能据此中止
        sys.exit(1 if has_fatal_failure(results) else 0)
    else:  # skills-update
        from trade.post_install import update_skills
        update_skills()
    return True


# ── Hermes 版本检查 ──────────────────────────────────────────────────────


# ── Hermes 共存状态（启动降级用）─────────────────────────────────────────
# 旧版 Hermes 与当前 Python 互斥时，Trade 不能再像以前那样直接 `sys.exit(1)`：
# 桌面端（tradewin）会开出一个空白窗口，用户一句解释都看不到。改为「记录状态 +
# 降级启动」——跳过所有会碰 Hermes 的步骤，让服务照常起来，由界面显示升级面板。
_hermes_compat_state: dict | None = None


def hermes_compat_state() -> dict:
    """返回本次启动的 Hermes 共存判定结果（供 API / 界面读取），只计算一次。"""
    global _hermes_compat_state
    if _hermes_compat_state is None:
        from trade.hermes_compat import hermes_python_compat

        _hermes_compat_state = hermes_python_compat()
    return _hermes_compat_state


def hermes_is_usable() -> bool:
    """Hermes 当前是否可用于 agent 功能。

    三种明确不可用：
      - `not_installed`  —— 本机没装 Hermes（去安装；S11/R12 的安装引导）
      - `too_old`        —— Hermes 版本低于共存下限（去升级 Hermes）
      - `python_too_old` —— Hermes 够新但它需要 3.14，而 Trade 的解释器更老
                            （去重装 Trade；升级 Hermes 在这里毫无用处）
    「未知」按可用处理（识别失败不等于不兼容，与既有门禁口径一致，避免误拦可用环境）。
    """
    return hermes_compat_state().get("verdict") not in (
        "not_installed", "too_old", "python_too_old",
    )


def check_hermes_version() -> bool:
    """检查已安装的 Hermes 能否与当前 Python 共存，并打印终端提示。

    判据为 `trade.hermes_compat.hermes_python_compat()`：读 checkout 的 requires-python
    与版本号，**全程不导入 Hermes**。为什么不能用 import 判 —— 旧版 Hermes 在新 Python
    上崩的是「缺依赖的 ImportError」（缺 openai/pydantic-core 等），用户看到的是依赖
    天书，而不是「版本过旧、去升级」这个可行动的结论。

    Returns True 表示可用（含「未知」），False 表示版本过旧、必须先升级 Hermes。
    """
    state = hermes_compat_state()
    verdict = state.get("verdict")

    if verdict == "too_old":
        from trade.hermes_compat import incompatible_upgrade_steps

        print(f"  ✗ Hermes 版本过旧，无法与当前 Python 共存：{state.get('reason')}")
        print(f"    已安装: {state.get('version') or '未知'}    Python: {state.get('python')}")
        for line in incompatible_upgrade_steps():
            print(f"    {line}")
        return False

    if verdict == "python_too_old":
        # 问题在 Trade 这一侧（venv 太老），升级 Hermes 解决不了 —— 所以给的是重装指引。
        # 这条分支的存在本身就是一次事故的产物：漏掉它会让界面只显示
        # 「AI Agent 模块未加载」，用户完全无从下手。
        from trade.hermes_compat import incompatible_rebuild_steps

        print(f"  ✗ Trade 的运行环境需要重建：{state.get('reason')}")
        print(f"    Hermes: {state.get('version') or '未知'}    Trade 的 Python: {state.get('python')}")
        for line in incompatible_rebuild_steps():
            print(f"    {line}")
        return False

    if verdict == "not_installed":
        # S11/R12：桌面端用户看不到终端，界面会由 /system/hermes-compat 拉出安装面板；
        # 这里仍打印一份，方便在终端直接操作。
        from trade.hermes_compat import incompatible_install_steps

        print(f"  ✗ 未检测到 Hermes（AI 引擎）：{state.get('reason')}")
        for line in incompatible_install_steps():
            print(f"    {line}")
        return False

    if verdict == "unknown":
        print(f"  ⚠️ 无法确定 Hermes 版本（{state.get('reason')}）")
        print("     跳过版本检查，继续启动。")
        return True

    print(f"  ✓ Hermes {state.get('version') or '（版本未知）'}（与 Python {state.get('python')} 可共存）")
    return True


def _search_arm64_python() -> str | None:
    """搜索 Apple Silicon 上的原生 arm64 Python。返回路径或 None。"""
    import subprocess

    for candidate in (
        "/opt/homebrew/bin/python3.13",
        "/opt/homebrew/bin/python3.12",
        "/opt/homebrew/bin/python3.11",
        "/opt/homebrew/bin/python3",
    ):
        import os as _os
        if not _os.path.isfile(candidate):
            continue
        try:
            arch = subprocess.run(
                [candidate, "-c", "import platform; print(platform.machine())"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            if arch == "arm64":
                return candidate
        except Exception:
            continue
    return None


def _restart_with_arm64_python(arm64_py: str) -> None:
    """用 arm64 Python 重新执行当前命令，替换当前进程。"""
    import subprocess

    print(f"  ✓ 检测到原生 arm64 Python: {arm64_py}")
    print("  🔄 正在切换到原生架构重启...")

    # 如果当前在 venv 内，检查 venv 是否是 arm64
    venv = os.environ.get("VIRTUAL_ENV", "")
    if venv:
        venv_python = Path(venv) / "bin" / "python"
        try:
            venv_arch = subprocess.run(
                [str(venv_python), "-c", "import platform; print(platform.machine())"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
        except Exception:
            venv_arch = ""
        if venv_arch == "arm64":
            print("  ✓ Venv 已经是 arm64，直接用 venv python 重启")
            arm64_py = str(venv_python)

    # execve: 替换当前进程，保留环境变量和命令行参数
    os.execve(arm64_py, [arm64_py] + sys.argv, os.environ)


def check_native_architecture(auto_repair: bool = True) -> bool:
    """全面检测平台与 Python 架构匹配性，必要时自动修复。

    在 Apple Silicon (arm64) Mac 上尤为重要：如果 Python 是 x86_64 (Rosetta)，
    pip 会安装 x86_64 的 C 扩展（pydantic-core, psutil 等），导致 Hermes 无法
    加载，Trade API 返回 422。

    当 auto_repair=True 且找到 arm64 Python 时，自动重启进程（execve），用户无感。

    检测维度：
      - 操作系统类型（Darwin / Linux / Windows）
      - CPU 硬件架构（arm64 / x86_64）
      - Python 进程架构（platform.machine）
      - Rosetta 翻译层（sysctl proc_translated）
      - Apple Silicon 能力（sysctl hw.optional.arm64）
      - 虚拟环境架构一致性

    Returns True 表示架构匹配（安全启动），False 表示不匹配且无法修复。
    """
    import platform as _platform
    import subprocess as _sp

    os_name = _platform.system()          # Darwin / Linux / Windows
    py_machine = _platform.machine()      # Python 进程的架构

    # ── 通用检测：所有平台 ──────────────────────────────────────────────
    # 获取硬件 CPU 架构（通过 uname，不受 Python 架构影响）
    try:
        hw_arch = _sp.run(
            ["uname", "-m"], capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        hw_arch = ""

    # ── macOS 专项检测 ──────────────────────────────────────────────────
    if os_name == "Darwin":
        # 检测 Rosetta 翻译层
        under_rosetta = False
        try:
            translated = _sp.run(
                ["sysctl", "-n", "sysctl.proc_translated"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            under_rosetta = translated == "1"
        except Exception:
            pass

        # 检测硬件是否支持 arm64（Apple Silicon 或有 Rosetta 的 Intel）
        hw_supports_arm64 = False
        try:
            arm64_opt = _sp.run(
                ["sysctl", "-n", "hw.optional.arm64"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            hw_supports_arm64 = arm64_opt == "1"
        except Exception:
            pass

        # Case 1: Rosetta 模式 — Python 运行在翻译层上
        if under_rosetta:
            print("  平台: Apple Silicon (Rosetta 翻译层)")
            print(f"  Python: {py_machine}  硬件: {hw_arch}")

            if auto_repair:
                arm64_py = _search_arm64_python()
                if arm64_py:
                    _restart_with_arm64_python(arm64_py)
                    return True

            print("  ✗ Python 运行在 Rosetta (x86_64 翻译) 下")
            print("    这会导致 Hermes C 扩展编译为 x86_64 后无法加载。")
            print()
            print("    修复：安装原生 arm64 Homebrew Python:")
            print("      /bin/bash -c \"$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\"")
            print("      brew install python@3.12")
            return False

        # Case 2: Apple Silicon 原生模式
        if hw_supports_arm64 and py_machine == "arm64" and hw_arch == "arm64":
            return True  # 一切正常

        # Case 3: arm64 硬件 + x86_64 Python（无 Rosetta 标记的 Rosetta 场景）
        if hw_arch == "arm64" and py_machine == "x86_64":
            if auto_repair:
                arm64_py = _search_arm64_python()
                if arm64_py:
                    _restart_with_arm64_python(arm64_py)
                    return True

            print("  ✗ 架构不匹配：CPU arm64，但 Python x86_64")
            print("    修复：使用原生 arm64 Python 重新运行")
            return False

        # Case 4: Intel Mac + arm64 Python（极罕见 — 交叉编译或容器）
        if hw_arch == "x86_64" and py_machine == "arm64":
            print("  ⚠ 架构异常：CPU x86_64，但 Python arm64")
            print("    请安装与 CPU 匹配的 Python 版本")
            return False

        return True

    # ── Linux 检测 ──────────────────────────────────────────────────────
    if os_name == "Linux":
        # Linux ARM (树莓派/ARM 服务器) — Python 架构需匹配硬件
        if hw_arch == "aarch64" and py_machine == "x86_64":
            print("  ⚠ 架构不匹配：CPU 是 aarch64 (ARM)，但 Python 是 x86_64")
            print("    请安装原生 ARM64 Python")
            return False
        if hw_arch == "x86_64" and py_machine == "aarch64":
            print("  ⚠ 架构不匹配：CPU 是 x86_64，但 Python 是 aarch64")
            return False
        return True

    # ── Windows 检测 ────────────────────────────────────────────────────
    if os_name == "Windows":
        # Windows ARM (Snapdragon X) — 检查是否存在 x86/x64 模拟
        if hw_arch.lower() in ("arm64", "aarch64") and py_machine == "AMD64":
            print("  ⚠ Windows ARM 上运行 x64 Python — Hermes C 扩展可能不兼容")
            print("    建议安装原生 ARM64 Python")
            return False
        if hw_arch.lower() in ("arm64", "aarch64") and py_machine == "ARM64":
            return True
        # x86_64 硬件 + AMD64 Python — 标准 x86_64 Windows
        return True

    # ── 未知 OS ─────────────────────────────────────────────────────────
    return True


# ── .env 加载 + YOLO 模式 ────────────────────────────────────────────────


def _mark_trade_host() -> None:
    """标记当前进程是 Trade（不是用户直接用 `hermes` 命令行）。

    守卫插件装在 `~/.hermes/plugins/`，Hermes CLI 也会加载它；不加区分的话
    strict 模式会连用户单独使用 Hermes 的能力一起掐掉（2026-10-29 Lau：
    这比守卫本身更不可接受）。环境变量只作用于本进程树。
    """
    os.environ["TRADE_HOST"] = "1"


def _disable_hermes_lazy_installs() -> None:
    """设置上游的 sealed-venv 开关（无导入、幂等，可重复调用）。

    必须在**任何 Hermes 导入之前**生效 —— 子命令（doctor/osint/company/update）与
    版本检查都发生在 `load_env_and_set_yolo()` 之前，而新版本 Hermes 会在 import 时
    发现「当前解释器 ≠ 托管解释器」并重拉进程（runpy 重跑当前命令）；重拉环境里没有
    trade 包，进程直接以 ModuleNotFoundError 崩掉（2026-10-14 实测：本机升级到
    Hermes main 后 `trade doctor` 每次 2 秒内即崩，见 COMPATIBILITY.md）。
    `load_env_and_set_yolo()` 在 dotenv 之后会**再设一次**（防用户的 .env 顶掉）。
    """
    os.environ["HERMES_DISABLE_LAZY_INSTALLS"] = "1"


def _trade_site_packages() -> str:
    """当前解释器的 site-packages 目录（取不到返回空串）。"""
    try:
        if os.name == "nt":
            candidate = Path(sys.prefix) / "Lib" / "site-packages"
        else:
            candidate = (
                Path(sys.prefix)
                / "lib"
                / f"python{sys.version_info.major}.{sys.version_info.minor}"
                / "site-packages"
            )
        if candidate.is_dir():
            return str(candidate)
    except Exception:
        pass
    # 兜底：从 sys.path 里认出属于本解释器 prefix 的那一条
    try:
        prefix = os.path.normcase(str(Path(sys.prefix)))
        for entry in sys.path:
            if entry.endswith(("site-packages", "dist-packages")) and os.path.normcase(entry).startswith(prefix):
                return entry
    except Exception:
        pass
    return ""


def _activate_hermes_env_and_restore_trade_paths() -> None:
    """显式触发 Hermes 的 pm 激活，然后立刻把 Trade 自己的 site-packages 补回 sys.path。

    **为什么必须显式触发**：`pm/environments.py::activate_dependencies()` 在
    `import hermes_bootstrap` 时把 `sys.path` 整体换成 Hermes 托管环境的 site-packages，
    **按目录名剥掉进程原有的全部 site-packages**（Trade 的依赖就此全灭），并覆盖
    `PYTHONPATH`。让它「晚一点在某个 import 里发生」会让失败点飘忽 —— 历史事故就是
    agent 线程静默死亡、前端只显示「Agent 未返回有效回复」。所以这里主动触发一次，
    紧接着把路径补回去，让时序可预期。

    **为什么补在末尾**：Trade 与 Hermes 的依赖版本是 lockstep 的（`requirements.txt`
    与上游 pin 对齐），同版本时顺序无关；一旦漂移，让 **Hermes 的托管代际优先胜出**，
    避免 Trade 的老 pin 把 Hermes 需要的版本压下去。隔离实测确认 `openai` 来自托管代际。

    只在 Hermes 可用时调用 —— 降级模式（版本过旧）下绝不该 import Hermes。
    """
    # 打包态下全部依赖已打进 PyInstaller _internal/，机器上可能根本没有 ~/.hermes/installs/；
    # 若此时 import hermes_bootstrap 会触发 pm.activate_dependencies() 并直接 SystemExit(1)。
    from trade.packaged import is_packaged

    if is_packaged():
        return

    trade_site = _trade_site_packages()
    try:
        import hermes_bootstrap  # noqa: F401 — 导入的副作用即目的
    except Exception:
        # Hermes 未安装或导入失败：交给调用方按「未知」处理，不在这里抛
        return

    # **唯一会「静默降级」的路径**：解析不到自己的 site-packages 时，下面两段补齐
    # 全部跳过 —— 进程表面还能跑，实际只剩 Hermes 的依赖（Trade 的被激活剥掉了）。
    # 2026-10-14 那次事故的现场就是这样：界面只显示「AI Agent 模块未加载」、
    # 完全指不到真因。所以这里必须响亮报出来，不能一声不响地继续。
    if not trade_site and not getattr(sys, "frozen", False):
        # 打包版没有自己的 site-packages（依赖都在 _MEIPASS），这不是错误
        print(
            "  ✗ 无法解析 Trade 自身的 site-packages —— Hermes 激活后可能已剥离 "
            "Trade 的依赖。请把这一行发给技术支持。"
        )

    # 激活剥掉了 Trade 的 site-packages → 补回（放末尾，让 Hermes 的依赖优先）。
    # 注意这段是**无条件**执行的：即使 hermes_bootstrap 已在 sys.modules 里、
    # 这次 import 没有任何副作用，也要确认路径在位（幂等）。
    if trade_site and trade_site not in sys.path:
        sys.path.append(trade_site)

    # 激活也用托管环境的路径覆盖了 PYTHONPATH；不补回来的话，Trade 起的子进程
    # （如走 holehe 的 OSINT Layer 1）会找不到 Trade 自己的依赖
    if trade_site:
        existing = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
        if trade_site not in existing:
            os.environ["PYTHONPATH"] = os.pathsep.join([*existing, trade_site])


def load_env_and_set_yolo():
    """加载 Hermes .env、开启 YOLO 模式，并禁用 Hermes 的懒加载重启。

    注意：pm 激活后的恢复**不在这里**做，而在 `prepare_hermes_import_paths()` ——
    它必须早于**任何** Hermes import（含子命令 doctor/osint），见其 docstring。
    """
    try:
        from hermes_cli.env_loader import load_hermes_dotenv
        from hermes_constants import get_hermes_home

        load_hermes_dotenv(hermes_home=get_hermes_home())
    except ImportError:
        # Hermes 完全缺失（未安装/环境被清）：跳过 .env 加载即可，不能抛 traceback。
        # 前面的版本检查已经决定「按未知放行」，这里再崩就自相矛盾了
        # （可用性优先；2026-11-21 实测缺失 Hermes 时启动直接崩在 import 上）。
        _logging.getLogger(__name__).warning(
            "未找到 Hermes，跳过 .env 加载（将以降级模式启动）"
        )
    os.environ["HERMES_YOLO_MODE"] = "true"

    # 禁用 Hermes 的「借用启动」：否则 `from run_agent import AIAgent` 会连带执行
    # hermes_bootstrap.py，它发现当前解释器不是 Hermes 的 store 解释器后，会把
    # server.py 重新 exec 到 Hermes 自带的 Python —— 那个解释器里没有 trade 包，
    # 于是子进程以 ModuleNotFoundError 退出，父进程 raise RelaunchExit(1)。
    # RelaunchExit 继承 SystemExit（BaseException），Trade 的 except Exception 抓不到，
    # agent 线程静默死亡，前端只会看到「Agent 未返回有效回复」（客户机实测，2026-10-08）。
    #
    # 这是上游正式的 sealed-venv 开关（Hermes tools/lazy_deps.py）。作用域仅限本进程树，
    # 不影响用户自己那个 hermes CLI；这里必须在 load_hermes_dotenv **之后**再设一次 ——
    # 该函数会用 os.environ[name] = value 覆盖，顺序反了会被用户的 .env 顶掉
    # （setup() 开头已先设过一次，覆盖子命令分发与版本检查这两个更早的窗口）。
    _disable_hermes_lazy_installs()
    _mark_trade_host()


# ── Skills 同步 ──────────────────────────────────────────────────────────


def _local_skills_sync():
    """仅做本地 hash 比对同步，不访问 GitHub。

    从项目目录（或 PyInstaller/运行时目录）复制 skills 到 Hermes，
    比对外部哈希避免重复写入。速度远快于 GitHub 下载。
    """
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        # 没有 Hermes 就没有可写入的 skills 目录：跳过而不是崩溃（降级启动）
        _logging.getLogger(__name__).warning("未找到 Hermes，跳过 skills 同步")
        return

    # 优先级：PyInstaller _MEIPASS > 运行时目录 > 开发目录
    _meipass = getattr(sys, "_MEIPASS", None)
    if _meipass:
        _project_skills = Path(_meipass) / "skills"
    else:
        _trade_home = os.environ.get("TRADE_HOME", "").strip()
        if not _trade_home:
            if os.name == "nt":
                _local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
                _trade_home = str(Path(_local) / "trade")
            else:
                _trade_home = str(Path.home() / ".trade")
        _runtime_skills = Path(_trade_home) / "foreign-trade-assistant" / "skills"
        if _runtime_skills.is_dir():
            _project_skills = _runtime_skills
        else:
            _project_root = Path(__file__).resolve().parent.parent
            _project_skills = _project_root / "skills"
    if not _project_skills.is_dir():
        return

    _hermes_skills = get_hermes_home() / "skills"
    _hermes_skills.mkdir(parents=True, exist_ok=True)

    # 停用 skill 的运行时残留要清掉（P1-13）：升级后没重装/没更新的老机器上，
    # ~/.hermes/skills/auto-smtp-email/ 会一直留到下一次安装；启动时也清一次。
    from trade.post_install.skills import _purge_blocked_skills
    from trade.skill_registry import _BLOCKED_SKILLS

    _purge_blocked_skills(_hermes_skills)

    synced = 0
    for skill_dir in sorted(_project_skills.iterdir()):
        if not skill_dir.is_dir() or not (
            skill_dir.name.startswith("b2b-") or skill_dir.name.startswith("auto-") or skill_dir.name == "chat-memory"
        ):
            continue
        if skill_dir.name in _BLOCKED_SKILLS:
            continue
        src = skill_dir / "SKILL.md"
        if not src.is_file():
            continue
        dst_dir = _hermes_skills / skill_dir.name
        dst = dst_dir / "SKILL.md"
        skill_changed = False
        src_hash = hashlib.sha256(src.read_bytes()).hexdigest()
        if not dst.is_file() or hashlib.sha256(dst.read_bytes()).hexdigest() != src_hash:
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            skill_changed = True
        # 审计 P2-28：同步 skill 下的 references/ 配套文件，保持打包态与开发态一致
        src_refs = skill_dir / "references"
        if src_refs.is_dir():
            dst_refs = dst_dir / "references"
            for ref_file in sorted(src_refs.rglob("*")):
                if not ref_file.is_file():
                    continue
                rel_ref = ref_file.relative_to(src_refs)
                dst_ref = dst_refs / rel_ref
                ref_hash = hashlib.sha256(ref_file.read_bytes()).hexdigest()
                if not dst_ref.is_file() or hashlib.sha256(dst_ref.read_bytes()).hexdigest() != ref_hash:
                    dst_ref.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ref_file, dst_ref)
                    skill_changed = True
        if skill_changed:
            synced += 1

    if synced > 0:
        # 启动同步也改了 SKILL.md → 清单必须同步更新，否则每天制造“旧清单+新文件”假报警
        try:
            from trade.post_install.skills import (
                _verify_manifest_or_warn,
                _write_skill_manifest,
            )

            _write_skill_manifest(_hermes_skills)
            _verify_manifest_or_warn(_hermes_skills)
        except Exception as e:  # noqa: BLE001 — 清单失败不影响启动
            print(f"  ⚠ skill 清单更新失败：{e}", file=sys.stderr)
        print(f"  Skills synced: {synced} updated (local)")
    else:
        print("  Skills: up-to-date")


def sync_b2b_skills():
    """启动时从本地复制 skills 到 Hermes（仅 hash 比对，不访问网络）。

    安装/升级时 install-trade-skills 已处理初始复制，
    这里做增量同步确保运行时目录变更对齐。
    后台 GitHub 同步由 app.py 在服务启动后异步触发。
    """
    _local_skills_sync()


# ── Hermes 插件同步（chat-memory） ────────────────────────────────────────

def _local_chat_memory_plugin_source() -> Path | None:
    """定位 chat-memory 插件的"源目录"（即 trade 仓库内自带的那个副本）。

    三个候选位置（按"该用谁"优先级）：
      1. PyInstaller _MEIPASS（打包后的运行目录）
      2. 运行时目录 ~/.trade/foreign-trade-assistant/hermes_chat_memory_plugin
         （upgrade 拉到本地的副本）
      3. 开发目录 <repo>/trade/hermes_chat_memory_plugin

    这与 _local_skills_sync 的源定位策略同构，照抄。
    """
    _meipass = getattr(sys, "_MEIPASS", None)
    if _meipass:
        cand = Path(_meipass) / "trade" / "hermes_chat_memory_plugin"
        if cand.is_dir():
            return cand

    _trade_home = os.environ.get("TRADE_HOME", "").strip()
    if not _trade_home:
        if os.name == "nt":
            _local = os.environ.get(
                "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
            )
            _trade_home = str(Path(_local) / "trade")
        else:
            _trade_home = str(Path.home() / ".trade")
    cand = Path(_trade_home) / "foreign-trade-assistant" / "trade" / "hermes_chat_memory_plugin"
    if cand.is_dir():
        return cand

    cand = Path(__file__).resolve().parent / "hermes_chat_memory_plugin"
    if cand.is_dir():
        return cand
    return None


def sync_chat_memory_plugin() -> None:
    """把 trade 自带的 chat-memory 插件部署到 ~/.hermes/plugins/chat-memory/。

    部署是**幂等**的：文件存在且内容一致就不写。安装脚本与每次 setup() 都调它，
    所以旧版升级时这步会自动让用户的 Hermes 看到新插件。

    副本来自 trade 仓库内的 <repo>/trade/hermes_chat_memory_plugin/（_local_chat_memory_plugin_source），
    目标位置 ~/.hermes/plugins/chat-memory/。与 _local_skills_sync 同样的"hash 比对、逐文件复制"，
    但因为是**目录级**（不是文件级），且插件要求 plugin.yaml + __init__.py + tools.py 三件同存，
    这里用"全文件 hash 集合相等"的判断避免误判。
    """
    src_root = _local_chat_memory_plugin_source()
    if src_root is None:
        # 开发环境改了 trade 的目录结构（极少见）；不抛、不影响主流程
        print("  chat-memory plugin: source not found, skipping")
        return

    # 目标位置：~/.hermes/plugins/chat-memory/
    # 路径来源与 _local_skills_sync 一致 —— 走 _get_hermes_home()（HERMES_HOME 优先）
    from trade.post_install.skills import _get_hermes_home

    _hermes_home = _get_hermes_home()
    dst_root = _hermes_home / "plugins" / "chat-memory"

    if not src_root.is_dir():
        print(f"  chat-memory plugin: source missing {src_root}, skipping")
        return

    # 收集源端的相对路径 → 内容 hash；只处理"真文件"（排除 __pycache__、.pyc 等）
    src_hashes: dict[str, str] = {}
    for p in src_root.rglob("*"):
        if p.is_file() and p.suffix not in {".pyc", ".pyo"}:
            rel = p.relative_to(src_root).as_posix()
            try:
                src_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
            except OSError:
                continue

    if not src_hashes:
        print("  chat-memory plugin: no source files, skipping")
        return

    # 收集目标端现有文件 → hash
    dst_hashes: dict[str, str] = {}
    if dst_root.is_dir():
        for p in dst_root.rglob("*"):
            if p.is_file() and p.suffix not in {".pyc", ".pyo"}:
                rel = p.relative_to(dst_root).as_posix()
                try:
                    dst_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
                except OSError:
                    continue

    if src_hashes == dst_hashes:
        print("  chat-memory plugin: up-to-date")
        return

    # 不同：整体覆盖（增量写容易漏改 .pyc / __pycache__ 等，不如整目录重写）
    if dst_root.exists():
        shutil.rmtree(dst_root)
    dst_root.mkdir(parents=True, exist_ok=True)
    copied = 0
    for rel in src_hashes:
        src_file = src_root / rel
        dst_file = dst_root / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        copied += 1
    print(f"  chat-memory plugin: deployed {copied} files to {dst_root}")


# ── 写 ~/.hermes/config.yaml：仅追加 chat-memory 到 enabled ───────────────

# 重要约束：trade 在 0.21.6+ 起以"插件形式"为 Hermes 提供 chat_memory_list 工具。
# 插件是 opt-in —— 不在 config.yaml 的 plugins.enabled 里写进去，Hermes 不会加载。
# 这函数只**追加**两个键（plugins.enabled 与 enabled_toolsets），其它键一行不碰：
# ① 用文件级 read_text/write_text（不走 hermes_cli.config.load_config，避免它的副作用
#    —— 比如它会触发迁移、覆写注释、规范化键顺序，把用户的格式搅乱）；
# ② 仅修改这两个键的**列表值**（list），不动 dict/str/int；
# ③ 已是 list 时只在末尾追加 "chat-memory"（去重）；
# ④ 不是 list → 静默 skip + log 警告（不覆盖用户改坏的数据）；
# ⑤ 用户的 plugins.disabled 包含 "chat-memory" → 跳过（disallow 总是赢）；
# ⑥ 用户**已有** "chat-memory" → 跳过（幂等）。
# 写盘前先备份 .bak —— 不是为了 rollback（fail-safe），是为了让"我刚才误改了什么"能查。

def _read_yaml_simple(path: Path) -> str:
    """只读文本返回（不做 yaml 解析 —— 避免把注释/格式/键顺序搅乱）。"""
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def _write_yaml_with_backup(path: Path, content: str) -> None:
    """写盘前在 .bak 留一份，幂等（多轮 setup 不会反复覆盖 .bak）。"""
    if path.is_file():
        bak = path.with_suffix(path.suffix + ".bak")
        # .bak 自身已存在时不重写 —— 保留最旧的一份
        if not bak.is_file():
            try:
                shutil.copy2(path, bak)
            except OSError:
                pass  # 备份失败不阻断主流程
    path.write_text(content, encoding="utf-8")


# 同一路径的损坏配置在进程内只告警一次，避免重复刷屏
_CORRUPT_CONFIG_WARNED: set[str] = set()
_BG_REVIEW_WARNED: set[str] = set()


def _warn_corrupt_config_once(config_path: Path) -> None:
    """检测到损坏的 Hermes config.yaml 时只打印一次提示并给出 .bak 路径。"""
    key = str(config_path)
    # 同一路径在当前进程已告警过则不再重复打印
    if key in _CORRUPT_CONFIG_WARNED:
        return
    _CORRUPT_CONFIG_WARNED.add(key)
    bak = config_path.with_suffix(config_path.suffix + ".bak")
    # 存在 .bak 备份时明确提示备份路径，方便用户手工恢复
    if bak.is_file():
        print(
            f"  ⚠️ Hermes config ({config_path}) 存在 YAML 语法错误，已跳过写入。"
            f"请检查修复或参考备份：{bak}"
        )
    else:
        print(
            f"  ⚠️ Hermes config ({config_path}) 存在 YAML 语法错误，已跳过写入。"
            f"备份路径（若已生成）：{bak}"
        )


def _indent_of(line: str) -> str:
    """返回一行的前导空白字符。"""
    body = line.lstrip()
    return line[: len(line) - len(body)]


def _split_yaml_key(stripped: str) -> tuple[str, str] | None:
    """若行以 `key:` 开头（非注释、非列表项），返回 (key, rest_without_comment)。"""
    # 注释行或列表项不是映射键
    if not stripped or stripped.startswith("#") or stripped.startswith("-"):
        return None
    colon = stripped.find(":")
    # 没有冒号或冒号在行首均不是合法键
    if colon <= 0:
        return None
    key = stripped[:colon].strip()
    after = stripped[colon + 1:]
    # YAML 要求冒号后为空白或行尾
    if after and after[0] not in (" ", "\t", "\r", "\n"):
        return None
    # 去掉行尾注释（简单场景：空白后跟 #）
    inline = after.strip()
    if inline.startswith("#"):
        inline = ""
    return key, inline


def _find_yaml_block(
    lines: list[str],
    start: int,
    end: int,
    key: str,
    expected_indent: int | None = None,
) -> tuple[int, int, str, str] | None:
    """在 lines[start:end] 中查找指定 key 及其子块范围。

    Returns:
        (key_line_idx, block_end_idx, indent_str, inline_val) 或 None。
    """
    for i in range(start, end):
        ln = lines[i]
        stripped = ln.lstrip()
        parsed = _split_yaml_key(stripped)
        # 非映射键行跳过
        if parsed is None:
            continue
        k, inline = parsed
        # 键名不匹配跳过
        if k != key:
            continue
        indent = _indent_of(ln)
        # 指定了缩进约束时必须精确匹配，避免误撞其他层级同名键
        if expected_indent is not None and len(indent) != expected_indent:
            continue
        # 扫描子块结束位置：遇到缩进 <= 当前键的非空非注释行（除同缩进列表项外）即结束
        block_end = end
        for j in range(i + 1, end):
            jstrip = lines[j].lstrip()
            # 空行或纯注释行不终止子块
            if not jstrip or jstrip.startswith("#"):
                continue
            jindent = _indent_of(lines[j])
            # 同缩进的 `- ` 在 YAML 中属于合法的无缩进块序列，仍属于本键子块
            if len(jindent) == len(indent) and (jstrip.startswith("- ") or jstrip.rstrip() == "-"):
                continue
            # 缩进小于或等于当前键的其他内容表示子块结束
            if len(jindent) <= len(indent):
                block_end = j
                break
        return i, block_end, indent, inline
    return None


def _ensure_trailing_newline(lines: list[str], idx: int) -> None:
    """确保 lines[idx] 以换行符结尾，避免插入新行时拼接到同一行。"""
    if 0 <= idx < len(lines) and not lines[idx].endswith("\n"):
        lines[idx] = lines[idx] + "\n"


def _patch_yaml_list(text: str, key_path: tuple[str, ...], value: str) -> str:
    """在 yaml 文本里把 key_path 路径下的 list 追加 value；**不改动其它任何内容**。

    设计原则（这是写用户 Hermes 配置的函数，安全性优先于功能）：
      - **只在值确实是 list 时追加**；值是 dict / 标量 / 形态不明 → 原样返回
        （宁可不生效，也不能破坏用户配置 —— 在 dict 后面混一个 list 会直接产出非法 yaml）；
      - 文本级追加（不重新 dump yaml）→ 保留用户的注释、键顺序、缩进风格；
      - 识别 YAML 合法的「无缩进块序列」（`- item` 与父 key 同缩进），避免重复插入；
      - 目标 key 不存在时，只在**父 key 存在且为空值**时插一行；父 key 也不存在 → 原样返回
        （由调用方决定整块追加）。

    支持的 list 形态：
        key: [a, b]           ← 行内
        key:
          - a
          - b                 ← 缩进多行
        key:
        - a
        - b                   ← 无缩进多行（PyYAML safe_dump 默认输出）
    """
    if not text or not key_path:
        return text

    lines = text.splitlines(keepends=True)
    target = key_path[-1]

    # 定位父块范围：若传入多级路径（如 ("plugins", "enabled")），限定只在父块内查找，
    # 防止误匹配到其他段里的同名键（如 auxiliary.background_review.enabled）。
    search_start, search_end = 0, len(lines)
    parent_info: tuple[int, int, str, str] | None = None
    if len(key_path) >= 2:
        parent = key_path[-2]
        parent_info = _find_yaml_block(lines, 0, len(lines), parent, expected_indent=0)
        # 父 key 不存在时原样返回（交由调用方决定是否整块追加）
        if parent_info is None:
            return text
        p_idx, p_end, _p_indent, p_inline = parent_info
        # 父 key 行内已有值（如 plugins: {...}）时不冒险改写
        if p_inline:
            return text
        search_start, search_end = p_idx + 1, p_end

    # ① 目标 key 已存在 → 按它的值形态决定
    target_info = _find_yaml_block(lines, search_start, search_end, target)
    if target_info is not None:
        i, block_end, indent, inline = target_info

        # 行内 list：key: [a, b]
        if inline.startswith("["):
            if not inline.endswith("]"):
                return text  # 跨行/畸形 → 不动
            inner = inline[1:-1].strip().rstrip(",")
            items = [x.strip().strip("'\"") for x in inner.split(",") if x.strip()] if inner else []
            # 目标值已在行内列表中 → 幂等返回
            if value in items:
                return text
            body = f"[{inner}, {value}]" if inner else f"[{value}]"
            lines[i] = f"{indent}{target}: {body}\n"
            return "".join(lines)

        # 行内标量（key: foo）→ 不是 list，不动
        if inline:
            return text

        # 多行：由第一个非空非注释子行决定形态（允许同缩进的无缩进块序列 `- item`）
        block_indent: str | None = None
        existing: list[str] = []
        last_item_end: int | None = None
        for j in range(i + 1, block_end):
            jl = lines[j]
            jstrip = jl.lstrip()
            # 跳过空行与注释行
            if not jstrip or jstrip.startswith("#"):
                continue
            child_indent = _indent_of(jl)
            is_list_item = jstrip.startswith("- ") or jstrip.rstrip() == "-"
            if block_indent is None:
                # 缩进更深但不是列表项 → 说明是 dict/嵌套结构，不动
                if not is_list_item:
                    return text
                # 允许 child_indent >= indent（兼容有缩进与无缩进块序列）
                if len(child_indent) < len(indent):
                    break
                block_indent = child_indent
            # 缩进回退到列表项缩进之前 → 列表块结束
            if len(child_indent) < len(block_indent):
                break
            # 同缩进的非列表项（如紧跟的同级键）→ 列表块结束
            if len(child_indent) == len(block_indent) and not is_list_item:
                break
            if len(child_indent) == len(block_indent) and jstrip.startswith("- "):
                raw_item = jstrip[2:].strip()
                # 去掉简单行尾注释与引号，准确做幂等去重
                if " #" in raw_item:
                    raw_item = raw_item.split(" #", 1)[0].strip()
                existing.append(raw_item.strip("'\""))
            last_item_end = j + 1

        # 已存在目标项 → 幂等返回
        if value in existing:
            return text
        # 空值（`key:` 后无任何子项）按空列表处理，使用父缩进 +2
        if block_indent is None:
            block_indent = indent + "  "
            insert_at = i + 1
        else:
            insert_at = last_item_end if last_item_end is not None else i + 1
        _ensure_trailing_newline(lines, insert_at - 1)
        lines.insert(insert_at, f"{block_indent}- {value}\n")
        return "".join(lines)

    # ② 目标 key 不存在 → 父 key 存在且为空值时在父 key 下一行插入
    if parent_info is not None:
        p_idx = parent_info[0]
        _ensure_trailing_newline(lines, p_idx)
        lines.insert(p_idx + 1, f"  {target}: [{value}]\n")
        return "".join(lines)
    return text


def _patch_yaml_nested_bool(
    text: str,
    top_key: str,
    sub_key: str,
    leaf_key: str,
    value: bool,
) -> str:
    """文本级设置三层布尔键（如 auxiliary.background_review.enabled: false），保留原注释与格式。"""
    bool_str = "true" if value else "false"
    lines = text.splitlines(keepends=True)

    top_info = _find_yaml_block(lines, 0, len(lines), top_key, expected_indent=0)
    # 顶层键不存在 → 文件末尾整块追加
    if top_info is None:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        return f"{text}{sep}{top_key}:\n  {sub_key}:\n    {leaf_key}: {bool_str}\n"

    t_idx, t_end, _t_indent, t_inline = top_info
    # 顶层键是空行内映射（如 auxiliary: {}）→ 展开为块映射
    if t_inline == "{}":
        lines[t_idx] = f"{top_key}:\n"
        lines.insert(t_idx + 1, f"  {sub_key}:\n    {leaf_key}: {bool_str}\n")
        return "".join(lines)
    # 顶层键是其他行内值（非块映射）→ 不冒险改写
    if t_inline:
        return text

    sub_info = _find_yaml_block(lines, t_idx + 1, t_end, sub_key)
    # 二级键不存在 → 在顶层键下方插入二级与三级键
    if sub_info is None:
        # 复用已有二级子键缩进（若无则默认 2 空格）
        sub_indent = "  "
        for j in range(t_idx + 1, t_end):
            jstrip = lines[j].lstrip()
            if jstrip and not jstrip.startswith("#"):
                cand = _indent_of(lines[j])
                if len(cand) > 0:
                    sub_indent = cand
                    break
        _ensure_trailing_newline(lines, t_idx)
        lines.insert(t_idx + 1, f"{sub_indent}{sub_key}:\n{sub_indent}  {leaf_key}: {bool_str}\n")
        return "".join(lines)

    s_idx, s_end, s_indent, s_inline = sub_info
    # 二级键是空行内映射（如 background_review: {}）→ 展开为块映射
    if s_inline == "{}":
        lines[s_idx] = f"{s_indent}{sub_key}:\n"
        lines.insert(s_idx + 1, f"{s_indent}  {leaf_key}: {bool_str}\n")
        return "".join(lines)
    # 二级键是其他行内值 → 不冒险改写
    if s_inline:
        return text

    leaf_info = _find_yaml_block(lines, s_idx + 1, s_end, leaf_key)
    # 三级键不存在 → 在二级键下方插入
    if leaf_info is None:
        leaf_indent = s_indent + "  "
        for j in range(s_idx + 1, s_end):
            jstrip = lines[j].lstrip()
            if jstrip and not jstrip.startswith("#"):
                cand = _indent_of(lines[j])
                if len(cand) > len(s_indent):
                    leaf_indent = cand
                    break
        _ensure_trailing_newline(lines, s_idx)
        lines.insert(s_idx + 1, f"{leaf_indent}{leaf_key}: {bool_str}\n")
        return "".join(lines)

    l_idx, _l_end, l_indent, _l_inline = leaf_info
    # 保留该行原有的行尾注释（若有）
    raw_line = lines[l_idx].rstrip("\r\n")
    comment = ""
    colon_pos = raw_line.find(":")
    if colon_pos != -1:
        after_colon = raw_line[colon_pos + 1:]
        hash_pos = after_colon.find(" #")
        if hash_pos != -1:
            comment = after_colon[hash_pos:]
    lines[l_idx] = f"{l_indent}{leaf_key}: {bool_str}{comment}\n"
    return "".join(lines)


def _patch_yaml_nested_str(
    text: str,
    top_key: str,
    sub_key: str,
    value: str,
) -> str:
    """文本级设置两层标量字符串键（如 web.search_backend: deepseek），保留原注释与格式。"""
    lines = text.splitlines(keepends=True)
    top_info = _find_yaml_block(lines, 0, len(lines), top_key, expected_indent=0)

    # 顶层键不存在 → 文件末尾整块追加
    if top_info is None:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        return f"{text}{sep}{top_key}:\n  {sub_key}: {value}\n"

    t_idx, t_end, _t_indent, t_inline = top_info
    # 顶层键是空行内映射（如 web: {}）→ 展开为块映射
    if t_inline == "{}":
        lines[t_idx] = f"{top_key}:\n"
        lines.insert(t_idx + 1, f"  {sub_key}: {value}\n")
        return "".join(lines)
    # 顶层键是其他行内值（非块映射）→ 不冒险改写
    if t_inline:
        return text

    sub_info = _find_yaml_block(lines, t_idx + 1, t_end, sub_key)
    # 二级键不存在 → 在顶层键下方插入
    if sub_info is None:
        sub_indent = "  "
        for j in range(t_idx + 1, t_end):
            jstrip = lines[j].lstrip()
            if jstrip and not jstrip.startswith("#"):
                cand = _indent_of(lines[j])
                if len(cand) > 0:
                    sub_indent = cand
                    break
        _ensure_trailing_newline(lines, t_idx)
        lines.insert(t_idx + 1, f"{sub_indent}{sub_key}: {value}\n")
        return "".join(lines)

    s_idx, _s_end, s_indent, _s_inline = sub_info
    # 保留该行原有的行尾注释（若有）
    raw_line = lines[s_idx].rstrip("\r\n")
    comment = ""
    colon_pos = raw_line.find(":")
    if colon_pos != -1:
        after_colon = raw_line[colon_pos + 1:]
        hash_pos = after_colon.find(" #")
        if hash_pos != -1:
            comment = after_colon[hash_pos:]
    lines[s_idx] = f"{s_indent}{sub_key}: {value}{comment}\n"
    return "".join(lines)


def ensure_web_search_backend_configured() -> bool:
    """`TRADE_SEARCH_BACKEND=deepseek` 时把 web.search_backend / extract_backend 显式钉成 deepseek。

    不设时不写 config.yaml，但 provider 已在 Trade 进程内注册：用户没配 Tavily 等搜索 key 时，
    Hermes 会自动选用 DeepSeek Search（按次计费）。这是 2026-11-30 Roger 确认的预期行为。
    """
    backend = os.environ.get("TRADE_SEARCH_BACKEND", "").strip().lower()
    if backend != "deepseek":
        return False

    from trade.post_install.skills import _get_hermes_home

    config_path = _get_hermes_home() / "config.yaml"
    original = _read_yaml_simple(config_path)
    if not original.strip():
        return False

    data = _try_load_yaml(original)
    if not isinstance(data, dict):
        _warn_corrupt_config_once(config_path)
        return False

    try:
        new_text = _patch_yaml_nested_str(original, "web", "search_backend", "deepseek")
        new_text = _patch_yaml_nested_str(new_text, "web", "extract_backend", "deepseek")
        if new_text == original:
            return False
        verified = _try_load_yaml(new_text)
        if not (
            isinstance(verified, dict)
            and isinstance(verified.get("web"), dict)
            and verified["web"].get("search_backend") == "deepseek"
            and verified["web"].get("extract_backend") == "deepseek"
        ):
            print("  ⚠️ failed to verify patched Hermes config for web backend, leaving it alone")
            return False
        _write_yaml_with_backup(config_path, new_text)
        return True
    except Exception as exc:
        print(f"  ⚠️ failed to configure web search backend: {exc}")
        return False


_CHAT_MEMORY_PLUGIN_KEY = "chat-memory"
# 没有配置文件时写下的最小骨架（**只**写这一个键，不碰工具集键）
_FRESH_CONFIG_SKELETON = (
    "# Written by trade-bootstrap on first install.\n"
    "# Trade only touches plugins.enabled below; everything else in this file is yours.\n"
    "plugins:\n"
    "  enabled: [chat-memory]\n"
)


def ensure_background_review_disabled() -> bool:
    """默认关闭 Hermes 的 auxiliary.background_review，避免对话结束后静默改写技能文件（U4）。

    - 显式设置环境变量 ``TRADE_ALLOW_SKILL_SELF_IMPROVE=1`` 时跳过（保留可开启能力）；
    - 文本级局部修改 ``HERMES_HOME/config.yaml`` 的 ``auxiliary.background_review.enabled``，
      保留用户注释、键顺序与缩进，绝不整份 safe_dump；
    - 写盘前用 PyYAML 校验结果合法且目标键已为 False，校验失败不写盘并告警；
    - 写盘前留 ``.bak`` 备份，损坏文件不写入，仅提示一次。

    Returns:
        实际写入修改返回 True，否则 False。
    """
    if os.environ.get("TRADE_ALLOW_SKILL_SELF_IMPROVE", "").strip().lower() in {
        "1", "true", "yes", "on",
    }:
        return False

    from trade.post_install.skills import _get_hermes_home

    config_path = _get_hermes_home() / "config.yaml"
    original = _read_yaml_simple(config_path)
    if not original.strip():
        return False

    data = _try_load_yaml(original)
    # 已有文件无法解析为 mapping（可能已损坏）→ 绝不写入，仅提示一次
    if not isinstance(data, dict):
        _warn_corrupt_config_once(config_path)
        return False

    aux = data.get("auxiliary")
    if isinstance(aux, dict):
        br = aux.get("background_review")
        if isinstance(br, dict) and br.get("enabled") is False:
            return False  # 已经显式关闭，无需改动

    try:
        new_text = _patch_yaml_nested_bool(
            original, "auxiliary", "background_review", "enabled", False
        )
        # 未产生文本变化（例如遇到不可安全改写的行内映射）→ 不写盘
        if new_text == original:
            return False
        # 写盘前二次解析校验：确保 YAML 合法且目标键确实为 False
        verified = _try_load_yaml(new_text)
        if not (
            isinstance(verified, dict)
            and isinstance(verified.get("auxiliary"), dict)
            and isinstance(verified["auxiliary"].get("background_review"), dict)
            and verified["auxiliary"]["background_review"].get("enabled") is False
        ):
            key = str(config_path)
            if key not in _BG_REVIEW_WARNED:
                _BG_REVIEW_WARNED.add(key)
                print("  ⚠️ failed to verify patched Hermes config for background_review, leaving it alone")
            return False
        _write_yaml_with_backup(config_path, new_text)
        return True
    except Exception as exc:
        print(f"  ⚠️ failed to disable auxiliary.background_review: {exc}")
        return False


def ensure_chat_memory_plugin_enabled() -> None:
    """把 chat-memory 加进 ~/.hermes/config.yaml 的 `plugins.enabled`。

    **为什么必须做**：Hermes 的插件是 **opt-in** —— `gate_manifest` 里
    `if enabled is None or not names & enabled: → 跳过`，即插件目录摆在
    `~/.hermes/plugins/` 不算数，必须在这份配置的 allow-list 里列出来（见
    `hermes_cli/plugins_discovery.py::_get_enabled_plugins` 的 docstring）。

    **为什么不管工具集键**（enabled_toolsets / default_toolsets）：启用插件工具集的键名
    取决于用户自己的 Hermes 配置写法（`default_toolsets` / `enabled_toolsets` /
    per-profile 各有不同），trade 无法可靠推断；写错只会在用户配置里留下无用段。所以
    这里只做「plugins.enabled」这一件确定的事。

    安全约束（这是写**用户的**配置，安全性优先于功能）：
      - 只动 `plugins.enabled` 一个键；其它键一行不碰；
      - 先用 PyYAML **只读**地确认值形态：是 list 或缺失才继续；是 dict/标量 → 不动；
      - `plugins.disabled` 含 chat-memory → 直接跳过（deny-list 总是赢）；
      - 文本级追加（不重新 dump yaml）→ 保留用户的注释、键顺序、缩进；
      - 写盘前二次校验 YAML 合法且 `plugins.enabled` 确含 chat-memory，校验失败不写盘；
      - 写盘前留 `.bak`（只留最旧一份，多轮调用不反复覆盖）；
      - 任何失败只打印警告 —— 写不了配置不能挡住 trade 启动（插件降级为"不生效"）。

    降级模式（Hermes 不可用）也会调它：不碰 Hermes、只写一个 yaml，与"现在能不能加载
    插件"解耦 —— 先把配置写好，等下次 Hermes 启动就生效。
    """
    from trade.post_install.skills import _get_hermes_home

    config_path = _get_hermes_home() / "config.yaml"
    original = _read_yaml_simple(config_path)

    # ── 没有配置文件 → 建最小骨架 ────────────────────────────────────────
    if not original.strip():
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            _write_yaml_with_backup(config_path, _FRESH_CONFIG_SKELETON)
            print(f"  Hermes config: created {config_path} with plugins.enabled=[chat-memory]")
        except OSError as exc:
            print(f"  ⚠️ failed to write Hermes config: {exc}")
        return

    # ── 只读地确认当前值形态（解析失败一律不动，并只告警一次）───────────────
    data = _try_load_yaml(original)
    if not isinstance(data, dict):
        _warn_corrupt_config_once(config_path)
        return
    plugins = data.get("plugins")
    if isinstance(plugins, dict):
        disabled = plugins.get("disabled")
        if isinstance(disabled, list) and _CHAT_MEMORY_PLUGIN_KEY in disabled:
            print("  Hermes config: chat-memory is in plugins.disabled, skipping")
            return
        enabled_val = plugins.get("enabled")
        if enabled_val is not None and not isinstance(enabled_val, list):
            print(
                "  Hermes config: plugins.enabled is "
                f"{type(enabled_val).__name__}, not a list — leaving it alone"
            )
            return

    # ── 文本级追加 ──────────────────────────────────────────────────────
    try:
        new_text = _patch_yaml_list(original, ("plugins", "enabled"), _CHAT_MEMORY_PLUGIN_KEY)
    except Exception as exc:  # noqa: BLE001 — 任何解析意外都只警告，不改文件
        print(f"  ⚠️ failed to patch Hermes config: {exc}")
        return

    # 配置里根本没有 plugins 段（_patch_yaml_list 会原样返回）→ 追加整块。
    # 注意判据用解析结果而不是字符串搜索：注释里的 "plugins:" 不该被当成已有段。
    if new_text == original and plugins is None:
        sep = "" if original.endswith("\n") else "\n"
        new_text = original + sep + _FRESH_CONFIG_SKELETON.split("\n", 2)[2]

    if new_text == original:
        print("  Hermes config: chat-memory already enabled, no change")
        return

    # 写盘前二次解析校验：确保新文本可被 YAML 解析且 plugins.enabled 确实是包含目标值的 list
    verified = _try_load_yaml(new_text)
    if not (
        isinstance(verified, dict)
        and isinstance(verified.get("plugins"), dict)
        and isinstance(verified["plugins"].get("enabled"), list)
        and _CHAT_MEMORY_PLUGIN_KEY in verified["plugins"]["enabled"]
    ):
        print("  ⚠️ failed to verify patched Hermes config for plugins.enabled, leaving it alone")
        return

    try:
        _write_yaml_with_backup(config_path, new_text)
        print(f"  Hermes config: enabled chat-memory in {config_path}")
    except OSError as exc:
        print(f"  ⚠️ failed to write Hermes config: {exc}")


def _try_load_yaml(text: str):
    """只读解析 yaml；失败返回 None（调用方据此放弃改动，绝不覆盖）。"""
    try:
        import yaml

        return yaml.safe_load(text)
    except Exception:  # noqa: BLE001 — 用户的 yaml 可能有任何语法问题
        return None


def _tool_guard_strict_mode() -> bool:
    """守卫是否被显式要求收紧（`TRADE_TOOL_GUARD=strict`）。默认 False。"""
    try:
        from trade.hermes_chat_memory_plugin.guardrails import strict_mode

        return strict_mode()
    except Exception:  # noqa: BLE001 — 插件未安装时按默认（关闭）处理
        return False


def verify_tool_guard_ready(announce: bool = False) -> dict:
    """检查 strict 模式的工具守卫是否真的会加载（插件已部署 + 已启用）。

    2026-10-29 起守卫**默认关闭**（`TRADE_TOOL_GUARD=strict` 才启用）：
    用户在自己电脑上操作自己的数据，不替用户设限。因此：
    - 非 strict 模式下无论插件状态如何都**不告警**（缺守卫是预期状态）；
    - strict 模式下才检查「插件已部署 + 已启用 + 宿主钩子能力已知为 True」，
      并在 `announce=True` 时把问题打到 stderr；
    - `/api/status` 始终返回事实状态（诊断用），前端不再据此弹 toast。

    旧版 Hermes 没有 register_hook 时插件会写 hooks=False；标记从未写过（None）
    视为**未知**，不算 ok —— 不能让它看起来像"已确认安全"。
    """
    if announce and not _tool_guard_strict_mode():
        # 默认关闭：守卫缺席是设计如此，不刷告警
        announce = False
    from trade.post_install.skills import _get_hermes_home

    hermes_home = _get_hermes_home()
    deployed = (hermes_home / "plugins" / "chat-memory" / "guardrails.py").is_file()

    enabled = False
    config_path = hermes_home / "config.yaml"
    try:
        data = _try_load_yaml(config_path.read_text(encoding="utf-8"))
    except OSError:
        data = None
    if isinstance(data, dict):
        plugins = data.get("plugins")
        if isinstance(plugins, dict):
            enabled_list = plugins.get("enabled")
            disabled_list = plugins.get("disabled")
            enabled = (
                isinstance(enabled_list, list)
                and _CHAT_MEMORY_PLUGIN_KEY in enabled_list
                and not (isinstance(disabled_list, list) and _CHAT_MEMORY_PLUGIN_KEY in disabled_list)
            )

    # 旧版 Hermes 的插件 ctx 没有 register_hook：插件能加载但守卫不生效，
    # 只靠"部署+启用"会误报 ok。插件每次注册时把能力写进标记文件。
    try:
        from trade.hermes_chat_memory_plugin.guardrails import recorded_hook_support

        hooks = recorded_hook_support()
    except Exception:  # noqa: BLE001 — 读不到标记就按"未知"处理
        hooks = None

    # hooks 未知（标记从未写过）不算 ok：不能让它看起来像"已确认安全"。
    ok = deployed and enabled and hooks is True
    state = {"ok": ok, "deployed": deployed, "enabled": enabled, "hooks": hooks}
    if announce and not ok:
        reasons = []
        if not deployed:
            reasons.append("插件文件未部署")
        if not enabled:
            reasons.append("~/.hermes/config.yaml 的 plugins.enabled 未启用 chat-memory")
        if hooks is False:
            reasons.append("当前 Hermes 不支持 register_hook，守卫无法挂载")
        elif hooks is None and deployed and enabled:
            reasons.append("宿主钩子状态未知（插件尚未记录）")
        # 未知 ≠ 已知坏：首次聊天后插件就会写标记，启动时不要误报“守卫未生效”
        if hooks is None and deployed and enabled:
            return state
        print(
            "  ⚠️ 工具安全守卫未生效（" + "；".join(reasons) + "）："
            "文件路径白名单、terminal 命令白名单、execute_code 拒绝当前都不起作用。"
            "请重启 Trade；若仍提示，检查 Hermes 配置里的 plugins.enabled 或升级 Hermes。",
            file=sys.stderr,
        )
    return state


def tool_guard_chat_block_reason() -> str | None:
    """聊天前的守卫门控：恒返回 None（不阻断任何聊天）。

    2026-10-29 Lau 决定：硬阻断降级为只警告，不再拦截任何聊天。
    原实现（92a53d8 / 7272c39 的 fail-closed）在守卫半配置状态（插件文件与
    plugins.enabled 对不上，或 Hermes 太旧没有 register_hook）下直接返回阻断
    文案，导致老用户更新后「完全无法聊天」且无自助出路；守卫本身在未配置的
    机器上本来就没生效，拦人只伤了可用性。

    函数签名保留（调用方 trade/api/chat.py 两处不动），恒返回 None。
    守卫本身默认关闭（`TRADE_TOOL_GUARD=strict` 才启用）；未启用时不告警、
    前端也不再弹提示（2026-10-29 用户口径：警告没用，别打扰）。
    """
    return None


def background_github_skills_sync():
    """后台 daemon 线程：启动后静默同步一次，此后每天中午 12:30 定时同步。

    失败不影响服务运行，仅记录日志。
    更新后 skill_router 的 mtime 缓存自动失效，下次请求热加载新内容，无需重启。
    """
    # 打包态坚持离线可用原则，不在后台偷偷连 GitHub 拉取文件
    from trade.packaged import is_packaged

    if is_packaged():
        return

    import datetime as _dt
    import threading
    import time as _time

    def _sync_once():
        try:
            from trade.post_install import update_skills
            update_skills(total_deadline=60.0)
        except SystemExit:
            pass  # update_skills 内部 sys.exit 转为静默返回
        except Exception as exc:
            # 静默失败，仅记录日志，不影响主服务
            import logging as _logging

            _logging.getLogger(__name__).debug("background_github_skills_sync failed: %s", exc)

    def _run():
        _time.sleep(10)  # 首次：等服务完全就绪
        _sync_once()
        # 此后：每天中午 12:30 定时同步（夜里电脑可能关机，选白天时段）
        while True:
            now = _dt.datetime.now()
            next_run = now.replace(hour=12, minute=30, second=0, microsecond=0)
            if next_run <= now:
                next_run += _dt.timedelta(days=1)
            _time.sleep((next_run - now).total_seconds())
            _sync_once()

    t = threading.Thread(target=_run, daemon=True)
    t.start()


# ── 文档解析依赖 ─────────────────────────────────────────────────────────

# PDF / 旧版 Office 解析必需。两者缺失时 Hermes 不报错，而是把 PDF 当纯文本
# 读成乱码，用户拿到的是垃圾内容；页数与扫描页检测也会退化成「未知」。
# 上游 Hermes v0.23.6 已废弃 tools.lazy_deps.ensure（现为必抛 ImportError 的旧更新器 shim），
# 因此统一由当前解释器直接 pip 安装，避免无意义的报错回退。
_REQUIRED_DOC_MODULES: tuple[tuple[str, str], ...] = (
    ("anydoc", "firecrawl-anydoc==0.2.4"),
    ("pypdfium2", "pypdfium2>=4.30.0,<6.0"),
)


def _importable(name: str) -> bool:
    """模块是否可导入（不触发网络，只做导入探测）。"""
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _document_deps_missing() -> list[tuple[str, str]]:
    """返回缺失的 (模块名, pip 规格) 列表。"""
    return [(module, spec) for module, spec in _REQUIRED_DOC_MODULES if not _importable(module)]


def _pip_install(specs: tuple[str, ...] | list[str]) -> None:
    """用当前解释器安装依赖。"""
    import subprocess
    subprocess.run(
        [sys.executable, "-m", "pip", "install", *specs],
        capture_output=True, timeout=600, check=True,
    )


def _install_document_deps() -> None:
    """强制安装缺失的文档解析依赖；失败只记录，不影响启动。"""
    missing = _document_deps_missing()
    if not missing:
        return
    pip_specs = [spec for _module, spec in missing]
    try:
        _pip_install(pip_specs)
    except Exception as exc:
        print(f"  Documents: 安装 {', '.join(pip_specs)} 失败（{exc}）—— PDF 可能无法解析")


def ensure_document_deps():
    """确保 PDF 解析依赖已安装。

    Hermes 把 anydoc 列为 core 依赖，但精简安装或旧环境可能缺失；
    pypdfium2 是页数与扫描页检测的回退路径。缺失时后台补齐，不阻塞启动。
    """
    # 打包态已内置文档解析依赖，且 sys.executable 是桌面主程序本身，绝不能跑 -m pip
    from trade.packaged import is_packaged

    if is_packaged():
        return

    missing = _document_deps_missing()
    if not missing:
        return
    names = "、".join(module for module, _ in missing)
    print(f"  Documents: 缺少 {names}（PDF 解析必需），后台安装中...")
    import threading

    def _run():
        _install_document_deps()
        if not _document_deps_missing():
            print("  Documents: 文档解析依赖已就绪")

    threading.Thread(target=_run, daemon=True).start()


# ── 一键 setup ───────────────────────────────────────────────────────────


def prepare_hermes_import_paths() -> bool:
    """把 sys.path 准备到「可以 import Hermes」，返回 Hermes 是否可用。

    供 `setup()` 与**安装脚本的自检**共用 —— 两者都必须在**任何 Hermes import 之前**调用。
    2026-10-15 干净机器实测踩到的两个坑都源于「漏调这一步」：

      1. 不调 `_adjust_sys_path()` 就 import → `No module named 'run_agent'`。
         Hermes 不再装进 Trade 的 venv（见 COMPATIBILITY.md 的「当前策略」），
         全靠这里把 checkout 插进 sys.path。
      2. 不调 `_activate_hermes_env_and_restore_trade_paths()` → Hermes 的 pm 激活会
         按目录名把 venv 的 site-packages 从 sys.path 踢掉且**不会自己恢复**，于是
         后续 `import holehe` / `sqlite_vec` 全部误报「未安装」（其实装了）。

    Returns:
        Hermes 是否可用。False 时调用方**不得** import Hermes（过旧会崩在缺依赖上）。
    """
    _disable_hermes_lazy_installs()
    # 在 Hermes 切换依赖搜索路径前加载 Trade 自己的验签后端。
    # 只导入 cryptography 顶层包不能发现 OpenSSL 动态库缺失。
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519

        from trade.license import _PUBLIC_KEY_BYTES

        ed25519.Ed25519PublicKey.from_public_bytes(_PUBLIC_KEY_BYTES)
    except Exception as exc:
        # 深层扩展加载失败会留下父包及其旧搜索路径，切换环境后必须重新解析整包。
        for name in tuple(sys.modules):
            if name == "cryptography" or name.startswith("cryptography."):
                sys.modules.pop(name, None)
        _logging.getLogger(__name__).warning("Trade 许可证验签依赖加载失败：%s", exc)
    _adjust_sys_path()
    usable = hermes_is_usable()
    # 只有明确可用才触发激活：过旧时 import Hermes 只会崩在缺依赖上
    if usable:
        _activate_hermes_env_and_restore_trade_paths()
    return usable


def setup():
    """执行 Trade 启动所需的所有引导步骤。

    调用顺序：
    0. Hermes 懒加载守卫（必须最先 —— 它只是设个环境变量，而后面每步都可能 import Hermes）
    1. 架构检查（不匹配 → 退出：Hermes 的 C 扩展根本装不上，降级也没有意义）
    2. 路径准备：sys.path + pm 激活后的恢复（见 prepare_hermes_import_paths）
    3. Hermes 共存检查（**过旧不再退出**，见下）
    4. 子命令分发（doctor/osint/… 会 import Hermes，所以必须在第 2 步之后）
    5. .env 加载 + YOLO 设置（需 Hermes）
    6. Skills 同步 / 文档依赖 / 桌面集成（失败不阻断）
    7. 端到端自检（要起 agent，需 Hermes）

    **第 1、4 步的顺序与 2026-10-15 之前相反**，这是干净机器实测逼出来的：
    子命令分发（尤其 `trade doctor`）会在自己的代码里 import Hermes，若排在路径准备
    之前，doctor 就成了「第一个 import Hermes 的人」—— pm 激活剥离 site-packages 后
    没有任何人恢复，导致 doctor 自己后面的依赖检查全部误报「未安装」。

    第 3 步为什么改成降级而不是退出：桌面端（tradewin）先起服务线程再开窗口，
    一旦在起服务前退出，用户只会看到一个空白窗口、一句解释都没有 —— 而 Trade 的
    用户群基本是电脑小白，这等于让他们以为软件坏了。改为「记录状态 + 跳过碰 Hermes
    的步骤 + 照常起服务」，界面才能显示升级面板把他们引到正确的动作上。
    """
    # 第 0 步：只设环境变量，必须先于一切可能 import Hermes 的动作
    _disable_hermes_lazy_installs()
    _mark_trade_host()

    # 第 0.5 步：就地认回旧数据目录（幂等、fail-open，打包态 exe 与终端安装均须执行）
    try:
        from trade.post_install.win_setup import resolve_and_adopt_trade_home

        resolve_and_adopt_trade_home(apply_env=True)
    except Exception:
        pass  # 随时可用 > 一切，探测失败绝不阻断启动

    # 第 1 步：架构检查在路径准备之前 —— 它不需要 Hermes，而架构不符时后面全是白跑
    if not check_native_architecture():
        sys.exit(1)

    # 第 2 步：路径准备（含 pm 激活后的恢复），必须在任何 Hermes import 之前
    prepare_hermes_import_paths()

    # 第 3 步：共存检查，**故意不退出**（理由见 docstring）
    hermes_usable = check_hermes_version()

    # 第 4 步：子命令分发。排在路径准备之后 —— doctor/osint 自己会 import Hermes
    if dispatch_subcommands():
        sys.exit(0)

    if not hermes_usable:
        # 过旧时跳过所有会 import Hermes 的步骤：load_env_and_set_yolo() 会 import
        # hermes_cli.env_loader / hermes_constants，端到端自检要起 agent —— 两者在
        # 旧 Hermes + 新 Python 下都会崩，服务就起不来了，升级面板也就无从显示。
        # 两种不可用的**用户动作完全不同**，提示必须分开，否则会把用户引到白折腾的路上
        _fix = hermes_compat_state().get("fix")
        if _fix == "rebuild_trade_venv":
            print("  ⚠️ Trade 的运行环境过旧，本次以降级模式启动：界面会给出重建步骤。")
        elif _fix == "install_hermes":
            print("  ⚠️ 未检测到 Hermes，本次以降级模式启动：界面会给出安装步骤。")
        else:
            print("  ⚠️ Hermes 不可用，本次以降级模式启动：界面会引导你升级 Hermes。")
        # 剩下这几步本意是「不碰 Hermes、照常跑以保持功能完整」，但它们**间接**仍会
        # 摸到 Hermes（例如 `_local_skills_sync` 要 `hermes_constants` 解析数据目录）。这里逐个兜住：
        # 降级模式唯一不可违反的不变量是**服务必须起得来** —— 任一可选项失败都绝不能
        # 把升级界面挡在门外，那会让用户彻底无从下手。
        for _optional_step in (sync_b2b_skills, sync_chat_memory_plugin, ensure_chat_memory_plugin_enabled, ensure_background_review_disabled, ensure_web_search_backend_configured, lambda: verify_tool_guard_ready(announce=True), ensure_document_deps, ensure_desktop_integration):
            try:
                _optional_step()
            except Exception as exc:  # noqa: BLE001 — 见上：降级模式必须走到起服务
                print(f"  ⚠️ {_optional_step.__name__} 跳过（{exc}）")
        # 只有「Hermes 过旧」才自动升级 Hermes。「Trade 运行环境过旧」时跑 hermes update
        # 毫无用处（问题在 Trade 这一侧），反而会让用户等一场没有结果的升级。
        if _fix == "upgrade_hermes":
            _start_hermes_upgrade_in_background()
        return

    load_env_and_set_yolo()
    sync_b2b_skills()
    sync_chat_memory_plugin()
    ensure_chat_memory_plugin_enabled()
    ensure_background_review_disabled()
    ensure_web_search_backend_configured()
    verify_tool_guard_ready(announce=True)
    ensure_document_deps()
    ensure_desktop_integration()
    start_doctor_if_needed()


def _start_hermes_upgrade_in_background() -> None:
    """降级模式下自动在后台升级 Hermes。

    用户明确要求「版本过低就直接帮用户升级」—— 桌面端用户看不到终端，让他们自己敲
    命令等于没做。升级本身会先查 GitHub 可达性（见 trade.hermes_upgrade）：网络不通
    绝不开始，否则失败会同时弄坏 Hermes 与 Trade。

    这里吞掉所有异常：自动升级失败不能反过来挡住服务启动，否则界面就出不来了。
    """
    try:
        from trade.hermes_upgrade import start_upgrade

        start_upgrade()
    except Exception as exc:  # noqa: BLE001 — 启动路径必须永不因升级失败而中断
        print(f"  ⚠️ 后台升级 Hermes 启动失败：{exc}")


def start_doctor_if_needed() -> None:
    """首次启动跑一次端到端自检；未通过则每次启动重试。

    为什么放在启动路径：客户的安装流程是「装 Hermes → 让 Hermes 装 Trade」，
    不会主动去调 `trade doctor` —— 只有启动这一步是必然发生的。

    为什么放后台线程而不是阻塞启动：
      - 自检要发真实请求（含一次对话回合），会拖慢启动几十秒
      - 自检失败不该妨碍 Trade 起服务（致命项的后果由 doctor 报告与安装脚本处理）
    为什么不是每次启动都跑：端到端验活要花 token 和 Tavily 配额，
    所以只在"没跑过 / 上次没过 / 配置变了"时跑（见 doctor.should_run_doctor）。
    """
    try:
        from trade.doctor import should_run_doctor

        if not should_run_doctor():
            return
    except Exception:
        return  # 判断失败就不跑，绝不因为自检影响启动

    import threading

    def _run() -> None:
        try:
            # 稍等，避免和启动阶段抢资源（skills 同步、文档依赖安装都在跑）
            time.sleep(5)
            from trade.doctor import (
                format_report,
                run_doctor,
                save_doctor_result,
            )

            print("[doctor] 首次运行自检中（会发一次真实对话与图片请求）...")
            results = run_doctor(deep=True)
            save_doctor_result(results)
            print(format_report(results))
        except Exception as e:
            # 自检自身出错绝不冒泡 —— 它只是诊断工具
            print(f"[doctor] 自检未能完成：{e}")

    threading.Thread(target=_run, name="trade-doctor", daemon=True).start()


def ensure_desktop_integration() -> None:
    """Windows：幂等地配好开机自启（隐藏窗口）与桌面快捷方式。

    为什么放在**服务启动**而不是只在安装脚本里：客户的部署流程是
    「装 Hermes → 让 Hermes 装 Trade」，**不经过 install.ps1** —— 只在脚本里配
    等于没配，用户得每次人工交代。放在这里，任何安装路径都会自动完成。

    行为约定：
      - 只在 Windows 执行（macOS/Linux 的自启由 install.sh 的 launchd/systemd 负责）
      - 幂等：已配好就跳过；检测到旧的会弹窗的任务（python.exe）会替换掉
      - 失败只打印警告，**绝不阻断启动** —— 自启是便利功能，不是运行前提
      - `TRADE_SKIP_AUTOSTART_SETUP=1` 可整体关掉（不想被改系统设置的用户）
    """
    if os.name != "nt":
        return
    # 打包态的桌面快捷方式与菜单入口由 Inno Setup 负责，不覆盖安装器创建的快捷方式
    from trade.packaged import is_packaged

    if is_packaged():
        return
    if os.environ.get("TRADE_SKIP_AUTOSTART_SETUP", "").strip() == "1":
        return

    try:
        from trade.post_install.win_setup import ensure_windows_setup, trade_dir_from_module

        for msg in ensure_windows_setup(trade_dir_from_module()):
            print(f"  {msg}")
    except Exception as e:
        # 自启配置是便利功能，失败绝不能影响 Trade 本身能不能用
        print(f"  ⚠ 桌面集成设置跳过：{e}")
