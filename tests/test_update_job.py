"""P1-1 后台升级任务、状态查询接口与跨进程落盘锁测试（虚构夹具，不联网）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade.api import deps
from trade.app import _create_system_router, _system_rate_lock, _system_rate_map
from trade.post_install import update_job


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    """构造挂载系统路由的测试客户端，隔离 TRADE_HOME 与限流表（虚构夹具）。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr(deps, "_SESSION_TOKEN", "test-update-token")
    update_job.reset_update_job_state()
    with _system_rate_lock:
        _system_rate_map.clear()

    app = FastAPI()
    app.include_router(_create_system_router(), prefix="/api/trade")
    with TestClient(app) as client:
        client.headers.update({"X-Hermes-Session-Token": "test-update-token"})
        yield client
    update_job.reset_update_job_state()


def test_update_returns_job_immediately_and_status_reports_running(app_client, monkeypatch):
    """POST /system/update 应立即返回 job_id，重复 POST 幂等返回同一 job_id，完成后 restart_ready=True。"""
    # 虚构夹具：用 Event 卡住 update_trade，模拟慢网升级
    gate = threading.Event()
    import trade.post_install as post_install_mod

    def fake_update(sha=None, *, on_message=None):
        if on_message:
            on_message("→ Step 3/7: fake step ...")
        gate.wait(5)
        return {
            "ok": True,
            "version": "9.9.9",
            "target_sha": "a" * 40,
            "errors": [],
            "warnings": [],
            "messages": ["→ Step 3/7: fake step ...", "fake done"],
        }

    monkeypatch.setattr(post_install_mod, "update_trade", fake_update)

    t0 = time.monotonic()
    r = app_client.post(
        "/api/trade/system/update",
        json={"target_sha": "a" * 40},
        headers={"X-Confirm-Update": "yes"},
    )
    assert time.monotonic() - t0 < 2.0
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    job = body["job_id"]
    assert job

    s = app_client.get("/api/trade/system/update-status").json()
    assert s["state"] == "running" and s["job_id"] == job

    # 重复点击升级：幂等返回同一 job_id，不再报失败
    r2 = app_client.post(
        "/api/trade/system/update",
        json={"target_sha": "a" * 40},
        headers={"X-Confirm-Update": "yes"},
    )
    assert r2.status_code == 200
    assert r2.json()["job_id"] == job and r2.json()["already_running"] is True

    # 升级中点重启必须返回 409
    r_restart = app_client.post("/api/trade/system/restart")
    assert r_restart.status_code == 409

    # 连续轮询超过 _SYS_MAX（5 次）不应触发 429
    for _ in range(10):
        poll = app_client.get("/api/trade/system/update-status")
        assert poll.status_code == 200

    gate.set()
    for _ in range(50):
        s = app_client.get("/api/trade/system/update-status").json()
        if s["state"] != "running":
            break
        time.sleep(0.05)

    assert s["state"] == "succeeded" and s["restart_ready"] is True
    assert s["step"] == "Step 3/7"


@pytest.mark.parametrize("windows", [True, False])
def test_update_lock_file_stale_pid_is_reclaimed(tmp_path, monkeypatch, windows):
    """锁文件里是不存在的 PID 时，新升级应接管锁并在 update.log 记录「接管过期锁」。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    lock_file = tmp_path / "data" / "update.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    # 虚构一个必然不存在的 PID
    fake_dead_pid = 99999991
    lock_file.write_text(
        json.dumps(
            {
                "pid": fake_dead_pid,
                "started_at": "2026-11-29T00:00:00",
                "started_ts": time.time(),
                "host": "fake-host",
                "source": "cli",
                "job_id": "stale-job",
            }
        ),
        encoding="utf-8",
    )

    ok, payload = update_job.acquire_update_lock(
        source="ui", job_id="new-job", windows=windows
    )
    try:
        assert ok is True
        assert payload is not None and payload["pid"] == os.getpid()
        log_file = tmp_path / "logs" / "update.log"
        assert log_file.is_file()
        assert "接管过期锁" in log_file.read_text(encoding="utf-8")
    finally:
        update_job.release_update_lock(job_id="new-job")


@pytest.mark.parametrize("windows", [True, False])
def test_update_lock_file_live_pid_blocks(tmp_path, monkeypatch, windows):
    """锁文件里是当前存活进程 PID 时，另一个子进程调用 acquire_update_lock 必须拿不到锁。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    ok, _ = update_job.acquire_update_lock(
        source="ui", job_id="live-job", windows=windows
    )
    assert ok is True
    try:
        env = dict(os.environ)
        env["TRADE_HOME"] = str(tmp_path)
        code = (
            "from trade.post_install.update_job import acquire_update_lock; "
            f"ok, holder = acquire_update_lock(source='cli', windows={windows!r}); "
            "print('OK' if ok else f'BLOCKED:{holder.get(\"pid\")}')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert f"BLOCKED:{os.getpid()}" in proc.stdout
    finally:
        update_job.release_update_lock(job_id="live-job")


def test_running_state_on_disk_with_dead_pid_marks_failed(tmp_path, monkeypatch):
    """进程重启后，若落盘状态为 running 但持锁 PID 已死，查询状态应将其置为 failed 并写日志。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    update_job.reset_update_job_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "update_state.json").write_text(
        json.dumps(
            {
                "job_id": "dead-job",
                "state": "running",
                "ok": None,
                "step": "Step 2/7",
                "step_num": 2,
                "step_total": 7,
                "messages": ["→ Step 2/7: fake"],
                "errors": [],
                "warnings": [],
                "restart_ready": False,
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "update.lock").write_text(
        json.dumps(
            {
                "pid": 99999992,
                "started_at": "2026-11-29T00:00:00",
                "started_ts": time.time(),
                "source": "ui",
                "job_id": "dead-job",
            }
        ),
        encoding="utf-8",
    )

    s = update_job.get_update_status()
    assert s["state"] == "failed"
    assert s["restart_ready"] is False
    assert "升级进程已退出" in s["error"]
    assert Path(s["log_path"]).is_file()
