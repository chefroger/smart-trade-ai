"""记忆进化第一轮 M4 回归测试：待确认条款列表、按客户批量确认、历史链与 AI 待办撤销接口。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade import database, profile, todo
from trade.api import deps, router


@pytest.fixture()
def m4_client(tmp_path: Path, monkeypatch):
    """隔离数据库并返回 (TestClient, headers, company_id, cust_a, cust_b)。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "trade.db"
    monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
    database.init_db()
    profile.invalidate_table_cache()

    token = "m4-test-token"
    deps.set_session_token(token)
    deps._ACTIVE_COMPANY.pop(token, None)
    fastapi_app = FastAPI()
    fastapi_app.include_router(router, prefix="/api/trade")

    from trade import company as company_mod

    desktop_root = tmp_path / "Desktop"
    desktop_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "trade.company.workdir._setup_work_directory",
        lambda name, slug, suggested_name="": (desktop_root / slug, True),
    )
    cid = int(company_mod.create(name="M4 外贸公司", slug="m4-api-co")["id"])

    conn = database.get_connection()
    try:
        cust_a = int(
            conn.execute(
                "INSERT INTO customers (company_id, name, contact) VALUES (?, ?, ?)",
                (cid, "Hans GmbH", "Hans"),
            ).lastrowid
        )
        cust_b = int(
            conn.execute(
                "INSERT INTO customers (company_id, name, contact) VALUES (?, ?, ?)",
                (cid, "Nordic AB", "Lars"),
            ).lastrowid
        )
        conn.commit()
    finally:
        conn.close()

    headers = {
        "X-Hermes-Session-Token": token,
        "X-Company-ID": str(cid),
    }
    return TestClient(fastapi_app), headers, cid, cust_a, cust_b


class TestM4PendingTermsApi:
    """跨客户待确认交易条款列表、按客户批量确认与历史链返回。"""

    def test_pending_terms_empty_grouped_and_confirm_per_customer(self, m4_client):
        client, headers, cid, cust_a, cust_b = m4_client

        # 1. 空态
        r0 = client.get("/api/trade/profile/pending-terms", headers=headers)
        assert r0.status_code == 200
        assert r0.json() == {"total": 0, "groups": []}

        # 2. cust_a 先确认旧版付款方式，再来新版待确认 + 一条交期待确认；cust_b 来一条目标价待确认
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="30% T/T", source_type="chat", source_ref=1, source_quote="30% T/T",
        ) == "inserted"
        old_id = profile.list_facts(cust_a, company_id=cid)[0]["id"]
        profile.confirm_fact(old_id, customer_id=cust_a, company_id=cid)

        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="100% L/C", source_type="chat", source_ref=2, source_quote="改成 100% L/C",
        ) == "inserted"
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="lead_time", subject="交期",
            content="35 天", source_type="chat", source_ref=3, source_quote="交期 35 天",
        ) == "inserted"
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_b,
            category="交易条款", slot="target_price", subject="目标价",
            content="$4.2/pcs", source_type="chat", source_ref=4, source_quote="目标价 $4.2",
        ) == "inserted"

        # 3. 跨客户列表：total=3，按客户分 2 组，cust_a 的 payment_terms 带 old_content='30% T/T'
        r1 = client.get("/api/trade/profile/pending-terms", headers=headers)
        assert r1.status_code == 200
        body = r1.json()
        assert body["total"] == 3
        assert len(body["groups"]) == 2
        by_cust = {g["customer_id"]: g for g in body["groups"]}
        assert by_cust[cust_a]["customer_name"] == "Hans GmbH"
        pay_item = next(i for i in by_cust[cust_a]["items"] if i["slot"] == "payment_terms")
        assert pay_item["old_content"] == "30% T/T"
        assert pay_item["content"] == "100% L/C"
        assert pay_item["slot_label"] == "付款方式"

        # 4. 仅确认 cust_a 全部 → cust_b 不受影响
        r_confirm = client.post(
            f"/api/trade/customers/{cust_a}/facts/confirm-pending-terms",
            headers=headers,
        )
        assert r_confirm.status_code == 200
        assert r_confirm.json()["confirmed"] == 2

        r2 = client.get("/api/trade/profile/pending-terms", headers=headers)
        assert r2.json()["total"] == 1
        assert r2.json()["groups"][0]["customer_id"] == cust_b

        # 5. cust_a 的 GET /facts 返回 term_history 包含旧版 30% T/T
        r_facts = client.get(f"/api/trade/customers/{cust_a}/facts", headers=headers)
        assert r_facts.status_code == 200
        f_body = r_facts.json()
        assert f_body["available"] is True
        assert any(h["content"] == "30% T/T" and h["slot"] == "payment_terms" for h in f_body["term_history"])


class TestM4TodoUndoApi:
    """AI 待办撤销完成接口。"""

    def test_undo_ai_complete_endpoint(self, m4_client):
        client, headers, cid, cust_a, _ = m4_client

        item = todo.create_todo(
            cid, title="给 Hans 发 PI", due_date="2026-12-17",
            customer_id=cust_a, source="ai", reason="周四前发 PI",
        )
        # 模拟 AI 自动勾掉
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE todos SET done = 1, done_at = datetime('now','localtime'), extra1 = ? WHERE id = ?",
                (json.dumps({"ai_done": True, "ai_done_quote": "刚发了"}, ensure_ascii=False), item["id"]),
            )
            conn.commit()
        finally:
            conn.close()

        r = client.post(f"/api/trade/todos/{item['id']}/undo-ai-complete", headers=headers)
        assert r.status_code == 200
        body = r.json()
        assert body["done"] == 0
        assert body["ai_meta"]["ai_done"] is False

        # 不存在的待办返回 404
        r404 = client.post("/api/trade/todos/999999/undo-ai-complete", headers=headers)
        assert r404.status_code == 404
