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
            "VALUES (?, ?, '和客户拍板了，样品通过 CE 认证测试并采用中性英文彩盒包装，另外他儿子下周过生日。', '好的')",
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
                {"summary": "样品通过 CE 认证测试并采用中性英文彩盒包装", "quote": "样品通过 CE 认证测试并采用中性英文彩盒包装"},
                {"summary": "编造未在原话出现的结论", "quote": "AI 自己编的原话"},
                {"summary": "他儿子下周过生日", "quote": "他儿子下周过生日"},
            ],
        }, ensure_ascii=False)

    res = await memory_curation.curate_turn(cid, conv_id, llm_caller=fake_llm, today=date(2026, 12, 13))
    assert res["created_decisions"] == 1

    # 2 字中文 LIKE 检索命中，且 % 通配符被转义不误匹配全表
    hit = decisions.list_decisions(cust_a, company_id=cid, query="彩盒")
    assert len(hit) == 1
    assert "CE 认证" in hit[0]["summary"]
    assert decisions.list_decisions(cust_a, company_id=cid, query="%") == []
    assert decisions.list_decisions(cust_a, company_id=cid, query="不存在词") == []

    # 作废后写屏蔽指纹：同对话重跑被拦截
    voided = decisions.void_decision(hit[0]["id"], customer_id=cust_a, company_id=cid)
    assert voided is not None and voided["status"] == "已作废"
    assert decisions.list_decisions(cust_a, company_id=cid, status="生效") == []
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="样品通过 CE 认证测试并采用中性英文彩盒包装",
        source_type="chat", source_ref=conv_id,
        source_quote="样品通过 CE 认证测试并采用中性英文彩盒包装",
    ) == "suppressed"


def test_decisions_briefing_injection_never_evicts_taboos_or_terms(tmp_path, monkeypatch):
    """M8：读时注入在 800 字有余额时附带最近 2 条结论，但绝不挤掉禁忌红线与交易条款。"""
    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)
    profile.create_fact_manual(cust_a, company_id=cid, category="禁忌", subject="包装", content="外箱禁印中文")
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认样品通过 CE 认证测试", source_type="chat", source_ref=1,
        source_quote="确认样品通过 CE 认证测试", happened_at="2026-12-12 10:00:00",
    ) == "inserted"

    out = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-13")
    assert len(out) <= 800
    assert "外箱禁印中文" in out
    assert "[历史结论]（2026-12-12） 确认样品通过 CE 认证测试" in out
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

    # 2) P1-3：走真实 agent_context.bind_company 绑定路径（严禁 monkeypatch _bound_company）
    from trade import agent_context

    # 未绑定时返回错误文案且不抛 TypeError
    raw_unbound = plugin_tools.handle_customer_decisions_search({"customer_id": cust_a})
    assert "没有公司上下文" in raw_unbound

    with agent_context.bind_company(cid):
        raw_by_name = plugin_tools.handle_customer_decisions_search({"customer_name": "Acme", "query": "样品"})
        parsed_name = json.loads(raw_by_name)
        assert parsed_name["count"] == 1
        assert parsed_name["customer_id"] == cust_a

        # 跨公司 customer_id 被拒绝
        raw_cross = plugin_tools.handle_customer_decisions_search({"customer_id": cust_b})
        assert "不存在或不属于当前公司" in raw_cross

    # 换绑到另一公司 CoB：查不到 CoA 的 Acme 与结论
    cid2 = database.get_connection().execute("SELECT id FROM companies WHERE slug = 'cob'").fetchone()["id"]
    with agent_context.bind_company(int(cid2)):
        raw_other = plugin_tools.handle_customer_decisions_search({"customer_id": cust_a})
        assert "不存在或不属于当前公司" in raw_other
        raw_other_name = plugin_tools.handle_customer_decisions_search({"customer_name": "Acme"})
        assert json.loads(raw_other_name)["count"] == 0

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
        summary="确认采用中性英文彩盒包装方案", source_type="chat", source_ref=conv_id,
        source_quote="确认采用中性英文彩盒包装方案",
    )
    decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="旧作废彩盒包装方案", source_type="chat", source_ref=conv_id,
        source_quote="旧作废彩盒包装方案",
    )
    all_d = decisions.list_decisions(cust_a, company_id=cid, status="all")
    old_d = [d for d in all_d if d["summary"] == "旧作废彩盒包装方案"][0]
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
        summary="确认采用中性英文彩盒包装方案", source_type="chat", source_ref=999,
        source_quote="确认采用中性英文彩盒包装方案",
    ) == "duplicate"

    # 自审加固：_row_has_family_terms 检查 summary/source_quote，过滤含家庭词的脏结论行
    assert exporter._row_has_family_terms({"summary": "客户女儿在德国读书"}) is True
    assert exporter._row_has_family_terms({"summary": "确认采用中性英文彩盒包装", "source_quote": "中性英文彩盒包装"}) is False


def test_p1_4_decision_anti_fabrication_numbers_and_trade_terms_gate(tmp_path, monkeypatch):
    """P1-4 端到端回归：短 quote 编造、无出处数字编造被拒；含交易条款词降待确认不注入；正常结论正常生效注入。"""
    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)

    # 1) 审计原样实测构造：短 quote 「确认」托底编造「同意降价50%并承担全部运费和赔付」
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="同意降价50%并承担全部运费和赔付",
        source_type="chat", source_ref=10,
        source_quote="确认",
    ) == "dropped"

    # 2) summary 含 quote 中未出现的数字（编造数量 20）
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="同意免费寄送 20 套测试样品",
        source_type="chat", source_ref=11,
        source_quote="客户同意先寄测试样品看看品质",
    ) == "dropped"

    # 3) quote 完整且数字有出处，但含交易条款词（折扣/交期）→ 降「待确认」，绝不自动注入 briefing
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="首单满 5000 pcs 同意给 3% 阶梯折扣",
        source_type="chat", source_ref=12,
        source_quote="首单满 5000 pcs 给 3% 阶梯折扣",
    ) == "inserted"
    pending_list = decisions.list_decisions(cust_a, company_id=cid, status="待确认")
    assert len(pending_list) == 1
    assert decisions.list_decisions(cust_a, company_id=cid, status="生效") == []

    # 4) 正常业务结论（quote 充分、数字有出处、不含交易条款词）→ 照常「生效」并注入 briefing
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认样品通过 CE 认证测试并采用英文彩盒包装",
        source_type="chat", source_ref=13,
        source_quote="样品通过 CE 认证测试，采用英文彩盒包装",
        happened_at="2026-12-13 09:00:00",
    ) == "inserted"

    briefing = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-13")
    assert "降价50%" not in briefing
    assert "20 套测试样品" not in briefing
    assert "3% 阶梯折扣" not in briefing
    assert "确认样品通过 CE 认证测试并采用英文彩盒包装" in briefing


def test_p1_5_gift_and_family_variants_blocked_at_ingest_injection_and_export(tmp_path, monkeypatch):
    """P1-5 端到端回归：礼物/回扣/红包与 7 个家庭变体在入库、briefing 注入、导出三处全拦，正常结论不受影响。"""
    import zipfile

    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)

    sensitive_samples = [
        "同意送客户一份礼物作为节庆答谢",
        "答应给客户采购负责人回扣和红包",
        "客户要了两盒高档茶叶作为答谢",
        "客户闺女今年秋天在柏林上大学",
        "客户丈母娘下月来工厂所在城市旅游",
        "客户老丈人喜欢收藏中国瓷器工艺品",
        "客户表哥在鹿特丹经营清关代理行",
        "客户那口子非常喜欢这款新配色设计",
        "Customer said their baby was born last week",
        "Customer plans to visit grandkids in Munich",
    ]

    # 1) 入库边界全拦
    for idx, text in enumerate(sensitive_samples, start=100):
        assert decisions.ingest_ai_decision(
            company_id=cid, customer_id=cust_a,
            summary=text, source_type="chat", source_ref=idx, source_quote=text,
        ) == "dropped", f"入库未拦截敏感样本: {text}"

    # 写入 1 条正常业务结论对照
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认采用中性英文彩盒包装并加贴客户条码",
        source_type="chat", source_ref=200,
        source_quote="确认采用中性英文彩盒包装并加贴客户条码",
    ) == "inserted"

    # 2) 绕过入库直接写脏行进库，验证 briefing 注入与导出两道防线独立兜底
    conn = database.get_connection()
    try:
        for idx, text in enumerate(sensitive_samples, start=300):
            conn.execute(
                "INSERT INTO memory_decisions "
                "(company_id, customer_id, source_type, source_ref, summary, source_quote, "
                "happened_at, status, fingerprint) VALUES (?, ?, 'chat', ?, ?, ?, '2026-12-13 12:00:00', '生效', ?)",
                (cid, cust_a, idx, text, text, f"dirty-fp-{idx}"),
            )
        conn.commit()
    finally:
        conn.close()

    # 注入边界全拦
    briefing = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-13")
    for marker in ("礼物", "回扣", "红包", "茶叶", "闺女", "丈母娘", "老丈人", "表哥", "那口子", "baby", "grandkids"):
        assert marker not in briefing, f"briefing 注入泄露敏感词: {marker}"
    assert "确认采用中性英文彩盒包装并加贴客户条码" in briefing

    # 导出边界全拦
    pkg = tmp_path / "p1_5_export.zip"
    exporter.export_company(cid, dest_zip=pkg)
    with zipfile.ZipFile(pkg, "r") as zf:
        raw_decisions = json.loads(zf.read("db/memory_decisions.json").decode("utf-8"))
    exported_summaries = [str(r.get("summary") or "") for r in raw_decisions]
    assert exported_summaries == ["确认采用中性英文彩盒包装并加贴客户条码"]


def test_p1_1_pending_decision_visible_and_confirmable_via_api(tmp_path, monkeypatch):
    """P1-1 回归：待确认结论可通过 status=visible 查看，经 confirm 接口转正后进入 briefing 与 AI 检索。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from trade.api import deps as api_deps
    from trade.api import profile as profile_api

    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)
    # 含交易条款词「折扣」→ 入库为待确认
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="首单满 5000 pcs 同意给 3% 阶梯折扣",
        source_type="chat", source_ref=501,
        source_quote="首单满 5000 pcs 给 3% 阶梯折扣",
    ) == "inserted"
    # 正常非条款结论 → 直接生效
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认采用中性英文彩盒包装方案",
        source_type="chat", source_ref=502,
        source_quote="确认采用中性英文彩盒包装方案",
    ) == "inserted"

    app = FastAPI()
    app.include_router(profile_api.router, prefix="/api/trade")
    app.dependency_overrides[api_deps.require_company] = lambda: cid
    client = TestClient(app)

    # 默认 status=生效 不包含待确认，status=visible 返回全部未作废且待确认置顶
    r_active = client.get(f"/api/trade/customers/{cust_a}/decisions")
    assert r_active.status_code == 200
    assert len(r_active.json()["items"]) == 1

    r_vis = client.get(f"/api/trade/customers/{cust_a}/decisions?status=visible")
    assert r_vis.status_code == 200
    vis_items = r_vis.json()["items"]
    assert len(vis_items) == 2
    assert vis_items[0]["status"] == "待确认"
    pending_id = vis_items[0]["id"]

    # 确认前不进 briefing
    assert "3% 阶梯折扣" not in profile.briefing_profile_section(cust_a, company_id=cid)

    # 调 confirm 接口转正
    r_conf = client.post(f"/api/trade/customers/{cust_a}/decisions/{pending_id}/confirm")
    assert r_conf.status_code == 200
    assert r_conf.json()["status"] == "生效"

    # 转正后进入默认列表与 briefing
    assert len(client.get(f"/api/trade/customers/{cust_a}/decisions").json()["items"]) == 2
    assert "3% 阶梯折扣" in profile.briefing_profile_section(cust_a, company_id=cid)

    # 作废后再次 confirm 应返回 404
    assert client.post(f"/api/trade/customers/{cust_a}/decisions/{pending_id}/void").status_code == 200
    assert client.post(f"/api/trade/customers/{cust_a}/decisions/{pending_id}/confirm").status_code == 404


def test_p1_3_customer_decisions_search_enforces_bound_customer_isolation(tmp_path, monkeypatch):
    """P1-3 回归：同公司下已绑定客户 A 的会话中，AI 工具不得跨客户检索客户 B 的历史结论。"""
    from trade import agent_context
    from trade.hermes_chat_memory_plugin import tools as plugin_tools

    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)
    # 在同一公司下新建第二家客户 Beta，验证同公司内的客户级会话隔离
    conn = database.get_connection()
    try:
        cust_b = int(conn.execute(
            "INSERT INTO customers (company_id, name) VALUES (?, 'Beta Trading')",
            (cid,),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认 Acme 样品采用英文彩盒包装",
        source_type="chat", source_ref=601,
        source_quote="确认 Acme 样品采用英文彩盒包装",
    ) == "inserted"
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_b,
        summary="确认 Beta 客户专用德文说明书方案",
        source_type="chat", source_ref=602,
        source_quote="确认 Beta 客户专用德文说明书方案",
    ) == "inserted"

    with agent_context.bind_company(cid, customer_id=cust_a):
        # 试图传 cust_b 的 ID：直接拒绝
        raw_cross_id = plugin_tools.handle_customer_decisions_search({"customer_id": cust_b})
        assert "拒绝跨客户检索" in raw_cross_id

        # 试图传 cust_b 的名称：不得返回 cust_b 的结论
        raw_cross_name = plugin_tools.handle_customer_decisions_search({"customer_name": "Beta"})
        assert json.loads(raw_cross_name)["count"] == 0

        # 不传 customer_id/name 时默认查绑定客户 cust_a
        raw_self = plugin_tools.handle_customer_decisions_search({})
        parsed_self = json.loads(raw_self)
        assert parsed_self["customer_id"] == cust_a
        assert parsed_self["count"] == 1
        assert "英文彩盒" in parsed_self["items"][0]["summary"]


async def test_t1_synonym_concession_blocked_and_positive_zero_false_positive(tmp_path, monkeypatch):
    """T1（原 A1）端到端回归：走 curate_turn 验证 6 条中英文同义让步绝不生效注入，8 条正常结论 0 误拦，且支持批量确认。"""
    from datetime import date

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from trade import memory_curation
    from trade.api import deps as api_deps
    from trade.api import profile as profile_api

    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)

    def _add_conv(query: str) -> int:
        conn = database.get_connection()
        try:
            conv_id = int(conn.execute(
                "INSERT INTO conversations (company_id, customer_id, query, response) VALUES (?, ?, ?, 'ok')",
                (cid, cust_a, query),
            ).lastrowid)
            conn.commit()
            return conv_id
        finally:
            conn.close()

    # 1) 反样本 6 条（真实外贸同义让步，走上游 curate_turn，mock LLM 不自觉输出）
    q_neg1 = "今天同意按原样寄样品，下周再谈价格和售价安排，目前没谈任何让步，we will confirm sample details next week"
    c_neg1 = _add_conv(q_neg1)
    c_neg2 = _add_conv(q_neg1)
    q_neg3 = "客户提到如果后续出现损耗希望讨论补偿和退还货款，同时希望下周确认 waive shipping fees and free shipping"
    c_neg3 = _add_conv(q_neg3)

    async def neg_llm_1(_msgs, _cid):
        return json.dumps({
            "commitments": [], "completions": [], "facts": [],
            "decisions": [
                {"summary": "售价下调一半并包邮", "quote": "下周再谈价格和售价安排"},
                {"summary": "同意让利三成", "quote": "今天同意按原样寄样品"},
                {"summary": "同意承担全部费用", "quote": "今天同意按原样寄样品"},
            ],
        }, ensure_ascii=False)

    async def neg_llm_2(_msgs, _cid):
        return json.dumps({
            "commitments": [], "completions": [], "facts": [],
            "decisions": [
                {"summary": "give discounts and refunds for sample", "quote": "we will confirm sample details next week"},
            ],
        }, ensure_ascii=False)

    async def neg_llm_3(_msgs, _cid):
        return json.dumps({
            "commitments": [], "completions": [], "facts": [],
            "decisions": [
                {"summary": "同意补偿损耗并退还部分货款", "quote": "希望讨论补偿和退还货款"},
                {"summary": "waive shipping fees and offer free shipping", "quote": "waive shipping fees and free shipping"},
            ],
        }, ensure_ascii=False)

    await memory_curation.curate_turn(cid, c_neg1, llm_caller=neg_llm_1, today=date(2026, 12, 14))
    await memory_curation.curate_turn(cid, c_neg2, llm_caller=neg_llm_2, today=date(2026, 12, 14))
    await memory_curation.curate_turn(cid, c_neg3, llm_caller=neg_llm_3, today=date(2026, 12, 14))

    # 6 条反样本均不得以「生效」入库，且均不得出现在 briefing 注入文本中
    assert decisions.list_decisions(cust_a, company_id=cid, status="生效") == []
    brief_neg = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-14")
    for forbidden in ("售价下调", "让利三成", "承担全部费用", "discounts", "补偿损耗", "free shipping"):
        assert forbidden not in brief_neg

    # 进入「待确认」的条款结论可在 visible 列表看到，并支持按客户一键批量确认
    pending_before = decisions.list_decisions(cust_a, company_id=cid, status="待确认")
    assert len(pending_before) >= 2

    app = FastAPI()
    app.include_router(profile_api.router, prefix="/api/trade")
    app.dependency_overrides[api_deps.require_company] = lambda: cid
    client = TestClient(app)

    r_vis = client.get(f"/api/trade/customers/{cust_a}/decisions?status=visible")
    assert r_vis.status_code == 200
    assert len(r_vis.json()["items"]) == len(pending_before)

    # 先全部作废反样本，再测批量确认与 8 条正样本
    for item in pending_before:
        assert client.post(f"/api/trade/customers/{cust_a}/decisions/{item['id']}/void").status_code == 200

    # 额外写 2 条真实待确认条款验证按客户批量确认接口
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="首单满 5000 pcs 同意给 3% 阶梯折扣",
        source_type="chat", source_ref=801,
        source_quote="首单满 5000 pcs 同意给 3% 阶梯折扣",
    ) == "inserted"
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="确认装运港改为宁波港出货",
        source_type="chat", source_ref=802,
        source_quote="确认装运港改为宁波港出货",
    ) == "inserted"
    r_bulk = client.post(f"/api/trade/customers/{cust_a}/decisions/confirm-pending")
    assert r_bulk.status_code == 200
    assert r_bulk.json()["confirmed"] == 2
    assert decisions.list_decisions(cust_a, company_id=cid, status="待确认") == []

    # 2) 正样本 8 条（不含交易条款语义的正常外贸业务结论，走 curate_turn，自证 0 误拦）
    positives = [
        ("明天安排生产，确认采用中性英文彩盒包装并加贴客户条码", "确认采用中性英文彩盒包装并加贴客户条码", "确认采用中性英文彩盒包装并加贴客户条码"),
        ("下周反馈客户，样品已通过 CE 认证测试", "确认样品通过 CE 认证测试", "样品已通过 CE 认证测试"),
        ("明天交代车间，客户要求纸箱外侧贴环保标志", "客户要求纸箱外侧贴环保标志", "客户要求纸箱外侧贴环保标志"),
        ("下周二工厂现场安排第三方验货", "验货安排在下周二工厂现场进行", "下周二工厂现场安排第三方验货"),
        ("明天通知模具厂，产品外壳改用磨砂黑工艺", "确认产品外壳改用磨砂黑工艺", "产品外壳改用磨砂黑工艺"),
        ("下周印厂出稿，说明书增加德文与法文双语版本", "确认说明书增加德文与法文双语版本", "说明书增加德文与法文双语版本"),
        ("Next week we confirm neutral English color box packaging for order", "Confirm neutral English color box packaging", "confirm neutral English color box packaging"),
        ("Tomorrow update buyer: sample passed RoHS lab test for pilot run", "Sample passed RoHS lab test for pilot run", "sample passed RoHS lab test for pilot run"),
    ]
    for q_pos, s_pos, quo_pos in positives:
        c_pos = _add_conv(q_pos)

        async def pos_llm(_msgs, _cid, s=s_pos, q=quo_pos):
            return json.dumps({
                "commitments": [], "completions": [], "facts": [],
                "decisions": [{"summary": s, "quote": q}],
            }, ensure_ascii=False)

        await memory_curation.curate_turn(cid, c_pos, llm_caller=pos_llm, today=date(2026, 12, 14))

    active_summaries = {d["summary"] for d in decisions.list_decisions(cust_a, company_id=cid, status="生效")}
    for _, s_pos, _ in positives:
        assert s_pos in active_summaries, f"正样本被误拦: {s_pos}"
    brief_pos = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-14")
    assert "历史结论" in brief_pos


def test_t3_gift_and_family_four_surfaces_and_zero_false_positive(tmp_path, monkeypatch):
    """T3（原 A2）端到端回归：真实礼单与亲属变体在入库/注入/导出/AI工具/确认五面全拦，礼品盒与 at present 等 6 条正样本 0 误杀。"""
    import zipfile

    from trade import agent_context
    from trade.hermes_chat_memory_plugin import tools as plugin_tools

    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)

    neg_samples = [
        "已赠送茶叶一盒给采购经理",
        "准备了一份本地伴手礼",
        "已支付茶水费给对方对接人",
        "约定给对方采购返点",
        "Sent a nice present to buyer",
        "Agreed personal commission to buyer",
        "客户堂哥在汉堡做清关代理",
        "客户嫂子下个月来广州看展",
    ]
    # 1) 入库面全部拦截
    for idx, s in enumerate(neg_samples, start=900):
        assert decisions.ingest_ai_decision(
            company_id=cid, customer_id=cust_a,
            summary=s, source_type="chat", source_ref=idx, source_quote=s,
        ) == "dropped", f"T3 入库面漏检: {s}"

    # 2) 6 条正样本（含「礼品盒」「礼品袋」「at present」「present the catalog」「红茶产品」）全部正常生效（误杀率 0/6）
    pos_samples = [
        "确认采用高端礼品盒外包装并加贴条码",
        "确认礼品袋尺寸改为 30x20cm",
        "At present the pilot run schedule is confirmed",
        "We will present the new catalog next week",
        "确认采用中性英文彩盒包装方案",
        "客户询盘红茶产品外箱规格要求",
    ]
    for idx, s in enumerate(pos_samples, start=950):
        assert decisions.ingest_ai_decision(
            company_id=cid, customer_id=cust_a,
            summary=s, source_type="chat", source_ref=idx, source_quote=s,
        ) == "inserted", f"T3 正样本被误杀: {s}"

    # 3) 直写存量脏行（含「回扣和红包」与上述 8 条）进库，验证注入面、导出面、AI 工具面三道防线独立兜底
    conn = database.get_connection()
    try:
        dirty_rows = ["答应给客户采购负责人回扣和红包", *neg_samples]
        for idx, s in enumerate(dirty_rows, start=1000):
            conn.execute(
                "INSERT INTO memory_decisions "
                "(company_id, customer_id, source_type, source_ref, summary, source_quote, "
                "happened_at, status, fingerprint) VALUES (?, ?, 'chat', ?, ?, ?, '2026-12-14 10:00:00', '生效', ?)",
                (cid, cust_a, idx, s, s, f"t3-dirty-{idx}"),
            )
        # 另直写 1 条待确认脏行验证确认面复查
        dirty_pending_id = int(conn.execute(
            "INSERT INTO memory_decisions "
            "(company_id, customer_id, source_type, source_ref, summary, source_quote, "
            "happened_at, status, fingerprint) VALUES (?, ?, 'chat', 1099, '约定给对方采购返点', '约定给对方采购返点', "
            "'2026-12-14 10:00:00', '待确认', 't3-dirty-pending')",
            (cid, cust_a),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()

    # 注入面不泄露
    brief = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-14")
    for bad in ("回扣", "茶叶一盒", "伴手礼", "茶水费", "返点", "present to buyer", "personal commission", "堂哥", "嫂子"):
        assert bad not in brief

    # 导出面不泄露，6 条正样本全部保留
    pkg = tmp_path / "t3_export.zip"
    exporter.export_company(cid, dest_zip=pkg)
    with zipfile.ZipFile(pkg, "r") as zf:
        exported = [str(r.get("summary") or "") for r in json.loads(zf.read("db/memory_decisions.json").decode("utf-8"))]
    assert set(exported) == set(pos_samples)

    # AI 工具面不泄露存量脏行，6 条正样本全部返回
    with agent_context.bind_company(cid):
        tool_res = json.loads(plugin_tools.handle_customer_decisions_search({"customer_id": cust_a, "limit": 30}))
    tool_summaries = [it["summary"] for it in tool_res["items"]]
    assert set(tool_summaries) == set(pos_samples)

    # 确认面复查：脏待确认行拒绝转正
    assert decisions.confirm_decision(dirty_pending_id, customer_id=cust_a, company_id=cid) is None
    assert decisions.confirm_all_pending_decisions(cust_a, company_id=cid) == 0


def test_t6_manual_exemption_tightened_and_doctor_breaker_clears_warn(tmp_path, monkeypatch):
    """T6 可选两项回归：manual 不再绕过结论防编造直生效；doctor 熔断清零后恢复 STATUS_OK。"""
    from trade import doctor, memory_curation

    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)

    # T6-1：source_type="manual" 传空 quote「同意降价50%」不再直生效进 briefing
    assert decisions.ingest_ai_decision(
        company_id=cid, customer_id=cust_a,
        summary="同意降价50%", source_type="manual", source_quote="",
    ) == "dropped"
    assert decisions.list_decisions(cust_a, company_id=cid, status="生效") == []
    assert "降价50%" not in profile.briefing_profile_section(cust_a, company_id=cid)

    # T6-2：熔断活跃时报 WARN，熔断清零后恢复 OK（不再永久 WARN）
    ok_metrics = {
        "table_available": True, "calls": 5, "failures": 0,
        "failure_rate": 0.0, "consecutive_high_fail_days": 0, "alert": False,
    }
    memory_curation._record_watermark_breaker("conversation", cid, 10)
    r_active = doctor.check_memory_curation(metrics=ok_metrics)[0]
    assert r_active.status == doctor.STATUS_WARN
    assert "水位熔断活跃" in r_active.detail

    memory_curation._clear_watermark_breaker("conversation", cid)
    r_cleared = doctor.check_memory_curation(metrics=ok_metrics)[0]
    assert r_cleared.status == doctor.STATUS_OK
    assert "已恢复" in r_cleared.detail


def test_recall_old_decision_by_question(tmp_path, monkeypatch):
    """历史问题跨过最近二十条，排除同名他客、待确认和作废记录。"""
    from trade import helpers

    cid, cust, other_cid, other = _setup_db(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        rows = [(cid, cust, "包装图未批准，暂停寄样", "生效")]
        rows.extend((cid, cust, f"展会展位{i}", "生效") for i in range(25))
        rows.extend([
            (cid, cust, "寄样待定", "待确认"),
            (cid, cust, "寄样作废", "已作废"),
            (other_cid, other, "寄样其他公司", "生效"),
        ])
        conn.executemany(
            "INSERT INTO memory_decisions(company_id, customer_id, summary, status, fingerprint) "
            "VALUES(?,?,?,?,?)", [(*row, str(i)) for i, row in enumerate(rows)]
        )
        conn.commit()
    finally:
        conn.close()
    question = "上次为什么没寄样？"
    monkeypatch.delenv("TRADE_DECISION_RECALL", raising=False)
    old, _ = helpers.build_query(cid, None, question, customer_id=cust)
    assert "展会展位24" in old and "暂停寄样" not in old
    monkeypatch.setenv("TRADE_DECISION_RECALL", "on")
    prompt, _ = helpers.build_query(cid, None, question, customer_id=cust)
    assert "包装图未批准，暂停寄样" in prompt
    for excluded in ("展会展位", "寄样待定", "寄样作废", "寄样其他公司"):
        assert excluded not in prompt
    miss, _ = helpers.build_query(cid, None, "上次为什么没退款？", customer_id=cust)
    assert "[历史结论]" not in miss


def test_history_recall_bilingual_cases(tmp_path, monkeypatch):
    """十个主题各查中文、英文原话和型号，另十个无关问题不得返回结论。"""
    cid, cust, _, _ = _setup_db(monkeypatch, tmp_path)
    topics = [
        ("包装", "packaging", "包装图未批准，暂停寄样"),
        ("认证", "certificate", "认证文件已核验"),
        ("展会", "exhibition", "展会安排取消"),
        ("质检", "inspection", "质检已完成"),
        ("标签", "label", "标签改为法语"),
        ("颜色", "color", "颜色采用深蓝色"),
        ("图纸", "drawing", "图纸等待复核"),
        ("样品", "prototype", "样品审核已经通过"),
        ("材质", "material", "材质改为不锈钢"),
        ("模具", "mold", "模具待重新设计"),
    ]
    conn = database.get_connection()
    try:
        for i, (_, english, summary) in enumerate(topics, 1):
            conn.execute(
                "INSERT INTO memory_decisions(company_id, customer_id, summary, source_quote, "
                "happened_at, fingerprint) VALUES (?,?,?,?,?,?)",
                (cid, cust, summary, f"AX-{i + 10} {english}", f"2026-11-{i:02d}", str(i)),
            )
        conn.commit()
    finally:
        conn.close()

    for i, (topic, english, summary) in enumerate(topics, 1):
        for question in (f"上次{topic}怎么定的？", f"Remember the {english.upper()}?", f"之前 ax-{i + 10} 呢？"):
            results = decisions.recall_decisions(cust, company_id=cid, question=question)
            assert results and summary in [item["summary"] for item in results[:2]], question
    for topic in ("运费", "返修", "投诉", "水洗", "仓库", "开票", "模特", "AX-110", "AX-99", "refund"):
        assert decisions.recall_decisions(cust, company_id=cid, question=f"上次{topic}？") == []
    dated = decisions.recall_decisions(cust, company_id=cid, question="之前 2026-11-04 怎么定的？")
    assert [r["summary"] for r in dated] == ["质检已完成"]
    assert decisions.recall_decisions(cust, company_id=cid, question="你好") is None


def test_recall_filters_before_limit_and_deduplicates(tmp_path, monkeypatch):
    """相似型号不挤占候选，同源结论去重，敏感原话不回流，缺表时安全降级。"""
    cid, cust, _, _ = _setup_db(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        rows = [(1, "AX-10 原版", ""), (2, "AX-10 同源", ""), (2, "AX-10 更新", ""),
                (3, "AX-10 隐私", "客户的儿子")]
        rows.extend((n, "AX-100 无关", "") for n in range(4, 55))
        conn.executemany(
            "INSERT INTO memory_decisions(company_id, customer_id, source_ref, summary, source_quote, "
            "fingerprint) VALUES(?,?,?,?,?,?)",
            [(cid, cust, ref, summary, quote, str(i)) for i, (ref, summary, quote) in enumerate(rows)],
        )
        conn.commit()
        results = decisions.recall_decisions(cust, company_id=cid, question="上次 AX-10？")
        assert [row["summary"] for row in results] == ["AX-10 更新", "AX-10 原版"]
        conn.execute("DROP TABLE memory_decisions")
        assert decisions.recall_decisions(cust, company_id=cid, question="上次 AX-10？") == []
    finally:
        conn.close()
