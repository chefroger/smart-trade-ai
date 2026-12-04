"""打包态（PyInstaller onedir + 内置 Hermes 快照）行为切换与裁剪脚本测试。"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

from scripts.prepare_hermes_snapshot import prune_snapshot_dir
from trade import bootstrap, hermes_compat, hermes_upgrade, packaged


def _make_bundled_root(tmp_path: Path, *, with_version: bool = True) -> Path:
    """构造一个模拟的 PyInstaller 打包根目录（含裁剪版 hermes-agent 与 HERMES_VERSION）。"""
    root = tmp_path / "bundled_app"
    hermes_dir = root / "hermes-agent"
    (hermes_dir / "hermes_cli").mkdir(parents=True)
    (hermes_dir / "hermes_cli" / "__init__.py").write_text("", encoding="utf-8")
    (hermes_dir / "run_agent.py").write_text("class AIAgent: pass\n", encoding="utf-8")
    if with_version:
        (hermes_dir / "HERMES_VERSION").write_text(
            json.dumps(
                {
                    "version": "0.23.6",
                    "tag": "v0.23.6",
                    "commit": "a6d60eda2aa6d0bf59189a79647ca8e35600a141",
                    "built_at": "2026-12-03T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
    return root


class _FakeResponse:
    """模拟 urllib.request.urlopen 上下文管理器。"""

    def __init__(self, body: str) -> None:
        self._buf = io.BytesIO(body.encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


class TestPackagedDetectionAndPaths:
    """验证打包态判定、内置 Hermes 隔离与用户目录保留。"""

    def test_bundled_hermes_isolated_from_machine_install(self, tmp_path, monkeypatch):
        """打包态只认包内 Hermes，不读机器上另装的 HERMES_HOME/hermes-agent。"""
        machine_home = tmp_path / "user_hermes"
        (machine_home / "hermes-agent" / "hermes_cli").mkdir(parents=True)
        bundled = _make_bundled_root(tmp_path)

        monkeypatch.setenv("TRADE_PACKAGED", "1")
        monkeypatch.setenv("TRADE_PACKAGED_ROOT", str(bundled))
        monkeypatch.setenv("HERMES_HOME", str(machine_home))

        resolved = bootstrap._resolve_hermes_checkout()
        assert Path(resolved) == bundled / "hermes-agent"

    def test_adjust_sys_path_does_not_overwrite_hermes_home(self, tmp_path, monkeypatch):
        """打包态注入包内 Hermes 到 sys.path，但绝不把 HERMES_HOME 指向只读安装目录。"""
        bundled = _make_bundled_root(tmp_path)
        monkeypatch.setenv("TRADE_PACKAGED", "1")
        monkeypatch.setenv("TRADE_PACKAGED_ROOT", str(bundled))
        monkeypatch.delenv("HERMES_HOME", raising=False)
        orig_path = list(sys.path)
        try:
            bootstrap._adjust_sys_path()
            assert str(bundled / "hermes-agent") in sys.path
            # HERMES_HOME 必须保持未污染（由用户目录 ~/.hermes 承接配置与记忆）
            assert not packaged.os.environ.get("HERMES_HOME")
        finally:
            sys.path[:] = orig_path

    def test_read_bundled_hermes_version_json_and_missing(self, tmp_path, monkeypatch):
        """包内 HERMES_VERSION 正常解析；缺失时 fail-open 返回 None。"""
        bundled = _make_bundled_root(tmp_path, with_version=True)
        monkeypatch.setenv("TRADE_PACKAGED", "1")
        monkeypatch.setenv("TRADE_PACKAGED_ROOT", str(bundled))

        meta = packaged.read_bundled_hermes_version()
        assert meta is not None
        assert meta["version"] == "0.23.6"
        assert meta["commit"].startswith("a6d60eda")

        (bundled / "hermes-agent" / "HERMES_VERSION").unlink()
        assert packaged.read_bundled_hermes_version() is None


class TestPackagedBehaviorSwitch:
    """验证打包态下关闭自升级、跳过 pm/pip/GitHub 同步、版本检查只给下载链接。"""

    def test_hermes_python_compat_uses_bundled_ok(self, tmp_path, monkeypatch):
        """打包态下 hermes_python_compat 直接认包内快照为 ok，不弹升级面板。"""
        bundled = _make_bundled_root(tmp_path)
        monkeypatch.setenv("TRADE_PACKAGED", "1")
        monkeypatch.setenv("TRADE_PACKAGED_ROOT", str(bundled))

        res = hermes_compat.hermes_python_compat()
        assert res["verdict"] == "ok"
        assert res["fix"] == "none"
        assert res["version"] == "0.23.6"
        assert res["bundled"] is True

    def test_hermes_upgrade_short_circuits_in_packaged_mode(self, monkeypatch):
        """打包态下 start_upgrade 短路返回 rejected，不启动后台线程。"""
        monkeypatch.setenv("TRADE_PACKAGED", "1")
        snap = hermes_upgrade.start_upgrade()
        assert snap.get("rejected")
        assert snap["status"] == hermes_upgrade.IDLE

    def test_bootstrap_skips_pm_pip_and_github_sync(self, monkeypatch):
        """打包态跳过 pm 激活、pip 补装、GitHub skills 后台同步。"""
        monkeypatch.setenv("TRADE_PACKAGED", "1")
        called: list[str] = []
        monkeypatch.setattr(bootstrap, "_pip_install", lambda specs: called.append("pip"))
        monkeypatch.setattr(bootstrap, "_document_deps_missing", lambda: [("anydoc", "firecrawl-anydoc==0.2.4")])

        bootstrap._activate_hermes_env_and_restore_trade_paths()
        bootstrap.ensure_document_deps()
        bootstrap.background_github_skills_sync()
        assert called == []

    def test_check_packaged_update_newer_same_and_offline(self, monkeypatch):
        """版本检查：有新版只给下载链接；已是最新不报更新；断网 fail-open 不抛错。"""
        monkeypatch.delenv("TRADE_DOWNLOAD_URL", raising=False)
        monkeypatch.delenv("TRADE_VERSION_CHECK_URL", raising=False)

        # 1. 有新版（GitHub Releases API 形态）
        res = packaged.check_packaged_update(
            "0.9.71",
            opener=lambda _req, timeout=5.0: _FakeResponse(json.dumps({"tag_name": "v0.9.80"})),
        )
        assert res["ok"] is True
        assert res["has_update"] is True
        assert res["latest_version"] == "0.9.80"
        assert res["download_url"] == packaged.PACKAGED_DOWNLOAD_URL

        # 2. 已是最新（站内 JSON 形态，含自定义 download_url）
        res2 = packaged.check_packaged_update(
            "0.9.80",
            opener=lambda _req, timeout=5.0: _FakeResponse(
                json.dumps({"version": "0.9.80", "download_url": "https://example.com/dl"})
            ),
        )
        assert res2["ok"] is True
        assert res2["has_update"] is False
        assert res2["download_url"] == "https://example.com/dl"

        # 3. 断网 fail-open
        def _offline(_req, timeout=5.0):
            raise urllib.error.URLError("offline")

        res3 = packaged.check_packaged_update("0.9.71", opener=_offline)
        assert res3["ok"] is False
        assert res3["has_update"] is False
        assert res3["packaged"] is True
        assert res3["download_url"] == packaged.PACKAGED_DOWNLOAD_URL


class TestHermesSnapshotPruner:
    """验证 Hermes 快照裁剪脚本剔除非运行目录并写入 HERMES_VERSION。"""

    def test_prune_snapshot_dir_removes_bloat_and_writes_version(self, tmp_path):
        src = tmp_path / "raw_hermes"
        # 运行必需文件
        (src / "hermes_cli").mkdir(parents=True)
        (src / "hermes_cli" / "config.py").write_text("x = 1\n", encoding="utf-8")
        (src / "run_agent.py").write_text("class AIAgent: pass\n", encoding="utf-8")
        (src / "agent").mkdir()
        (src / "agent" / "turn.py").write_text("pass\n", encoding="utf-8")
        # 应裁剪目录与文件
        for bloat_dir in (".git", "tests", "apps", "website", "optional-skills", "ui-tui"):
            d = src / bloat_dir
            d.mkdir(parents=True)
            (d / "big.txt").write_text("X" * 4096, encoding="utf-8")
        (src / "Dockerfile").write_text("FROM python:3.14\n", encoding="utf-8")
        (src / "hermes_cli" / "config.pyc").write_bytes(b"\x00" * 128)

        out = tmp_path / "pruned_hermes"
        meta = prune_snapshot_dir(src, out, version="0.23.6", tag="v0.23.6", commit="abc123")

        assert (out / "hermes_cli" / "config.py").is_file()
        assert (out / "run_agent.py").is_file()
        assert (out / "agent" / "turn.py").is_file()
        for bloat_dir in (".git", "tests", "apps", "website", "optional-skills", "ui-tui"):
            assert not (out / bloat_dir).exists()
        assert not (out / "Dockerfile").exists()
        assert not (out / "hermes_cli" / "config.pyc").exists()

        ver_file = out / "HERMES_VERSION"
        assert ver_file.is_file()
        parsed = json.loads(ver_file.read_text(encoding="utf-8"))
        assert parsed["version"] == "0.23.6"
        assert parsed["commit"] == "abc123"
        assert meta["bytes_before"] > meta["bytes_after"] > 0


def test_tradewin_ensure_stdio_streams_handles_none(monkeypatch):
    """Windows console=False 下 sys.stdout/stderr 为 None 时安全重定向。"""
    import tradewin

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    try:
        tradewin._ensure_stdio_streams()
        assert sys.stdout is not None
        assert sys.stderr is not None
        print("silent-ok")
    finally:
        if sys.stdout is not None:
            sys.stdout.close()
        if sys.stderr is not None:
            sys.stderr.close()


@pytest.mark.asyncio
async def test_api_endpoints_in_packaged_mode(tmp_path, monkeypatch):
    """验证 /api/status、/system/update-preview、/system/update 在打包态的响应。"""
    from fastapi.testclient import TestClient

    from trade import app as app_mod

    bundled = _make_bundled_root(tmp_path)
    monkeypatch.setenv("TRADE_PACKAGED", "1")
    monkeypatch.setenv("TRADE_PACKAGED_ROOT", str(bundled))
    monkeypatch.setattr(
        packaged,
        "check_packaged_update",
        lambda cur: {
            "ok": True,
            "packaged": True,
            "current_version": cur,
            "latest_version": "0.9.99",
            "has_update": True,
            "download_url": "https://example.com/download",
            "message": "发现新版本",
        },
    )

    app = app_mod.create_app()
    client = TestClient(app)
    headers = {"X-Hermes-Session-Token": app_mod._SESSION_TOKEN}

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["packaged"] is True
    assert body["bundled_hermes"]["version"] == "0.23.6"

    r_prev = client.get("/api/trade/system/update-preview", headers=headers)
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["packaged"] is True
    assert prev["has_update"] is True
    assert prev["download_url"] == "https://example.com/download"

    r_upd = client.post("/api/trade/system/update", headers={**headers, "X-Confirm-Update": "yes"})
    assert r_upd.status_code == 200
    upd = r_upd.json()
    assert upd["ok"] is False
    assert upd["packaged"] is True
    assert upd["download_url"]


def test_onboarding_osint_allows_one_free_trial_then_blocks(monkeypatch):
    """试用用户首次引导允许 1 次免费 OSINT 背调，第 2 次恢复 402 付费门禁。"""
    from fastapi import HTTPException

    from trade import database, skill_router
    from trade import license as lic_mod
    from trade.api import chat as chat_api

    database.init_db()
    conn = database.get_connection()
    try:
        conn.execute("DELETE FROM trial_events WHERE kind = 'onboarding_osint'")
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(lic_mod, "license_state", lambda: ("trial", "试用中"))
    monkeypatch.setattr(skill_router, "match_skill_routed", lambda _q: {"name": "b2b-osint"})

    # 第 1 次引导背调：放行
    chat_api._require_paid_chat_skill(
        "请对 acme.com 做背景调查", "", company_id=1, is_onboarding=True
    )

    # 第 2 次引导背调：已用完 1 次体验额度，必须拦截 402
    with pytest.raises(HTTPException) as exc_info:
        chat_api._require_paid_chat_skill(
            "请对 another.com 做背景调查", "", company_id=1, is_onboarding=True
        )
    assert exc_info.value.status_code == 402

    # 普通聊天触发背调（非引导）：直接拦截 402
    with pytest.raises(HTTPException) as exc_info2:
        chat_api._require_paid_chat_skill(
            "请对 third.com 做背景调查", "", company_id=1, is_onboarding=False
        )
    assert exc_info2.value.status_code == 402
