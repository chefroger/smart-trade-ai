"""
Trade AI Assistant — 系统数据备份与还原。

备份范围：
  - ~/.trade/data/trade.db（SQLite 数据库）
  - ~/.trade/companies/{slug}/（公司数据目录）
  - ~/.trade/prompts/（系统提示词文件）
  - ~/.hermes/memories/（Hermes 记忆文件）
  - ~/.hermes/skills/b2b-*/（B2B skill 定义）

输出格式：tar.gz 压缩包，文件名格式 trade-backup-YYYY-MM-DD-HHMM.tar.gz
"""

from __future__ import annotations

import shutil
import subprocess as _sp
import sys
import tarfile
import tempfile
from datetime import datetime as _real_datetime
from pathlib import Path

from trade.post_install.skills import _get_hermes_home, _get_trade_home

# ── 数据库一致性快照 ──────────────────────────────────────────────────────

def snapshot_db(db_path: Path, dest: Path) -> None:
    """生成 SQLite 的一致性快照（含 WAL 中已提交但未回写的事务）。

    为什么不能 `shutil.copy2(trade.db)`：数据库跑在 WAL 模式（database.py:47），
    近期已提交的事务可能还只在 `-wal` 文件里 —— 只拷主库会静默丢掉这些改动。
    这里用 sqlite3 官方的在线备份 API（Connection.backup）：它自己在源库上加锁、
    把 WAL 内容一起快照，不依赖文件系统拷贝的时序。只读打开源库，不改动它。
    """
    import sqlite3

    dest.parent.mkdir(parents=True, exist_ok=True)
    # 先 checkpoint 一次，缩短后续备份窗口（失败不阻断：backup() 本身仍然一致）
    # 注意：sqlite3 连接的 with 语句只提交事务、**不关闭连接** —— 显式 close，
    # 否则句柄泄漏，Windows 上会锁住 trade.db（实测：restore 测试清理临时目录
    # 时报 WinError 32）。
    try:
        _ck = sqlite3.connect(str(db_path))
        try:
            _ck.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            _ck.close()
    except sqlite3.Error:
        pass

    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def backup_db_before_upgrade(db_path: Path, backups_dir: Path, keep: int = 5) -> Path | None:
    """升级前自动备份数据库；返回备份路径（数据库不存在时返回 None）。

    只保留最近 `keep` 份 `*-before-upgrade.db`，防止无限增长。
    备份失败会抛异常 —— 由调用方决定是否中止升级（宁可中止，也不要在没有
    可回退备份的情况下做 schema 迁移）。
    """
    if not db_path.is_file():
        return None

    stamp = _real_datetime.now().strftime("%Y%m%d-%H%M%S")
    backups_dir.mkdir(parents=True, exist_ok=True)
    dest = backups_dir / f"trade-{stamp}-before-upgrade.db"
    snapshot_db(db_path, dest)

    try:
        olds = sorted(backups_dir.glob("trade-*-before-upgrade.db"), reverse=True)
        for stale in olds[keep:]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass  # 清理失败不影响本次备份
    return dest


# ── 系统备份 ──────────────────────────────────────────────────────────────

def backup_trade(output_dir: str | None = None) -> str:
    """备份 Trade 系统数据为 tar.gz 压缩包。

    备份内容：
      - SQLite 数据库（仅有该文件即是最小可恢复备份）
      - 公司数据目录（companies/）
      - 系统提示词（prompts/）
      - Hermes 记忆文件（.md / .json / .txt）
      - B2B skill 定义（SKILL.md）

    Args:
        output_dir: 输出目录（默认桌面）

    Returns:
        生成的 tar.gz 文件绝对路径
    """
    import datetime

    if output_dir is None:
        # 未指定输出目录时默认使用桌面。
        # 用 workdir._get_desktop_path()（Windows 走 SHGetFolderPathW 拿真实桌面）——
        # 自己猜 ~/Desktop 在 OneDrive 重定向桌面的机器上会把备份落到
        # `C:\Users\x\`（一个用户根本不会去看的地方），而界面提示的是"已保存到桌面"。
        from trade.company.workdir import _get_desktop_path

        desktop = _get_desktop_path()
        output_dir = str(desktop if desktop.is_dir() else Path.home())

    timestamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M")
    filename = f"trade-backup-{timestamp}.tar.gz"
    out_path = Path(output_dir) / filename

    trade_home = _get_trade_home()
    hermes_home = _get_hermes_home()

    # 收集需要打包的文件路径列表
    sources: list[tuple[Path, str]] = []  # (绝对路径, tar 内的 arcname)

    # 1) SQLite 数据库：最关键的备份目标
    #    必须走一致性快照而不是直接拷贝 —— 见 snapshot_db 的说明（WAL / -wal 丢事务）
    db_path = trade_home / "data" / "trade.db"
    tmp_dir: Path | None = None
    if db_path.is_file():
        try:
            tmp_dir = Path(tempfile.mkdtemp(prefix="trade-backup-db-"))
            snap = tmp_dir / "trade.db"
            snapshot_db(db_path, snap)
            sources.append((snap, ".trade/data/trade.db"))
        except Exception as e:
            # 快照失败 → 绝不回退到"拷主库"（那正是会丢 WAL 事务的错误做法）
            print(f"[backup] ERROR: 数据库快照失败，已中止备份：{e}", file=sys.stderr)
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            sys.exit(1)

    # 2) 公司数据目录：递归收集所有文件
    companies_dir = trade_home / "companies"
    if companies_dir.is_dir():
        for company_dir in companies_dir.iterdir():
            if company_dir.is_dir():
                for f in company_dir.rglob("*"):
                    if f.is_file():
                        rel = str(f.relative_to(trade_home))
                        sources.append((f, f".trade/{rel}"))

    # 2.5) 公司级物理隔离记忆目录（~/.trade/{slug}/memories/，P2-新1 闭环）
    _reserved_top = {
        "data", "companies", "prompts", "backups",
        "venv", "venv.new", "foreign-trade-assistant",
    }
    if trade_home.is_dir():
        for entry in trade_home.iterdir():
            if not entry.is_dir() or entry.is_symlink() or entry.name in _reserved_top:
                continue
            co_mem_dir = entry / "memories"
            if co_mem_dir.is_dir() and not co_mem_dir.is_symlink():
                for f in co_mem_dir.rglob("*"):
                    if f.is_file() and not f.is_symlink() and f.suffix in (".md", ".json", ".txt"):
                        rel = f.relative_to(trade_home).as_posix()
                        sources.append((f, f".trade/{rel}"))

    # 3) 系统提示词（prompts/system.md 等）
    prompts_dir = trade_home / "prompts"
    if prompts_dir.is_dir():
        for f in prompts_dir.rglob("*"):
            if f.is_file():
                sources.append((f, f".trade/{f.relative_to(trade_home)}"))

    # 4) Hermes 记忆文件（.md / .json / .txt）
    memories_dir = hermes_home / "memories"
    if memories_dir.is_dir():
        for f in memories_dir.rglob("*"):
            if f.is_file() and f.suffix in (".md", ".json", ".txt"):
                sources.append(
                    (f, f".hermes/memories/{f.relative_to(memories_dir)}")
                )

    # 5) B2B skill 定义（每个 b2b-* 目录下的 SKILL.md）
    skills_dir = hermes_home / "skills"
    if skills_dir.is_dir():
        for skill_dir in skills_dir.iterdir():
            if skill_dir.is_dir() and skill_dir.name.startswith("b2b-"):
                skill_md = skill_dir / "SKILL.md"
                if skill_md.is_file():
                    sources.append(
                        (skill_md, f".hermes/skills/{skill_dir.name}/SKILL.md")
                    )

    if not sources:
        print("[backup] WARNING: No data found to backup.")
        sys.exit(1)

    # 打包为 tar.gz
    print(f"[backup] Packaging {len(sources)} files ...")
    try:
        with tarfile.open(out_path, "w:gz") as tar:
            for abs_path, arcname in sources:
                tar.add(str(abs_path), arcname=arcname)
    finally:
        # 数据库快照是临时文件，无论打包成败都要清掉
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"[backup] Done: {out_path} ({size_mb:.1f} MB)")
    return str(out_path)


# ── 系统还原 ──────────────────────────────────────────────────────────────

def restore_trade(backup_file: str = "") -> str:
    """从 tar.gz 备份文件还原系统数据。

    还原步骤：
      1. 解压 tar.gz 到临时目录
      2. SQLite 完整性检查（PRAGMA integrity_check）
      3. 备份当前数据（trade-before-restore-{timestamp}.db）
      4. 替换 data/ + companies/
      5. 重启 Trade 服务

    Args:
        backup_file: tar.gz 备份文件路径

    Returns:
        还原结果消息
    """
    src = Path(backup_file)
    if not src.is_file():
        return f"✗ 备份文件不存在: {backup_file}"

    trade_home = _get_trade_home()

    # 步骤 1: 解压到临时目录（使用内建 tarfile，跨平台兼容）
    print(f"[restore] 解压 {src.name} ...")
    tmp_dir = Path(tempfile.mkdtemp(prefix="trade-restore-"))
    try:
        with tarfile.open(src, "r:gz") as tar:
            # filter="data" 有两个作用：Python 3.14 起这是默认行为（不加会
            # DeprecationWarning 且将来行为改变），且它拒绝路径穿越条目 ——
            # 备份文件是可以从别处拿到的，解压不可信归档时必须有这层防护。
            #
            # **不回退到裸 extractall**：3.11.4 之前的 Python 没有该参数，
            # 但那时回退等于允许 `../` 逃逸写任意路径（审计 P2-2）。Trade 的
            # 运行环境是 3.14；旧解释器上宁可报错让用户换环境，也不静默降级。
            tar.extractall(path=tmp_dir, filter="data")
    except Exception as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return f"✗ 解压失败: {e}"

    # 步骤 2: 定位备份内容的根目录
    #
    # 备份写入的 arcname 带 `.trade/` 前缀（见本文件 backup_trade 的
    # ".trade/data/trade.db"、".trade/{rel}"）。解压后内容在
    # `tmp_dir/.trade/...`，而历史上还原代码找的是 `tmp_dir/companies`、
    # `tmp_dir/data/trade.db` —— 永远不存在，于是 if exists() 静默跳过、
    # 不报错，最后照样说"已还原"。公司档案/提示词/记忆全丢，只有 DB 被
    # rglob 兜底碰巧救回，让整条路径看起来是对的。
    root = _resolve_backup_root(tmp_dir)

    # 步骤 3: SQLite 完整性检查（先锁定唯一还原源，确保校验对象与还原对象完全一致，审计 P2-20）
    # 用 Python 的 sqlite3 模块而不是命令行 —— Windows 不带 sqlite3.exe
    # （Python 只内置模块），精简 Linux 镜像同样没有。
    preferred_db = root / "data" / "trade.db"
    if preferred_db.is_file():
        source_db = preferred_db
    else:
        db_candidates = list(root.rglob("trade.db"))
        if not db_candidates:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return "✗ 备份中未找到 trade.db"
        source_db = db_candidates[0]

    try:
        import sqlite3

        conn = sqlite3.connect(str(source_db))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            verdict = (row[0] if row else "").lower()
        finally:
            conn.close()
    except Exception as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return f"✗ 数据库完整性检查失败: {e}"

    if "ok" not in verdict:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return f"✗ 数据库完整性检查失败: {verdict}"

    print("[restore] 数据库完整性检查通过")

    # 步骤 3.5: 还原写回前先停掉正在运行的 Trade 服务，避免活服务并发写库污染还原结果（复审任务 2）
    stopped_ok, stop_err, service_stopped = _stop_trade_service(trade_home)
    if not stopped_ok:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return f"✗ {stop_err}"

    def _abort_restore(msg: str) -> str:
        """停服后若后续步骤失败，清理临时目录并尝试拉起先前停止的服务，如实反馈重启结果（P3-7）。"""
        shutil.rmtree(tmp_dir, ignore_errors=True)
        restart_note = ""
        if service_stopped:
            try:
                _restart_trade_service()
                restart_note = "；已尝试在当前状态下重启服务"
            except Exception as exc:
                restart_note = f"；重启服务失败（{exc}），请手动启动服务"
        return f"✗ {msg}{restart_note}"

    # 步骤 4: 备份当前数据（用 snapshot_db 走 SQLite backup API，完整保留 WAL 事务，审计 P1-6）
    # 当前库可能不存在（首次还原到全新安装）—— 此时没有东西可保护，跳过即可。
    backup_ts = _real_datetime.now().strftime("%Y%m%d-%H%M%S")
    current_db = trade_home / "data" / "trade.db"
    before_restore_snap: Path | None = None
    if current_db.is_file():
        current_db.parent.mkdir(parents=True, exist_ok=True)
        before_restore_snap = trade_home / "data" / f"trade-before-restore-{backup_ts}.db"
        try:
            snapshot_db(current_db, before_restore_snap)
        except Exception as e:
            return _abort_restore(f"还原前安全备份失败: {e}")

    # 步骤 4.5: 校验无任何活动连接（含空闲连接）占用目标库
    if current_db.is_file():
        busy_err = _check_db_exclusive_available(current_db)
        if busy_err:
            return _abort_restore(busy_err)

    # 步骤 5: 使用 SQLite backup API 写回，并清理残留的 -wal/-shm 避免旧事务重放（审计 P1-6）
    current_db.parent.mkdir(parents=True, exist_ok=True)
    try:
        src_conn = sqlite3.connect(f"file:{source_db}?mode=ro", uri=True)
        try:
            dst_conn = sqlite3.connect(str(current_db), timeout=1.0)
            try:
                src_conn.backup(dst_conn)
                try:
                    dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
    except sqlite3.Error as e:
        return _abort_restore(f"数据库写入失败（可能仍有活动连接占用）: {e}")
    # 清理可能残留的旧 WAL/SHM 旁路文件，防止服务重启时重放旧事务顶掉还原结果
    for suffix in ("-wal", "-shm"):
        stale_sidecar = Path(f"{current_db}{suffix}")
        try:
            stale_sidecar.unlink(missing_ok=True)
        except OSError:
            pass

    # 步骤 6: 还原其余数据目录
    # 逐个明确处理并**如实报告**：静默跳过是这条路径历史上最严重的问题
    # （用户以为全还原了，实际只回来了一个 DB）。
    restored: list[str] = ["database"]
    missing: list[str] = []

    def _abort_partial_restore(
        reason: str, *, failed_label: str, unattempted: list[str],
    ) -> str:
        """新 P2-3 & P3-6/P3-7：数据库已替换后若目录还原失败，如实披露已完成/半拷贝失败项/未尝试项与快照路径。"""
        parts = [f"已完成还原：{'、'.join(restored)}"]
        parts.append(f"失败项（可能已部分写入）：{failed_label}")
        if unattempted:
            parts.append(f"尚未尝试：{'、'.join(unattempted)}")
        if before_restore_snap is not None:
            parts.append(f"还原前数据库快照保留在 {before_restore_snap}")
        return _abort_restore(f"{reason}（{'；'.join(parts)}）")

    # companies/ 与 prompts/ 在 ~/.trade 下；memories/ 与 skills/ 在 ~/.hermes 下
    # P2-1/P3-5/P3-6：目录拷贝任何异常都走 _abort_partial_restore，精确披露已完成/失败/未尝试项
    dir_specs = (
        ("companies", trade_home, "companies"),
        ("prompts", trade_home, "prompts"),
        ("memories", _get_hermes_home(), "memories"),
        ("skills", _get_hermes_home(), "skills"),
    )
    for idx, (rel, dst_root, label) in enumerate(dir_specs):
        src_dir = root / rel
        if not src_dir.is_dir():
            missing.append(label)
            continue
        dst_dir = dst_root / rel
        try:
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copytree(str(src_dir), str(dst_dir), dirs_exist_ok=True)
        except Exception as e:
            remaining = [sp[2] for sp in dir_specs[idx + 1:]] + ["company_memories"]
            return _abort_partial_restore(
                f"数据目录还原失败（{label}）: {e}",
                failed_label=label,
                unattempted=remaining,
            )
        restored.append(label)

    # 还原公司级物理隔离记忆目录（.trade/{slug}/memories/），逐 slug 入账
    _reserved_restore = {
        "data", "companies", "prompts", "memories", "skills", ".hermes",
    }
    if root.is_dir():
        try:
            co_subs = sorted(
                (
                    sub for sub in root.iterdir()
                    if sub.is_dir() and not sub.is_symlink() and sub.name not in _reserved_restore
                    and (sub / "memories").is_dir() and not (sub / "memories").is_symlink()
                ),
                key=lambda p: p.name,
            )
        except Exception as e:
            return _abort_partial_restore(
                f"扫描公司记忆目录失败: {e}",
                failed_label="company_memories",
                unattempted=[],
            )
        for idx, sub in enumerate(co_subs):
            slug_label = f"company_memories:{sub.name}"
            src_co_mem = sub / "memories"
            dst_co_mem = trade_home / sub.name / "memories"
            try:
                dst_co_mem.mkdir(parents=True, exist_ok=True)
                shutil.copytree(str(src_co_mem), str(dst_co_mem), dirs_exist_ok=True)
            except Exception as e:
                rem_slugs = [f"company_memories:{s.name}" for s in co_subs[idx + 1:]]
                return _abort_partial_restore(
                    f"公司记忆目录还原失败（{sub.name}）: {e}",
                    failed_label=slug_label,
                    unattempted=rem_slugs,
                )
            restored.append(slug_label)

    shutil.rmtree(tmp_dir, ignore_errors=True)

    # 步骤 7: 重启服务
    print("[restore] 数据已还原，正在重启服务 ...")
    _restart_trade_service()

    msg = f"✓ 已从 {src.name} 还原（{'、'.join(restored)}），服务已重启"
    if missing:
        # 备份里本就没有这些内容（如只备份了 DB）—— 必须说出来，不能静默
        msg += f"\n  ⚠ 备份中未找到：{'、'.join(missing)}（这部分数据未还原）"
    return msg


def _resolve_backup_root(tmp_dir: Path) -> Path:
    """定位解压后的备份内容根目录。

    新版备份把内容放在 `.trade/` 前缀下（`tmp_dir/.trade/...`）；也容忍
    没有前缀的备份（早期版本或手工打包），此时根目录就是 tmp_dir 本身。

    判据：目录下是否存在 `data/` 或 `companies/`。
    """
    nested = tmp_dir / ".trade"
    if nested.is_dir() and any(
        (nested / sub).exists() for sub in ("data", "companies", "prompts")
    ):
        return nested
    return tmp_dir


# ── 服务重启（跨平台） ────────────────────────────────────────────────────

def _is_trade_process(pid: int) -> bool | None:
    """核对目标 PID 是否为 Trade 服务进程，防止陈旧 PID 被系统复用后误杀无关进程。

    返回 True=确认是 Trade 相关进程；False=确认是无关进程；None=无法核实身份。
    """
    import platform

    markers = ("trade", "server.py", "tradewin", "smarttradeai", "uvicorn")
    try:
        import psutil

        proc = psutil.Process(pid)
        name = (proc.name() or "").lower()
        cmdline = " ".join(proc.cmdline() or []).lower()
        combined = f"{name} {cmdline}"
        if any(m in combined for m in markers):
            return True
        return False
    except Exception:
        pass

    sys_name = platform.system()
    try:
        if sys_name == "Windows":
            res = _sp.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            out = (res.stdout or "").lower()
            if str(pid) not in out:
                return False
            return any(m in out for m in ("python", "trade", "smarttradeai"))
        res = _sp.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=5,
        )
        out = (res.stdout or "").strip().lower()
        if not out:
            return False
        return any(m in out for m in markers)
    except Exception:
        return None


def _stop_trade_service(trade_home: Path) -> tuple[bool, str, bool]:
    """还原前停止正在运行的 Trade 服务进程（依据 trade.pid）。

    返回 (ok, error_message, stopped_any)：
      - 若在服务进程自身内部调用（pid == os.getpid()），拒绝在线还原；
      - 杀进程前先核对进程身份，PID 被复用为无关进程时仅清理陈旧 PID 文件，绝不误杀；
      - 若进程停不掉，返回 (False, 明确原因, False) 中止还原。
    """
    import os as _os_module
    import platform
    import signal as _signal
    import time as _time_module

    pid_file = trade_home / "data" / "trade.pid"
    if not pid_file.is_file():
        # 无 PID 文件，说明当前无托管服务记录（后续由连接检测兜底）
        return True, "", False

    try:
        pid_text = pid_file.read_text(encoding="utf-8").strip()
    except OSError as e:
        return False, f"无法读取服务 PID 文件（{pid_file}）: {e}", False
    if not pid_text:
        return True, "", False
    try:
        old_pid = int(pid_text)
    except ValueError:
        return False, f"服务 PID 文件内容损坏（{pid_file}），无法确认服务是否已停止，请手动停止 Trade 并清理 PID 文件后重试。", False

    if old_pid <= 0:
        return True, "", False
    if old_pid == _os_module.getpid():
        # 复审任务 2：禁止在运行中的 Trade 服务进程内部在线还原自身数据库
        return False, "不能在正在运行的 Trade 服务进程内部执行还原，请先停止服务后在终端运行 trade-restore。", False

    # 复审任务 2：杀进程前核对进程身份，避免 PID 被系统复用后误杀无关进程
    identity = _is_trade_process(old_pid)
    if identity is False:
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        return True, "", False
    if identity is None:
        return False, f"无法核实 PID={old_pid} 是否为 Trade 服务进程，已拒绝盲目终止；请手动确认并停止 Trade 后重试。", False

    sys_name = platform.system()
    stopped_any = False
    if sys_name == "Windows":
        try:
            res = _sp.run(
                ["taskkill", "/PID", str(old_pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode != 0:
                stderr_out = ((res.stderr or "") + (res.stdout or "")).lower()
                if "not found" not in stderr_out and "找不到" not in stderr_out:
                    return False, f"无法停止 Trade 服务（PID={old_pid}），请先手动关闭 Trade 后再还原。", False
            else:
                stopped_any = True
        except Exception as e:
            return False, f"停止 Trade 服务（PID={old_pid}）失败: {e}", False
    else:
        try:
            _os_module.kill(old_pid, 0)
        except ProcessLookupError:
            pass
        except PermissionError:
            return False, f"无权限停止正在运行的 Trade 服务（PID={old_pid}），请先手动关闭后再还原。", False
        else:
            stopped_any = True
            try:
                _os_module.kill(old_pid, _signal.SIGTERM)
            except ProcessLookupError:
                stopped_any = False
            except OSError as e:
                return False, f"停止 Trade 服务（PID={old_pid}）失败: {e}", False
            still_alive = stopped_any
            for _ in range(20):
                if not still_alive:
                    break
                _time_module.sleep(0.1)
                try:
                    _os_module.kill(old_pid, 0)
                except ProcessLookupError:
                    still_alive = False
                    break
                except OSError:
                    break
            if still_alive:
                try:
                    _os_module.kill(old_pid, _signal.SIGKILL)
                except ProcessLookupError:
                    still_alive = False
                except OSError as e:
                    return False, f"强制停止 Trade 服务（PID={old_pid}）失败: {e}", False
                for _ in range(10):
                    _time_module.sleep(0.05)
                    try:
                        _os_module.kill(old_pid, 0)
                    except ProcessLookupError:
                        still_alive = False
                        break
                    except OSError:
                        break
            if still_alive:
                return False, f"Trade 服务（PID={old_pid}）未能停止，已中止还原以避免在线覆盖写坏数据库。", False

    try:
        pid_file.unlink(missing_ok=True)
    except OSError:
        pass
    return True, "", stopped_any


def _check_db_exclusive_available(db_path: Path) -> str:
    """检测目标库是否存在任何活动连接（包括正在写与空闲 WAL 连接）。

    SQLite 在 WAL 模式下，只要有任何其他空闲连接映射了 `-shm`，
    `PRAGMA journal_mode=DELETE` 就会立刻返回 `database is locked`。
    若目标库原本就是 WAL 模式，探针通过后会干净切回原模式或保持独占安全窗口。
    """
    import sqlite3

    conn = sqlite3.connect(str(db_path), timeout=0.5, isolation_level=None)
    try:
        orig_mode_row = conn.execute("PRAGMA journal_mode").fetchone()
        orig_mode = str(orig_mode_row[0] or "").lower() if orig_mode_row else ""
        # 先验证无活动写事务占用
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("ROLLBACK")
        if orig_mode == "wal":
            # WAL 模式关键探针：只要存在任意其他空闲活连接，切出 WAL 会立即报 database is locked
            new_mode_row = conn.execute("PRAGMA journal_mode = DELETE").fetchone()
            new_mode = str(new_mode_row[0] or "").lower() if new_mode_row else ""
            if new_mode == "wal":
                return "数据库正被其他活动连接（含空闲连接）占用，无法安全还原，请先停止所有访问 Trade 的进程后重试。"
        else:
            # 非 WAL 模式下尝试独占模式切换 + 立即写锁探针，进一步排查其它连接
            conn.execute("PRAGMA locking_mode = EXCLUSIVE")
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("ROLLBACK")
            conn.execute("PRAGMA locking_mode = NORMAL")
        return ""
    except sqlite3.OperationalError:
        return "数据库正被其他活动连接（含空闲连接）占用，无法安全还原，请先停止 Trade 服务后再重试。"
    finally:
        conn.close()


def _restart_trade_service() -> None:
    """重启 Trade 服务进程（跨平台实现）。

    重启策略（按优先级）：
      1. 通过 PID 文件查找旧进程 → kill + 重新启动（推荐）
      2. launchd (macOS) → unload + load plist
      3. systemd (Linux) → systemctl --user restart
      4. 打印手动操作指引（所有自动方式都失败时）

    注意：此函数用于 restore 场景。正常升级/重启走 app.py 的
    _perform_restart()（独立 shell 子进程方式）。
    """
    import platform
    import signal as _signal
    import time as _time_module

    sys_name = platform.system()

    # ── 策略 1：通过 PID 文件终止旧进程，然后启动新进程 ──
    trade_home = _get_trade_home()
    pid_file = trade_home / "data" / "trade.pid"
    old_pid = None
    if pid_file.is_file():
        try:
            _pid_text = pid_file.read_text().strip()
            if _pid_text:
                old_pid = int(_pid_text)
        except (ValueError, OSError):
            pass  # PID 文件损坏或无内容，跳过 kill 步骤

    if old_pid is not None:
        try:
            if sys_name == "Windows":
                # Windows: taskkill 终止进程树
                _sp.run(
                    ["taskkill", "/PID", str(old_pid), "/T", "/F"],
                    capture_output=True, timeout=10,
                )
            else:
                # Unix: SIGTERM 优雅终止 → 等 2 秒 → SIGKILL 强制终止
                _os_module = __import__("os")
                _os_module.kill(old_pid, _signal.SIGTERM)
                _waited = 0
                for _ in range(20):  # 最多等 2 秒（20 × 0.1s）
                    _time_module.sleep(0.1)
                    _waited += 0.1
                    try:
                        _os_module.kill(old_pid, 0)  # 信号 0 = 检查进程是否存活
                    except OSError:
                        break  # 进程已退出
                else:
                    # 进程仍在运行，SIGKILL 强制终止
                    try:
                        _os_module.kill(old_pid, _signal.SIGKILL)
                    except OSError:
                        pass  # 进程可能已经不存在
        except Exception:
            pass  # 进程可能已经不存在，不阻塞后续重启
        finally:
            # 清理旧 PID 文件（无论 kill 成功与否）
            try:
                pid_file.unlink()
            except OSError:
                pass

    # ── 策略 2：重新启动 Trade（继承原始启动参数） ──
    cmd = _build_restart_command()
    try:
        kwargs = {
            "stdout": _sp.DEVNULL,
            "stderr": _sp.DEVNULL,
        }
        if sys_name == "Windows":
            kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True  # 独立进程会话，脱离父进程生命周期
        _sp.Popen(cmd, **kwargs)
        print("  ↻ Trade 服务已重新启动")
        return
    except Exception as e:
        print(f"  ⚠ 自动重启失败: {e}")

    # ── 策略 3：launchd (macOS) / systemd (Linux) ──
    label = "com.trade.assistant"

    if sys_name == "Darwin":
        _try_launchd_restart(label)
        return

    if sys_name == "Linux":
        _try_systemd_restart(label)
        return

    # ── 策略 4：无法自动重启，打印手动指引 ──
    _print_manual_restart_instructions(sys_name, label)


def _build_restart_command() -> list[str]:
    """根据当前进程的启动方式，推断并构建重启命令。

    支持两种启动方式：
      - python server.py（直接运行脚本）→ 复用同路径
      - 其它（console_scripts 入口等）→ 走包内入口

    **不要用 `-m trade`**：那需要 `trade/__main__.py`，而本仓库没有这个文件
    （console script 是指向 `trade.cli:run_server` 的）。历史上这里返回
    `-m trade`，子进程以 `No module named trade.__main__` 秒退，但 Popen 本身
    成功 → 照样打印「↻ Trade 服务已重新启动」，用户被告知服务已起、实际已下线。
    """
    # 通过 sys.argv 推断启动方式
    if len(sys.argv) > 0 and "server.py" in sys.argv[0]:
        # python server.py 方式 → 复用同路径
        server_py = Path(sys.argv[0]).resolve()
        if server_py.is_file():
            return [sys.executable, str(server_py)]

    # 默认：调用包内的真实入口（等价于 console script `trade`）
    return [sys.executable, "-c", "from trade.cli import run_server; run_server()"]


def _try_launchd_restart(label: str) -> None:
    """尝试通过 macOS launchd 重启服务。"""
    plist = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    if not plist.exists():
        return

    _launchctl = shutil.which("launchctl") or "/bin/launchctl"
    try:
        _sp.run(
            [_launchctl, "unload", str(plist)],
            capture_output=True, timeout=10,
        )
        _sp.run(
            [_launchctl, "load", str(plist)],
            capture_output=True, timeout=10,
        )
        print("  ↻ Trade 后台服务已重新加载（launchd）")
    except Exception:
        pass  # launchd 失败时静默 fallthrough


def _try_systemd_restart(label: str) -> None:
    """尝试通过 Linux systemd user unit 重启服务。"""
    for cmd in (
        ["systemctl", "--user", "restart", label],
        ["sudo", "systemctl", "restart", label],
    ):
        r = _sp.run(cmd, capture_output=True, timeout=10)
        if r.returncode == 0:
            print("  ↻ Trade 后台服务已重新启动（systemd）")
            return


def _print_manual_restart_instructions(sys_name: str, label: str) -> None:
    """当所有自动重启方式都失败时，打印明确的手动操作指引。"""
    print("  💡 Trade 代码已更新。请重启 Trade 以应用更改：")
    if sys_name == "Windows":
        print("     关闭当前 Trade 窗口后重新运行 trade 命令")
    elif sys_name == "Darwin":
        print(f"     launchctl unload ~/Library/LaunchAgents/{label}.plist")
        print(f"     launchctl load ~/Library/LaunchAgents/{label}.plist")
        print("     或手动运行: trade")
    else:
        print(f"     systemctl --user restart {label}")
        print("     或手动运行: trade")
