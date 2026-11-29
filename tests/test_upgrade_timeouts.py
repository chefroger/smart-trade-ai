"""P1-3 升级过程 git/pip 超时统一捕获、按致命失败处理并回滚测试（虚构夹具，不联网）。"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from trade.post_install import update as update_mod


@dataclass
class _GitInstallFixture:
    """临时 TRADE_HOME 下的真实本地 git 仓库夹具（虚构夹具）。"""

    trade_home: Path
    path: Path
    old_sha: str
    new_sha: str

    def head(self) -> str:
        """读取仓库当前 HEAD SHA。"""
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.path),
            capture_output=True,
            text=True,
            check=True,
        )
        return r.stdout.strip()


def _make_git_install(tmp_path: Path) -> _GitInstallFixture:
    """构建带本地 bare origin 的临时 git 仓库，含 old 和 new 两个提交（虚构夹具）。"""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)

    repo = tmp_path / "foreign-trade-assistant"
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "fake@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Fake User"], cwd=str(repo), check=True)
    subprocess.run(["git", "checkout", "-b", "stable"], cwd=str(repo), check=True, capture_output=True)

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "smart-trade-ai"\nversion = "0.9.1"\n',
        encoding="utf-8",
    )
    (repo / "requirements.txt").write_text("fastapi>=0.100\n", encoding="utf-8")
    (repo / "app.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "old"], cwd=str(repo), check=True, capture_output=True)
    old_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()

    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(repo), check=True)
    subprocess.run(["git", "push", "-u", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)

    # 在本地再做一个 new 提交推到 origin/stable，然后把本地回退到 old_sha
    (repo / "app.txt").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "new"], cwd=str(repo), check=True, capture_output=True)
    new_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run(["git", "push", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "reset", "--hard", old_sha], cwd=str(repo), check=True, capture_output=True)

    return _GitInstallFixture(trade_home=tmp_path, path=repo, old_sha=old_sha, new_sha=new_sha)


def _matches(stage: str, cmd: list[str]) -> bool:
    """判断子进程命令是否命中待注入超时的阶段。"""
    joined = " ".join(str(x) for x in cmd)
    if stage == "pip_requirements":
        return "pip" in joined and "-r" in cmd
    if stage == "pip_editable":
        return "pip" in joined and "-e" in cmd
    if stage == "git_fetch":
        return cmd[:2] == ["git", "fetch"]
    if stage == "git_checkout":
        return cmd[:2] == ["git", "checkout"]
    return False


@pytest.mark.parametrize("stage", ["pip_requirements", "pip_editable", "git_fetch", "git_checkout"])
def test_timeout_is_fatal_and_rolls_back(stage, tmp_path, monkeypatch):
    """git/pip 任一关键阶段超时都必须返回 ok=False、携带超时错误并回滚到升级前提交。"""
    inst = _make_git_install(tmp_path)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)
    monkeypatch.setattr(update_mod, "_install_optional_deps", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_sync_trade_template", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_ensure_auto_start", lambda *_a, **_k: None)
    monkeypatch.setattr("trade.database.init_db", lambda: str(tmp_path / "fake.db"))

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if _matches(stage, cmd):
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 60))
        if any("pip" in str(x) for x in cmd):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(update_mod.subprocess, "run", fake_run)

    r = update_mod.update_trade(inst.new_sha)
    assert r["ok"] is False
    assert any("超时" in e or "timed out" in e for e in r["errors"]), r["errors"]
    assert inst.head() == inst.old_sha
