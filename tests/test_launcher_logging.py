"""P2-5 / P3 启动脚本追加写、macOS plist 日志路径与启动记录测试（虚构夹具）。"""

from __future__ import annotations

import pytest


def test_autostart_bat_appends():
    """Windows 开机自启与快捷方式 .bat 必须使用 >> 追加写日志。"""
    from trade.post_install.win_setup import build_autostart_bat, build_open_bat

    assert ' >> "' in build_autostart_bat("python.exe server.py", r"C:\x\trade-autostart.log")
    assert ' >> "' in build_open_bat("python.exe server.py", r"C:\x\trade-open.log")


def test_macos_plist_has_log_paths(tmp_path, monkeypatch):
    """新建与修补旧 macOS launchd plist 都必须包含 StandardOutPath/StandardErrorPath。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    import trade.post_install.update as update_mod

    monkeypatch.setattr(update_mod.subprocess, "run", lambda *a, **k: None)
    update_mod._ensure_macos_auto_start(tmp_path)
    plist = tmp_path / "Library" / "LaunchAgents" / "com.trade.assistant.plist"
    xml = plist.read_text(encoding="utf-8")
    assert "StandardOutPath" in xml and "StandardErrorPath" in xml and "/.trade/logs/" in xml

    # 模拟旧 plist 缺少日志路径，验证自动补齐
    plist.write_text(
        '<?xml version="1.0"?><plist><dict><key>Label</key><string>com.trade.assistant</string></dict></plist>',
        encoding="utf-8",
    )
    update_mod._ensure_macos_auto_start(tmp_path)
    xml2 = plist.read_text(encoding="utf-8")
    assert "StandardOutPath" in xml2 and "StandardErrorPath" in xml2


@pytest.mark.parametrize("reason", ["autostart", "restart", "watchdog", "manual"])
def test_startup_journal_line(tmp_path, monkeypatch, reason):
    """record_startup 必须在 logs/startup.log 记录 started_at、pid 与 reason。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    from trade.app import record_startup

    record_startup(reason=reason)
    line = (tmp_path / "logs" / "startup.log").read_text(encoding="utf-8").splitlines()[-1]
    assert f"reason={reason}" in line and "pid=" in line and "started_at=" in line


def test_p2_4_bat_scripts_include_start_reason():
    """P2-4：Windows 自启与快捷方式 .bat 都必须带上 --start-reason 且保留 >> 追加。"""
    from trade.post_install.win_setup import build_autostart_bat, build_open_bat

    auto = build_autostart_bat("python.exe server.py", r"C:\x\trade-autostart.log")
    op = build_open_bat("python.exe server.py", r"C:\x\trade-open.log")
    assert "--start-reason autostart" in auto and ' >> "' in auto
    assert "--start-reason open" in op and ' >> "' in op


@pytest.mark.parametrize("windows", [True, False])
def test_p2_4_with_start_reason_and_fix_restart_argv(tmp_path, windows):
    """P2-4（虚构夹具）：_with_start_reason 去重替换，且 Windows trade.exe 先换 server.py。"""
    from trade.app import _fix_restart_argv, _with_start_reason

    argv = ["C:\\Apps\\trade.exe" if windows else "server.py", "--no-browser"]
    fixed = _fix_restart_argv(argv, windows=windows)
    if windows:
        assert fixed[0].endswith("server.py")

    out1 = _with_start_reason(fixed, "restart")
    assert out1[-2:] == ["--start-reason", "restart"]

    out2 = _with_start_reason(["server.py", "--start-reason", "open", "--port", "9119"], "restart")
    assert out2 == ["server.py", "--port", "9119", "--start-reason", "restart"]


def test_p2_4_perform_restart_passes_restart_and_watchdog_reasons(tmp_path, monkeypatch):
    """P2-4（虚构夹具）：_perform_restart 普通路径传 restart，watchdog 路径传 watchdog。"""
    import subprocess as sp
    import sys

    from trade import app as app_mod

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_mod, "_get_trade_data_dir", lambda: data_dir)
    monkeypatch.setattr(app_mod, "_kill_gateway", lambda: None)
    monkeypatch.setattr(app_mod, "_launchd_label_if_managed", lambda: "")
    monkeypatch.setattr(sys, "argv", ["server.py", "--no-browser"])

    popens = []
    monkeypatch.setattr(sp, "Popen", lambda cmd, **_kw: popens.append(cmd))

    # 1) 普通重启路径
    app_mod._perform_restart()
    assert len(popens) >= 1
    plain_str = " ".join(popens[-1]) if isinstance(popens[-1], list) else str(popens[-1])
    assert "--start-reason restart" in plain_str

    # 2) watchdog 路径（存在 pending_update.json）
    popens.clear()
    (data_dir / "pending_update.json").write_text('{"pre_update_sha": "abc1234"}', encoding="utf-8")
    app_mod._perform_restart()
    assert len(popens) >= 1
    wd_cmd = popens[-1]
    assert "--start-reason" in wd_cmd and "watchdog" in wd_cmd


def test_p2_4_unknown_reason_sanitized_to_unknown(tmp_path, monkeypatch):
    """P2-4：非白名单 reason 必须记成 unknown，防止日志注入。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    from trade.app import record_startup

    record_startup(reason="bad\ninjected=1")
    line = (tmp_path / "logs" / "startup.log").read_text(encoding="utf-8").splitlines()[-1]
    assert "reason=unknown" in line
    assert "injected=1" not in line


def test_p2_4_tradewin_records_desktop_startup(tmp_path, monkeypatch):
    """P2-4（虚构夹具）：tradewin 启动时记录 reason=desktop 到 startup.log。"""
    import sys
    import types

    import tradewin

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.setup", lambda: None)
    monkeypatch.setattr(tradewin, "_acquire_single_instance", lambda _p: True)
    monkeypatch.setattr(tradewin, "_existing_trade_running", lambda _h, _p: False)
    monkeypatch.setattr(tradewin, "_pick_free_port", lambda _h, _p: 9199)
    monkeypatch.setattr(tradewin, "_write_lock_port", lambda _p, _port: None)
    monkeypatch.setattr("trade.app.create_app", lambda: object())
    monkeypatch.setattr("trade.app._install_cors", lambda _a, _p: None)
    monkeypatch.setattr("trade.app.serve_trade_chat", lambda _a: None)
    monkeypatch.setattr("uvicorn.run", lambda **_kw: None)
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: None)

    fake_wv = types.SimpleNamespace(create_window=lambda *_a, **_kw: None, start=lambda **_kw: None)
    monkeypatch.setitem(sys.modules, "webview", fake_wv)

    with pytest.raises(SystemExit) as exc_info:
        tradewin.main()
    assert exc_info.value.code == 0
    log_file = tmp_path / "logs" / "startup.log"
    assert log_file.is_file()
    assert "reason=desktop" in log_file.read_text(encoding="utf-8")


def test_p3_4_bat_scripts_rotate_before_redirect():
    """P3-4：两个 bat 都包含轮转行与 >> 追加，含空格路径也带引号。"""
    from trade.post_install.win_setup import build_autostart_bat, build_open_bat

    p1 = r"C:\Users\Test User\trade-autostart.log"
    p2 = r"C:\Users\Test User\trade-open.log"
    b1 = build_autostart_bat("python.exe server.py", p1)
    b2 = build_open_bat("python.exe server.py", p2)

    assert f'for %%F in ("{p1}") do if %%~zF GTR 5242880 move /Y "{p1}" "{p1}.1" >nul' in b1
    assert f' >> "{p1}" 2>&1' in b1
    assert b1.index("move /Y") < b1.index(">>")

    assert f'for %%F in ("{p2}") do if %%~zF GTR 5242880 move /Y "{p2}" "{p2}.1" >nul' in b2
    assert f' >> "{p2}" 2>&1' in b2
    assert b2.index("move /Y") < b2.index(">>")


def test_p3_4_rotate_oversized_logs_permission_error_warns(tmp_path, monkeypatch):
    """P3-4（虚构夹具）：_rotate_oversized_logs 遇到 PermissionError 时写入 server.log 警告，不抛异常。"""
    from trade import app as app_mod

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    big_log = log_dir / "trade-autostart.log"
    big_log.write_bytes(b"x" * 128)

    monkeypatch.setattr(
        app_mod.os,
        "replace",
        lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("file in use")),
    )

    app_mod._configure_server_logging()
    app_mod._rotate_oversized_logs(max_bytes=64)

    server_log = log_dir / "server.log"
    assert server_log.is_file()
    assert "启动日志轮转失败" in server_log.read_text(encoding="utf-8")
