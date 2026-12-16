"""离线诊断、隐私、异常传播与分层探活回归。"""

import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from trade import diagnostic_events as events
from trade import diagnostics as diag


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """隔离配置与诊断事件。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))


def test_offline_export(tmp_path):
    """禁用第三方包时仍能独立导出，不创建业务目录。"""
    output = tmp_path / "result.json"
    subprocess.run(
        [sys.executable, "-S", "-m", "trade.diagnostics", "--output", str(output)],
        timeout=20,
        check=True,
    )
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["quick_check"] == "missing" and report["api"] == "skipped"
    assert list(tmp_path.iterdir()) == [output]


def test_boot_import_failure(tmp_path):
    """没有 Uvicorn 仍保留入口、导入错误与安全堆栈。"""
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import sys; sys.modules['uvicorn']=None; import tradewin; tradewin.main()",
        ],
        timeout=15,
        capture_output=True,
    )
    assert result.returncode
    records, _ = diag.history()
    assert [row["event"] for row in records] == ["desktop", "main_error"]
    assert records[-1]["error"] == "ModuleNotFoundError" and records[-1]["frames"]


def test_private_fields(tmp_path):
    """消息、伪造字段、异常类型及路径均不得流入预览或导出。"""
    marker = "SECRET_CUSTOMER_sk-123_MAIL_QUOTE_CHAT"
    try:
        raise RuntimeError(marker)
    except RuntimeError as exc:
        events.record("thread_error", exc, detail=marker)
    path = tmp_path / "logs/events.jsonl"
    assert marker not in path.read_text(encoding="utf-8")
    with path.open("a", encoding="utf-8") as stream:
        stream.write("bad json\n")
        stream.write(
            json.dumps(
                {
                    "event": "main_error",
                    "trade": marker,
                    "error": marker,
                    "pid": 99,
                    "frames": [[marker, 22]],
                    "extra": {"mail": marker},
                }
            )
            + "\n"
        )
    report = diag.collect()
    assert marker not in json.dumps(report) + diag.summary(report)
    assert report["errors"][-1] == {
        "event": "main_error",
        "error": "other",
        "frames": [["other", 22]],
    }


def test_readonly_db(tmp_path):
    """WAL 可读，损坏时只报状态，许可证与数据库不被修写。"""
    path = tmp_path / "data/trade.db"
    path.parent.mkdir()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE demo (name TEXT)")
        db.commit()
        assert diag.database() == "ok"
    path.write_bytes(b"broken SECRET" * 40)
    before = path.read_bytes()
    assert diag.database() == "failed"
    assert path.read_bytes() == before


def test_unknown_process(monkeypatch):
    """PID 被复用时不发送 HTTP。"""
    import psutil

    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(create_time=lambda: 9))
    monkeypatch.setattr(diag, "probe", lambda *_: pytest.fail("unexpected probe"))
    assert diag.service((1, 4, 9120))["process"] == "stale"


def test_external_probe(tmp_path, monkeypatch):
    """拒绝自定义主机及回环地址，官方目标只执行握手。"""
    config = tmp_path / "config.yaml"
    config.write_text(
        "model: {provider: deepseek, base_url: 'https://other.example'}", encoding="utf-8"
    )
    assert diag.external() == "skipped"
    config.write_text("model: {provider: deepseek, api_key: SECRET}", encoding="utf-8")
    monkeypatch.setattr(
        diag.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 443))]
    )
    assert diag.external() == "skipped"
    from unittest.mock import MagicMock

    sock, tls = MagicMock(), MagicMock()
    monkeypatch.setattr(
        diag.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("1.1.1.1", 443))]
    )
    monkeypatch.setattr(diag.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(diag.ssl, "create_default_context", lambda: tls)
    assert diag.external() == "tls_ok"
    tls.wrap_socket.assert_called_once_with(sock.__enter__(), server_hostname="api.deepseek.com")
    assert not tls.wrap_socket().__enter__().method_calls


async def test_async_and_exit():
    """异步异常保留原处理器，退出分类与异常码可追溯。"""
    app = SimpleNamespace(state=SimpleNamespace())
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    calls = []
    loop.set_exception_handler(lambda _, ctx: calls.append(ctx))
    try:
        async with events.lifespan(app):
            loop.call_exception_handler({"exception": ValueError("secret")})
        assert len(calls) == 1 and app.state.shutdown_seen
    finally:
        loop.set_exception_handler(previous)

    def fail(**kwargs):
        """模拟 Uvicorn 提前退出。"""
        raise SystemExit(3)

    with pytest.raises(SystemExit) as exc:
        events.run_server(fail, app, "127.0.0.1", 9120)
    assert exc.value.code == 3
    events.run_server(lambda **kw: None, app, "127.0.0.1", 9120)
    events.run_server(
        lambda **kw: setattr(app.state, "shutdown_seen", True), app, "127.0.0.1", 9120
    )
    records, _ = diag.history()
    assert [row["event"] for row in records if row["event"] != "serving"] == [
        "async_error",
        "server_exit",
        "unexpected_return",
        "stopped",
    ]
    assert records[2]["code"] == 3


def test_health(tmp_path, monkeypatch):
    """本地事件循环探测独立于业务库，远端不可读取。"""
    from fastapi.testclient import TestClient

    from trade import app

    path = tmp_path / "probe.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE demo (name TEXT)")
    monkeypatch.setattr(app, "_init_db", lambda: path)
    monkeypatch.setattr(app, "_check_license", lambda: (True, ""))
    monkeypatch.setattr("trade.osint.sanctions.loader.start_background_refresh", lambda: None)
    monkeypatch.setattr("trade.memory_curation.start_background_catch_up", lambda: None)
    application = app.create_app()
    app.serve_trade_chat(application)
    with TestClient(application, client=("127.0.0.1", 1234)) as client:
        page = client.get("/trade").text
        assert "__TRADE_STARTED_AT__" not in page and str(app._STARTED_AT) in page
        assert client.get("/readyz").status_code == 200

        async def slow_worker(_fn):
            """模拟业务线程池耗尽，不执行真正的业务操作。"""
            await asyncio.sleep(10)

        with monkeypatch.context() as local:
            local.setattr(app, "run_in_threadpool", slow_worker)
            assert client.get("/readyz").json()["status"] == "timeout"
            assert client.get("/healthz").json()["status"] == "ok"
        path.write_bytes(b"not sqlite" * 60)
        assert client.get("/readyz").status_code == 503
        assert client.get("/healthz").json()["status"] == "ok"
        url = "/api/trade/system/connection?seconds=9&restarted=false"
        assert client.post(url).status_code == 401
        assert (
            client.post(url, headers={"X-Hermes-Session-Token": app._SESSION_TOKEN}).status_code
            == 200
        )
        assert diag.history()[0][-1]["event"] == "reconnected"
    with TestClient(application, client=("192.0.2.1", 1234)) as client:
        assert client.get("/healthz").status_code == client.get("/readyz").status_code == 404


def test_legacy_and_unwritable(tmp_path):
    """旧版启动日志只接受完整白名单格式，目录不可写也不影响调用者。"""
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "startup.log").write_text(
        "started_at=2026-12-15T14:09:00 pid=100 reason=manual version=0.9.80\n"
        "started_at=2026-12-15T14:09:01 pid=200 reason=SECRET version=0.9.80\n",
        encoding="utf-8",
    )
    records, instance = diag.history()
    assert instance is None and len(records) == 1
    assert records[0]["reason"] == "manual" and records[0]["trade"] == "0.9.80"
    (logs / "events.jsonl").mkdir()
    events.record("cli")
    assert diag.history()[0] == records


def test_thread_hook(tmp_path):
    """真实线程未处理异常会被记录，原钩子仍然收到异常。"""
    script = """
import threading
from trade import diagnostic_events
threading.excepthook = lambda args: print('previous')
diagnostic_events.install('cli')
thread = threading.Thread(target=lambda: int('SECRET'))
thread.start()
thread.join()
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", script], timeout=15, capture_output=True, check=True
    )
    assert result.stdout.strip() == b"previous"
    assert diag.history()[0][-1]["event"] == "thread_error"
    assert "SECRET" not in (tmp_path / "logs/events.jsonl").read_text(encoding="utf-8")


def test_shifted_port(monkeypatch):
    """已验证桌面进程顺延到 9120 时分别探测事件循环和业务线程。"""
    import psutil

    conn = SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(port=9120, ip="127.0.0.1"))
    proc = SimpleNamespace(
        create_time=lambda: 10,
        name=lambda: "SmartTradeAI.exe",
        net_connections=lambda kind: [conn],
        is_running=lambda: True,
    )
    monkeypatch.setattr(psutil, "Process", lambda pid: proc)
    monkeypatch.setattr(
        diag, "probe", lambda port, path: "ok" if path == "/healthz" and port == 9120 else "timeout"
    )
    assert diag.service((123, 10, 9120)) == {
        "process": "running",
        "port": 9120,
        "listener": "owned",
        "health": "ok",
        "ready": "timeout",
    }


# ==== 独立入口与证据范围 ====
def test_diagnostic_entry_without_post_install(tmp_path):
    """以 -m 的执行方式加载入口，安装包初始化会抛错时仍输出同一报告。"""
    normal = tmp_path / "normal.json"
    isolated = tmp_path / "isolated.json"
    subprocess.run(
        [sys.executable, "-S", "-m", "trade.diagnostics", "--output", str(normal)],
        check=True,
        timeout=20,
    )
    script = """
import runpy, sys
class BrokenInstall:
    def find_spec(self, fullname, path=None, target=None):
        '''模拟安装模块顶层损坏。'''
        if fullname == 'trade.post_install' or fullname.startswith('trade.post_install.'):
            raise RuntimeError('broken installation')
sys.meta_path.insert(0, BrokenInstall())
runpy.run_module('trade.diagnostics', run_name='__main__', alter_sys=True)
assert not any(name.startswith('trade.post_install') for name in sys.modules)
"""
    subprocess.run(
        [sys.executable, "-S", "-c", script, "--output", str(isolated)], check=True, timeout=20
    )
    assert json.loads(isolated.read_text(encoding="utf-8")) == json.loads(
        normal.read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(
    ("quick", "expected"),
    [
        ("failed", "数据库快检异常"),
        ("missing", "数据库快检未找到文件"),
        ("ok", "数据库快检通过"),
    ],
)
def test_summary_limits_claims_to_probes(quick, expected):
    """探针响应与数据库完整性分开描述，不暗示聊天授权或模型已可用。"""
    report = {
        "service": {"listener": "owned", "health": "ok", "ready": "ok"},
        "quick_check": quick,
        "api": "tls_ok",
    }
    lines = diag.summary(report).splitlines()
    assert lines[0] == "本机服务已响应，业务读取检查通过。"
    assert expected in lines[1]
    assert "未检查许可证状态、API Key 是否已配置或 Hermes 是否可用" in lines[-1]
