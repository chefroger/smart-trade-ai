"""独立故障诊断。无需 FastAPI、Hermes、授权或运行中的 Trade。"""

import argparse
import http.client
import ipaddress
import json
import platform
import queue
import re
import socket
import sqlite3
import ssl
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from trade import __version__
from trade.diagnostic_events import LIMIT, safe_event, version
from trade.home_paths import _get_hermes_home, _get_trade_home

# ==== 本地记录与只读检查 ====
HOSTS = {
    "deepseek": "api.deepseek.com",
    "openai": "api.openai.com",
    "anthropic": "api.anthropic.com",
    "openrouter": "openrouter.ai",
}


def history():
    """只读最近两段结构化事件，私有进程信息不进入报告。"""
    events, instance = [], None
    logs = _get_trade_home() / "logs"
    for name in ("events.old", "events.jsonl"):
        try:
            with (logs / name).open(encoding="utf-8", errors="replace") as stream:
                lines = stream.read(LIMIT + 8192).splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                raw = json.loads(line)
                item = safe_event(raw)
                if not item:  # 忽略损坏或未识别的记录
                    continue
                if item["event"] == "serving" and item.get("port"):  # 只取最后的服务实例
                    instance = (raw.get("pid"), raw.get("created"), item["port"])
                events.append(item)
            except (ValueError, TypeError, RecursionError):
                continue
    if not events:  # 尚未升级的机器只解析旧启动日志，绝不导出整行
        try:
            with (logs / "startup.log").open(encoding="utf-8", errors="replace") as stream:
                lines = stream.read(LIMIT).splitlines()[-10:]
            for line in lines:
                match = re.fullmatch(
                    r"started_at=([0-9T:-]{19}) pid=[0-9]+ reason=([a-z]+) version=([0-9.]+)", line
                )
                if match:  # 时间与版本都重新构造
                    stamp, reason, build = match.groups()
                    epoch = int(time.mktime(time.strptime(stamp, "%Y-%m-%dT%H:%M:%S")))
                    events.append(
                        safe_event(
                            {
                                "event": "legacy_start",
                                "time": epoch,
                                "reason": reason,
                                "trade": build,
                            }
                        )
                    )
        except (OSError, ValueError, OverflowError):
            pass
    return events, instance


def database():
    """限时只读快检，绝不返回 SQLite 原始诊断。"""
    path = _get_trade_home() / "data" / "trade.db"
    if not path.is_file():  # 不创建空库
        return "missing"
    if not path.stat().st_size:  # 零字节空库不能当作完好
        return "empty"
    deadline = time.monotonic() + 4
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.3)
        ) as db:
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            return "ok" if db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",) else "failed"
    except sqlite3.Error as exc:
        return {
            sqlite3.SQLITE_BUSY: "busy",
            sqlite3.SQLITE_LOCKED: "busy",
            sqlite3.SQLITE_INTERRUPT: "timeout",
            sqlite3.SQLITE_CORRUPT: "failed",
            sqlite3.SQLITE_NOTADB: "failed",
        }.get(getattr(exc, "sqlite_errorcode", None), "unknown")


def probe(port, path):
    """直连已核验的本机端口，不跟随重定向或读取业务响应。"""
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)) as conn:
            conn.request("GET", path)
            response = conn.getresponse()
            if response.status == 404:  # 旧版本无探针
                return "unsupported"
            data = json.loads(response.read(512))
            if data.get("app") == "Trade":  # 不把其他服务的 200 视为健康
                if response.status == 503 and data.get("status") in (
                    "busy",
                    "timeout",
                ):  # 不透传错误正文
                    return data["status"]
                return (
                    "ok" if response.status == 200 and data.get("status") == "ok" else "unavailable"
                )
    except TimeoutError:
        return "timeout"
    except Exception:
        pass
    return "unknown"


def trade_process(proc):
    """只在本机核验可执行文件与入口，不收集或导出命令行。"""
    name = proc.name().lower()
    if name in ("smarttradeai.exe", "tradewin.exe", "trade.exe"):  # Windows 打包及安装入口
        return True
    if name.startswith("python"):  # 源码或 console script 入口
        return any(
            Path(arg).name.lower() in {"server.py", "tradewin.py", "trade", "tradewin"}
            for arg in proc.cmdline()[1:3]
        )
    return False


def service(instance):
    """核验 PID、创建时间和监听归属，禁止对未知程序发送请求。"""
    import psutil

    pid, created, port = instance or (None, None, 9119)
    result = {"port": port, "process": "unknown", "listener": "unknown"}
    try:
        if type(pid) is int and pid > 0 and type(created) in (float, int):  # 排除 PID 复用
            proc = psutil.Process(pid)
            result["process"] = (
                "running" if proc.create_time() == created and trade_process(proc) else "stale"
            )
            if result["process"] == "running":  # 只访问该进程实际监听的端口
                for conn in proc.net_connections(kind="tcp"):
                    if (
                        conn.status == "LISTEN"
                        and conn.laddr.port == port
                        and conn.laddr.ip in ("127.0.0.1", "0.0.0.0")
                        and proc.is_running()
                    ):
                        result.update(
                            listener="owned",
                            health=probe(port, "/healthz"),
                            ready=probe(port, "/readyz"),
                        )
                        return result
    except psutil.NoSuchProcess:
        result["process"] = "exited"
    except psutil.Error:
        return result
    try:
        with socket.socket() as sock:
            sock.settimeout(0.4)
            result["listener"] = (
                "occupied_unverified"
                if sock.connect_ex(("127.0.0.1", port)) == 0
                else "unreachable"
            )
    except OSError:
        pass
    return result


# ==== 仅握手，不发送 HTTP 或凭据 ====
def external():
    """仅探测明确配置的官方域名，拒绝任意地址及非公网解析。"""
    path = _get_hermes_home() / "config.yaml"
    if not path.is_file() or path.stat().st_size > LIMIT:  # 缺少可靠配置时跳过
        return "skipped"
    import yaml

    model = yaml.safe_load(path.read_text(encoding="utf-8")).get("model", {})
    host = HOSTS.get(model.get("provider"))
    url = urlsplit(model.get("base_url") or "https://" + (host or ""))
    if (
        not host or url.scheme != "https" or url.netloc not in (host, host + ":443")
    ):  # 自定义代理不探测
        return "skipped"
    stage = "dns"
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for family, kind, proto, _, addr in addresses:
            ip = ipaddress.ip_address(addr[0])
            if not ip.is_global or ip.is_multicast:  # 锁定已解析的公网地址
                continue
            stage = "tcp"
            with socket.socket(family, kind, proto) as sock:
                sock.settimeout(2)
                sock.connect(addr)
                stage = "tls"
                with ssl.create_default_context().wrap_socket(sock, server_hostname=host):
                    return "tls_ok"
        return "skipped"
    except OSError:
        return stage + "_failed"


def collect(cancel=None):
    """并行执行独立检查，保留超时或取消前的安全结果。"""
    results = queue.Queue()

    def timeline():
        """将进程线索保留在采集线程中。"""
        events, instance = history()
        results.put(("events", events[-10:]))
        results.put(("errors", [e for e in events if "error" in e][-5:]))
        for kind, key in (
            (("desktop", "cli", "legacy_start"), "last_launch"),
            (("serving",), "last_server"),
        ):
            results.put((key, next((e for e in reversed(events) if e["event"] in kind), None)))
        status = service(instance)
        if status.get("listener") == "owned":  # 已验证的服务才可标为运行版本
            server = next((e for e in reversed(events) if e["event"] == "serving"), {})
            status["running_version"] = server.get("trade")
        return status

    def run(name, check):
        """隔离缺依赖、权限和配置错误。"""
        try:
            results.put((name, check()))
        except Exception:
            results.put((name, "unknown"))

    checks = {"service": timeline, "quick_check": database, "api": external}
    pending = set(checks)
    deadline = time.monotonic() + 10
    for name, check in checks.items():
        threading.Thread(target=run, args=(name, check), daemon=True).start()
    arch = platform.machine().lower()
    system = platform.system()
    report = {
        "diagnostic_build": version(__version__),
        "diagnostic_python": version(platform.python_version()),
        "os": system if system in ("Windows", "Darwin", "Linux") else "other",
        "os_version": version(
            platform.mac_ver()[0]
            if system == "Darwin"
            else platform.version()
            if system == "Windows"
            else platform.release().split("-")[0]
        ),
        "arch": arch if arch in ("arm64", "aarch64", "amd64", "x86_64", "x86", "i386") else "other",
    }
    while pending and time.monotonic() < deadline and not (cancel and cancel.is_set()):
        try:
            key, value = results.get(timeout=0.1)
            report[key] = value
            pending.discard(key)
        except queue.Empty:
            continue
    for key in pending:
        report[key] = "cancelled" if cancel and cancel.is_set() else "timeout"
    return report


# ==== 本地预览和导出 ====
def summary(data):
    """依据检查结果提示下一步，不推断故障原因。"""
    lines = []
    status = data.get("service")
    if not isinstance(status, dict) or status.get("listener") != "owned":  # 无证据时不重启
        lines.append("未确认 Trade 正在监听，请检查主程序是否已打开。")
    elif status["health"] != "ok":  # 监听存在但无有效响应
        lines.append("服务端口存在，尚未确认程序能响应。请稍后再试。")
    elif status["ready"] != "ok":  # 后台工作线程或数据库尚未响应
        lines.append("服务有响应，业务检查未通过。请稍后再试。")
    else:
        lines.append("本机服务已响应，业务读取检查通过。")
    lines.append(
        "数据库快检"
        + {
            "ok": "通过。",
            "failed": "异常，请保留原文件并联系支持。",
            "missing": "未找到文件。",
            "busy": "遇到占用，请稍后重试。",
        }.get(data["quick_check"], "未完成。")
    )
    lines.append(
        {"tls_ok": "外部接口握手成功，未验证账号和额度。", "skipped": "已跳过外部接口检查。"}.get(
            data["api"], "外部接口连接未确认。"
        )
    )
    lines.append("未检查许可证状态、API Key 是否已配置或 Hermes 是否可用。")
    return "\n".join(lines)


def main():
    """命令行可无界面导出，桌面版点击一次即可检查并预览。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check-ui", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.check_ui:  # 构建冒烟同时验证 Tcl/Tk 和可选依赖确实已打包
        import tkinter

        import psutil
        import yaml

        window = tkinter.Tk()
        window.withdraw()
        window.destroy()
        psutil.Process().create_time()
        yaml.safe_load("{}")
    if args.output:  # 无图形环境也能诊断
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(collect(), stream, ensure_ascii=False, indent=2)
        return
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext

    root = tk.Tk()
    root.title("Smart Trade AI 故障诊断")
    tk.Label(root, text="只在本机生成报告。仅检查连接，不调用模型，不上传数据。").pack(pady=10)
    view = scrolledtext.ScrolledText(root, width=76, height=15, wrap="word", state="disabled")
    view.pack(fill="both", expand=True, padx=12)
    stop = threading.Event()
    done = queue.Queue()
    brief = ""
    details = ""

    def render():
        """默认显示操作建议，按需展开全部报告。"""
        view.configure(state="normal")
        view.delete("1.0", "end")
        view.insert("end", brief + ("\n\n" + details if expanded.get() else ""))
        view.configure(state="disabled")

    def save():
        """只保存已预览的脱敏报告，取消时保留预览。"""
        path = filedialog.asksaveasfilename(
            initialfile=time.strftime("Trade-%Y%m%d-%H%M%S"),
            filetypes=[("文本报告", "*.txt"), ("结构化报告", "*.json")],
            defaultextension=".txt",
        )
        if path:  # 用户主动选择本地保存位置
            try:
                with open(path, "x", encoding="utf-8") as stream:
                    stream.write(
                        details if path.lower().endswith(".json") else brief + "\n\n" + details
                    )
            except OSError:
                messagebox.showwarning("未保存", "请换一个新文件名或选择其他目录。")

    def poll():
        """只在主线程更新界面。"""
        nonlocal brief, details
        try:
            data = done.get_nowait()
        except queue.Empty:
            root.after(100, poll)
            return
        brief = summary(data)
        details = json.dumps(data, ensure_ascii=False, indent=2)
        render()
        start.configure(text="重新诊断", state="normal")
        cancel.configure(state="disabled")
        export.configure(state="normal")

    def begin():
        """启动后台采集，界面可随时取消。"""
        nonlocal brief, details
        brief, details = "正在检查本机服务、数据库和接口连接…", ""
        render()
        stop.clear()
        start.configure(state="disabled", text="正在检查…")
        cancel.configure(state="normal")
        export.configure(state="disabled")
        threading.Thread(target=lambda: done.put(collect(stop)), daemon=True).start()
        poll()

    expanded = tk.BooleanVar()
    tk.Checkbutton(root, text="预览完整报告", variable=expanded, command=render).pack(
        side="right", padx=12
    )
    brief = "点击「开始诊断」即可检查。即使 Trade 无法打开，也可以使用此工具。"
    render()
    start = tk.Button(root, text="开始诊断", command=begin)
    cancel = tk.Button(root, text="取消", command=stop.set, state="disabled")
    export = tk.Button(root, text="保存报告", command=save, state="disabled")
    for button in (start, cancel, export):
        button.pack(side="left", padx=12, pady=12)
    root.mainloop()


if __name__ == "__main__":
    main()
