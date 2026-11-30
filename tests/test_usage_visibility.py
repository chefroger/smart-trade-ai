"""
终审工单 P1 验收测试：用量与费用界面可见（只展示，不拦截、不加付费门禁）。

所有账本数据、公司、汇率覆盖均为虚构测试夹具，在独立临时 SQLite 库中运行。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade import company as company_mod
from trade import database as db_mod
from trade import usage as usage_mod
from trade.api import router as trade_router
from trade.api.deps import _ACTIVE_COMPANY, set_session_token


@pytest.fixture()
def usage_env(tmp_path, monkeypatch):
    """构建带独立临时库、2 家虚构公司与已鉴权 TestClient 的测试环境。"""
    trade_home = tmp_path / "trade_home"
    trade_home.mkdir(parents=True, exist_ok=True)
    db_path = trade_home / "data" / "trade.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("TRADE_HOME", str(trade_home))
    monkeypatch.setattr(db_mod, "_get_db_path", lambda: db_path)
    monkeypatch.setattr(company_mod.crud, "TRADE_HOME", trade_home)

    def _fake_work_dir(name, slug, suggested_name=""):
        wd = tmp_path / "work" / (slug or "co")
        wd.mkdir(parents=True, exist_ok=True)
        return wd, True

    monkeypatch.setattr(company_mod.workdir, "_setup_work_directory", _fake_work_dir)
    db_mod.init_db()

    co_a = company_mod.create(name="Fictional Alpha", slug="fictional-alpha")
    co_b = company_mod.create(name="Fictional Beta", slug="fictional-beta")
    cid_a = int(co_a["id"])
    cid_b = int(co_b["id"])

    app = FastAPI()
    app.include_router(trade_router, prefix="/api/trade")
    client = TestClient(app)

    tok_a = "tok-usage-vis-a"
    tok_b = "tok-usage-vis-b"
    set_session_token(tok_a)
    _ACTIVE_COMPANY.clear()

    def _headers(cid: int, tok: str = tok_a) -> dict[str, str]:
        set_session_token(tok)
        _ACTIVE_COMPANY[tok] = cid
        return {"X-Hermes-Session-Token": tok, "X-Company-ID": str(cid)}

    yield {
        "client": client,
        "cid_a": cid_a,
        "cid_b": cid_b,
        "headers": _headers,
        "tok_a": tok_a,
        "tok_b": tok_b,
    }
    _ACTIVE_COMPANY.clear()


def test_usage_summary_today_cny_isolation_and_calendar_boundary(usage_env, monkeypatch):
    """验收 1/2/3/6：今日统计按本地日历日、按公司隔离、CNY 换算精确、no-store 且无 exceeded。"""
    # 使用测试指定汇率（虚构汇率夹具 7.0）
    monkeypatch.setenv("TRADE_USD_CNY_RATE", "7.0")
    day_start = usage_mod._day_start_ts()

    conn = db_mod.get_connection()
    try:
        # 昨天 23:59（不应计入 period=today）
        usage_mod.record_usage(
            conn,
            company_id=usage_env["cid_a"],
            skill="chat",
            model="deepseek-flash",
            prompt_tokens=100_000,
            completion_tokens=10_000,
            ts=day_start - 60,
        )
        # 今天 00:01（应计入公司 A 的 today）
        cost_today = usage_mod.record_usage(
            conn,
            company_id=usage_env["cid_a"],
            skill="b2b-osint",
            model="deepseek-flash",
            prompt_tokens=200_000,
            completion_tokens=50_000,
            ts=day_start + 60,
        )
        # 公司 B 的今日行（不得混入公司 A）
        usage_mod.record_usage(
            conn,
            company_id=usage_env["cid_b"],
            skill="chat",
            model="deepseek-flash",
            prompt_tokens=900_000,
            completion_tokens=100_000,
            ts=day_start + 120,
        )
    finally:
        conn.close()

    resp = usage_env["client"].get(
        "/api/trade/usage/summary?period=today",
        headers=usage_env["headers"](usage_env["cid_a"]),
    )
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("cache-control", "")
    data = resp.json()
    assert "exceeded" not in data
    assert data["period"] == "today"
    assert data["calls"] == 1
    assert data["total_tokens"] == 250_000
    assert data["cost_usd"] == round(cost_today, 4)
    assert data["cost_cny"] == round(cost_today * 7.0, 2)
    assert len(data["by_skill"]) == 1
    assert data["by_skill"][0]["skill"] == "b2b-osint"
    assert data["by_skill"][0]["cost_cny"] == round(cost_today * 7.0, 2)

    # /usage/today 同步附带 cost_cny / cost_usd / calls，且保留原有字段
    r_today = usage_env["client"].get(
        "/api/trade/usage/today",
        headers=usage_env["headers"](usage_env["cid_a"]),
    )
    assert r_today.status_code == 200
    t_data = r_today.json()
    assert t_data["used"] == 250_000
    assert t_data["calls"] == 1
    assert t_data["cost_cny"] == round(cost_today * 7.0, 2)
    assert t_data["cost_usd"] == round(cost_today, 4)


def test_usage_summary_empty_db_error_and_missing_rate(usage_env, monkeypatch):
    """验收 4/5：空库返回 200 全零；读库异常返回 200 全零；无汇率时 cost_cny 为 null。"""
    # 无汇率：cost_cny 必须为 None，绝不用硬编码数字顶替
    monkeypatch.setenv("TRADE_USD_CNY_RATE", "none")
    r_empty = usage_env["client"].get(
        "/api/trade/usage/summary?period=7d",
        headers=usage_env["headers"](usage_env["cid_a"]),
    )
    assert r_empty.status_code == 200
    d_empty = r_empty.json()
    assert d_empty["calls"] == 0
    assert d_empty["total_tokens"] == 0
    assert d_empty["cost_cny"] is None

    # 读库抛异常时仍返回 200 全零
    def _boom(*_a, **_kw):
        raise RuntimeError("simulated sqlite failure")

    monkeypatch.setattr("trade.api.usage.get_connection", _boom)
    r_err = usage_env["client"].get(
        "/api/trade/usage/summary?period=30d",
        headers=usage_env["headers"](usage_env["cid_a"]),
    )
    assert r_err.status_code == 200
    d_err = r_err.json()
    assert d_err["calls"] == 0
    assert d_err["total_tokens"] == 0
    assert d_err["cost_cny"] is None


def test_usage_never_blocks_chat_and_trial_can_view_summary(usage_env, monkeypatch):
    """验收 7/8：超日额度时 /usage/summary、/usage/today 与 /chat 均 200 不拦截；试用态可看用量。"""
    from trade import license as license_mod

    monkeypatch.setenv("TRADE_DAILY_TOKEN_LIMIT", "1")
    monkeypatch.setenv("TRADE_USD_CNY_RATE", "7.0")
    monkeypatch.setattr(license_mod, "license_state", lambda: ("trial", "试用中"))
    monkeypatch.setattr(license_mod, "check_license", lambda _cid=None: (True, "试用有效"))

    # 写入远超日额度 1 的虚构用量
    conn = db_mod.get_connection()
    try:
        usage_mod.record_usage(
            conn,
            company_id=usage_env["cid_a"],
            skill="chat",
            model="deepseek-flash",
            prompt_tokens=50_000,
            completion_tokens=10_000,
        )
    finally:
        conn.close()

    hdrs = usage_env["headers"](usage_env["cid_a"])
    assert usage_env["client"].get("/api/trade/usage/summary?period=today", headers=hdrs).status_code == 200
    assert usage_env["client"].get("/api/trade/usage/today", headers=hdrs).status_code == 200

    # 桩 agent 驱动真实 /chat：即使超日额度仍 200 正常返回完整回复
    class _StubAgent:
        provider = "deepseek"
        model = "deepseek-flash"
        session_prompt_tokens = 100
        session_completion_tokens = 50

        def chat(self, _q):
            return "正常回复，不受用量展示影响"

    monkeypatch.setattr("trade.api.chat.create_agent", lambda **_kw: _StubAgent())
    monkeypatch.setattr("trade.bootstrap.tool_guard_chat_block_reason", lambda: None)

    r_chat = usage_env["client"].post(
        "/api/trade/chat",
        headers=hdrs,
        json={"query": "你好"},
    )
    assert r_chat.status_code == 200
    assert "正常回复" in r_chat.json()["response"]


def test_p2_2_search_cost_included_in_summary_and_pricing_config(usage_env, monkeypatch):
    """P2-2（虚构账本行，仅测试用）：搜索费用纳入总费用，对话口径不变，支持缺失与环境变量覆盖。"""
    monkeypatch.setenv("TRADE_USD_CNY_RATE", "7.0")
    conn = db_mod.get_connection()
    try:
        # 2 条虚构对话行
        usage_mod.record_usage(
            conn,
            company_id=usage_env["cid_a"],
            skill="chat",
            model="deepseek-flash",
            prompt_tokens=100_000,
            completion_tokens=10_000,
        )
        usage_mod.record_usage(
            conn,
            company_id=usage_env["cid_a"],
            skill="b2b-osint",
            model="deepseek-flash",
            prompt_tokens=100_000,
            completion_tokens=10_000,
        )
        # 1 条 DeepSeek 搜索行 + 1 条 Tavily 搜索行
        usage_mod.record_search_usage(
            conn,
            provider="deepseek",
            tool_name="web_search",
            company_id=usage_env["cid_a"],
            call_count=1,
        )
        usage_mod.record_search_usage(
            conn,
            provider="tavily",
            tool_name="web_search",
            company_id=usage_env["cid_a"],
            call_count=1,
        )
    finally:
        conn.close()

    hdrs = usage_env["headers"](usage_env["cid_a"])
    resp = usage_env["client"].get("/api/trade/usage/summary?period=today", headers=hdrs)
    assert resp.status_code == 200
    data = resp.json()
    assert "exceeded" not in data
    assert data["calls"] == 2
    assert data["total_tokens"] == 220_000
    assert data["search_calls"] == 2
    assert abs(data["cost_usd"] - (data["chat_cost_usd"] + data["search_cost_usd"])) <= 2e-4
    tv_row = next(r for r in data["search_by_provider"] if r["provider"] == "tavily")
    assert tv_row["estimated"] is True

    # 2) 配置删掉 [search.deepseek] 后：cost_usd=0 且 extra2 写 price_unknown
    conn = db_mod.get_connection()
    try:
        usage_mod.record_search_usage(
            conn,
            provider="deepseek",
            tool_name="web_search",
            company_id=usage_env["cid_a"],
            config={"search": {}},
        )
        row = conn.execute(
            "SELECT cost_usd, extra2 FROM usage_ledger "
            "WHERE company_id = ? AND call_type = 'search' ORDER BY id DESC LIMIT 1",
            (usage_env["cid_a"],),
        ).fetchone()
        assert float(row[0]) == 0.0
        assert "price_unknown" in str(row[1])
    finally:
        conn.close()

    # 3) 环境变量覆盖单价生效
    monkeypatch.setenv("TRADE_SEARCH_PRICE_DEEPSEEK", "0.002")
    p_override, known = usage_mod.search_unit_price("deepseek", "web_search")
    assert known is True
    assert abs(p_override - 0.002) < 1e-9

    # 4) Tavily Extract：7 个成功 URL 记 2 credits
    assert usage_mod.tavily_extract_credits(7) == 2
    assert usage_mod.tavily_extract_credits(5) == 1
