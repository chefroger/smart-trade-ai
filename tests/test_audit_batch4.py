"""批次 4 审计收尾回归测试：卸载/打包/安装脚本（P1-8/P2-24/P2-25/P2-28/P2-34）与 Hermes 边界（P2-30/P2-31/P2-32/P2-33）。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestInstallerAndPackagingAuditBatch4:
    """P1-8 / P2-24 / P2-25 / P2-28 / P2-34 静态与行为回归测试。"""

    def test_p1_8_and_p2_24_inno_uninstall_cleans_task_lnk_and_custom_env(self):
        """P1-8 & P2-24：卸载脚本无条件删计划任务与 Trade.lnk，并动态读取 TRADE_HOME/HERMES_HOME。"""
        iss = (ROOT / "installer" / "smart-trade-ai.iss").read_text(encoding="utf-8")
        assert iss.count("procedure CurUninstallStepChanged") == 1
        assert '/delete /tn "SmartTradeAI" /f' in iss
        assert "Trade.lnk" in iss
        assert "GetEnv('TRADE_HOME')" in iss
        assert "GetEnv('HERMES_HOME')" in iss

    def test_p2_25_install_core_aborts_on_git_pull_failure(self):
        """P2-25：install-core.ps1 在 git pull/fetch/checkout 失败时返回 $false 中止安装。"""
        ps1 = (ROOT / "scripts" / "install-core.ps1").read_text(encoding="utf-8")
        assert "继续使用现有代码" not in ps1
        assert "中止安装" in ps1

    def test_p2_28_and_p2_34_pyinstaller_spec_includes_references_and_requires_snapshot(self):
        """P2-28 & P2-34：pyinstaller.spec 打包 skills/*/references 且默认强制要求 Hermes 快照。"""
        spec = (ROOT / "pyinstaller.spec").read_text(encoding="utf-8")
        assert 'skills/{_skill_d.name}/references' in spec
        assert "TRADE_ALLOW_MISSING_HERMES_SNAPSHOT" in spec
        assert "elif not _allow_missing_snapshot:" in spec

    def test_p2_28_bootstrap_local_skills_sync_copies_references(self, tmp_path, monkeypatch):
        """P2-28：_local_skills_sync 同步 SKILL.md 时一并同步 references/ 配套文件。"""
        import sys
        import types

        from trade import bootstrap

        proj_skills = tmp_path / "proj_skills"
        osint_refs = proj_skills / "b2b-osint" / "references"
        osint_refs.mkdir(parents=True)
        (proj_skills / "b2b-osint" / "SKILL.md").write_text("# osint\n", encoding="utf-8")
        (osint_refs / "qa_pairs.md").write_text("# qa\n", encoding="utf-8")

        hermes_home = tmp_path / ".hermes"
        fake_hc = types.SimpleNamespace(get_hermes_home=lambda: hermes_home)
        monkeypatch.setitem(sys.modules, "hermes_constants", fake_hc)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        # _MEIPASS / "skills" 指向 proj_skills
        (tmp_path / "skills").symlink_to(proj_skills)

        bootstrap._local_skills_sync()
        dst_ref = hermes_home / "skills" / "b2b-osint" / "references" / "qa_pairs.md"
        assert dst_ref.is_file()
        assert dst_ref.read_text(encoding="utf-8") == "# qa\n"


class TestHermesAndSearchAuditBatch4:
    """P2-30 / P2-31 / P2-32 / P2-33 回归测试。"""

    def test_p2_30_prompt_no_fake_database_tool(self):
        """P2-30：prompt.py 不得承诺不存在的 `database` 工具。"""
        from trade.prompt import COMPANY_ISOLATION_BLOCK

        assert "from `database` tool" not in COMPANY_ISOLATION_BLOCK

    def test_p2_31_start_upgrade_concurrent_idempotent(self, monkeypatch):
        """P2-31：并发调用 start_upgrade() 只启动一个升级线程，不出现双升级竞态。"""
        from trade import hermes_upgrade as hu
        from trade import packaged

        monkeypatch.setattr(packaged, "is_packaged", lambda: False)
        monkeypatch.setattr(hu, "_not_applicable_reason", lambda: (time.sleep(0.05), None)[1])
        monkeypatch.setattr(hu, "_hermes_launcher", lambda: "/usr/local/bin/hermes")

        started: list[str] = []
        monkeypatch.setattr(hu, "_run_upgrade", lambda launcher: started.append(launcher))

        with hu._lock:
            hu._state["status"] = hu.IDLE

        try:
            t1 = threading.Thread(target=hu.start_upgrade)
            t2 = threading.Thread(target=hu.start_upgrade)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            time.sleep(0.1)
            assert len(started) == 1
        finally:
            with hu._lock:
                hu._state["status"] = hu.IDLE

    def test_p2_32_linkedin_empty_tavily_falls_back_to_deepseek(self, monkeypatch):
        """P2-32：LinkedIn 路由 Tavily 返回空结果时，继续尝试 DeepSeek 后端。"""
        from trade import deepseek_search as ds

        monkeypatch.setattr(
            ds,
            "_fallback_to_tavily_search",
            lambda *a, **kw: {"success": True, "provider": "tavily", "data": {"web": []}},
        )
        monkeypatch.setattr(
            ds,
            "deepseek_search_raw",
            lambda *a, **kw: {
                "results": [{"title": "Alice CEO", "url": "https://linkedin.com/in/alice", "summary": "ok"}],
                "billable_calls": 1,
            },
        )
        monkeypatch.setattr(ds, "_record_search_usage_safe", lambda **kw: None)

        client = ds.DeepSeekWebSearchImpl()
        res = client.search("site:linkedin.com/in Alice CEO", limit=5)
        assert res["provider"] == "deepseek"
        assert len(res["data"]["web"]) == 1

    def test_p2_33_cron_list_filtered_by_company_and_unbound_allowed(self, tmp_path, monkeypatch):
        """P2-33：list 返回体按公司过滤不跨司暴露，且未绑定公司（Gateway）仍放行。"""
        from trade import cron_binding as cb
        from trade import database

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()
        conn = database.get_connection()
        try:
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (1, 'Co1', 'co1', 1)")
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (2, 'Co2', 'co2', 1)")
            conn.commit()
        finally:
            conn.close()

        cb.bind_job("j1", 1)
        cb.bind_job("j2", 2)

        raw = json.dumps({"jobs": [{"id": "j1", "name": "A"}, {"id": "j2", "name": "B"}]})
        filtered = json.loads(cb.filter_cron_list_result(raw, 1))
        assert [j["id"] for j in filtered["jobs"]] == ["j1"]

        # Gateway 未绑定公司（cid=None）放行
        assert cb.filter_cron_list_result(raw, None) == raw
        monkeypatch.setattr(cb, "_current_company_id", lambda: None)
        assert cb.on_pre_tool_call("cronjob_manage", {"action": "run", "job_id": "j2"}) is None

        # 绑定公司 1 时，查公司 2 的 job_id 被拦截
        monkeypatch.setattr(cb, "_current_company_id", lambda: 1)
        blocked = cb.on_pre_tool_call("cronjob_manage", {"action": "list", "job_id": "j2"})
        assert blocked and blocked["action"] == "block"
