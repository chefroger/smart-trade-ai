"""
Trade AI Assistant — 一键系统更新。

update_trade() 按序执行 7 个步骤：
  1. fetch + checkout 更新分支（在运行目录拉取最新代码；拉取前钉选远端
     更新分支的 SHA，拉取后回读 HEAD 必须与之一致，否则中止并回退）
  2. install_skills()（安装新增的 b2b-* skill 目录 + 模板）
  3. update_skills()（从 GitHub 同步每个 SKILL.md 内容）
  4. pip install -e .（更新包及依赖）
  5. _sync_trade_template()（同步新增的模板文件）
  6. _ensure_auto_start()（开机自启设置幂等检查）
  7. 数据库迁移检查

用法：trade-update（或 trade update）
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

from trade.post_install.skills import (
    _get_trade_home,
    install_skills,
    update_skills,  # noqa: F401 — 保留模块级导出以兼容旧单测 monkeypatch
)


def _pip_env() -> dict:
    """pip 子进程环境：强制关闭 user-site。

    用户 `~/.config/pip/pip.conf` 里若写了 `no-user = 1`，pip 26 会把它当成
    `use_user_site="1"`（字符串真值）—— 在 venv 里做 --user 安装必报
    「Can not perform a '--user' install」，升级第 4 步直接失败并回滚。
    `--no-user` 是 pip 的隐藏 CLI 开关（优先级高于配置文件）；PIP_USER=0
    再加一道环境层保险，两者都写死，升级不再受用户 pip 配置影响。
    """
    env = dict(os.environ)
    env["PIP_USER"] = "0"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


def _run(
    cmd: list[str],
    *,
    timeout: int | float,
    step: str,
    cwd: str | Path | None = None,
    kind: str = "git",
    reraise_not_found: bool = False,
) -> subprocess.CompletedProcess:
    """统一子进程调用包装：注入非交互环境并把 TimeoutExpired/OSError 转为结构化失败。

    为什么必须统一包装：pip / git 超时抛出的 subprocess.TimeoutExpired 一旦穿透
    update_trade()，会导致代码已切到新提交却跳过回滚、依赖装到一半。
    返回码约定：124 = 超时，127 = 命令不存在，126 = 其他 OSError。
    """
    if kind == "git":
        env = {**os.environ, **_GIT_ENV}
    elif kind == "pip":
        env = _pip_env()
    else:
        env = None

    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if env is not None:
        kwargs["env"] = env

    try:
        return subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            cmd, 124, "", f"{step} 超时（{int(timeout)} 秒）"
        )
    except FileNotFoundError:
        if reraise_not_found:
            raise
        return subprocess.CompletedProcess(
            cmd, 127, "", f"{step} 命令未找到：{cmd[0] if cmd else ''}"
        )
    except OSError as exc:
        return subprocess.CompletedProcess(
            cmd, 126, "", f"{step} 执行失败：{exc}"
        )


def _trade_venv_python() -> Path | None:
    """Trade 自己的虚拟环境解释器；不存在（或不是 venv）返回 None。"""
    for base in (_get_trade_home() / "venv", Path.home() / ".trade" / "venv"):
        if not (base / "pyvenv.cfg").is_file():
            continue
        for rel in (("Scripts", "python.exe"), ("bin", "python")):
            cand = base.joinpath(*rel)
            if cand.is_file():
                return cand
    return None


def _pip_python() -> tuple[str, str | None]:
    """pip 该用哪个解释器：优先 Trade 的 venv，其次当前解释器。

    返回 (解释器路径, 给用户看的提示或 None)。

    为什么要这个：升级按钮必须在任何运行方式下都能用（可用性第一）。
    老 README 教用户用系统 Python 跑 `python server.py`，这些机器上没有
    Trade venv —— 原实现直接拒绝升级（not_in_trade_venv），用户只会看到
    「更新失败」且毫无自助出路。现在改为：有 Trade venv 就把依赖装进
    venv（不污染系统）；没有就用当前解释器继续升级，只提示、不中止。
    """
    venv_py = _trade_venv_python()
    if venv_py is not None:
        try:
            same = venv_py.resolve() == Path(sys.executable).resolve()
        except OSError:
            same = False
        if not same:
            return str(venv_py), f"依赖将安装到 Trade 的虚拟环境：{venv_py}"
        return sys.executable, None
    if sys.prefix == sys.base_prefix:
        return sys.executable, (
            "当前不在虚拟环境内，依赖会装进系统 Python（升级继续，不会中止）"
        )
    return sys.executable, None


def _pip_install_args(*args: str) -> list[str]:
    return [_pip_python()[0], "-m", "pip", "install", "--no-user", *args]

# ── 目录同步 ──────────────────────────────────────────────────────────────

def _sync_dir_rsync(src: Path, dst: Path) -> None:
    """递归同步目录 src → dst（覆盖旧文件，删除目标中多余文件）。

    不跟踪软链接，不保留权限（统一 0o644/0o755）。
    跳过 __pycache__、.DS_Store、.pyc 文件。
    """
    if not src.is_dir():
        return
    dst.mkdir(parents=True, exist_ok=True)

    _keep = set()  # 记录源目录的所有目标路径，用于后续清理
    for item in src.rglob("*"):
        # 跳过构建产物和系统文件
        if item.name in ("__pycache__", ".DS_Store") or item.name.endswith(".pyc"):
            continue
        rel = item.relative_to(src)
        target = dst / rel
        _keep.add(str(target))
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 只复制修改过的文件（mtime 比对，减少不必要的写盘）
            if not target.is_file() or item.stat().st_mtime != target.stat().st_mtime:
                shutil.copy2(item, target)

    # 删除目标中多余的文件（源目录已移除的文件在目标中也应删除）
    for item in sorted(dst.rglob("*"), reverse=True):
        if item.name in ("__pycache__", ".DS_Store"):
            continue
        if str(item) not in _keep:
            if item.is_dir() and not any(
                str(c).startswith(str(item)) for c in _keep
            ):
                shutil.rmtree(item)
            elif item.is_file():
                item.unlink()


def _sync_trade_template(template_src: Path, trade_home: Path) -> None:
    """将 .trade-template/ 中新增的模板文件同步到 Trade 运行时目录。

    仅复制新增的文件，不覆盖用户已有数据。
    同时处理 prompts/system.md 的植入逻辑（与 install_skills 行为一致）。
    """
    if not template_src.is_dir():
        return

    _dest = trade_home / ".trade-template"
    if not _dest.exists():
        # 模板目录不存在：全量复制
        shutil.copytree(template_src, _dest, dirs_exist_ok=False)
        for f in _dest.rglob("*"):
            if f.is_file() and os.name != "nt":
                f.chmod(0o644)
    else:
        # 模板目录已存在：仅复制源目录中有但目标目录中缺少的文件
        for item in template_src.rglob("*"):
            rel = item.relative_to(template_src)
            target = _dest / rel
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif item.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                if os.name != "nt":
                    target.chmod(0o644)

    # 植入初始 system prompt（仅当目标文件尚不存在时，不覆盖用户编辑的内容）
    prompts_src = template_src / "prompts" / "system.md"
    prompts_dir = trade_home / "prompts"
    prompts_dst = prompts_dir / "system.md"
    if prompts_src.is_file() and not prompts_dst.is_file():
        prompts_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(prompts_src, prompts_dst)
        if os.name != "nt":
            prompts_dst.chmod(0o644)


# ── 开机自启动 ────────────────────────────────────────────────────────────

def _auto_start_present() -> bool:
    """当前机器上是否已有 Trade 的开机自启项（用于更新时尊重用户的关闭决定）。

    近似的存在性检查即可：更新只决定「要不要重新注册」，不需要精确状态。
    任何异常都按"不存在"处理（宁可不碰自启配置）。
    """
    try:
        if os.name == "nt":
            from trade.post_install.win_setup import TASK_NAME

            r = subprocess.run(
                ["schtasks", "/query", "/tn", TASK_NAME],
                capture_output=True, timeout=15,
            )
            return r.returncode == 0
        if sys.platform == "darwin":
            return (
                Path.home() / "Library" / "LaunchAgents" / "com.trade.assistant.plist"
            ).is_file()
        if sys.platform == "linux":
            return (Path.home() / ".config" / "systemd" / "user" / "trade.service").is_file()
    except Exception:
        pass
    return False


def _ensure_auto_start(
    trade_dir: Path,
    *,
    reload_now: bool = True,
    windows: bool | None = None,
    darwin: bool | None = None,
) -> None:
    """确保 Trade 在操作系统启动时自动运行（幂等操作：已存在则跳过）。

    支持的平台：
      - Windows: Task Scheduler 登录时触发
      - macOS:   launchd plist 用户级守护进程
      - Linux:   systemd user unit
    """
    is_win = (os.name == "nt") if windows is None else windows
    is_mac = (sys.platform == "darwin") if darwin is None else darwin
    if is_win:
        _ensure_windows_auto_start(trade_dir)
    elif is_mac:
        _ensure_macos_auto_start(trade_dir, reload_now=reload_now)
    elif sys.platform == "linux":
        _ensure_linux_auto_start(trade_dir)


def _ensure_windows_auto_start(trade_dir: Path) -> None:
    """Windows: 开机自启（隐藏窗口）+ 桌面快捷方式。

    委托给 `trade.post_install.win_setup` —— 那里是唯一实现，install.ps1 和
    服务启动路径也调它。历史教训：这段逻辑曾有三份互相不一致的拷贝，其中两份
    跑 python.exe（登录必弹终端窗口），只有文档里的手动教程是对的。
    """
    from trade.post_install.win_setup import ensure_windows_setup

    for msg in ensure_windows_setup(trade_dir):
        print(f"  {msg}")


def _patch_plist_program_args(xml_text: str) -> str:
    """为老版本 plist 的 ProgramArguments 补入 --start-reason launchd（纯文本局部修补）。"""
    if "--start-reason" in xml_text:
        return xml_text
    marker = "<key>ProgramArguments</key>"
    idx = xml_text.find(marker)
    if idx == -1:
        return xml_text
    arr_end = xml_text.find("</array>", idx)
    if arr_end == -1:
        return xml_text
    reason_xml = (
        "            <string>--start-reason</string>\n"
        "            <string>launchd</string>\n"
        "        "
    )
    return xml_text[:arr_end] + reason_xml + xml_text[arr_end:]


def _write_plist_reload_pending(reason: str = "plist_log_paths") -> None:
    """记录 macOS plist 已修补但延迟重载的标记文件（<TRADE_HOME>/data/plist_reload_pending）。"""
    data_dir = _get_trade_home() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    pending_file = data_dir / "plist_reload_pending"
    payload = json.dumps(
        {"patched_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason},
        ensure_ascii=False,
    )
    tmp = data_dir / f".plist_reload_pending.{os.getpid()}.tmp"
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, pending_file)


def _launchd_label_if_running(
    label: str = "com.trade.assistant",
    *,
    darwin: bool | None = None,
) -> str:
    """判断指定 macOS launchd 任务当前是否正在运行（PID 列为数字而非 '-'）。

    与 trade.app._launchd_label_if_managed 的区别：
    后者用于服务端重启，必须确认当前进程 PID 就是被托管进程；
    终端 CLI 运行 `trade-update` 时自身绝不是被托管 PID，因此这里仅检查
    `launchctl list` 中该 label 的 PID 列是否为运行中的数字，避免误 bootout 运行中服务。
    """
    is_mac = (sys.platform == "darwin") if darwin is None else darwin
    # 非 macOS 平台不存在 launchd 任务
    if not is_mac:
        return ""
    try:
        r = subprocess.run(
            ["launchctl", "list"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        # launchctl 不可用或超时时无法确认服务未运行：保守视为可能在跑，避免误 bootout
        return label
    # launchctl list 返回非零时同理保守视为可能在跑，避免卸载运行中服务
    if r.returncode != 0:
        return label
    for line in (r.stdout or "").splitlines():
        cols = line.split("\t")
        # 沿用制表符分列、最后一列为 label 的口径
        if len(cols) >= 3 and cols[-1].strip() == label:
            pid_col = cols[0].strip()
            # PID 列非 '-' 且为纯数字即表示任务正在运行
            if pid_col and pid_col != "-" and pid_col.isdigit():
                return label
            return ""
    return ""


def _should_reload_macos_plist(
    *,
    in_service_process: bool,
    darwin: bool | None = None,
) -> bool:
    """决定升级流程是否允许立即重载 macOS plist（bootout + bootstrap）。

    服务进程内始终返回 False；CLI 路径仅在 launchd 任务未运行时允许重载。
    """
    # 服务进程内更新禁止立即重载，防止 bootout 杀死当前进程
    if in_service_process:
        return False
    # CLI 路径下检测到 launchd 任务正在运行时禁止 bootout
    if _launchd_label_if_running(darwin=darwin):
        return False
    return True


def _patch_plist_log_paths(existing: str, launchd_log: str) -> tuple[str, bool]:
    """修补 macOS launchd plist 的顶层 StandardOutPath / StandardErrorPath。

    优先用标准库 plistlib 解析顶层字典：
    1. 若两个日志键已在顶层且未误落入 EnvironmentVariables，返回 (existing, False)；
    2. 若顶层缺失，或曾被旧版 replace('</dict>', ..., 1) 误写入 EnvironmentVariables，
       则从 EnvironmentVariables 清理误放键并写入顶层字典，同时补齐 --start-reason launchd；
    3. 若 plist 非合法 XML：缺少 </dict> 时原样返回，否则用 rsplit('</dict>', 1)
       写入最外层 </dict> 之前，避免命中内层嵌套字典。
    """
    import plistlib

    try:
        parsed = plistlib.loads(existing.encode("utf-8"))
    except Exception:
        parsed = None

    # 合法 XML plist：直接操作顶层 dict，彻底避开嵌套 <dict>（如 EnvironmentVariables）
    if isinstance(parsed, dict):
        env = parsed.get("EnvironmentVariables")
        env_misplaced = isinstance(env, dict) and (
            "StandardOutPath" in env or "StandardErrorPath" in env
        )
        has_top_logs = "StandardOutPath" in parsed and "StandardErrorPath" in parsed
        # 顶层两个日志键均齐全且 EnvironmentVariables 中无误放键时无需改动
        if has_top_logs and not env_misplaced:
            return existing, False
        # 自愈：清理曾被旧版 replace(..., 1) 误塞进 EnvironmentVariables 的日志键
        if isinstance(env, dict):
            env.pop("StandardOutPath", None)
            env.pop("StandardErrorPath", None)
        # 补齐顶层日志路径（若顶层已有其一则保留原值）
        if "StandardOutPath" not in parsed:
            parsed["StandardOutPath"] = launchd_log
        if "StandardErrorPath" not in parsed:
            parsed["StandardErrorPath"] = launchd_log
        # 同步补齐 ProgramArguments 中的 --start-reason launchd
        prog_args = parsed.get("ProgramArguments")
        if isinstance(prog_args, list) and "--start-reason" not in prog_args:
            prog_args.extend(["--start-reason", "launchd"])
        return plistlib.dumps(parsed, sort_keys=False).decode("utf-8"), True

    # 非合法 XML 兜底：已含两个日志键或缺少 </dict> 时原样返回，不改文件
    if "StandardOutPath" in existing and "StandardErrorPath" in existing:
        return existing, False
    if "</dict>" not in existing:
        return existing, False
    patch_lines = []
    if "StandardOutPath" not in existing:
        patch_lines.append(
            f"        <key>StandardOutPath</key>\n        <string>{launchd_log}</string>\n"
        )
    if "StandardErrorPath" not in existing:
        patch_lines.append(
            f"        <key>StandardErrorPath</key>\n        <string>{launchd_log}</string>\n"
        )
    patched = _patch_plist_program_args(existing)
    # 从末尾切最后一个 </dict>，确保插在最外层而非内层嵌套 dict
    head, tail = patched.rsplit("</dict>", 1)
    return head + "".join(patch_lines) + "    </dict>" + tail, True


def _ensure_macos_auto_start(trade_dir: Path, *, reload_now: bool = True) -> None:
    """macOS: 创建或修补 launchd plist 用户级守护进程（Label: com.trade.assistant）。

    plist 写入 ~/Library/LaunchAgents/，login 时自动加载；必须配置 StandardOutPath /
    StandardErrorPath 到 ~/.trade/logs/trade-launchd.log，避免服务端崩溃日志丢失。
    若旧 plist 已存在但缺少这两个日志键，仅在 reload_now=True（服务未运行）时重载；
    服务运行中（reload_now=False）只原子落盘并写 plist_reload_pending 标记，绝不 bootout 自己。
    """
    home_str = os.environ.get("HOME") or str(Path.home())
    home_path = Path(home_str)
    plist_dir = home_path / "Library" / "LaunchAgents"
    plist_file = plist_dir / "com.trade.assistant.plist"
    log_dir = home_path / ".trade" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    # macOS launchd plist 始终使用 POSIX 正斜杠路径（在 Windows 跑单测时亦保持一致）
    launchd_log = (log_dir / "trade-launchd.log").as_posix()
    uid = os.getuid() if hasattr(os, "getuid") else 501

    if plist_file.is_file():
        existing = plist_file.read_text(encoding="utf-8")
        patched, changed = _patch_plist_log_paths(existing, launchd_log)
        # 顶层日志键已齐全（或损坏 plist 无法修补）时直接跳过
        if not changed:
            print("  ✓ 开机自启动任务已存在")
            return
        # 原子替换 plist 文件
        tmp_plist = plist_dir / f".com.trade.assistant.{os.getpid()}.plist.tmp"
        tmp_plist.write_text(patched, encoding="utf-8")
        os.replace(tmp_plist, plist_file)
        if reload_now:
            subprocess.run(
                ["launchctl", "bootout", f"gui/{uid}/com.trade.assistant"],
                capture_output=True, timeout=30,
            )
            subprocess.run(
                ["launchctl", "bootstrap", f"gui/{uid}", str(plist_file)],
                capture_output=True, timeout=30,
            )
            print("  ✓ 已为旧版开机自启 plist 补齐日志路径")
        else:
            _write_plist_reload_pending("plist_log_paths")
            print("  ✓ 已为开机自启补齐日志路径（下次登录后生效）")
        return

    # trade 命令路径（优先 ~/.local/bin/trade，其次 PATH 中的 trade）
    trade_bin = home_str + "/.local/bin/trade"
    plist_content = textwrap.dedent(f"""\
    <?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
    <plist version="1.0">
    <dict>
        <key>Label</key>
        <string>com.trade.assistant</string>
        <key>ProgramArguments</key>
        <array>
            <string>{trade_bin}</string>
            <string>--no-browser</string>
            <string>--start-reason</string>
            <string>launchd</string>
        </array>
        <key>StandardOutPath</key>
        <string>{launchd_log}</string>
        <key>StandardErrorPath</key>
        <string>{launchd_log}</string>
        <key>RunAtLoad</key>
        <true/>
        <key>KeepAlive</key>
        <true/>
    </dict>
    </plist>""")

    plist_dir.mkdir(parents=True, exist_ok=True)
    plist_file.write_text(plist_content, encoding="utf-8")
    # bootstrap 加载到当前用户的 GUI session
    subprocess.run(
        ["launchctl", "bootstrap", f"gui/{uid}", str(plist_file)],
        capture_output=True, timeout=30,
    )
    print("  ✓ 已设置开机自启动")


def _ensure_linux_auto_start(trade_dir: Path) -> None:
    """Linux: 创建 systemd user unit → daemon-reload → enable → start。"""
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_file = unit_dir / "trade.service"
    if unit_file.is_file():
        print("  ✓ 开机自启动任务已存在")
        return

    py_exe = sys.executable
    server_py = str(trade_dir / "server.py")
    unit_content = textwrap.dedent(f"""\
    [Unit]
    Description=Smart Trade AI
    After=network.target

    [Service]
    Type=simple
    ExecStart={py_exe} {server_py} --no-browser
    Restart=on-failure
    RestartSec=10

    [Install]
    WantedBy=default.target
    """)

    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_file.write_text(unit_content, encoding="utf-8")
    subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        capture_output=True, timeout=30,
    )
    subprocess.run(
        ["systemctl", "--user", "enable", "trade.service"],
        capture_output=True, timeout=30,
    )
    subprocess.run(
        ["systemctl", "--user", "start", "trade.service"],
        capture_output=True, timeout=30,
    )
    print("  ✓ 已设置开机自启动")


# ── Windows「正在运行的 exe 被占用」识别 ─────────────────────────────────

def _looks_like_exe_lock(err: str) -> bool:
    """判断 pip 失败是不是「正在运行的 exe 被占用」。

    2026-10-30 Windows 客户机实测（铁证）：Trade 由 venv\\Scripts\\trade.exe
    （pip 生成的 console script）启动，而升级第 4 步的 `pip install -e .` 要重写
    同一个 trade.exe —— **Windows 不允许替换正在运行的 exe**（WinError 32）。
    pip 的退路（先改名成 .deleteme）同样失败，于是 updater 判致命 → 回滚代码 →
    界面只显示「升级失败」，而真实原因在界面上完全看不到。

    判据要**同时**满足两个条件，避免误报：
      1. 文本里有 Windows 的「占用」特征（WinError 32 / being used by another
         process / 另一个程序正在使用此文件）；
      2. 文本里提到了 .exe（pip 重写 console script 时会带上 'trade.exe.deleteme'）。
    """
    low = err.lower()
    if ".exe" not in low:
        return False
    markers = (
        "winerror 32",
        "being used by another process",
        "另一个程序正在使用此文件",
        "resource temporarily unavailable",
    )
    return any(m in low for m in markers)


def _install_trade_package(trade_dir: Path, emit, warnings: list[str]) -> str | None:
    """editable 重装 Trade 自身（pip install -e . --no-deps）。

    返回 None = 成功；返回字符串 = 致命错误（调用方要中止升级并回滚代码）。

    「正在运行的 exe 被占用」在 Windows 上是升级按钮的经典死结：
    pip 要重写的 trade.exe 正被本服务占着（WinError 32）。但它**不是致命错误**：
    Trade 是 editable 安装，代码已由 Step 1 的 git pull 更新到位，版本号读的是
    源码里的 pyproject.toml（trade/app.py:_pyproject_path），跟 pip 重装无关。
    跳过的只是 console script 的重写 —— 而我们正在把启动方式从 trade.exe 迁到
    python.exe + server.py（见 win_setup.resolve_trade_command）。所以这里降级为
    警告，**升级照常算成功**（可用性高于一切）。
    """
    result = _run(
        _pip_install_args("-e", str(trade_dir), "--no-deps"),
        timeout=600,
        step="Step 3 pip install -e .",
        kind="pip",
    )
    if result.returncode == 0:
        emit("  ✓ Package updated")
        return None
    err = result.stderr.strip()
    if _looks_like_exe_lock(err):
        hint = _exe_lock_hint(trade_dir)
        emit("  ⚠ pip install -e . 因文件被占用而跳过（不影响本次升级生效）")
        emit(f"  💡 {hint}")
        warnings.append(hint)
        return None
    emit(f"  ❌ pip install failed: {err}")
    return err


def _exe_lock_hint(trade_dir: Path) -> str:
    """给出「占用」场景下用户**能照做**的下一步（而不是一句「升级失败」）。

    这次升级**不会因此失败**（editable 安装下代码已通过 git pull 生效，
    版本号读的是源码里的 pyproject.toml）——跳过的只是 console script 的重写。
    根治办法是让 Trade 不再由 trade.exe 启动：开机自启与桌面快捷方式在本次升级
    里已改成 `python.exe + server.py`，**重启一次**即可生效。
    """
    py = Path(sys.executable)
    server_py = trade_dir / "server.py"
    return (
        "Trade 正由 trade.exe 启动，Windows 不允许替换正在运行的可执行文件，"
        "所以本次升级跳过了「重写 console script」这一步（不影响代码与版本号生效）。"
        "请**重启一次 Trade** —— 重启后开机自启与桌面快捷方式会改用 "
        f'"{py}" "{server_py}" 启动，之后升级就不会再撞这个问题。'
    )


# ── 可选依赖（best-effort）───────────────────────────────────────────────

# 客户语义检索默认关闭（opt-in），升级链路不再默认安装 sqlite-vec。
# 需要时用户显式开启：pip install sqlite-vec + TRADE_SEMANTIC=on
# （见 docs/EXEMPTIONS.md）。保留空元组是为了让 _install_optional_deps
# 的结构不变，未来有真正默认安装的可选依赖时直接加回来。
#
# 每项是 (import 名, pip 规格, 展示名, 超时秒数)。
_OPTIONAL_DEPS = ()


def _install_optional_deps(emit, warnings: list[str]) -> None:
    """装可选依赖；已装则跳过，任何失败只记警告，绝不阻断升级。

    emit 由调用方传入（update_trade() 里的闭包，同时 print + 记 messages）——
    本函数是模块级的，拿不到那个闭包。
    """
    for module_name, spec, label, timeout in _OPTIONAL_DEPS:
        # 已装就跳过（不重复下载）
        if importlib.util.find_spec(module_name) is not None:
            continue
        emit(f"→ Step 4b: 可选依赖（{label}）...")
        try:
            result = subprocess.run(
                _pip_install_args(spec),
                capture_output=True, text=True, timeout=timeout, env=_pip_env(),
            )
        except Exception as e:  # 超时/环境异常都不该拖垮升级
            emit(f"  ⚠ {label} 安装跳过：{e}")
            warnings.append(f"optional dep {label} skipped: {e}")
            continue
        if result.returncode == 0:
            emit(f"  ✓ {label} 已安装")
        else:
            emit(f"  ⚠ {label} 安装失败：相关能力自动降级（其余功能不受影响）")
            warnings.append(f"optional dep {label} failed to install")


# ── 一键更新主函数 ────────────────────────────────────────────────────────

def _interpreter_note() -> str | None:
    """升级环境提示（**不中止升级**）：pip 会装到哪、可能有什么后果。

    2026-10-29：原 `_refuse_reason_for_interpreter()` 会直接中止升级
    （`not_in_trade_venv`）—— 老 README 教用户用系统 Python 跑 Trade，这些
    机器永远升不了级，用户只看到「更新失败」。可用性第一：改为提示 + 继续，
    pip 解释器由 `_pip_python()` 选择（有 Trade venv 就装进 venv）。
    """
    _, hint = _pip_python()
    return hint


def _git_head(trade_dir: Path) -> str | None:
    """读取检出当前的 HEAD sha；目录不存在 / 非 git 仓库 / 无 git 时返回 None。"""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(trade_dir), capture_output=True, text=True, timeout=30,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return None
    sha = r.stdout.strip()
    return sha if r.returncode == 0 and len(sha) >= 7 else None


#: git 子进程的固定环境：禁止任何交互提示。
#: 私有仓库/凭证过期时，`git` 会在后台服务里静等账号密码，界面永远停在"更新中"。
# _GIT_ENV 已在模块顶部定义，此处复用同一配置

# 更新跟随的分支（2026-11-20 决定）：main 开发，stable 只在验证后快进。
# 环境变量可覆盖，用于回滚到 main 或临时测试其它分支。
_UPDATE_BRANCH = (os.environ.get("TRADE_UPDATE_BRANCH", "stable").strip() or "stable")


def _explain_git_error(stderr: str, stdout: str = "") -> str:
    """把 git 的报错翻成**能照做**的中文提示（而不是笼统的「检查网络」）。

    2026-11-02 客户机实测：界面只显示「无法解析远端更新分支的最新提交，请检查网络
    或代理后重试」，但真实原因可能是 git 没走代理、credential 过期、origin 配置
    丢了 —— 三种情况的解法完全不同，笼统提示等于没有提示。
    """
    text = (stderr or stdout or "").strip()
    low = text.lower()

    if "could not resolve host" in low or "failed to connect" in low or \
            "connection timed out" in low or "network is unreachable" in low or \
            "connection refused" in low or "unable to access" in low:
        return (
            "连不上 GitHub（" + _first_line(text) + "）。"
            "若浏览器能打开 GitHub，请在当前终端设置 $env:HTTPS_PROXY / export https_proxy，"
            "或执行 git -c http.proxy=http://127.0.0.1:<代理端口> fetch"
        )
    if "authentication failed" in low or "could not read username" in low or \
            "permission denied" in low or "invalid username or password" in low:
        return "GitHub 认证失败（凭证过期或无权限）：到 Git 凭据管理器里删除旧凭据后重试。"
    if "does not appear to be a git repository" in low or "no such remote" in low or \
            "not a git repository" in low:
        return (
            "安装目录的 git 配置异常（origin 不存在或指向错误）："
            "在安装目录执行 git remote -v 检查。"
        )
    return f"git 读取远端失败：{_first_line(text)}"


def _first_line(text: str) -> str:
    """取报错里第一行有效内容（UI 上只放得下一行）。"""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:160]
    return "无输出"


def _remote_main_sha_diagnose(remote: str, cwd: Path) -> tuple[str | None, str]:
    """解析远端更新分支（默认 stable）的 SHA；返回 (sha, 失败原因)。

    函数名带 main 是历史遗留（2026-11-20 起更新改跟 stable），调用方与测试
    依赖这个名字，故不改名。

    sha 为 None 时，第二个值是给用户看的可读原因（调用方直接展示）。
    """
    try:
        r = subprocess.run(
            ["git", "ls-remote", remote, f"refs/heads/{_UPDATE_BRANCH}"],
            cwd=str(cwd), capture_output=True, text=True, timeout=60,
            env={**os.environ, **_GIT_ENV},
        )
    except FileNotFoundError:
        return None, "未找到 git 命令 —— 请先安装 Git（winget install Git.Git）后重开 Trade。"
    except subprocess.TimeoutExpired:
        return None, (
            "读取远端超时（60 秒）。网络能连但太慢时，请在当前终端设置 "
            "$env:HTTPS_PROXY / export https_proxy，"
            "或执行 git -c http.proxy=http://127.0.0.1:<代理端口> fetch"
        )
    except OSError as e:
        return None, f"无法运行 git：{e}"
    except subprocess.SubprocessError as e:
        return None, f"git 执行失败：{e}"

    if r.returncode != 0:
        return None, _explain_git_error(r.stderr, r.stdout)

    parts = r.stdout.split()
    sha = parts[0].strip().lower() if parts else ""
    if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        return None, "远端返回的提交号无效（可能是仓库地址指向了非 git 页面）。"
    return sha, ""


def _remote_main_sha_from(remote: str, cwd: Path) -> str | None:
    """解析 `remote` 的更新分支当前提交 SHA；解析失败返回 None。"""
    sha, _reason = _remote_main_sha_diagnose(remote, cwd)
    return sha


def _remote_main_sha(trade_dir: Path) -> str | None:
    """解析 origin 更新分支当前的提交 SHA，用于把本次更新钉死在这个提交上。

    为什么先查远端：`git fetch origin <branch>` 拉的是"命令执行那一刻"的分支头，
    若拉取过程中远端被推了新提交，装进来的就未必是用户点更新时那个版本。
    先记下 SHA、拉取后再回读 HEAD 比对，不一致就中止 —— 宁可让用户重试，
    也不要把一个未经确认的提交装进本机。
    """
    return _remote_main_sha_from("origin", trade_dir)


def _remote_main_sha_ex(trade_dir: Path) -> tuple[str | None, str]:
    """同 `_remote_main_sha`，但失败时返回可读原因（用于界面提示）。"""
    return _remote_main_sha_diagnose("origin", trade_dir)


def _normalize_sha(value: str | None) -> str | None:
    """接受 40 位十六进制提交 SHA；非法返回 None（防参数注入）。"""
    if not isinstance(value, str):
        return None
    sha = value.strip().lower()
    if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        return None
    return sha


def preview_update_target() -> dict:
    """前端确认框用：返回本次更新将要钉选的远端更新分支短 SHA。"""
    trade_dir = _get_trade_home() / "foreign-trade-assistant"
    if not trade_dir.is_dir():
        return {"ok": False, "error": "安装目录不存在，无法检查更新目标。"}
    sha, reason = _remote_main_sha_ex(trade_dir)
    if not sha:
        return {"ok": False, "error": f"无法解析远端 {_UPDATE_BRANCH} 的最新提交：{reason}"}
    return {"ok": True, "sha": sha, "short": sha[:8]}


def _pending_update_path() -> Path:
    return _get_trade_home() / "data" / "pending_update.json"


def _record_pending_update(
    pre_update_sha: str | None, target_sha: str | None, version: str,
) -> None:
    """记下"已更新、待重启"的现场，供重启 watchdog 回退使用。

    只有真正换了代码（有旧提交 + 目标提交）才写；首次安装没有可回退点。
    """
    if not pre_update_sha or not target_sha:
        return
    try:
        path = _pending_update_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "pre_update_sha": pre_update_sha,
                    "target_sha": target_sha,
                    "version": version,
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
    except OSError as e:
        print(f"  ⚠ 无法记录待重启更新现场（{e}）；重启将跳过自动回退。", file=sys.stderr)


def _verify_pinned_head(
    trade_dir: Path, target_sha: str, emit, errors: list[str],
) -> bool:
    """回读 HEAD，确认它正是本次钉选的提交；不一致记错误并返回 False。"""
    got = _git_head(trade_dir)
    if got == target_sha:
        emit(f"  ✓ 已停在钉选提交 {target_sha[:8]}")
        return True
    got_short = (got or "unknown")[:8]
    emit(f"  ❌ HEAD 与钉选提交不一致：期望 {target_sha[:8]}，实际 {got_short}")
    errors.append(f"pinned head mismatch: expected {target_sha[:8]}, got {got_short}")
    return False


def _git_process_running_in(repo: Path, *, windows: bool | None = None) -> bool:
    """检查当前是否有活跃的 git 进程正在操作指定仓库目录（支持注入 windows=）。"""
    is_win = (os.name == "nt") if windows is None else bool(windows)
    git_names = {"git.exe", "git"} if is_win else {"git"}
    try:
        target = str(repo.resolve()).lower() if is_win else str(repo.resolve())
    except OSError:
        target = str(repo).lower() if is_win else str(repo)

    try:
        import psutil
    except ImportError:
        return False

    for proc in psutil.process_iter(["name", "cwd", "cmdline"]):
        try:
            info = proc.info or {}
            name = (info.get("name") or "").lower()
            if name not in git_names:
                continue
            cwd = info.get("cwd") or ""
            if cwd:
                norm_cwd = cwd.lower() if is_win else cwd
                if norm_cwd == target or norm_cwd.startswith(target + os.sep):
                    return True
            cmdline = info.get("cmdline") or []
            joined = " ".join(str(a) for a in cmdline)
            if is_win:
                joined = joined.lower()
            if target in joined:
                return True
        except Exception:  # noqa: BLE001 — 进程退出或无权限读取时安全跳过
            continue
    return False


def _handle_stale_git_index_lock(
    trade_dir: Path,
    emit,
    *,
    windows: bool | None = None,
    stale_seconds: float = 120.0,
) -> str | None:
    """检查并处理残留的 `.git/index.lock`。

    仅当同时满足「无活跃 git 进程在操作本仓库」且「锁文件超过 stale_seconds 未更新」
    时才清理并记日志；否则返回错误信息中止升级，避免破坏正在进行的 git 操作。
    """
    lock_file = trade_dir / ".git" / "index.lock"
    if not lock_file.exists():
        return None

    if _git_process_running_in(trade_dir, windows=windows):
        return "检测到正在运行的 git 进程占用 .git/index.lock，请等待其完成或关闭相关终端后重试。"

    try:
        age = time.time() - lock_file.stat().st_mtime
    except OSError:
        return None

    if age < stale_seconds:
        return (
            "检测到刚创建的 .git/index.lock（2 分钟内），可能有其他正在运行的 git 进程，"
            "请稍候重试。"
        )

    try:
        lock_file.unlink(missing_ok=True)
        emit(f"  🧹 已清理残留的过期 .git/index.lock（空闲 {int(age)} 秒，无活跃 git 进程）")
        return None
    except OSError as exc:
        return f"无法清理残留的 .git/index.lock：{exc}"


def _set_branch_upstream(trade_dir: Path) -> None:
    """将本地更新分支的 upstream 指到 origin/<分支>（仅写本仓库 .git/config，失败忽略）。"""
    _run(
        [
            "git",
            "branch",
            f"--set-upstream-to=origin/{_UPDATE_BRANCH}",
            _UPDATE_BRANCH,
        ],
        cwd=trade_dir,
        timeout=30,
        step="Step 1 set upstream",
        kind="git",
    )


def _sync_to_update_branch(trade_dir: Path, target_sha: str) -> subprocess.CompletedProcess:
    """把本地检出切到更新分支并钉在 target_sha 上。

    为什么不用 `git pull origin <branch>`：老用户的仓库还停在 main，pull 会把
    更新分支合进 main 且从此不再快进。`fetch` + `checkout -B` 能一次性完成
    「切换分支 + 对齐到确认过的提交」（2026-11-20 起更新跟随 stable）。
    """
    fetch = _run(
        ["git", "fetch", "origin", _UPDATE_BRANCH],
        cwd=trade_dir,
        timeout=120,
        step="Step 1 git fetch",
        kind="git",
        reraise_not_found=True,
    )
    # 拉取失败原样返回，交给调用方走现有的 stash/重试流程（超时 124 直接致命失败）
    if fetch.returncode != 0:
        return fetch
    # fetch 成功后再把本地分支对齐到钉选提交（checkout 失败同样交给调用方）
    res = _run(
        ["git", "checkout", "-B", _UPDATE_BRANCH, target_sha],
        cwd=trade_dir,
        timeout=120,
        step="Step 1 git checkout",
        kind="git",
        reraise_not_found=True,
    )
    if res.returncode == 0:
        _set_branch_upstream(trade_dir)
    return res


def _prune_failed_migration_copies(backups_dir: Path, keep: int = 3) -> None:
    """只保留最近 `keep` 份 `*-failed-migration.db` 现场副本。

    每次迁移失败都会另存一份；不清理会无限累积（审计 P1-10 残留）。
    清理失败只忽略 —— 留盘比中断恢复安全。
    """
    try:
        olds = sorted(
            backups_dir.glob("trade-*-failed-migration.db"), reverse=True,
        )
        for stale in olds[keep:]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass


def _restore_db_after_failed_migration(
    backup_path: Path, db_path: Path, emit, warnings: list[str],
) -> bool:
    """数据库迁移失败后，把库恢复到升级前的快照。

    为什么不能只回滚代码：Step 7 的迁移可能已经改了表结构（ALTER TABLE 不可逆），
    旧代码面对半迁移的库仍可能起不来。升级前那份备份本来就是为了这一刻。

    恢复前先把"迁移失败后的库"另存一份（`*-failed-migration.db`）—— 它可能已经是
    半迁移状态，但仍是排查迁移 bug 的唯一现场，不能直接覆盖掉。
    """
    import sqlite3

    if backup_path is None or not backup_path.is_file():
        warnings.append("no pre-upgrade db backup to restore")
        return False

    stamp = time.strftime("%Y%m%d-%H%M%S")
    failed_copy = backup_path.parent / f"trade-{stamp}-failed-migration.db"
    try:
        from trade.post_install.backup import snapshot_db

        snapshot_db(db_path, failed_copy)
        emit(f"  ℹ️ 迁移失败的库已另存：{failed_copy.name}")
        _prune_failed_migration_copies(backup_path.parent)
    except Exception as e:
        # 现场拷贝失败不阻断恢复：备份本身还在
        warnings.append(f"failed-migration snapshot skipped: {e}")

    try:
        # 用 SQLite 在线备份 API 写回，而不是 shutil.copy2：服务仍在运行，
        # 直接覆盖文件会与 WAL / 活跃连接打架。
        src = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(str(db_path), timeout=30)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except Exception as e:
        emit(f"  ❌ 恢复数据库备份失败：{e}")
        emit(f"  💡 请手动用备份覆盖数据库：{backup_path}")
        warnings.append(f"db restore after failed migration failed: {e}")
        return False

    emit(f"  ↩ 数据库已恢复到升级前备份（{backup_path.name}）")
    return True


def _format_manual_rollback_hint(
    trade_dir: Path,
    target_sha: str,
    *,
    windows: bool | None = None,
) -> str:
    """生成回滚失败后用户可照做的恢复命令（分 Windows / macOS 两套，不含全局配置）。"""
    is_win = (os.name == "nt") if windows is None else bool(windows)
    short_sha = target_sha[:8]
    if is_win:
        return (
            "手动恢复步骤（Windows PowerShell）：\n"
            '  cd "$env:LOCALAPPDATA\\trade\\foreign-trade-assistant"\n'
            "  git stash push --include-untracked -m manual-restore\n"
            f"  git checkout -B {_UPDATE_BRANCH} {short_sha}"
        )
    return (
        "手动恢复步骤（macOS / Linux 终端）：\n"
        f"  cd {trade_dir}\n"
        "  git stash push --include-untracked -m manual-restore\n"
        f"  git checkout -B {_UPDATE_BRANCH} {short_sha}"
    )


def _rollback_checkout(
    trade_dir: Path,
    target_sha: str,
    emit,
    warnings: list[str],
    *,
    windows: bool | None = None,
) -> bool:
    """把检出回退到升级前的提交，返回是否成功。

    回滚前先执行 `git stash push --include-untracked` 安全收起本地改动（避免
    `reset --keep` 因未提交改动报错而让 HEAD 停在新提交），随后尝试 `reset --keep`
    并在失败时再试 `checkout -B <分支> <旧提交>`。回滚成功后不自动 pop，而是明确
    告诉用户改动保存在哪条 stash 以及如何取回。
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stash_label = f"trade-rollback-{stamp}"
    stashed_name = ""

    # 1) 回滚前先安全收起本地改动（含未跟踪文件），避免覆盖或导致回滚中止
    stash_res = _run(
        ["git", "stash", "push", "--include-untracked", "-m", stash_label],
        cwd=trade_dir,
        timeout=60,
        step="rollback git stash",
        kind="git",
    )
    stash_out = ((stash_res.stdout or "") + "\n" + (stash_res.stderr or "")).strip()
    if stash_res.returncode == 0 and "No local changes to save" not in stash_out:
        stashed_name = stash_label
        emit(f"  💾 回滚前已暂存本地改动：{stashed_name}")

    # 2) 先尝试 reset --keep；失败或 HEAD 未对齐时再尝试 checkout -B
    r = _run(
        ["git", "reset", "--keep", target_sha],
        cwd=trade_dir,
        timeout=120,
        step="rollback git reset --keep",
        kind="git",
    )
    now_head = _git_head(trade_dir) if r.returncode == 0 else None
    if r.returncode != 0 or now_head is None or not now_head.startswith(target_sha[:8]):
        r2 = _run(
            ["git", "checkout", "-B", _UPDATE_BRANCH, target_sha],
            cwd=trade_dir,
            timeout=120,
            step="rollback git checkout -B",
            kind="git",
        )
        if r2.returncode == 0:
            now_head = _git_head(trade_dir)
        else:
            r = r2

    if now_head is None or not now_head.startswith(target_sha[:8]):
        detail = (r.stderr or r.stdout or "").strip()[:200]
        msg = f"rollback to {target_sha[:8]} failed: {detail or f'HEAD={now_head}'}"
        emit(f"  ❌ 回退未生效：{detail or f'HEAD 仍停在 {now_head}'}")
        emit(_format_manual_rollback_hint(trade_dir, target_sha, windows=windows))
        warnings.append(msg)
        return False

    emit(f"  ↩ 已回退代码到升级前版本（{target_sha[:8]}），继续用旧版本运行。")
    if stashed_name:
        emit(f"  💡 你的本地改动已保存在 {stashed_name}，可按需执行：git stash pop")

    # 回退代码后重新同步本地技能，保持「代码版本 ↔ 技能版本」自洽；失败只记警告。
    try:
        install_skills()
    except (SystemExit, Exception) as e:
        warnings.append(f"skills resync after rollback failed: {e}")
    return True


# ==== 升级期间保护本机已激活的许可证 ====

def _snapshot_license(trade_home: Path) -> Path | None:
    """原样备份已签名许可证，不经过会补写试用锚点的运行时读取流程。"""
    source = trade_home / "data" / "license.json"
    # 未激活安装没有付费签名需要迁移。
    if not source.is_file():
        return None
    raw = source.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError):
        # 原文件已损坏时不覆盖上次备份，也不阻止安装修复版本。
        return None
    # 无签名的试用或空记录保持原来的升级行为。
    if not isinstance(data, dict) or not data.get("activated") or not data.get("signature"):
        return None
    directory = trade_home / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = directory / "license-before-upgrade.json"
    # 临时文件默认仅所有者可读写，原子替换避免中途失败截断旧备份。
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
        out.write(raw)
    os.replace(out.name, snapshot)
    return snapshot


def _probe_upgrade_license(trade_dir: Path, license_path: Path) -> int:
    """独立解释器验证原签名，避免复用升级进程已加载的旧加密库和公钥。"""
    # 不向命令行、环境变量和日志传递许可证内容，只读文件并用原绑定验签。
    script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from trade import bootstrap
bootstrap.prepare_hermes_import_paths()
from trade import license as lic
try:
    from cryptography.hazmat.primitives.asymmetric import ed25519
    ed25519.Ed25519PublicKey.from_public_bytes(lic._PUBLIC_KEY_BYTES)
except (ImportError, OSError):
    sys.exit(20)
data = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))
binding = lic._binding_id(data)
sys.exit(0 if binding and lic._verify_license_for(data, binding) else 21)
"""
    return _run(
        [_pip_python()[0], "-I", "-c", script, str(trade_dir), str(license_path)],
        timeout=20, step="license verification", kind="python",
    ).returncode


def _check_upgrade_license(trade_dir: Path, previous: int, *, warn=None) -> bool:
    """升级后复验，专用虚拟环境缺少可加载后端时仅尝试修复一次。"""
    current = trade_dir.parent / "data" / "license.json"
    # 复验当前磁盘原件，避免快照尚在但安装过程误删或覆盖授权却通过。
    result = _probe_upgrade_license(trade_dir, current)
    # 仅修复本应用管理的解释器，不在系统 Python 或 Hermes 环境中重装依赖。
    if result == 20 and Path(_pip_python()[0]) == _trade_venv_python():
        repair = _run(
            _pip_install_args("--force-reinstall", "--only-binary=:all:", "--no-deps", "cryptography>=42,<52"),
            timeout=180, step="repair license verification dependency", kind="pip",
        )
        # 修复是否有效必须由新进程真实验签确认。
        if repair.returncode == 0:
            result = _probe_upgrade_license(trade_dir, current)
    if result == 0:  # 新版已能验证原签名
        return True
    if previous == 0:  # 升级前验签成功、升级后失败，必须回滚
        return False
    # 旧版异常可能被新版识别为无效签名，允许安装修复版本，权限仍由运行时验签判定。
    message = f"升级前后许可证验签均失败（退出码 {previous} → {result}），继续安装。授权尚未验证，请在升级后检查授权状态。"
    logging.getLogger(__name__).warning(message)
    if warn is not None:  # 升级进度和最终报告均须可见
        warn(message)
    return True


def update_trade(
    target_sha_request: str | None = None,
    *,
    on_message=None,
    in_service_process: bool = False,
) -> dict:
    """一键更新 Foreign Trade Assistant 系统。

    `target_sha_request`：前端预览接口返回、用户确认过的目标提交。
    提供时更新钉在**这一个**提交上（不再临场重取更新分支），保证"确认框显示的
    SHA = 实际安装的 SHA"。

    返回结构化结果: {"ok": bool, "version": str, "target_sha": str,
                     "errors": list[str], "messages": list[str]}

    7 步更新流程（全部在 ~/.trade/foreign-trade-assistant/ 中执行，不依赖开发目录）：
      1. git fetch + checkout / git clone
      2. install_skills()
      3. update_skills()
      4. pip install -e .
      5. template sync
      6. auto-start check
      7. database migration
    """
    trade_home = _get_trade_home()
    trade_dir = trade_home / "foreign-trade-assistant"
    # errors = 致命失败（git / pip / 数据库），必须阻止重启
    # warnings = 非致命失败（skills / 模板 / 开机自启），记录并上报但继续重启
    errors: list[str] = []
    warnings: list[str] = []
    messages: list[str] = []
    new_version = ""
    pre_update_db_backup: Path | None = None

    # 前端确认过的目标提交（可选）。非法值直接拒绝，不进入任何 git 操作。
    requested_sha = _normalize_sha(target_sha_request) if target_sha_request else None
    if target_sha_request and not requested_sha:
        return {
            "ok": False, "version": "", "target_sha": "",
            "error": "目标提交 SHA 格式非法（需要 40 位十六进制）。",
            "errors": ["invalid target_sha"], "warnings": [], "messages": [],
        }

    def _emit(msg: str) -> None:
        """同时 print、记录到 messages，并在提供回调时实时推送进度。"""
        print(msg)
        messages.append(msg)
        if on_message is not None:
            try:
                on_message(msg)
            except Exception:  # noqa: BLE001 — 进度回调失败不得中断升级
                pass

    # ── Step 0: 架构检测 ─────────────────────────────────────────────────
    from trade.bootstrap import check_native_architecture
    if not check_native_architecture():
        _emit("  ✗ 升级已中止：架构不匹配，继续升级会导致 Hermes 不可用。")
        return {
            "ok": False,
            "version": "",
            "errors": ["architecture_mismatch"],
            "warnings": warnings,
            "messages": messages,
        }

    # ── Step 0b: 解释器提示（只提示，不中止）───────────────────────────────
    # 可用性第一：无论用户是 venv 还是系统 Python 跑的 Trade，升级都必须能进行。
    _note = _interpreter_note()
    if _note:
        _emit(f"  ℹ️ {_note}")
        warnings.append(_note)

    # ── Step 0c: 升级前数据库备份 ──────────────────────────────────────────
    # 为什么必须在 Step 1 之前：数据库迁移不可逆，一旦迁移失败或新版本行为有变，
    # 没有开工前的快照就无法回到"能跑"的状态。备份失败必须**中止升级** ——
    # 在没有可回退备份的情况下换代码 + 迁移 schema，比"升级失败"严重得多。
    try:
        from trade.post_install.backup import backup_db_before_upgrade

        license_snapshot = _snapshot_license(trade_home)
        previous_license = _probe_upgrade_license(trade_dir, license_snapshot) if license_snapshot else None
        pre_update_db_backup = backup_db_before_upgrade(
            trade_home / "data" / "trade.db",
            trade_home / "backups",
        )
        if pre_update_db_backup:
            _emit(f"  ✓ 升级前数据库备份：{pre_update_db_backup.name}")
        else:
            _emit("  ℹ️ 尚无数据库（首次安装），跳过备份")
    except Exception as e:
        _emit(f"  ❌ 升级前备份失败，已中止升级：{e}")
        errors.append(f"pre-upgrade backup failed: {e}")
        return {
            "ok": False, "version": "", "error": f"升级前备份失败：{e}",
            "errors": errors, "warnings": warnings, "messages": messages,
        }

    # 升级前的提交：Step 1 之后任何致命失败都要回退到这里（见 _rollback_checkout）。
    # clone 场景没有旧提交 —— 目录本身不存在，失败时无事可回退。
    pre_update_sha = _git_head(trade_dir) if trade_dir.is_dir() else None

    def _rollback_if_possible(reason: str) -> None:
        """致命失败后回退源码（有旧提交时）；回滚失败只记警告，不掩盖原始错误。"""
        if not pre_update_sha:
            return
        if _rollback_checkout(trade_dir, pre_update_sha, _emit, warnings):
            warnings.append(f"checkout rolled back after {reason}")

    # ── Step 1: git fetch + checkout / clone ───────────────────────────────
    # 本次更新钉选的提交（clone 也在 clone 后 checkout 到同一个 SHA）
    target_sha: str | None = None
    _REPO_URL = "https://github.com/chefroger/smart-trade-ai.git"
    if not trade_dir.is_dir():
        _emit("→ Step 1/6: git clone (install directory not found) ...")
        _emit(f"  Target: {trade_dir}")
        trade_dir.parent.mkdir(parents=True, exist_ok=True)
        # 首次安装同样钉选：clone 拿到的是 clone 那一刻的分支头，先记下 SHA
        target_sha, why = _remote_main_sha_diagnose(_REPO_URL, trade_dir.parent)
        if not target_sha:
            _emit(f"  ❌ 无法解析远端 {_UPDATE_BRANCH} 的最新提交：{why}，已中止安装。")
            # 内部标记保留 main 字样：既有失败识别与测试依赖它
            errors.append(f"cannot resolve remote main commit: {why}")
            return {
                "ok": False, "version": "",
                "error": f"无法解析远端 {_UPDATE_BRANCH} 的最新提交：{why}",
                "errors": errors, "warnings": warnings, "messages": messages,
            }
        _emit(f"  ℹ️ 本次安装钉选提交：{target_sha[:8]}")
        try:
            clone_result = _run(
                ["git", "clone", _REPO_URL, str(trade_dir)],
                timeout=300,
                step="Step 1 git clone",
                kind="git",
                reraise_not_found=True,
            )
        except FileNotFoundError:
            _emit("  ❌ git 命令未找到，请先安装 Git for Windows 并重启终端")
            errors.append("git not found")
            return {"ok": False, "version": "", "error": "Git 未安装或不在 PATH 中，请先安装 Git for Windows", "errors": errors, "warnings": warnings, "messages": messages}
        if clone_result.returncode != 0:
            err = clone_result.stderr.strip()
            _emit(f"  ❌ git clone failed: {err}")
            errors.append(f"git clone failed: {err}")
            return {"ok": False, "version": "", "error": err, "errors": errors, "warnings": warnings, "messages": messages}
        # 把本地更新分支指到钉选提交（clone 期间远端可能被推进）；之后回读校验
        pinned = _run(
            ["git", "checkout", "-B", _UPDATE_BRANCH, target_sha],
            cwd=trade_dir,
            timeout=120,
            step="Step 1 git checkout",
            kind="git",
        )
        if pinned.returncode != 0:
            err = (pinned.stderr or pinned.stdout).strip()
            _emit(f"  ❌ 无法检出钉选提交 {target_sha[:8]}：{err[:200]}")
            errors.append(f"checkout pinned clone failed: {err[:200]}")
            _emit("  💡 已删除不完整的安装目录，请重试。")
            shutil.rmtree(trade_dir, ignore_errors=True)
            return {"ok": False, "version": "", "error": err[:200], "errors": errors, "warnings": warnings, "messages": messages}
        if not _verify_pinned_head(trade_dir, target_sha, _emit, errors):
            shutil.rmtree(trade_dir, ignore_errors=True)
            return {
                "ok": False, "version": "",
                "error": f"clone 后 HEAD 与钉选提交不一致（期望 {target_sha[:8]}），已删除不完整目录。",
                "errors": errors, "warnings": warnings, "messages": messages,
            }
        _set_branch_upstream(trade_dir)
        _emit(f"  ✓ Repository cloned to {trade_dir}")
    else:
        _emit(f"→ Step 1/6: git fetch + checkout ({_UPDATE_BRANCH}) ...")
        # 清理上次异常中断残留的过期 .git/index.lock；若有活跃 git 进程则中止
        lock_err = _handle_stale_git_index_lock(trade_dir, _emit)
        if lock_err:
            _emit(f"  ❌ {lock_err}")
            errors.append(lock_err)
            return {
                "ok": False, "version": "", "error": lock_err,
                "errors": errors, "warnings": warnings, "messages": messages,
            }
        # 目标提交：前端确认过就用它（显示即所用）；否则临场取更新分支当前头。
        if requested_sha:
            target_sha = requested_sha
            _emit(f"  ℹ️ 本次更新钉选提交（用户确认）：{target_sha[:8]}")
        else:
            target_sha, why = _remote_main_sha_ex(trade_dir)
            if not target_sha:
                _emit(f"  ❌ 无法解析远端 {_UPDATE_BRANCH} 的最新提交：{why}，已中止升级。")
                # 内部标记保留 main 字样：既有失败识别与测试依赖它
                errors.append(f"cannot resolve remote main commit: {why}")
                return {
                    "ok": False, "version": "",
                    "error": f"无法解析远端 {_UPDATE_BRANCH} 的最新提交：{why}",
                    "errors": errors, "warnings": warnings, "messages": messages,
                }
            _emit(f"  ℹ️ 本次更新钉选提交：{target_sha[:8]}")
        try:
            result = _sync_to_update_branch(trade_dir, target_sha)
        except FileNotFoundError:
            _emit("  ❌ git 命令未找到，请先安装 Git for Windows 并重启终端")
            errors.append("git not found")
            return {"ok": False, "version": "", "error": "Git 未安装或不在 PATH 中，请先安装 Git for Windows", "errors": errors, "warnings": warnings, "messages": messages}
        if result.returncode != 0:
            err_text = result.stderr.strip()
            # 超时（124）直接致命中止并回滚，不再无意义地 stash 重试
            if result.returncode == 124:
                _emit(f"  ❌ {err_text}")
                errors.append(err_text)
                _rollback_if_possible(err_text)
                return {
                    "ok": False, "version": "", "error": err_text,
                    "errors": errors, "warnings": warnings, "messages": messages,
                }
            _emit(f"  ⚠ git 同步失败: {err_text}")
            _emit("  💡 尝试自动 stash 后重试...")
            before_list = _run(
                ["git", "stash", "list"], cwd=trade_dir,
                timeout=15, step="Step 1 git stash list (before)", kind="git",
            )
            before_count = len([ln for ln in (before_list.stdout or "").splitlines() if ln.strip()])
            stash_label = f"trade-update-{time.strftime('%Y%m%d-%H%M%S')}"
            stash = _run(
                ["git", "stash", "push", "--include-untracked", "-m", stash_label],
                cwd=trade_dir,
                timeout=30, step="Step 1 git stash", kind="git",
            )
            if stash.returncode == 0:
                stash_out = ((stash.stdout or "") + "\n" + (stash.stderr or "")).strip()
                after_list = _run(
                    ["git", "stash", "list"], cwd=trade_dir,
                    timeout=15, step="Step 1 git stash list (after)", kind="git",
                )
                after_count = len([ln for ln in (after_list.stdout or "").splitlines() if ln.strip()])
                # 真实 git 无改动时会输出 "No local changes to save" 且条数不变；
                # 兼容旧单测 mock（stdout/list 皆为空时按确实 stash 处理）
                if "No local changes to save" in stash_out:
                    did_stash = False
                elif after_count > before_count:
                    did_stash = True
                elif stash_out == "" and before_count == 0 and after_count == 0:
                    did_stash = True
                else:
                    did_stash = False

                # stash 成功后重试同一套「fetch + checkout」同步
                sync_retry = _sync_to_update_branch(trade_dir, target_sha)
                if sync_retry.returncode == 0:
                    _emit(f"  ✓ 已同步到 {_UPDATE_BRANCH}@{target_sha[:8]}（stash 后重试）")
                    if did_stash:
                        pop = _run(
                            ["git", "stash", "pop"], cwd=trade_dir,
                            timeout=30, step="Step 1 git stash pop", kind="git",
                        )
                        # stash pop 冲突：index 进入 unmerged 状态，后续 reset --keep 必然
                        # fatal。必须立即中止，并把代码恢复到升级前（改动仍在 stash 里，
                        # 用户手动 pop 可取回），不能让仓库停在「冲突 + 新代码」的混合态。
                        if pop.returncode != 0:
                            _emit(f"  ⚠ git stash pop 冲突：{pop.stderr.strip()}")
                            if pre_update_sha:
                                # 统一走 _rollback_checkout（先 stash -u 再回退），避免 reset --hard 误删未跟踪文件
                                _rollback_checkout(trade_dir, pre_update_sha, _emit, warnings)
                            else:
                                # 没有可回退点（读不到 HEAD）：仓库可能停在 UU 冲突态
                                _emit(
                                    "  ⚠ 没有升级前的提交可回退，仓库可能停在冲突状态；"
                                    f"请先 cd {trade_dir} && git status 查看后再处理。"
                                )
                            _emit(f"  ⚠ 你的本地改动仍在 git stash（{stash_label}）中（未丢失）")
                            _emit(
                                f"  💡 恢复方式：cd {trade_dir} && git status && git stash pop"
                            )
                            errors.append("git stash pop conflicted; update aborted")
                            warnings.append("local changes remain stashed (git stash pop conflicted)")
                            return {
                                "ok": False, "version": "",
                                "error": "本地改动与升级内容冲突，升级已中止；改动仍在 git stash 中。",
                                "errors": errors, "warnings": warnings, "messages": messages,
                            }
                else:
                    err2 = sync_retry.stderr.strip() or err_text
                    _emit(f"  ❌ git 同步失败（stash 后）: {err2}")
                    if did_stash:
                        # 只有确实存入了 stash 才提示用户去 pop，避免空 stash 误导
                        _emit(f"  ⚠ 你的本地改动已被暂存到 git stash（{stash_label}，未自动恢复）")
                        _emit(f"  💡 恢复方式：cd {trade_dir} && git stash pop")
                        warnings.append(
                            f"local changes were stashed ({stash_label}) and not restored (run: git stash pop)"
                        )
                    errors.append(f"git pull failed: {err2}")
                    return {"ok": False, "version": "", "error": err2, "errors": errors,
                            "warnings": warnings, "messages": messages}
            else:
                err_s = stash.stderr.strip()
                _emit(f"  ❌ git stash also failed: {err_s}")
                errors.append(f"git stash failed: {err_s}")
                return {"ok": False, "version": "", "error": err_s, "errors": errors, "warnings": warnings, "messages": messages}
        else:
            # checkout 不会给 pull 那种 "Already up-to-date" 输出，直接报同步结果
            _emit(f"  ✓ 已同步到 {_UPDATE_BRANCH}@{target_sha[:8]}")

        # 用户确认过的固定提交：拉取后钉回该提交（拉取期间远端可能已前进）。
        if requested_sha:
            anc = _run(
                ["git", "merge-base", "--is-ancestor", target_sha, "FETCH_HEAD"],
                cwd=trade_dir, timeout=60,
                step="Step 1 git merge-base", kind="git",
            )
            if anc.returncode != 0:
                # 内部标记保留 main 字样：既有失败识别与测试依赖它
                _rollback_if_possible("target sha not on main")
                _emit(f"  ❌ 目标提交 {target_sha[:8]} 不在远端 {_UPDATE_BRANCH} 上，已中止。")
                errors.append("target sha not on main")
                return {
                    "ok": False, "version": "", "target_sha": target_sha,
                    "error": f"目标提交不在 {_UPDATE_BRANCH} 分支上，请重新检查更新后重试。",
                    "errors": errors, "warnings": warnings, "messages": messages,
                }
            pin = _run(
                ["git", "reset", "--keep", target_sha],
                cwd=trade_dir, timeout=120,
                step="Step 1 git reset --keep", kind="git",
            )
            if pin.returncode != 0:
                detail = (pin.stderr or pin.stdout).strip()[:200]
                _rollback_if_possible("cannot pin requested sha")
                _emit(f"  ❌ 无法钉到确认的提交 {target_sha[:8]}：{detail}")
                errors.append(f"cannot pin requested sha: {detail}")
                return {
                    "ok": False, "version": "", "target_sha": target_sha,
                    "error": f"无法切换到确认的版本：{detail}",
                    "errors": errors, "warnings": warnings, "messages": messages,
                }
            _emit(f"  ✓ 已钉到确认的提交 {target_sha[:8]}")

        # 回读 HEAD：只认钉选的那个提交。不一致说明拉取过程中远端被推进
        # （或工作区有异常），此时装进来的不是用户确认过的版本 —— 回退并中止。
        if not _verify_pinned_head(trade_dir, target_sha, _emit, errors):
            _rollback_if_possible("remote main moved during update")
            return {
                "ok": False, "version": "",
                "error": f"更新期间远端 {_UPDATE_BRANCH} 发生变化（期望 {target_sha[:8]}），请重试。",
                "errors": errors, "warnings": warnings, "messages": messages,
            }

    # ── 读取更新后的版本号并写入 version.txt ─────────────────────────────
    try:
        import tomllib as _toml_v
    except ImportError:
        import tomli as _toml_v
    try:
        pyproject = trade_dir / "pyproject.toml"
        # 显式 utf-8：Windows 默认 cp1252，pyproject.toml 含中文注释会读失败
        data = _toml_v.loads(pyproject.read_text(encoding="utf-8"))
        new_version = data.get("project", {}).get("version", "")
        _emit(f"  ℹ️  Target version: v{new_version}")
    except Exception:
        pass

    # ── Step 2: 从本次检出安装技能（纯本地复制，不联网） ────────────────────
    # 升级不再调用远程 update_skills()：Step 1 已经检出目标提交对应的 skills/，
    # 本地安装即可保证代码与技能版本一致，且避免慢网逐个下载 44 个 SKILL.md 拖垮升级。
    _emit("→ Step 2/6: 从本次检出安装技能 ...")
    try:
        install_skills()
        _emit("  ✓ Skills installed")
    # 必须同时捕 SystemExit 与 Exception（两者**没有**继承关系）：
    #   - SystemExit：install_skills 内部会 sys.exit()
    #   - Exception：文件复制（shutil.copy2/copytree）遇到目录只读、磁盘满、
    #     杀软占用时会抛 OSError/PermissionError
    # 只捕前者会让后者穿透，而这一步被明确定义为「非致命」。穿透的后果是
    # 半升级状态：代码已 git pull 到新版、依赖没装、服务不重启、UI 只有一个 500。
    except (SystemExit, Exception) as e:
        msg = f"install_skills failed: {e}"
        _emit(f"  ⚠ {msg}（非致命，继续升级）")
        warnings.append(msg)

    # ── Step 3: pip install ───────────────────────────────────────────────
    # 与 install.sh Step 3 保持一致：先按 requirements.txt 装依赖，再用
    # --no-deps 装 Trade 自身。不能不带 --no-deps——Hermes 的 setup.py 已
    # 明确拒绝通过 pip 构建（直接抛 RuntimeError），它由安装脚本单独
    # editable 安装；让 pip 去解析这个依赖会让整次升级失败。
    _emit("→ Step 3/6: pip install ...")
    req_file = trade_dir / "requirements.txt"
    if req_file.is_file():
        result = _run(
            _pip_install_args("-r", str(req_file)),
            timeout=600,
            step="Step 3 pip install -r requirements.txt",
            kind="pip",
        )
        if result.returncode != 0:
            err = result.stderr.strip()
            _emit(f"  ❌ 依赖安装失败: {err}")
            errors.append(f"pip install -r requirements.txt failed: {err[:200]}")
            _rollback_if_possible("pip install -r requirements.txt failed")
            return {"ok": False, "version": "", "error": err[:200], "errors": errors, "warnings": warnings, "messages": messages}
    pkg_err = _install_trade_package(trade_dir, _emit, warnings)
    if pkg_err is not None:
        errors.append(f"pip install failed: {pkg_err[:200]}")
        _rollback_if_possible("pip install -e . failed")
        return {"ok": False, "version": "", "error": pkg_err[:200], "errors": errors, "warnings": warnings, "messages": messages}

    # ── Step 4b: 可选依赖（best-effort，失败只警告）────────────────────────
    _install_optional_deps(_emit, warnings)

    # 必须在迁移和自动重启之前确认新版仍能读取原授权，不调用激活或改写原文件。
    def _warn_license(message: str) -> None:
        """将原有验签故障记入升级警告和实时进度。"""
        warnings.append(message)
        _emit(f"  ⚠ {message}")

    if previous_license is not None and not _check_upgrade_license(trade_dir, previous_license, warn=_warn_license):
        msg = "新版许可证验签失败，已停止升级。请检查 Trade 加密依赖，保留原许可证。"
        _emit(f"  ❌ {msg}")
        errors.append(msg)
        _rollback_if_possible("license verification failed")
        return {"ok": False, "version": "", "error": msg, "errors": errors, "warnings": warnings, "messages": messages}

    # ── Step 5: template sync ─────────────────────────────────────────────
    _emit("→ Step 4/6: template sync ...")
    try:
        template_src = trade_dir / ".trade-template"
        trade_home = _get_trade_home()
        trade_home.mkdir(parents=True, exist_ok=True)
        _sync_trade_template(template_src, trade_home)
        _emit("  ✓ Templates synced")
    except Exception as e:
        _emit(f"  ⚠ Template sync failed: {e}")
        warnings.append(f"template sync failed: {e}")

    # ── Step 6: auto-start ────────────────────────────────────────────────
    # 尊重用户的关闭决定：已有自启项才重新注册；用户手动关掉的，更新不能
    # 又替他打开（审计 P2-20）。首次安装（clone，pre_update_sha=None）照常注册。
    _emit("→ Step 5/6: auto-start check ...")
    try:
        if pre_update_sha is None or _auto_start_present():
            reload_now = _should_reload_macos_plist(in_service_process=in_service_process)
            _ensure_auto_start(trade_dir, reload_now=reload_now)
            _emit("  ✓ Auto-start OK")
        else:
            _emit("  ℹ️ 开机自启已被你关闭，更新不会重新打开（如需启用请手动设置）")
    except Exception as e:
        _emit(f"  ⚠ Auto-start setup failed: {e}")
        warnings.append(f"auto-start setup failed: {e}")

    # ── Step 7: database ──────────────────────────────────────────────────
    _emit("→ Step 6/6: database check ...")
    try:
        from trade.database import init_db
        db_path = init_db()
        _emit(f"  ✓ Database OK ({db_path})")
    except Exception as e:
        _emit(f"  ❌ Database check failed: {e}")
        errors.append(f"Database check failed: {e}")
        # 迁移失败可能已经改了表结构（ALTER TABLE 不可逆）：光回滚代码不够，
        # 把库也恢复到升级前的快照（Step 0c 的备份就是为这一刻留的）。
        if pre_update_db_backup is not None:
            if not _restore_db_after_failed_migration(
                pre_update_db_backup, trade_home / "data" / "trade.db",
                _emit, warnings,
            ):
                _emit(f"  ⚠ 数据库未能自动恢复，备份仍在：{pre_update_db_backup}")
        # DB 迁移失败同样回退源码：新代码 + 未迁移完的库，重启只会更糟
        _rollback_if_possible("database check failed")
        return {"ok": False, "version": "", "error": str(e), "errors": errors, "warnings": warnings, "messages": messages}

    # ── 结果 ──────────────────────────────────────────────────────────────
    # errors 只装致命失败（git pull/clone、pip install、数据库），
    # 非致命失败（skills、模板同步、开机自启）走 warnings，不影响重启
    has_critical_errors = bool(errors)
    ok = not has_critical_errors

    # 注意：这里**不再**写 version.txt。
    # version.txt 的语义是「正在运行的代码版本」，由 trade.app 在进程启动时写入。
    # 若在此处提前写入目标版本，重启前的窗口里 UI 会显示新版本号，
    # 一旦重启失败（或本次 ok=False）就成了「假升级成功」。

    if ok:
        # 记录"已更新待重启"现场：重启 watchdog 探活失败时回退到这里。
        _record_pending_update(pre_update_sha, target_sha, new_version)
        # 更新不再自动重启：用户看到结果后自己点重启（P1-10 的安全替代）
        if warnings:
            _emit(
                f"\n✅ Trade update complete（{len(warnings)} 项警告）. "
                "Restart Trade manually to apply."
            )
        else:
            _emit("\n✅ Trade update complete. Restart Trade manually to apply.")
    else:
        _emit("\n⚠️  Update completed with errors. No restart scheduled.")
    return {"ok": ok, "version": new_version, "target_sha": target_sha or "",
            "errors": errors, "warnings": warnings, "messages": messages}


def cli_update_trade(target_sha_request: str | None = None) -> int:
    """CLI `trade-update` 入口：与界面后台升级共用同一把跨进程锁。

    拿不到锁时打印持锁方 PID 与开始时间并以退出码 1 退出；升级失败时返回退出码 1。
    """
    from trade.post_install.update_job import acquire_update_lock, release_update_lock

    ok_lock, holder = acquire_update_lock(source="cli")
    if not ok_lock:
        h_pid = (holder or {}).get("pid", "?")
        h_at = (holder or {}).get("started_at", "?")
        h_src = (holder or {}).get("source", "unknown")
        print(
            f"❌ 已有升级正在进行（来源={h_src}，PID={h_pid}，开始时间={h_at}），"
            "请等待其完成后再运行 trade-update。",
            file=sys.stderr,
        )
        raise SystemExit(1)

    try:
        res = update_trade(target_sha_request)
    finally:
        release_update_lock()

    if not res.get("ok"):
        raise SystemExit(1)
    return 0
