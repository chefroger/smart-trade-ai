"""本机故障事件。只接受枚举和数字，入口阶段不依赖应用框架。"""

import asyncio
import json
import os
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from trade import __version__

# ==== 采集与导出共用白名单 ====
KINDS = set(
    """
desktop cli bootstrap app_created no_port serving window_ready window_closed startup_timeout legacy_start
main_error thread_error async_error server_error server_exit stopped unexpected_return
restart_requested stream_interrupted reconnected restarted
""".split()
)
REASONS = {
    "autostart",
    "open",
    "desktop",
    "restart",
    "watchdog",
    "rollback",
    "launchd",
    "manual",
    "unknown",
}
ERRORS = set(
    """
TypeError ValueError ImportError ModuleNotFoundError RuntimeError OSError SystemExit
PermissionError FileNotFoundError ConnectionError ConnectionResetError TimeoutError
MemoryError AttributeError KeyError OperationalError DatabaseError AssertionError
""".split()
)
MODULES = {
    "tradewin",
    "server",
    "trade.app",
    "trade.bootstrap",
    "trade.database",
    "trade.cli",
    "uvicorn.main",
    "uvicorn.server",
    "asyncio.runners",
    "threading",
    "trade.api.chat",
    "trade.diagnostic_events",
    "__main__",
}
_lock = threading.Lock()
_installed = False
LIMIT = 256 * 1024


def version(value):
    """仅接受数字版本，排除本地标签与路径。"""
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"\d{1,4}(?:\.\d{1,5}){1,3}", value, re.ASCII)
        else None
    )


def safe_event(raw):
    """即使日志被污染，也只重建约定字段。"""
    if not isinstance(raw, dict) or raw.get("event") not in KINDS:  # 旧格式不透传
        return {}
    result = {"event": raw["event"]}
    for key, maximum in (
        ("time", 4102444800),
        ("port", 65535),
        ("code", 65535),
        ("seconds", 86400),
    ):
        number = raw.get(key)
        if type(number) is int and 0 <= number <= maximum:  # 限制标量范围
            result[key] = number
    for key in ("trade", "python", "hermes"):
        if version(raw.get(key)):  # 禁止自由文本
            result[key] = raw[key]
    if raw.get("reason") in REASONS:  # 仅允许已知启动方式
        result["reason"] = raw["reason"]
    if raw.get("install") in ("desktop", "source", "package"):  # 来源固定
        result["install"] = raw["install"]
    if "error" in raw:  # 不保留未知异常类名
        name = raw["error"]
        result["error"] = name if isinstance(name, str) and name in ERRORS else "other"
        frames = []
        for frame in raw.get("frames", [])[-20:]:
            if isinstance(frame, list) and len(frame) == 2:  # 仅模块与行号
                module, line = frame
                if type(line) is int and 0 < line < 1000000:  # 排除源码及路径
                    frames.append([module if module in MODULES else "other", line])
        result["frames"] = frames
    return result


def record(event, exc=None, **fields):
    """尽力追加，日志不可写或元数据不可用时不改变应用行为。"""
    try:
        from trade.post_install.skills import _get_trade_home

        if exc is not None:  # 不格式化异常消息、源码和局部变量
            frames = []
            tb = exc.__traceback__
            while tb:
                frames.append([tb.tb_frame.f_globals.get("__name__"), tb.tb_lineno])
                tb = tb.tb_next
            fields.update(error=type(exc).__name__, frames=frames)
        item = safe_event(
            dict(
                fields,
                event=event,
                time=int(time.time()),
                trade=__version__,
                python=".".join(map(str, sys.version_info[:3])),
            )
        )
        item["pid"] = os.getpid()
        if event == "serving":  # 仅本机核验 PID，导出时丢弃
            try:
                import psutil

                item["created"] = psutil.Process().create_time()
            except Exception:
                pass
        path = _get_trade_home() / "logs" / "events.jsonl"
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size >= LIMIT:  # 保留一份历史
                path.replace(path.with_suffix(".old"))
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(item) + "\n")
    except Exception:
        pass


# ==== 进程与事件循环 ====
def install(entry):
    """在业务导入前安装异常钩子，保留原处理器。"""
    global _installed
    if _installed:  # 多入口复用时不叠加
        return
    _installed = True
    mode = (
        "desktop"
        if getattr(sys, "frozen", False)
        else (
            "source" if (Path(__file__).parent.parent / "pyproject.toml").is_file() else "package"
        )
    )
    record(entry, install=mode)
    previous, threaded = sys.excepthook, threading.excepthook

    def main_error(kind, exc, tb):
        """记录主线程异常。"""
        if not getattr(exc, "_trade_recorded", False):  # 服务异常已由外层记录
            record("main_error", exc)
        previous(kind, exc, tb)

    def thread_error(args):
        """记录后台线程异常。"""
        if not getattr(args.exc_value, "_trade_recorded", False):  # 防止重复记录
            record("thread_error", args.exc_value)
        threaded(args)

    sys.excepthook, threading.excepthook = main_error, thread_error


@asynccontextmanager
async def lifespan(app):
    """仅在应用运行期间记录事件循环未处理的异常。"""
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handler(loop, context):
        """忽略上下文中的商业数据，链式调用原处理器。"""
        record("async_error", context.get("exception"))
        if previous:  # 尊重宿主处理器
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(handler)
    app.state.shutdown_seen = False
    try:
        yield
    finally:
        loop.set_exception_handler(previous)
        app.state.shutdown_seen = True


def run_server(runner, app, host, port, log_level="warning"):
    """记录服务启动尝试和退出，原样传播退出码供现有重试逻辑处理。"""
    hermes = None
    try:
        from trade.packaged import read_bundled_hermes_version

        hermes = (read_bundled_hermes_version() or {}).get("version")
        if not hermes:  # 源码安装优先使用安装印章，不导入 Hermes
            from trade.hermes_compat import _read_checkout_metadata

            hermes, _ = _read_checkout_metadata()
        if not version(hermes) or hermes == "0.0.0":  # 无有效印章再看包元数据
            from importlib.metadata import version as package_version

            hermes = package_version("hermes-agent")
    except Exception:
        pass
    record("serving", port=port, hermes=hermes if hermes != "0.0.0" else None)
    state = getattr(app, "state", None)
    if state is not None:  # 新一次端口尝试
        state.shutdown_seen = False
    try:
        runner(app=app, host=host, port=port, log_level=log_level)
    except BaseException as exc:
        record(
            "server_exit" if isinstance(exc, SystemExit) else "server_error",
            exc,
            port=port,
            code=getattr(exc, "code", None),
        )
        try:
            exc._trade_recorded = True
        except Exception:
            pass
        raise
    record("stopped" if getattr(state, "shutdown_seen", False) else "unexpected_return", port=port)
