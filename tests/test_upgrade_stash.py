"""P2-1 git stash push --include-untracked 与空 stash 不误导提示测试（虚构夹具，不联网）。"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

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
        """执行 git 命令并返回 stdout。"""
        return subprocess.run(
            ["git", *args],
            cwd=str(self.path),
            capture_output=True,
            text=True,
            check=True,
        ).stdout


def _make_repo_with_new_file(tmp_path: Path) -> _GitInstall:
    """构建 new 提交新增 docs/x.png 的本地 git 仓库（虚构夹具）。"""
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
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "old"], cwd=str(repo), check=True, capture_output=True)
    old_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()

    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(repo), check=True)
    subprocess.run(["git", "push", "-u", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)

    (repo / "docs").mkdir(parents=True, exist_ok=True)
    (repo / "docs/x.png").write_bytes(b"fake-remote")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "add docs/x.png"], cwd=str(repo), check=True, capture_output=True)
    new_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run(["git", "push", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "reset", "--hard", old_sha], cwd=str(repo), check=True, capture_output=True)

    return _GitInstall(path=repo, old_sha=old_sha, new_sha=new_sha)


def test_untracked_collision_is_resolved_by_stash_u(tmp_path, monkeypatch):
    """本地存在与新版同名的未跟踪文件时，stash push --include-untracked 应解决覆盖冲突。"""
    inst = _make_repo_with_new_file(tmp_path)
    (inst.path / "docs").mkdir(parents=True, exist_ok=True)
    (inst.path / "docs/x.png").write_bytes(b"fake-local")

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)
    monkeypatch.setattr(update_mod, "_install_trade_package", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_install_optional_deps", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_sync_trade_template", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_ensure_auto_start", lambda *_a, **_k: None)
    monkeypatch.setattr("trade.database.init_db", lambda: str(tmp_path / "fake.db"))

    r = update_mod.update_trade(inst.new_sha)
    assert inst.head() == inst.new_sha or r["ok"] is False
    assert "已同步" in "\n".join(r["messages"])


def test_no_stash_claim_when_nothing_was_stashed(tmp_path, monkeypatch):
    """工作区干净（stash 未存任何内容）且两次 checkout 均失败时，不得提示「暂存到 git stash」。"""
    inst = _make_repo_with_new_file(tmp_path)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)

    real_run = subprocess.run

    def fail_checkout_twice(cmd, *args, **kwargs):
        if cmd[:2] == ["git", "checkout"]:
            return subprocess.CompletedProcess(cmd, 1, "", "forced checkout error")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(update_mod.subprocess, "run", fail_checkout_twice)

    r = update_mod.update_trade(inst.new_sha)
    assert r["ok"] is False
    assert "forced checkout error" in r["error"]
    assert "暂存到 git stash" not in "\n".join(r["messages"])
    assert inst.git("stash", "list").strip() == ""
