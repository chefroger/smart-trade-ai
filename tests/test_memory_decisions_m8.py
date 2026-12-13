"""M8（L3）：历史业务结论摘要、中文 LIKE 检索、导入导出与 Hermes 只读工具回归测试。"""

from __future__ import annotations

import json
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade import database, decisions, memory_curation, profile
from trade.api import deps
from trade.api.profile import router as profile_router
from trade.company.transfer import exporter, importer
from trade.hermes_chat_memory_plugin import tools as plugin_tools


def _setup_db(monkeypatch, tmp_path):
    """初始化独立测试库并返回 (company_id, cust_a, other_cid, cust_b)。"""
    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    database.init_db()

    conn = database.get_connection()
    try:
        cid = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('CoA', 'coa')").lastrowid)
        cid2 = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('CoB', 'cob')").lastrowid)
        cust_a = int(conn.execute("INSERT INTO customers (company_id, name) VALUES (?, 'Acme GmbH')", (cid,)).lastrowid)
        cust_b = int(conn.execute("INSERT INTO customers (company_id, name) VALUES (?, 'Beta Ltd')", (cid2,)).lastrowid)
        conn.commit()
    finally:
        conn.close()
    return cid, cust_a, cid2, cust_b


async def test_curate_turn_emits_decisions_with_quote_guard_family_block_and_like_search(tmp_path, monkeypatch):
    """M8：聊天识别零额外 LLM 调用顺手产出历史结论；原话守卫与家庭词红线生效；支持 2 字中文 LIKE 检索与作废屏蔽。"""
    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        conv_id = int(conn.execute(
            "INSERT INTO conversations (company_id, customer_id, query, response) "
            "VALUES (?, ?, '和客户拍板了，首单满 5000 pcs 给 3% 阶梯折扣，另外他儿子下周过生日。', '好的')",
            (cid, cust_a),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()

    async def fake_llm(_msgs, _cid):
        return json.dumps({
            "commitments": [],
            "completions": [],
            "facts": [],
            "decisions": [
                {"summary": "首单满 5000 pcs 同意给 3% 阶梯折扣", "quote": "首单满 5000 pcs 给 3% 阶梯折扣"},
                {"summary": "编造未在原话出现的结论", "quote": "AI 自己编的原话"},
                {"summary": "他儿子下周过生日", "quote": "他儿子下周过生日"},
            ],
        }, ensure_ascii=False)

    res = await memory_curation.curate_turn(cid, conv_id, llm_caller=fake_llm, today=date(2026, 12, 13))
    assert res["created_decisions"] == 1

    # 2 字中文 LIKE 检索命中，且 % 通配符被转义不误匹配全表
    hit = decisions.list_decisions(cust_a, company_id=cid, query="折扣")
    assert len(hit) == 1
    assert "3% 阶梯折扣" in hit[0]["summary"]
    assert decisions.list_decisions(cust_a, company_id=cid, query="%") == [hit[0]]
    assert decisions.list_decisions(cust_a, company_id=cid, query="不存在词") == []

    # 作废后写屏蔽指纹：同对话重跑被拦截
    voided = decisions.void_decision(hit[0]["id"], customer_id=cust_a, company_id=cid)
    assert voided is not None and voided["status"] == "已作废"
    assert decisions.list_decisions(cust_a, company_id=cid, status="生效") == []
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="首单满 5000 pcs 同意给 3% 阶梯折扣",
        source_type="chat", source_ref=conv_id,
        source_quote="首单满 5000 pcs 给 3% 阶梯折扣",
    ) == "suppressed"


def test_decisions_briefing_injection_never_evicts_taboos_or_terms(tmp_path, monkeypatch):
    """M8：读时注入在 800 字有余额时附带最近 2 条结论，但绝不挤掉禁忌红线与交易条款。"""
    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)
    profile.create_fact_manual(cust_a, company_id=cid, category="禁忌", subject="包装", content="外箱禁印中文")
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="同意首单给 3% 阶梯折扣", source_type="chat", source_ref=1,
        source_quote="同意首单给 3% 阶梯折扣", happened_at="2026-12-12 10:00:00",
    ) == "inserted"

    out = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-13")
    assert len(out) <= 800
    assert "外箱禁印中文" in out
    assert "[历史结论]（2026-12-12） 同意首单给 3% 阶梯折扣" in out
    assert out.index("外箱禁印中文") < out.index("[历史结论]")


def test_decisions_api_and_hermes_plugin_search_tool(tmp_path, monkeypatch):
    """M8：REST API 与 Hermes 只读检索工具 customer_decisions_search 均正常工作且严格按公司隔离。"""
    cid, cust_a, _, cust_b = _setup_db(monkeypatch, tmp_path)
    decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认样品通过 CE 认证测试", source_type="chat", source_ref=1,
        source_quote="样品通过 CE 认证测试",
    )

    # 1) API 路由测试
    app = FastAPI()
    app.include_router(profile_router, prefix="/api/trade")
    app.dependency_overrides[deps.require_company] = lambda: cid
    client = TestClient(app)

    r_list = client.get(f"/api/trade/customers/{cust_a}/decisions", params={"q": "样品"})
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) == 1 and "CE 认证" in items[0]["summary"]
    assert client.get(f"/api/trade/customers/{cust_b}/decisions").status_code == 404

    # 2) Hermes 插件只读工具测试（按客户名与客户 ID 检索）
    monkeypatch.setattr(plugin_tools, "_bound_company", lambda: (cid, None))
    raw_by_name = plugin_tools.handle_customer_decisions_search({"customer_name": "Acme", "query": "样品"})
    parsed_name = json.loads(raw_by_name)
    assert parsed_name["count"] == 1
    assert parsed_name["customer_id"] == cust_a

    # 跨公司 customer_id 被拒绝
    raw_cross = plugin_tools.handle_customer_decisions_search({"customer_id": cust_b})
    assert "不存在或不属于当前公司" in raw_cross

    # 作废接口
    did = items[0]["id"]
    r_void = client.post(f"/api/trade/customers/{cust_a}/decisions/{did}/void")
    assert r_void.status_code == 200 and r_void.json()["status"] == "已作废"


def test_decisions_export_import_and_idempotent_merge(tmp_path, monkeypatch):
    """M8：memory_decisions 随公司包导出导入，重映射 source_ref，二次 merge 0 新增不翻倍。"""
    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        conv_id = int(conn.execute(
            "INSERT INTO conversations (company_id, customer_id, query, response) VALUES (?, ?, 'q', 'a')",
            (cid, cust_a),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()

    decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认 25 天交期", source_type="chat", source_ref=conv_id,
        source_quote="确认 25 天交期",
    )
    decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="旧作废结论", source_type="chat", source_ref=conv_id,
        source_quote="旧作废结论",
    )
    all_d = decisions.list_decisions(cust_a, company_id=cid)
    old_d = [d for d in all_d if d["summary"] == "旧作废结论"][0]
    decisions.void_decision(old_d["id"], customer_id=cust_a, company_id=cid)

    pkg = tmp_path / "m8_export.zip"
    exporter.export_company(cid, dest_zip=pkg)

    dst_db = tmp_path / "dst" / "data" / "trade.db"
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: dst_db)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path / "dst"))
    database.init_db()

    r1 = importer.import_company(pkg)
    assert r1["tables"]["memory_decisions"]["inserted"] == 2
    dst_cid = int(r1["target"]["id"])

    # 二次重复 merge 导入：生效行与已作废行全部跳过，0 新增
    r2 = importer.import_company(pkg, target_company_id=dst_cid)
    assert r2["tables"]["memory_decisions"]["inserted"] == 0

    # 自审加固：跨机重编号后，同摘要结论再次识别精准判重（duplicate），不产生重复行
    dst_cust = database.get_connection().execute(
        "SELECT id FROM customers WHERE company_id = ? LIMIT 1", (dst_cid,)
    ).fetchone()["id"]
    assert decisions.ingest_ai_decision(
        company_id=dst_cid, customer_id=int(dst_cust),
        summary="确认 25 天交期", source_type="chat", source_ref=999,
        source_quote="确认 25 天交期",
    ) == "duplicate"

    # 自审加固：_row_has_family_terms 检查 summary/source_quote，过滤含家庭词的脏结论行
    assert exporter._row_has_family_terms({"summary": "客户女儿在德国读书"}) is True
    assert exporter._row_has_family_terms({"summary": "确认交期 25 天", "source_quote": "25 天交期"}) is False
