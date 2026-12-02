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

    def test_perform_restart_does_not_pass_reload_plist_when_pending_exists(
        self, tmp_path, monkeypatch,
    ):
        """方案 A：存在 plist_reload_pending 时，_perform_restart 不传 --reload-plist，退回 kickstart 且保留标记。"""
        from unittest.mock import MagicMock

        from trade import app as app_mod
        from trade import restart_watchdog as wd

        marker = tmp_path / "plist_reload_pending"
        marker.write_text('{"reason": "plist_log_paths"}', encoding="utf-8")

        fake_popen = MagicMock()
        monkeypatch.setattr(app_mod, "_get_trade_data_dir", lambda: tmp_path)
        monkeypatch.setattr(app_mod, "_launchd_label_if_managed", lambda: "com.trade.assistant")
        monkeypatch.setattr(app_mod, "_kill_gateway", lambda: None)
        monkeypatch.setattr(app_mod._sp, "Popen", fake_popen)

        app_mod._perform_restart()

        assert fake_popen.called
        cmd = fake_popen.call_args[0][0]
        assert "trade.restart_watchdog" in cmd
        assert "--launchd-label" in cmd
        assert cmd[cmd.index("--launchd-label") + 1] == "com.trade.assistant"
        assert "--reload-plist" not in cmd
        assert "--plist-path" not in cmd
        assert "--plist-pending-file" not in cmd
        assert marker.is_file()

        # 同时验证 watchdog 在未传 --reload-plist 时走 kickstart 且不会误删 plist_reload_pending
        calls = []

        def fake_run(argv, **_k):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stderr=b"")

        monkeypatch.setattr(wd.subprocess, "run", fake_run)
        monkeypatch.setattr(wd.time, "sleep", lambda _s: None)
        monkeypatch.setattr(wd, "_wait_healthy", lambda *a, **k: True)

        args = SimpleNamespace(
            launchd_label="com.trade.assistant",
            reload_plist=False,
            plist_path="",
            plist_pending_file="",
            old_pid=0,
            port=9119,
            timeout=5.0,
            pending_file=str(tmp_path / "pending_update.json"),
            pre_sha="",
            repo="",
        )
        rc = wd._run_launchd(args, tmp_path / "wd.log")
        assert rc == 0
        assert len(calls) == 1
        assert calls[0][:2] == ["launchctl", "kickstart"]
        assert not any("bootout" in c or "bootstrap" in c for c in calls)
        assert marker.is_file()


class TestCliTradeUpdateLaunchdCheck:
    """P2：终端运行 trade-update 时根据 launchctl list 的 PID 列判断任务是否在跑，而非比对当前 PID。"""

    def test_cli_trade_update_skips_bootout_when_launchd_job_running(
        self, tmp_path, monkeypatch, capsys,
    ):
        """launchctl list 中该 label 有数字 PID（与当前 CLI PID 不同）时，CLI 不调用 bootout/bootstrap 并写标记。"""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        plist_file.write_text(_old_plist_xml(), encoding="utf-8")

        calls = []

        def fake_run(cmd, **_k):
            calls.append(cmd)
            if cmd == ["launchctl", "list"]:
                # 使用明显不同于当前测试进程 PID 的数字，验证不再按自身 PID 过滤
                return SimpleNamespace(
                    returncode=0,
                    stdout="PID\tStatus\tLabel\n999999\t0\tcom.trade.assistant\n",
                )
            return SimpleNamespace(returncode=0, stdout="")

        monkeypatch.setattr(update_mod.subprocess, "run", fake_run)

        assert update_mod._launchd_label_if_running(darwin=True) == "com.trade.assistant"
        reload_now = update_mod._should_reload_macos_plist(
            in_service_process=False, darwin=True,
        )
        assert reload_now is False

        update_mod._ensure_auto_start(
            tmp_path, reload_now=reload_now, windows=False, darwin=True,
        )

        # 只调用过 launchctl list，未调用 bootout / bootstrap
        assert all(c[:2] == ["launchctl", "list"] for c in calls)
        assert (tmp_path / ".trade" / "data" / "plist_reload_pending").is_file()
        out = capsys.readouterr().out
        assert "下次登录后生效" in out

    def test_cli_trade_update_reloads_when_launchd_job_not_running(
        self, tmp_path, monkeypatch,
    ):
        """launchctl list 中 PID 为 '-' 或无该 label 时，CLI 允许 reload_now=True 执行 bootout+bootstrap。"""
        for idx, list_stdout in enumerate(
            [
                "PID\tStatus\tLabel\n-\t0\tcom.trade.assistant\n",
                "PID\tStatus\tLabel\n12345\t0\tcom.example.other\n",
            ]
        ):
            case_home = tmp_path / f"case_{idx}"
            monkeypatch.setenv("HOME", str(case_home))
            monkeypatch.setenv("TRADE_HOME", str(case_home / ".trade"))
            plist_dir = case_home / "Library" / "LaunchAgents"
            plist_dir.mkdir(parents=True)
            plist_file = plist_dir / "com.trade.assistant.plist"
            plist_file.write_text(_old_plist_xml(), encoding="utf-8")

            calls = []

            def fake_run(cmd, *, _stdout=list_stdout, _calls=calls, **_k):
                _calls.append(cmd)
                if cmd == ["launchctl", "list"]:
                    return SimpleNamespace(returncode=0, stdout=_stdout)
                return SimpleNamespace(returncode=0, stdout="")

            monkeypatch.setattr(update_mod.subprocess, "run", fake_run)

            assert update_mod._launchd_label_if_running(darwin=True) == ""
            reload_now = update_mod._should_reload_macos_plist(
                in_service_process=False, darwin=True,
            )
            assert reload_now is True

            update_mod._ensure_auto_start(
                case_home, reload_now=reload_now, windows=False, darwin=True,
            )

            non_list_calls = [c for c in calls if c != ["launchctl", "list"]]
            assert len(non_list_calls) == 2
            assert non_list_calls[0][:2] == ["launchctl", "bootout"]
            assert non_list_calls[1][:2] == ["launchctl", "bootstrap"]
            assert not (case_home / ".trade" / "data" / "plist_reload_pending").exists()

    def test_in_service_process_never_reloads_regardless_of_launchctl_state(
        self, monkeypatch,
    ):
        """服务进程内（in_service_process=True）无论 launchd 任务是否在跑，都禁止 bootout。"""
        calls = []

        def fake_run(cmd, **_k):
            calls.append(cmd)
            return SimpleNamespace(returncode=0, stdout="PID\tStatus\tLabel\n-\t0\tcom.trade.assistant\n")

        monkeypatch.setattr(update_mod.subprocess, "run", fake_run)

        assert update_mod._should_reload_macos_plist(
            in_service_process=True, darwin=True,
        ) is False
        # 守住 P1：服务进程内短路返回 False，甚至不依赖 launchctl 探测
        assert calls == []

    def test_plist_with_env_dict_puts_log_paths_at_top_level(self, tmp_path, monkeypatch):
        """含 EnvironmentVariables 嵌套 <dict> 的旧 plist：日志键必须落在顶层而非 EnvironmentVariables 内。"""
        import plistlib

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        plist_file.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<plist version="1.0">\n'
            "<dict>\n"
            "    <key>Label</key><string>com.trade.assistant</string>\n"
            "    <key>ProgramArguments</key>\n"
            "    <array><string>/usr/local/bin/trade</string><string>--no-browser</string></array>\n"
            "    <key>EnvironmentVariables</key>\n"
            "    <dict>\n"
            "        <key>TRADE_HOME</key><string>/tmp/.trade</string>\n"
            "    </dict>\n"
            "</dict>\n"
            "</plist>\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(update_mod.subprocess, "run", lambda *a, **k: None)
        update_mod._ensure_auto_start(tmp_path, reload_now=False, windows=False, darwin=True)

        parsed = plistlib.loads(plist_file.read_bytes())
        assert "StandardOutPath" in parsed
        assert "StandardErrorPath" in parsed
        assert parsed["StandardOutPath"].endswith("/.trade/logs/trade-launchd.log")
        assert "StandardOutPath" not in parsed["EnvironmentVariables"]
        assert "StandardErrorPath" not in parsed["EnvironmentVariables"]
        assert parsed["EnvironmentVariables"]["TRADE_HOME"] == "/tmp/.trade"
        assert "--start-reason" in parsed["ProgramArguments"]

    def test_plist_self_heals_misplaced_log_paths_inside_env_dict(self, tmp_path, monkeypatch):
        """曾被旧版误把日志键写进 EnvironmentVariables 的 plist 必须自动迁回顶层。"""
        import plistlib

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TRADE_HOME", str(tmp_path / ".trade"))
        plist_dir = tmp_path / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True)
        plist_file = plist_dir / "com.trade.assistant.plist"
        plist_file.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<plist version="1.0">\n'
            "<dict>\n"
            "    <key>Label</key><string>com.trade.assistant</string>\n"
            "    <key>EnvironmentVariables</key>\n"
            "    <dict>\n"
            "        <key>TRADE_HOME</key><string>/tmp/.trade</string>\n"
            "        <key>StandardOutPath</key><string>/old/trade-launchd.log</string>\n"
            "        <key>StandardErrorPath</key><string>/old/trade-launchd.log</string>\n"
            "    </dict>\n"
            "</dict>\n"
            "</plist>\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(update_mod.subprocess, "run", lambda *a, **k: None)
        update_mod._ensure_auto_start(tmp_path, reload_now=False, windows=False, darwin=True)

        parsed = plistlib.loads(plist_file.read_bytes())
        assert parsed["StandardOutPath"].endswith("/.trade/logs/trade-launchd.log")
        assert parsed["StandardErrorPath"].endswith("/.trade/logs/trade-launchd.log")
        assert "StandardOutPath" not in parsed["EnvironmentVariables"]
        assert "StandardErrorPath" not in parsed["EnvironmentVariables"]
        assert (tmp_path / ".trade" / "data" / "plist_reload_pending").is_file()

    def test_cli_trade_update_conservatively_skips_bootout_when_launchctl_fails(self, monkeypatch):
        """审计 H1：launchctl list 失败/超时/非零时无法确认服务未跑，保守返回 False 不执行 bootout。"""
        # 情况 1：launchctl 返回非零
        monkeypatch.setattr(
            update_mod.subprocess,
            "run",
            lambda *_a, **_k: SimpleNamespace(returncode=1, stdout=""),
        )
        assert update_mod._should_reload_macos_plist(
            in_service_process=False, darwin=True,
        ) is False

        # 情况 2：launchctl 抛 OSError
        def _boom(*_a, **_k):
            raise OSError("launchctl unavailable")

        monkeypatch.setattr(update_mod.subprocess, "run", _boom)
        assert update_mod._should_reload_macos_plist(
            in_service_process=False, darwin=True,
        ) is False
