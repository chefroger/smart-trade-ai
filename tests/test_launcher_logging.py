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
