"""P1-2 技能本地安装、远程同步改跟 stable 与总时限测试（虚构夹具，不联网）。"""

from __future__ import annotations

import subprocess
import time
import urllib.request

from trade.post_install import skills as skills_mod
from trade.post_install import update as update_mod


def test_update_trade_never_hits_network_for_skills(tmp_path, monkeypatch):
    """系统升级过程只从本次检出安装技能，绝不应访问网络下载技能。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    trade_dir = tmp_path / "foreign-trade-assistant"
    trade_dir.mkdir(parents=True, exist_ok=True)
    (trade_dir / "pyproject.toml").write_text(
        '[project]\nname = "smart-trade-ai"\nversion = "9.9.9"\n',
        encoding="utf-8",
    )

    def boom(*_args, **_kwargs):
        raise AssertionError("升级过程不应访问网络下载技能")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr("trade.bootstrap.check_native_architecture", lambda: True)
    monkeypatch.setattr(
        update_mod,
        "_sync_to_update_branch",
        lambda *_a, **_k: subprocess.CompletedProcess(["git"], 0, "", ""),
    )
    monkeypatch.setattr(update_mod, "_install_trade_package", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_install_optional_deps", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_sync_trade_template", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_ensure_auto_start", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "_record_pending_update", lambda *_a, **_k: None)
    monkeypatch.setattr(update_mod, "install_skills", lambda: None)
    monkeypatch.setattr("trade.database.init_db", lambda: str(tmp_path / "fake.db"))
    monkeypatch.setattr(
        update_mod.subprocess,
        "run",
        lambda cmd, *_a, **_k: subprocess.CompletedProcess(cmd, 0, "a" * 40 + "\n", ""),
    )

    r = update_mod.update_trade("a" * 40)
    assert r["ok"] is True


def test_background_sync_follows_update_branch(monkeypatch):
    """技能远程基地址默认跟随 stable，不得硬编码 /main/。"""
    monkeypatch.delenv("TRADE_UPDATE_BRANCH", raising=False)
    assert "/main/" not in skills_mod.skills_raw_base()
    assert skills_mod.skills_raw_base().endswith("/stable/skills")

    monkeypatch.setenv("TRADE_UPDATE_BRANCH", "stable")
    assert skills_mod.skills_raw_base().endswith("/stable/skills")


def test_remote_skill_sync_has_total_deadline(tmp_path, monkeypatch):
    """网络全部超时时，update_skills 必须在总时限内提前中止并返回 aborted_by_deadline=True。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))

    # 虚构夹具：构造 5 个假 skill 目录
    fake_pkg = tmp_path / "fake_skills"
    for i in range(5):
        d = fake_pkg / f"b2b-fake-{i}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text("---\nname: fake\n---\n", encoding="utf-8")

    monkeypatch.setattr(skills_mod, "_get_package_skills_dir", lambda: fake_pkg)
    calls = {"n": 0}

    def fake_urlopen(*_a, **_k):
        calls["n"] += 1
        raise TimeoutError("fake timeout")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    t0 = time.monotonic()
    res = skills_mod.update_skills(total_deadline=0.5)
    assert time.monotonic() - t0 < 2.0
    assert res["aborted_by_deadline"] is True
    # 首个技能重试 3 次失败后即判定网络不可用快断，不应跑满 5*3=15 次
    assert calls["n"] <= 3
