"""P2-2 升级后自动设置 stable@{upstream} -> origin/stable 测试（虚构夹具，不联网）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from trade.post_install import update as update_mod


def test_update_sets_upstream_to_origin_branch(tmp_path: Path, monkeypatch):
    """同步到 stable 后，本地 stable 分支必须自动设置 upstream 为 origin/stable。"""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)

    repo = tmp_path / "foreign-trade-assistant"
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "fake@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Fake User"], cwd=str(repo), check=True)
    subprocess.run(["git", "checkout", "-b", "stable"], cwd=str(repo), check=True, capture_output=True)

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "smart-trade-ai"\nversion = "0.9.2"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=str(repo), check=True, capture_output=True)
    old_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()

    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(repo), check=True)
    subprocess.run(["git", "push", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)

    (repo / "README.txt").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "v2"], cwd=str(repo), check=True, capture_output=True)
    new_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run(["git", "push", "origin", "stable"], cwd=str(repo), check=True, capture_output=True)
    # 回退到无 upstream 的本地分支状态（复现 checkout -B 旧行为）
    subprocess.run(["git", "checkout", "-B", "stable", old_sha], cwd=str(repo), check=True, capture_output=True)

    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)
    monkeypatch.setattr(update_mod, "_install_trade_package", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_install_optional_deps", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_sync_trade_template", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_ensure_auto_start", lambda *_a, **_k: None)
    monkeypatch.setattr("trade.database.init_db", lambda: str(tmp_path / "fake.db"))

    r = update_mod.update_trade(new_sha)
    assert r["ok"] is True

    upstream = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "stable@{upstream}"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert upstream == "origin/stable"
