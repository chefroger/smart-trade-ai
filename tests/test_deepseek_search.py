"""DeepSeek Search/Fetch 双轨后端、插件注册、config 写入、doctor 与记账测试。"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from trade import bootstrap, doctor, usage
from trade.database import init_db
from trade.deepseek_search import (
    DeepSeekWebSearchImpl,
    clamp_search_count,
    deepseek_search_raw,
    on_web_post_tool_call,
    split_search_query,
)

# ==== A1 / A2 / A3：参数处理、正常返回与 fallback =============================

class TestQueryAndCount:
    def test_clamp_search_count(self):
        assert clamp_search_count(0) == 1
        assert clamp_search_count(-5) == 1
        assert clamp_search_count(100) == 50
        assert clamp_search_count(12) == 12
        assert clamp_search_count("bad") == 5

    def test_split_long_dork_under_128(self):
        dork = (
            'site:linkedin.com/in ("Purchasing Manager" OR "Procurement Director") '
            '("ACME Industrial" OR "ACME Trading") ("Dubai" OR "UAE") email'
        )
        assert len(dork) > 128
        chunks = split_search_query(dork)
        assert len(chunks) >= 2
        assert all(len(c) <= 128 for c in chunks)

    def test_long_query_splits_and_dedups(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        calls = []

        def fake_post(url, payload, headers, timeout):
            calls.append(payload)
            assert len(payload["query"]) <= 128
            assert 1 <= payload["count"] <= 50
            return 200, {
                "results": [
                    {"title": "ACME", "url": "https://acme.example.com", "summary": "Profile"},
                    {"title": f"Extra {len(calls)}", "url": f"https://ex{len(calls)}.com", "snippet": "info"},
                ]
            }

        long_q = " ".join([f"keyword{i}" for i in range(30)])
        assert len(long_q) > 128
        res = deepseek_search_raw(long_q, count=80, http_post=fake_post)
        assert len(calls) >= 2
        urls = [r["url"] for r in res["results"]]
        assert urls.count("https://acme.example.com") == 1
        assert res["billable_calls"] == len(calls)


class TestProviderSearchAndFallback:
    def test_a1_search_and_extract_deepseek_only(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        def fake_post(url, payload, headers, timeout):
            if url.endswith("/search"):
                return 200, {
                    "results": [
                        {"title": "DeepSeek", "url": "https://deepseek.com", "summary": "AI"}
                    ]
                }
            return 200, {"title": "Page Title", "content": "Extracted body"}

        prov = DeepSeekWebSearchImpl(http_post=fake_post)
        sres = prov.search("DeepSeek", limit=3)
        assert sres["success"] is True
        assert sres["provider"] == "deepseek"
        assert sres["data"]["web"][0]["url"] == "https://deepseek.com"
        assert sres["data"]["web"][0]["description"] == "AI"

        eres = prov.extract(["https://deepseek.com"])
        assert len(eres) == 1
        assert eres[0]["content"] == "Extracted body"
        assert eres[0]["metadata"]["provider"] == "deepseek"

    @pytest.mark.parametrize("err_code", [402, 429, 503, "timeout"])
    def test_a2_fallback_to_tavily_on_error(self, monkeypatch, err_code):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")

        def fake_post(url, payload, headers, timeout):
            if "deepseek.com" in url:
                if err_code == "timeout":
                    raise TimeoutError("timed out")
                return err_code, {"error": {"message": f"err {err_code}"}}
            return 200, {
                "results": [
                    {"title": "Tavily Hit", "url": "https://tavily.example", "content": "fallback"}
                ]
            }

        prov = DeepSeekWebSearchImpl(http_post=fake_post)
        res = prov.search("test query", limit=3)
        assert res["success"] is True
        assert res["provider"] == "tavily"
        assert res["fallback_from"] == "deepseek"
        assert res["data"]["web"][0]["title"] == "Tavily Hit"

    def test_a2_no_tavily_returns_explicit_error(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        def fake_post(url, payload, headers, timeout):
            return 402, {"error": {"message": "Insufficient Balance"}}

        prov = DeepSeekWebSearchImpl(http_post=fake_post)
        res = prov.search("test query", limit=3)
        assert res["success"] is False
        assert res["provider"] == "deepseek"
        assert "402" in res["error"]

    def test_linkedin_routes_to_tavily_first_and_fail_open(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
        called_urls = []

        def fake_post(url, payload, headers, timeout):
            called_urls.append(url)
            return 200, {
                "results": [
                    {"title": "John Doe - LinkedIn", "url": "https://www.linkedin.com/in/johndoe", "content": "Buyer"}
                ]
            }

        prov = DeepSeekWebSearchImpl(http_post=fake_post)
        res = prov.search('site:linkedin.com/in "Purchasing" "Bosch"', limit=3)
        assert res["success"] is True
        assert res["provider"] == "tavily"
        assert res["route_reason"] == "linkedin"
        assert all("deepseek.com" not in u for u in called_urls)

        # 未配 Tavily 时降级回 DeepSeek（不阻断）
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        called_urls.clear()
        res2 = prov.search('site:linkedin.com/in "Purchasing" "Bosch"', limit=3)
        assert res2["success"] is True
        assert res2["provider"] == "deepseek"
        assert any("deepseek.com" in u for u in called_urls)


# ==== A4：插件注册与守卫 ======================================================

class TestPluginRegistration:
    def test_a4_registers_only_when_trade_host_set(self, monkeypatch):
        from trade import hermes_chat_memory_plugin as plugin

        monkeypatch.delenv("TRADE_HOST", raising=False)
        ctx = MagicMock()
        plugin.register(ctx)
        ctx.register_web_search_provider.assert_not_called()

        monkeypatch.setenv("TRADE_HOST", "1")
        ctx2 = MagicMock()
        plugin.register(ctx2)
        ctx2.register_web_search_provider.assert_called_once()
        registered = ctx2.register_web_search_provider.call_args[0][0]
        assert registered.name == "deepseek"

    def test_a4_fail_open_when_register_missing_or_raises(self, monkeypatch, caplog):
        from trade import hermes_chat_memory_plugin as plugin

        monkeypatch.setenv("TRADE_HOST", "1")

        class OldCtx:
            def register_tool(self, **_kw):
                pass

        with caplog.at_level(logging.WARNING):
            plugin.register(OldCtx())
        assert "no register_web_search_provider" in caplog.text

        ctx_err = MagicMock()
        ctx_err.register_web_search_provider.side_effect = RuntimeError("boom")
        with caplog.at_level(logging.WARNING):
            plugin.register(ctx_err)
        assert "Failed to register deepseek web search provider" in caplog.text


# ==== A5：config.yaml 默认不动，显式 env 才写入标量 ==========================

class TestConfigPatch:
    def test_a5_default_does_not_touch_config_yaml(self, tmp_path, monkeypatch):
        hermes_dir = tmp_path / "hermes"
        hermes_dir.mkdir()
        cfg = hermes_dir / "config.yaml"
        cfg.write_text("# user config\nmodel: deepseek-chat\n", encoding="utf-8")
        before_hash = hashlib.sha256(cfg.read_bytes()).hexdigest()

        monkeypatch.setenv("HERMES_HOME", str(hermes_dir))
        monkeypatch.delenv("TRADE_SEARCH_BACKEND", raising=False)
        assert bootstrap.ensure_web_search_backend_configured() is False
        after_hash = hashlib.sha256(cfg.read_bytes()).hexdigest()
        assert before_hash == after_hash
        assert "search_backend" not in cfg.read_text(encoding="utf-8")

    def test_a5_explicit_env_writes_scalar_keys(self, tmp_path, monkeypatch):
        import yaml

        hermes_dir = tmp_path / "hermes"
        hermes_dir.mkdir()
        cfg = hermes_dir / "config.yaml"
        cfg.write_text("# user comment\nmodel: deepseek-chat\n", encoding="utf-8")

        monkeypatch.setenv("HERMES_HOME", str(hermes_dir))
        monkeypatch.setenv("TRADE_SEARCH_BACKEND", "deepseek")
        assert bootstrap.ensure_web_search_backend_configured() is True

        text = cfg.read_text(encoding="utf-8")
        assert "# user comment" in text
        parsed = yaml.safe_load(text)
        assert parsed["web"]["search_backend"] == "deepseek"
        assert parsed["web"]["extract_backend"] == "deepseek"


# ==== A6：doctor 升级 ========================================================

class TestDoctorWebSearch:
    def test_a6_deepseek_only_ok_no_warn(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        res = doctor.check_web_search(
            deep=True,
            ds_prober=lambda _k: (True, "搜索可用"),
        )
        assert len(res) == 1
        assert res[0].status == doctor.STATUS_OK
        assert "当前生效后端" in res[0].detail
        assert "DeepSeek Search" in res[0].detail
        assert "Tavily" in res[0].detail

    def test_a6_deepseek_402_reports_balance(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        res = doctor.check_web_search(
            deep=True,
            ds_prober=lambda _k: (False, "余额不足（HTTP 402），请充值 DeepSeek"),
        )
        assert res[0].status == doctor.STATUS_WARN
        assert "402" in res[0].detail
        assert "余额" in res[0].detail

    def test_p3_1_tavily_active_and_failing_warns_even_if_deepseek_ok(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
        monkeypatch.setenv("TAVILY_API_KEY", "tv-key")
        monkeypatch.setattr(doctor, "_detect_active_web_backend", lambda _d, _t: ("tavily", True))

        res = doctor.check_web_search(
            deep=True,
            ds_prober=lambda _k: (True, "搜索可用"),
            tavily_prober=lambda _k: (False, "HTTP 432 额度用尽"),
        )
        assert res[0].status == doctor.STATUS_WARN
        assert "Tavily 不可用" in res[0].detail
        assert "推测" in res[0].detail
        assert "pricing.toml" in res[0].detail

    def test_p3_1_both_ok_returns_ok(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
        monkeypatch.setenv("TAVILY_API_KEY", "tv-key")
        monkeypatch.setattr(doctor, "_detect_active_web_backend", lambda _d, _t: ("tavily", False))

        res = doctor.check_web_search(
            deep=True,
            ds_prober=lambda _k: (True, "搜索可用"),
            tavily_prober=lambda _k: (True, "搜索可用"),
        )
        assert res[0].status == doctor.STATUS_OK
        assert "推测" not in res[0].detail


class TestSearchBudget:
    def test_p3_2_partial_timeout_on_3_chunks_returns_1_and_3(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        t = [0.0]
        idx = [0]

        def fake_clock():
            return t[0]

        def fake_post(url, payload, headers, timeout):
            idx[0] += 1
            n = idx[0]
            if n == 2:
                t[0] += 1.0
                raise TimeoutError("chunk 2 timed out")
            t[0] += 1.0
            return 200, {
                "results": [
                    {"title": f"Hit {n}", "url": f"https://hit{n}.example.com", "summary": f"s{n}"}
                ]
            }

        # 构造 3 段 >128 字符查询
        q = " ".join([f"kw{i:02d}abcdefghij" for i in range(25)])
        prov = DeepSeekWebSearchImpl(http_post=fake_post, budget_seconds=10.0, clock=fake_clock)
        res = prov.search(q, limit=10)
        assert res["success"] is True
        assert res.get("partial") is True
        urls = [w["url"] for w in res["data"]["web"]]
        assert "https://hit1.example.com" in urls
        assert "https://hit3.example.com" in urls

    def test_p3_2_all_timeout_returns_error_without_fabrication(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        def fake_post(url, payload, headers, timeout):
            raise TimeoutError("all timed out")

        prov = DeepSeekWebSearchImpl(http_post=fake_post, budget_seconds=5.0)
        res = prov.search("test query", limit=5)
        assert res["success"] is False
        assert res["provider"] == "deepseek"

    def test_p3_2_402_fallback_shares_same_budget(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
        monkeypatch.setenv("TAVILY_API_KEY", "tv-test-key")

        t = [0.0]
        seen_timeouts = []

        def fake_clock():
            return t[0]

        def fake_post(url, payload, headers, timeout):
            seen_timeouts.append((url, timeout))
            if "deepseek.com" in url:
                t[0] += 18.0  # 消耗 18s 预算
                return 402, {"error": {"message": "Insufficient Balance"}}
            return 200, {"results": [{"title": "TV", "url": "https://tv.com", "content": "ok"}]}

        prov = DeepSeekWebSearchImpl(http_post=fake_post, budget_seconds=25.0, clock=fake_clock)
        res = prov.search("test query", limit=3)
        assert res["success"] is True
        assert res["provider"] == "tavily"
        # Tavily 拿到的 timeout 只能是剩余预算 7.0s
        assert seen_timeouts[-1][1] == 7.0


# ==== A7：usage_ledger 记账与统计隔离 ========================================

class TestUsageLedgerSearchIsolation:
    def test_a7_search_usage_recorded_and_isolated(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRADE_HOME", str(tmp_path))
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        init_db()

        from trade.database import get_connection

        conn = get_connection()
        try:
            usage.record_usage(
                conn,
                skill="b2b-osint",
                provider="deepseek",
                model="deepseek-chat",
                prompt_tokens=1000,
                completion_tokens=200,
                company_id=1,
                duration_ms=1500,
            )
            before_summary = usage.summary(conn, days=7, company_id=1)
            before_rows = conn.execute("SELECT COUNT(*) FROM usage_ledger").fetchone()[0]
        finally:
            conn.close()

        # 成功非空搜索 → 记账 $0.00075
        def ok_post(url, payload, headers, timeout):
            return 200, {"results": [{"title": "Hit", "url": "https://a.com", "summary": "ok"}]}

        prov = DeepSeekWebSearchImpl(http_post=ok_post)
        prov.search("test company", limit=3)

        # 空结果与失败请求 → 不记账
        def empty_post(url, payload, headers, timeout):
            return 200, {"results": []}

        DeepSeekWebSearchImpl(http_post=empty_post).search("empty", limit=3)
        DeepSeekWebSearchImpl(http_post=lambda *_a: (500, {})).search("fail", limit=3)

        # post_tool_call 跳过已由 deepseek provider 记过账的结果，补记纯 tavily 结果
        on_web_post_tool_call(
            "web_search",
            {},
            json.dumps({"success": True, "provider": "deepseek", "data": {"web": [{"url": "https://a.com"}]}}),
        )
        on_web_post_tool_call(
            "web_search",
            {},
            json.dumps({"success": True, "data": {"web": [{"url": "https://tv.com"}]}}),
        )

        conn = get_connection()
        try:
            after_rows = conn.execute("SELECT COUNT(*) FROM usage_ledger").fetchone()[0]
            assert after_rows == before_rows + 2  # 1 deepseek + 1 pure tavily

            ds_row = conn.execute(
                "SELECT call_type, cost_usd, provider FROM usage_ledger "
                "WHERE call_type = 'search' AND provider = 'deepseek'"
            ).fetchone()
            assert ds_row is not None
            expected_price, known = usage.search_unit_price("deepseek", "web_search")
            assert known is True
            assert abs(float(ds_row[1]) - expected_price) < 1e-9

            after_summary = usage.summary(conn, days=7, company_id=1)
            assert after_summary["calls"] == before_summary["calls"]
            assert after_summary["unknown_model_calls"] == before_summary["unknown_model_calls"]
            assert after_summary["total_tokens"] == before_summary["total_tokens"]
        finally:
            conn.close()


class TestBenchmarkDatasetAndReport:
    def test_a9_dataset_has_100_questions_and_6_categories(self):
        from scripts.benchmark_search_providers import validate_questions

        qpath = Path(__file__).resolve().parent.parent / "scripts" / "benchmark_questions_v1.json"
        questions = json.loads(qpath.read_text(encoding="utf-8"))
        info = validate_questions(questions)
        assert 95 <= info["total"] <= 105
        assert len(info["categories"]) == 6
        assert all(15 <= cnt <= 20 for cnt in info["categories"].values())
        assert info["negative_count"] >= 10

    def test_a10_generate_report_from_blind_scores(self, tmp_path):
        from scripts.benchmark_search_providers import generate_report

        raw_p = tmp_path / "ab_raw_results.jsonl"
        blind_p = tmp_path / "ab_blind_eval.jsonl"
        key_p = tmp_path / "ab_blind_key.json"
        rep_p = tmp_path / "ab_report.md"

        raw_p.write_text(
            json.dumps({
                "id": "Q1",
                "category": "overseas_company_osint",
                "deepseek": {"ok": True, "latency_ms": 210, "cost_usd": 0.00075},
                "tavily": {"ok": True, "latency_ms": 480, "cost_usd": 0.008},
            }) + "\n",
            encoding="utf-8",
        )
        key_p.write_text(
            json.dumps({"Q1": {"candidate_a": "deepseek", "candidate_b": "tavily"}}),
            encoding="utf-8",
        )
        blind_p.write_text(
            json.dumps({
                "id": "Q1",
                "category": "overseas_company_osint",
                "a_top3_hit": True,
                "b_top3_hit": True,
                "a_fp": False,
                "b_fp": False,
                "winner": "a",
            }) + "\n",
            encoding="utf-8",
        )
        generate_report(raw_p, blind_p, key_p, rep_p)
        text = rep_p.read_text(encoding="utf-8")
        assert "DeepSeek Search/Fetch" in text
        assert "100.0%" in text
        assert "场景 A" in text
