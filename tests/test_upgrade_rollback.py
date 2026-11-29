"""P1-4 回滚前先 stash -u 与回滚失败可照做恢复命令测试（虚构夹具，不联网）。"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from trade.post_install import update as update_mod


@dataclass
class _GitInstall:
    """临时本地 git 仓库夹具（虚构夹具）。"""

    path: Path
    old_sha: str
    new_sha: str

    def head(self) -> str:
        """读取仓库当前 HEAD。"""
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.path),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def git(self, *args: str) -> str:
        """在临时仓库中执行 git 命令并返回 stdout。"""
        return subprocess.run(
            ["git", *args],
            cwd=str(self.path),
            capture_output=True,
            text=True,
            check=True,
        ).stdout


def _setup_repo(tmp_path: Path) -> _GitInstall:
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
    (repo / "static/js").mkdir(parents=True, exist_ok=True)
    (repo / "static/js/api.js").write_text("// v1\n", encoding="utf-8")
    (repo / "other.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "old"], cwd=str(repo), check=True, capture_output=True)
    old_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()

    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(repo), check=True)
    subprocess.run(["git", "push", "-u", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)

    # 新提交修改 other.txt（与 static/js/api.js 不冲突，使 stash pop 成功后再在 pip 失败）
    (repo / "other.txt").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "new"], cwd=str(repo), check=True, capture_output=True)
    new_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run(["git", "push", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "reset", "--hard", old_sha], cwd=str(repo), check=True, capture_output=True)

    return _GitInstall(path=repo, old_sha=old_sha, new_sha=new_sha)


def test_rollback_succeeds_with_local_tracked_change(tmp_path, monkeypatch):
    """存在本地已跟踪文件改动且 pip 失败时，回滚前应 stash -u 并成功退回旧提交。"""
    inst = _setup_repo(tmp_path)
    (inst.path / "static/js/api.js").write_text("// 虚构的本地改动\n", encoding="utf-8")

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)
    monkeypatch.setattr(update_mod, "_install_optional_deps", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_sync_trade_template", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_ensure_auto_start", lambda *_a, **_k: None)
    monkeypatch.setattr("trade.database.init_db", lambda: str(tmp_path / "fake.db"))

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if any("pip" in str(x) for x in cmd):
            return subprocess.CompletedProcess(cmd, 1, "", "fake pip error")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(update_mod.subprocess, "run", fake_run)

    r = update_mod.update_trade(inst.new_sha)
    assert r["ok"] is False
    assert inst.head() == inst.old_sha
    assert "trade-rollback-" in inst.git("stash", "list")
    assert any("git stash pop" in m for m in r["messages"])


@pytest.mark.parametrize("windows", [True, False])
def test_rollback_failure_message_is_actionable(tmp_path, monkeypatch, windows):
    """回滚失败时必须输出可照做的平台恢复命令，且不得包含 --global 或 setx。"""
    inst = _setup_repo(tmp_path)
    msgs: list[str] = []
    warnings: list[str] = []

    def fail_git(cmd, *args, **kwargs):
        if cmd[:2] == ["git", "stash"]:
            return subprocess.CompletedProcess(cmd, 0, "No local changes to save\n", "")
        if cmd[:2] in (["git", "reset"], ["git", "checkout"]):
            return subprocess.CompletedProcess(cmd, 1, "", "forced rollback failure")
        return subprocess.CompletedProcess(cmd, 0, inst.new_sha + "\n", "")

    monkeypatch.setattr(update_mod.subprocess, "run", fail_git)

    ok = update_mod._rollback_checkout(
        inst.path, inst.old_sha, msgs.append, warnings, windows=windows
    )
    assert ok is False
    hint = "\n".join(msgs)
    for must in (
        "cd ",
        "git stash push --include-untracked",
        "git checkout -B stable",
        inst.old_sha[:8],
    ):
        assert must in hint, hint
    assert "--global" not in hint and "setx" not in hint.lower()
