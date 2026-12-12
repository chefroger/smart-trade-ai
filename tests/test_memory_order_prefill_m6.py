"""M6：用已确认交易条款事实预填新订单的后端与 API 回归测试。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade import database, profile
from trade.api import deps
from trade.api.profile import router as profile_router


def _setup_db(monkeypatch, tmp_path):
    """初始化独立测试库并返回 (company_id, cust_a, cust_b)。"""
    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    database.init_db()
    conn = database.get_connection()
    try:
        cid = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('CoA', 'coa')").lastrowid)
        cid2 = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('CoB', 'cob')").lastrowid)
        cust_a = int(conn.execute("INSERT INTO customers (company_id, name) VALUES (?, 'Acme')", (cid,)).lastrowid)
        cust_b = int(conn.execute("INSERT INTO customers (company_id, name) VALUES (?, 'Other')", (cid2,)).lastrowid)
        conn.commit()
    finally:
        conn.close()
    return cid, cust_a, cid2, cust_b


def test_get_order_prefill_only_uses_confirmed_unexpired_terms_and_latest_order(tmp_path, monkeypatch):
    """M6：仅取已确认且未过期的交易条款事实；忽略待确认/已作废/已过期；附带最近成交订单只读参考。"""
    cid, cust_a, _, _ = _setup_db(monkeypatch, tmp_path)

    # 1) 已确认的 4 个直接映射槽位（含 lead_time → lead_time_text）
    profile.create_fact_manual(
        cust_a, company_id=cid, category="交易条款", slot="payment_terms",
        subject="付款方式", content="50% T/T, 50% B/L",
    )
    profile.create_fact_manual(
        cust_a, company_id=cid, category="交易条款", slot="incoterm",
        subject="贸易术语", content="CIF Hamburg",
    )
    profile.create_fact_manual(
        cust_a, company_id=cid, category="交易条款", slot="lead_time",
        subject="交期", content="25天",
    )
    # 2) 已作废的旧值不应覆盖已确认值，且新增另一条额外槽位（moq）进 extra_terms
    f_old = profile.create_fact_manual(
        cust_a, company_id=cid, category="交易条款", slot="port_of_loading",
        subject="装运港", content="Ningbo",
    )
    profile.void_fact(f_old["id"], customer_id=cust_a, company_id=cid)
    profile.create_fact_manual(
        cust_a, company_id=cid, category="交易条款", slot="moq",
        subject="起订量", content="3000 pcs",
    )

    # 3) 待确认的新条款不应预填
    assert profile.ingest_ai_fact(
        company_id=cid, customer_id=cust_a,
        category="交易条款", slot="port_of_loading", subject="装运港",
        content="Shanghai", source_type="chat", source_ref=1, source_quote="Shanghai",
    ) == "inserted"

    # 4) 已过期的已确认条款不应预填
    assert profile.ingest_ai_fact(
        company_id=cid, customer_id=cust_a,
        category="交易条款", slot="certification", subject="认证要求",
        content="临时CE豁免", source_type="chat", source_ref=2,
        source_quote="临时CE豁免", expires_at="2026-12-01",
    ) == "inserted"
    pending_cert = [
        f for f in profile.list_facts(cust_a, company_id=cid, status="待确认")
        if f["slot"] == "certification"
    ][0]
    profile.confirm_fact(pending_cert["id"], customer_id=cust_a, company_id=cid)

    # 5) 订单：1 笔报价中（应忽略）+ 1 笔已下单（应作为 latest_order_ref）
    conn = database.get_connection()
    try:
        conn.execute(
            "INSERT INTO orders (company_id, customer_id, order_no, product_name, status, payment_terms, created_at) "
            "VALUES (?, ?, 'PO-DONE-1', 'Lamp', '已下单', '30% T/T', '2026-11-10 10:00:00')",
            (cid, cust_a),
        )
        conn.execute(
            "INSERT INTO orders (company_id, customer_id, order_no, product_name, status, payment_terms, created_at) "
            "VALUES (?, ?, 'QT-SKIP-1', 'Lamp', '报价中', 'OA 90天', '2026-12-10 10:00:00')",
            (cid, cust_a),
        )
        conn.commit()
    finally:
        conn.close()

    res = profile.get_order_prefill(cust_a, company_id=cid, today="2026-12-13")
    assert res["fields"] == {
        "payment_terms": "50% T/T, 50% B/L",
        "incoterm": "CIF Hamburg",
        "lead_time_text": "25天",
    }
    assert "port_of_loading" not in res["fields"]
    assert [x["slot"] for x in res["extra_terms"]] == ["moq"]
    assert res["extra_terms"][0]["content"] == "3000 pcs"
    assert "PO-DONE-1" in res["latest_order_ref"]
    assert "30% T/T" in res["latest_order_ref"]
    assert "QT-SKIP-1" not in res["latest_order_ref"]


def test_order_prefill_api_endpoint_and_company_isolation(tmp_path, monkeypatch):
    """M6：GET /api/trade/customers/{id}/order-prefill 正常返回预填数据并校验跨公司归属。"""
    cid, cust_a, _, cust_b = _setup_db(monkeypatch, tmp_path)
    profile.create_fact_manual(
        cust_a, company_id=cid, category="交易条款", slot="payment_terms",
        subject="付款方式", content="100% L/C",
    )

    app = FastAPI()
    app.include_router(profile_router, prefix="/api/trade")
    app.dependency_overrides[deps.require_company] = lambda: cid
    client = TestClient(app)

    r_ok = client.get(f"/api/trade/customers/{cust_a}/order-prefill")
    assert r_ok.status_code == 200
    assert r_ok.json()["fields"]["payment_terms"] == "100% L/C"

    r_other = client.get(f"/api/trade/customers/{cust_b}/order-prefill")
    assert r_other.status_code == 404
