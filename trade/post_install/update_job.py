"""Trade 后台升级任务管理与跨进程文件锁。

为什么需要本模块：
1. `POST /system/update` 原先同步执行全部升级步骤，慢网环境下极易超过前端 120s
   超时，导致前端误报失败而后端仍在运行；
2. 仅靠进程内 `threading.Lock` 挡不住终端 `trade-update` 或手动命令并发执行。

本模块将升级改为后台线程执行，状态原子落盘到 `<TRADE_HOME>/data/update_state.json`，
并用 `<TRADE_HOME>/data/update.lock` 实现跨进程互斥（支持 Windows 与 POSIX）。
"""

from __future__ import annotations

import inspect
import json
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from trade.post_install.skills import _get_trade_home

# 锁文件默认过期阈值：2 小时（秒）
DEFAULT_LOCK_STALE_SECONDS = 7200.0

# 匹配 update_trade _emit 输出中的真实步骤标记，例如 "→ Step 2/7: ..."
_STEP_RE = re.compile(r"Step\s+(\d+)/(\d+)")

# 进程内任务状态缓存（按当前进程维护，测试可通过 reset_update_job_state 重置）
_state_lock = threading.Lock()
_mem_state: dict[str, Any] | None = None
_mem_trade_home: Path | None = None
_worker_thread: threading.Thread | None = None


# ==============================================================================
# 跨进程锁：PID 存活检测 + 原子文件锁
# ==============================================================================


def _data_dir() -> Path:
    """返回当前 TRADE_HOME 下的 data 目录并确保存在。"""
    d = _get_trade_home() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _lock_path() -> Path:
    """返回跨进程升级锁文件路径。"""
    return _data_dir() / "update.lock"


def _state_path() -> Path:
    """返回升级状态落盘文件路径。"""
    return _data_dir() / "update_state.json"


def _append_update_log(message: str) -> str:
    """向 `<TRADE_HOME>/logs/update.log` 追加一行日志（best-effort）。"""
    try:
        log_dir = _get_trade_home() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "update.log"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
        return str(log_file)
    except OSError:
        return ""


def is_pid_alive(pid: int, *, windows: bool | None = None) -> bool:
    """检查指定 PID 的进程是否存活（支持注入 windows= 以便跨平台单测）。"""
    # 非正整数 PID 不可能对应真实进程
    if not isinstance(pid, int) or pid <= 0:
        return False

    is_win = (os.name == "nt") if windows is None else bool(windows)
    # 重要：Windows 上 os.kill(pid, 0) 的 0 是 CTRL_C_EVENT，会直接把目标进程（含测试父进程）
    # 打断成 KeyboardInterrupt；因此只要实际宿主机是 Windows，即便单测传入 windows=False，
    # 也必须走 psutil.pid_exists / OpenProcess，绝不调用 os.kill(pid, 0)。
    if is_win or os.name == "nt":
        # Windows 路径优先用 psutil.pid_exists（底层 OpenProcess）
        try:
            import psutil

            return bool(psutil.pid_exists(pid))
        except Exception:  # noqa: BLE001 — psutil 异常时尝试 ctypes OpenProcess
            try:
                import ctypes

                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                handle = ctypes.windll.kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION, False, pid
                )
                if handle:
                    ctypes.windll.kernel32.CloseHandle(handle)
                    return True
                return False
            except Exception:  # noqa: BLE001
                return False

    # POSIX 路径使用 kill(pid, 0) 探测进程存在性
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # 无权限发信号但进程确实存在
        return True
    except OSError:
        return False


def read_update_lock() -> dict[str, Any] | None:
    """读取当前锁文件内容；不存在或损坏时返回 None。"""
    lp = _lock_path()
    if not lp.exists():
        return None
    try:
        raw = lp.read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
        return None
    except (OSError, json.JSONDecodeError):
        return None


def _is_lock_stale(
    holder: dict[str, Any] | None,
    *,
    windows: bool | None = None,
    stale_seconds: float = DEFAULT_LOCK_STALE_SECONDS,
    now: float | None = None,
) -> tuple[bool, str]:
    """判断已有锁是否过期，返回 (是否过期, 原因说明)。"""
    # 锁文件内容损坏或为空：视为过期可接管
    if not holder:
        return True, "锁文件内容损坏"

    pid = holder.get("pid")
    if not is_pid_alive(pid, windows=windows):
        return True, f"持锁进程 PID={pid} 已退出"

    started_ts = holder.get("started_ts")
    cur_now = time.time() if now is None else now
    if isinstance(started_ts, (int, float)) and (cur_now - started_ts) > stale_seconds:
        return True, f"锁已超过 {int(stale_seconds)} 秒未释放"

    return False, ""


def _create_lock_atomic(lp: Path, payload: dict[str, Any]) -> bool:
    """通过 O_CREAT|O_EXCL 原子创建锁文件并写入 JSON。"""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(lp), flags, 0o600)
    except FileExistsError:
        return False
    try:
        content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        os.write(fd, content)
    finally:
        os.close(fd)
    return True


def acquire_update_lock(
    *,
    source: str = "ui",
    job_id: str = "",
    windows: bool | None = None,
    stale_seconds: float = DEFAULT_LOCK_STALE_SECONDS,
    now: float | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """尝试获取跨进程升级锁。

    返回 (True, payload) 表示获取成功；返回 (False, holder) 表示已被其他活跃进程持有。
    若检测到过期锁（持锁 PID 已死或超过 stale_seconds），自动接管并记入 update.log。
    """
    lp = _lock_path()
    cur_now = time.time() if now is None else now
    payload = {
        "pid": os.getpid(),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(cur_now)),
        "started_ts": cur_now,
        "host": socket.gethostname(),
        "source": source,
        "job_id": job_id,
    }

    if _create_lock_atomic(lp, payload):
        return True, payload

    # 锁已存在：检查是否过期
    holder = read_update_lock()
    stale, reason = _is_lock_stale(
        holder, windows=windows, stale_seconds=stale_seconds, now=cur_now
    )
    if not stale:
        return False, holder

    # 过期锁：先删旧锁再重新原子创建
    _append_update_log(
        f"接管过期锁（{reason}，原锁={holder}，新持锁方 source={source} pid={os.getpid()}）"
    )
    try:
        lp.unlink(missing_ok=True)
    except OSError:
        return False, holder

    if _create_lock_atomic(lp, payload):
        return True, payload

    # 极短时间窗口被另一进程抢先创建
    return False, read_update_lock()


def release_update_lock(job_id: str = "") -> None:
    """释放由当前进程持有的升级锁。"""
    lp = _lock_path()
    holder = read_update_lock()
    if not holder:
        return
    # 仅允许持锁进程自身释放，防止误删其他进程的锁
    if holder.get("pid") != os.getpid():
        return
    if job_id and holder.get("job_id") and holder.get("job_id") != job_id:
        return
    try:
        lp.unlink(missing_ok=True)
    except OSError:
        pass


# ==============================================================================
# 状态落盘与读取
# ==============================================================================


def _write_state_atomic(state: dict[str, Any]) -> None:
    """将升级状态原子写入 `<TRADE_HOME>/data/update_state.json`。"""
    sp = _state_path()
    tmp = sp.with_name(f".update_state.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(sp))
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _read_state_disk() -> dict[str, Any] | None:
    """从磁盘读取上次落盘的升级状态。"""
    sp = _state_path()
    if not sp.exists():
        return None
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
        return None
    except (OSError, json.JSONDecodeError):
        return None


def _idle_state() -> dict[str, Any]:
    """返回无升级任务时的默认空闲状态。"""
    return {
        "job_id": "",
        "state": "idle",
        "ok": None,
        "step": "",
        "step_num": 0,
        "step_total": 0,
        "version": "",
        "target_sha": "",
        "started_at": "",
        "finished_at": "",
        "messages": [],
        "error": "",
        "errors": [],
        "warnings": [],
        "restart_ready": False,
        "log_path": "",
    }


def _parse_step_from_message(msg: str) -> tuple[str, int, int] | None:
    """从日志行中提取真实的 `Step n/m` 信息；没有则返回 None。"""
    m = _STEP_RE.search(msg or "")
    if not m:
        return None
    cur, total = int(m.group(1)), int(m.group(2))
    return f"Step {cur}/{total}", cur, total


def reset_update_job_state() -> None:
    """清空进程内升级任务状态缓存（供单测隔离使用）。"""
    global _mem_state, _mem_trade_home, _worker_thread
    with _state_lock:
        _mem_state = None
        _mem_trade_home = None
        _worker_thread = None


def is_update_running(*, windows: bool | None = None) -> bool:
    """判断当前是否有正在运行的升级任务（结合内存线程与跨进程锁）。"""
    status = get_update_status(windows=windows)
    return status.get("state") == "running"


def update_lock_holder(*, windows: bool | None = None) -> dict[str, Any] | None:
    """若跨进程升级锁存在且未过期，返回持锁方信息；过期时记录接管日志并清理锁。"""
    holder = read_update_lock()
    if holder is None:
        return None
    stale, reason = _is_lock_stale(holder, windows=windows)
    if stale:
        _append_update_log(
            f"接管过期锁（{reason}）：原 PID={holder.get('pid')} source={holder.get('source')}"
        )
        try:
            _lock_path().unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return holder


def _parse_finished_ts(snap: dict[str, Any]) -> float | None:
    """解析升级完成时间戳：优先读取 finished_at_ts，兼容旧版 ISO finished_at 字符串。"""
    raw_ts = snap.get("finished_at_ts")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return float(raw_ts)
    raw_str = str(snap.get("finished_at") or "").strip()
    if raw_str:
        try:
            return time.mktime(time.strptime(raw_str, "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            return None
    return None


def _current_running_version() -> str:
    """读取当前已安装运行中的 smart-trade-ai 版本号，不可得时返回空串。"""
    try:
        from importlib.metadata import version

        return str(version("smart-trade-ai") or "").strip()
    except Exception:
        return ""


def get_update_status(
    *,
    windows: bool | None = None,
    log_failure_fn: Callable[[str], str] | None = None,
    current_started_at: float | None = None,
    current_version: str | None = None,
) -> dict[str, Any]:
    """获取当前升级任务状态。

    优先读取当前进程内存状态；若进程刚重启或跨进程查询，则读取落盘状态。
    若落盘状态为 `running` 但本进程无活跃升级线程且持锁进程已退出，则修正为 `failed`。
    """
    global _mem_state
    cur_home = _get_trade_home()
    with _state_lock:
        if _mem_state is not None and _mem_trade_home == cur_home:
            snap = dict(_mem_state)
            snap["messages"] = list(_mem_state.get("messages", []))
            snap["errors"] = list(_mem_state.get("errors", []))
            snap["warnings"] = list(_mem_state.get("warnings", []))
            worker_alive = _worker_thread is not None and _worker_thread.is_alive()
        else:
            snap = None
            worker_alive = False

    if snap is None:
        disk = _read_state_disk()
        snap = disk if disk is not None else _idle_state()

    # 检查「进程重启/被杀后遗留的 running 状态」
    if snap.get("state") == "running" and not worker_alive:
        holder = read_update_lock()
        stale, _ = _is_lock_stale(holder, windows=windows)
        if holder is None or stale:
            err_msg = "升级进程已退出（可能被重启或关闭）"
            logger = log_failure_fn or _append_update_log
            log_path = logger(f"更新失败：{err_msg}")
            snap["state"] = "failed"
            snap["ok"] = False
            snap["error"] = err_msg
            snap["errors"] = list(snap.get("errors") or []) + [err_msg]
            snap["restart_ready"] = False
            snap["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            snap["log_path"] = log_path
            _write_state_atomic(snap)
            with _state_lock:
                if _mem_trade_home == cur_home:
                    _mem_state = dict(snap)

    # 重启进入新进程后清理已完成的 succeeded 状态，避免「重启」按钮永久残留
    if snap.get("state") == "succeeded" and current_started_at is not None:
        prev_started = snap.get("server_started_at")
        finished_ts = _parse_finished_ts(snap)
        restarted = (
            (prev_started is not None and float(current_started_at) != float(prev_started))
            or (finished_ts is not None and float(current_started_at) > float(finished_ts))
        )
        if restarted:
            target_ver = str(snap.get("version") or "").strip()
            running_ver = (
                str(current_version).strip()
                if current_version is not None
                else _current_running_version()
            )
            if target_ver and running_ver and target_ver != running_ver:
                warn_msg = f"重启后版本仍为 {running_ver}，升级可能未生效"
                warnings = list(snap.get("warnings") or [])
                if warn_msg not in warnings:
                    warnings.append(warn_msg)
                    snap["warnings"] = warnings
                    _write_state_atomic(snap)
            else:
                idle = _idle_state()
                idle["last_job"] = {
                    "job_id": str(snap.get("job_id") or ""),
                    "version": target_ver,
                    "finished_at": str(snap.get("finished_at") or ""),
                    "restarted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
                _write_state_atomic(idle)
                with _state_lock:
                    if _mem_trade_home == cur_home:
                        _mem_state = dict(idle)
                snap = idle

    # 检查是否存在外部（如终端 trade-update）持有的有效升级锁
    ext_holder = update_lock_holder(windows=windows)
    if ext_holder and ext_holder.get("source") == "cli":
        snap["external_lock"] = {
            "source": "cli",
            "pid": ext_holder.get("pid"),
            "started_at": str(ext_holder.get("started_at") or ""),
        }
    else:
        snap["external_lock"] = None

    return snap


# ==============================================================================
# 后台升级任务启动器
# ==============================================================================


def _call_update_fn(
    update_fn: Callable[..., dict[str, Any]],
    target_sha: str | None,
    on_message: Callable[[str], None],
) -> dict[str, Any]:
    """调用 update_trade，兼容不接受 on_message / in_service_process 的 mock 桩函数。"""
    accepts_cb = False
    accepts_in_svc = False
    try:
        sig = inspect.signature(update_fn)
        params = sig.parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        accepts_cb = "on_message" in params or has_varkw
        accepts_in_svc = "in_service_process" in params or has_varkw
    except (TypeError, ValueError):
        pass

    kwargs: dict[str, Any] = {}
    if accepts_cb:
        kwargs["on_message"] = on_message
    if accepts_in_svc:
        kwargs["in_service_process"] = True
    return update_fn(target_sha, **kwargs)


def start_update_job(
    target_sha: str | None = None,
    *,
    update_fn: Callable[..., dict[str, Any]],
    log_failure_fn: Callable[[str], str] | None = None,
    in_proc_lock: threading.Lock | None = None,
    windows: bool | None = None,
    server_started_at: float | None = None,
) -> dict[str, Any]:
    """启动后台升级任务并立即返回 job_id。

    - 若本进程已有任务在运行：幂等返回同一个 job_id 和 `already_running=True`。
    - 若其他进程（如终端 `trade-update`）持有落盘锁：返回 `ok=False` 并附持锁方信息。
    """
    global _mem_state, _mem_trade_home, _worker_thread
    cur_home = _get_trade_home()

    # 第一道闸：本进程内已有活跃升级线程时幂等返回
    with _state_lock:
        if (
            _mem_state is not None
            and _mem_trade_home == cur_home
            and _mem_state.get("state") == "running"
            and _worker_thread is not None
            and _worker_thread.is_alive()
        ):
            return {
                "ok": True,
                "job_id": _mem_state["job_id"],
                "state": "running",
                "already_running": True,
                "restart_scheduled": False,
            }

    # 进程内互斥锁（兼容外部直接 acquire _update_lock 的场景）
    acquired_in_proc = False
    if in_proc_lock is not None:
        acquired_in_proc = in_proc_lock.acquire(blocking=False)
        if not acquired_in_proc:
            # 若内存里刚好有 running job_id 则复用，否则提示进行中
            with _state_lock:
                existing_id = (
                    _mem_state.get("job_id", "")
                    if (_mem_state and _mem_trade_home == cur_home)
                    else ""
                )
            return {
                "ok": True if existing_id else False,
                "job_id": existing_id,
                "state": "running",
                "already_running": True,
                "error": "" if existing_id else "更新正在进行中，请等待完成后再试。",
                "restart_scheduled": False,
            }

    job_id = uuid.uuid4().hex
    lock_ok, holder = acquire_update_lock(source="ui", job_id=job_id, windows=windows)
    if not lock_ok:
        if acquired_in_proc and in_proc_lock is not None:
            in_proc_lock.release()
        h_pid = (holder or {}).get("pid", "?")
        h_at = (holder or {}).get("started_at", "?")
        h_src = (holder or {}).get("source", "cli")
        return {
            "ok": False,
            "job_id": (holder or {}).get("job_id", ""),
            "state": "running",
            "already_running": True,
            "error": f"已有升级正在进行（来源 {h_src}，PID {h_pid}，开始于 {h_at}），请等待完成后再试。",
            "errors": ["update lock held by another process"],
            "warnings": [],
            "messages": [],
            "restart_scheduled": False,
        }

    started_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    initial_state: dict[str, Any] = {
        "job_id": job_id,
        "state": "running",
        "ok": None,
        "step": "",
        "step_num": 0,
        "step_total": 0,
        "version": "",
        "target_sha": target_sha or "",
        "started_at": started_at,
        "finished_at": "",
        "messages": [],
        "error": "",
        "errors": [],
        "warnings": [],
        "restart_ready": False,
        "log_path": "",
    }
    with _state_lock:
        _mem_state = initial_state
        _mem_trade_home = cur_home
    _write_state_atomic(initial_state)

    logger = log_failure_fn or _append_update_log

    def _on_message(msg: str) -> None:
        """实时同步 update_trade 的每一条输出与步骤编号到内存和磁盘。"""
        parsed = _parse_step_from_message(msg)
        with _state_lock:
            if _mem_state is None or _mem_state.get("job_id") != job_id:
                return
            _mem_state["messages"].append(msg)
            if parsed:
                _mem_state["step"], _mem_state["step_num"], _mem_state["step_total"] = parsed
            snap = dict(_mem_state)
            snap["messages"] = list(_mem_state["messages"])
        _write_state_atomic(snap)

    def _worker() -> None:
        """后台升级线程主体：执行升级、落盘终态与失败日志、释放锁。"""
        global _mem_state
        result: dict[str, Any]
        try:
            result = _call_update_fn(update_fn, target_sha, _on_message)
        except Exception as exc:  # noqa: BLE001 — 绝不让线程静默崩溃
            import traceback

            traceback.print_exc()
            log_path = logger(f"未预期异常，已尝试回滚：{exc}")
            result = {
                "ok": False,
                "version": "",
                "target_sha": target_sha or "",
                "error": f"更新过程中出现未预期异常（已尝试回滚）：{exc}",
                "errors": [str(exc)],
                "warnings": [],
                "messages": [],
                "log_path": log_path,
            }
        finally:
            release_update_lock(job_id=job_id)
            if acquired_in_proc and in_proc_lock is not None:
                in_proc_lock.release()

        is_ok = bool(result.get("ok"))
        log_path = str(result.get("log_path") or "")
        if not is_ok and not log_path:
            detail = " | ".join(
                str(x)
                for x in (
                    result.get("error", ""),
                    result.get("errors", []),
                    result.get("warnings", []),
                )
                if x
            )
            log_path = logger(f"更新失败：{detail}")

        finished_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        with _state_lock:
            base = dict(_mem_state) if (_mem_state and _mem_state.get("job_id") == job_id) else dict(initial_state)
            # 合并最终 messages（不丢失实时输出，也兼容未走 on_message 的 mock 返回）
            final_msgs = list(result.get("messages") or base.get("messages") or [])
            # 从最终 messages 里再扫一遍最后的步骤号
            step = base.get("step", "")
            step_num = base.get("step_num", 0)
            step_total = base.get("step_total", 0)
            for line in final_msgs:
                parsed = _parse_step_from_message(line)
                if parsed:
                    step, step_num, step_total = parsed

            base.update(
                {
                    "state": "succeeded" if is_ok else "failed",
                    "ok": is_ok,
                    "step": step,
                    "step_num": step_num,
                    "step_total": step_total,
                    "version": str(result.get("version") or ""),
                    "target_sha": str(result.get("target_sha") or base.get("target_sha") or ""),
                    "finished_at": finished_at,
                    "finished_at_ts": time.time(),
                    "server_started_at": server_started_at,
                    "messages": final_msgs,
                    "error": str(result.get("error") or ""),
                    "errors": list(result.get("errors") or []),
                    "warnings": list(result.get("warnings") or []),
                    "restart_ready": is_ok,
                    "log_path": log_path,
                }
            )
            _mem_state = base
            snap = dict(base)
        _write_state_atomic(snap)

    # daemon=False：避免主线程关闭前升级被粗暴截断
    t = threading.Thread(target=_worker, name=f"trade-update-{job_id[:8]}", daemon=False)
    with _state_lock:
        _worker_thread = t
    t.start()

    return {
        "ok": True,
        "job_id": job_id,
        "state": "running",
        "already_running": False,
        "restart_scheduled": False,
    }
