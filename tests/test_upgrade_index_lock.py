"""P2-3 残留 .git/index.lock 清理与终端/界面跨进程锁互斥测试（虚构夹具，不联网）。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from trade.post_install import update as update_mod
from trade.post_install import update_job


@dataclass
class _GitInstall:
    """临时本地 git 仓库夹具（虚构夹具）。"""

    path: Path
    old_sha: str
    new_sha: str


def _make_repo(tmp_path: Path) -> _GitInstall:
    """构建带本地 bare origin 的临时 git 仓库（虚构夹具）。"""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)

    repo = tmp_path / "foreign-trade-assistant"
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "fake@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Fake User"], cwd=str(repo), check=True)
    subprocess.run(["git", "checkout", "-b", "stable"], cwd=str(repo), check=True, capture_output=True)

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "smart-trade-ai"\nversion = "0.9.3"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=str(repo), check=True, capture_output=True)
    old_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()

    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(repo), check=True)
    subprocess.run(["git", "push", "-u", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)

    (repo / "f.txt").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "v2"], cwd=str(repo), check=True, capture_output=True)
    new_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run(["git", "push", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "reset", "--hard", old_sha], cwd=str(repo), check=True, capture_output=True)
    return _GitInstall(path=repo, old_sha=old_sha, new_sha=new_sha)


@pytest.mark.parametrize("windows", [True, False])
def test_stale_index_lock_removed_when_no_git_running(tmp_path, windows, monkeypatch):
    """无活跃 git 进程且 index.lock 超过 2 分钟时，升级前应自动清理并继续成功。"""
    inst = _make_repo(tmp_path)
    lock = inst.path / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    old = time.time() - 600
    os.utime(lock, (old, old))

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "_git_process_running_in", lambda repo, windows=None: False)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)
    monkeypatch.setattr(update_mod, "_install_trade_package", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_install_optional_deps", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_sync_trade_template", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_ensure_auto_start", lambda *_a, **_k: None)
    monkeypatch.setattr("trade.database.init_db", lambda: str(tmp_path / "fake.db"))

    r = update_mod.update_trade(inst.new_sha)
    assert r["ok"] is True
    assert not lock.exists()
    assert any("index.lock" in m for m in r["messages"])


def test_fresh_index_lock_with_live_git_is_respected(tmp_path, monkeypatch):
    """存在活跃 git 进程时，不得删除 index.lock，升级应中止并提示。"""
    inst = _make_repo(tmp_path)
    lock = inst.path / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "_git_process_running_in", lambda repo, windows=None: True)

    r = update_mod.update_trade(inst.new_sha)
    assert r["ok"] is False
    assert "正在运行的 git" in r["error"]
    assert lock.exists()


def test_cli_and_ui_share_update_lock(tmp_path, monkeypatch, capsys):
    """子进程持有 update.lock 时，主进程调用 CLI cli_update_trade 必须非 0 退出并打印持锁 PID。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    env = dict(os.environ)
    env["TRADE_HOME"] = str(tmp_path)
    # 启动一个短暂持锁的子进程
    holder_proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import time; from trade.post_install.update_job import acquire_update_lock; "
                "ok, _ = acquire_update_lock(source='ui', job_id='sub-job'); "
                "print('LOCKED' if ok else 'FAIL', flush=True); "
                "time.sleep(10)"
            ),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = holder_proc.stdout.readline().strip()
        assert line == "LOCKED"
        with pytest.raises(SystemExit) as exc_info:
            update_mod.cli_update_trade()
        assert exc_info.value.code != 0
        captured = capsys.readouterr()
        assert str(holder_proc.pid) in captured.err
    finally:
        holder_proc.terminate()
        holder_proc.wait(timeout=5)
        update_job.release_update_lock()
