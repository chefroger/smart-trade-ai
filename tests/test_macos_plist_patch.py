"""P1 macOS launchd plist 修补与延迟重载测试（虚构夹具）。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from trade.post_install import update as update_mod
from trade.post_install import update_job as update_job_mod


def _old_plist_xml() -> str:
    """构造缺少日志路径与 --start-reason 的虚构老版本 plist。"""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<plist version=\"1.0\">\n"
        "    <dict>\n"
        "        <key>Label</key>\n"
        "        <string>com.trade.assistant</string>\n"
        "        <key>ProgramArguments</key>\n"
        "        <array>\n"
        "            <string>/usr/local/bin/trade</string>\n"
        "            <string>--no-browser</string>\n"
        "        </array>\n"
        "    </dict>\n"
        "</plist>\n"
    )


class TestMacosPlistPatch:
    def test_1_old_plist_reload_false_skips_launchctl_and_writes_marker(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        plist_file.write_text(_old_plist_xml(), encoding="utf-8")

        calls = []
        monkeypatch.setattr(update_mod.subprocess, "run", lambda *a, **k: calls.append(a))

        update_mod._ensure_auto_start(tmp_path, reload_now=False, windows=False, darwin=True)

        assert calls == []
        patched = plist_file.read_text(encoding="utf-8")
        assert "StandardOutPath" in patched
        assert "StandardErrorPath" in patched
        assert "--start-reason" in patched
        assert "launchd" in patched

        marker = tmp_path / ".trade" / "data" / "plist_reload_pending"
        assert marker.is_file()
        data = json.loads(marker.read_text(encoding="utf-8"))
        assert data["reason"] == "plist_log_paths"

    def test_2_old_plist_reload_true_calls_bootout_then_bootstrap(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        plist_file.write_text(_old_plist_xml(), encoding="utf-8")

        calls = []
        monkeypatch.setattr(update_mod.subprocess, "run", lambda cmd, **_k: calls.append(cmd))

        update_mod._ensure_auto_start(tmp_path, reload_now=True, windows=False, darwin=True)

        assert len(calls) == 2
        assert calls[0][:2] == ["launchctl", "bootout"]
        assert calls[1][:2] == ["launchctl", "bootstrap"]
        assert not (tmp_path / ".trade" / "data" / "plist_reload_pending").exists()

    def test_3_existing_log_keys_noop_and_no_marker(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        orig = (
            "<plist><dict>"
            "<key>StandardOutPath</key><string>/a</string>"
            "<key>StandardErrorPath</key><string>/a</string>"
            "</dict></plist>"
        )
        plist_file.write_text(orig, encoding="utf-8")

        calls = []
        monkeypatch.setattr(update_mod.subprocess, "run", lambda *a, **k: calls.append(a))

        update_mod._ensure_auto_start(tmp_path, reload_now=False, windows=False, darwin=True)

        assert calls == []
        assert plist_file.read_text(encoding="utf-8") == orig
        assert not (tmp_path / ".trade" / "data" / "plist_reload_pending").exists()

    def test_4_missing_plist_creates_new_and_bootstraps_once(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))

        calls = []
        monkeypatch.setattr(update_mod.subprocess, "run", lambda cmd, **_k: calls.append(cmd))

        update_mod._ensure_auto_start(tmp_path, reload_now=False, windows=False, darwin=True)

        plist_file = tmp_path / "Library" / "LaunchAgents" / "com.trade.assistant.plist"
        assert plist_file.is_file()
        assert len(calls) == 1
        assert calls[0][:2] == ["launchctl", "bootstrap"]

    def test_5_start_update_job_never_calls_launchctl_bootout(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        plist_file.write_text(_old_plist_xml(), encoding="utf-8")

        calls = []
        monkeypatch.setattr(update_mod.subprocess, "run", lambda cmd, **_k: calls.append(cmd))

        def fake_update_fn(target_sha=None, *, on_message=None, in_service_process=False):
            update_mod._ensure_auto_start(
                tmp_path,
                reload_now=not in_service_process,
                windows=False,
                darwin=True,
            )
            return {"ok": True, "version": "0.9.66", "target_sha": target_sha or "", "errors": [], "warnings": [], "messages": []}

        res = update_job_mod.start_update_job(None, update_fn=fake_update_fn, windows=False)
        assert res["ok"] is True
        # 等待后台线程结束
        import time
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = update_job_mod.get_update_status()
            if st["state"] != "running":
                break
            time.sleep(0.05)

        assert all("bootout" not in cmd for cmd in calls)
        assert (tmp_path / ".trade" / "data" / "plist_reload_pending").is_file()

    def test_6_corrupt_plist_without_closing_dict_noop(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        corrupt = "<plist><dict><key>Label</key>"
        plist_file.write_text(corrupt, encoding="utf-8")

        calls = []
        monkeypatch.setattr(update_mod.subprocess, "run", lambda *a, **k: calls.append(a))

        update_mod._ensure_auto_start(tmp_path, reload_now=True, windows=False, darwin=True)

        assert calls == []
        assert plist_file.read_text(encoding="utf-8") == corrupt

    def test_source_guard_bootout_only_under_reload_now(self):
        """源码守卫：update.py 中 bootout 只能出现在 reload_now 为真的分支内。"""
        src = Path(update_mod.__file__).read_text(encoding="utf-8")
        idx = src.index("def _ensure_macos_auto_start")
        end = src.index("def _ensure_linux_auto_start")
        body = src[idx:end]
        assert "if reload_now:" in body
        assert body.index("if reload_now:") < body.index('"bootout"')


class TestWatchdogReloadPlist:
    def test_watchdog_reload_plist_uses_bootout_bootstrap_and_clears_marker(self, tmp_path, monkeypatch):
        from trade import restart_watchdog as wd

        pending = tmp_path / "plist_reload_pending"
        pending.write_text("{}", encoding="utf-8")
        plist = tmp_path / "com.trade.assistant.plist"
        plist.write_text("<plist/>", encoding="utf-8")
        log_path = tmp_path / "wd.log"

        calls = []

        def fake_run(cmd, **_k):
            calls.append(cmd)
            return SimpleNamespace(returncode=0, stderr=b"")

        monkeypatch.setattr(wd.subprocess, "run", fake_run)
        monkeypatch.setattr(wd.time, "sleep", lambda _s: None)
        monkeypatch.setattr(wd, "_wait_healthy", lambda *a, **k: True)

        args = SimpleNamespace(
            launchd_label="com.trade.assistant",
            reload_plist=True,
            plist_path=str(plist),
            plist_pending_file=str(pending),
            old_pid=0,
            port=9119,
            timeout=5.0,
            pending_file="",
            pre_sha="",
            repo="",
        )
        rc = wd._run_launchd(args, log_path)
        assert rc == 0
        assert calls[0][:2] == ["launchctl", "bootout"]
        assert calls[1][:2] == ["launchctl", "bootstrap"]
        assert not any("kickstart" in cmd for cmd in calls)
        assert not pending.exists()
