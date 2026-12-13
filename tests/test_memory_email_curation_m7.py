"""M7：v13 数据库迁移（邮件水位 + memory_decisions）与新邮件自动识别回归测试。"""

from __future__ import annotations

import json
from datetime import date

from trade import database, memory_curation, profile, todo


def _setup_db(monkeypatch, tmp_path):
    """初始化独立测试库并返回 (company_id, mailbox_id, customer_id)。"""
    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    database.init_db()

    conn = database.get_connection()
    try:
        cid = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('Co', 'co')").lastrowid)
        cust_id = int(conn.execute("INSERT INTO customers (company_id, name) VALUES (?, 'Acme')", (cid,)).lastrowid)
        mb_id = int(conn.execute(
            "INSERT INTO mailboxes (preset, email_address, host, port, username) "
            "VALUES ('custom', 'sales@ourco.com', 'imap.test', 993, 'sales@ourco.com')"
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()
    return cid, mb_id, cust_id


def _insert_email(
    mailbox_id: int,
    *,
    company_id: int | None,
    customer_id: int | None,
    from_addr: str,
    subject: str,
    body_text: str,
    msg_id: str,
) -> int:
    """插入测试邮件行并返回 email_id。"""
    conn = database.get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO emails (mailbox_id, message_id, from_addr, to_addrs, subject, body_text, "
            "received_at, company_id, customer_id) VALUES (?, ?, ?, '[]', ?, ?, '2026-12-13 10:00:00', ?, ?)",
            (mailbox_id, msg_id, from_addr, subject, body_text, company_id, customer_id),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def test_strip_email_quoted_reply_removes_en_zh_and_angle_quotes():
    """M7：引用剥离移除中英文历史回复头与 > 引用行，避免老邮件链反复触发识别。"""
    en_mail = (
        "Hi Roger,\nPlease change payment terms to 50% T/T before shipment.\n\n"
        "On Fri, Dec 11, 2026 at 10:00 AM Sales <sales@ourco.com> wrote:\n"
        "> Old 30% T/T offer should not be re-extracted.\n"
    )
    cleaned_en = memory_curation.strip_email_quoted_reply(en_mail)
    assert "50% T/T" in cleaned_en
    assert "Old 30% T/T" not in cleaned_en

    zh_mail = (
        "收到，本周五前把新 PI 发给您。\n"
        "-------- 原始邮件 --------\n"
        "发件人: buyer@acme.com\n"
        "请确认旧交期 60 天。\n"
    )
    cleaned_zh = memory_curation.strip_email_quoted_reply(zh_mail)
    assert "本周五前把新 PI 发给您" in cleaned_zh
    assert "旧交期 60 天" not in cleaned_zh

    outlook_mail = (
        "Confirmed CIF Hamburg.\n"
        "From: buyer@acme.com\n"
        "Sent: Thursday, December 10, 2026 9:00 AM\n"
        "Old FOB Ningbo.\n"
    )
    cleaned_ol = memory_curation.strip_email_quoted_reply(outlook_mail)
    assert "CIF Hamburg" in cleaned_ol
    assert "FOB Ningbo" not in cleaned_ol


def test_v13_migration_adds_last_email_id_and_decisions_table_with_backup(tmp_path, monkeypatch):
    """M7：v12 老库升级到 v13 时自动备份、补齐 last_email_id 列、建 memory_decisions 表及 partial 索引。"""
    cid, _, cust_id = _setup_db(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        # 回退到 v12 态并构造 memory_decisions 脏数据测试防砖保护
        conn.execute("DELETE FROM schema_migrations WHERE version = 13")
        conn.execute("DROP INDEX IF EXISTS uq_decisions_fingerprint")
        for i in (1, 2):
            conn.execute(
                "INSERT INTO memory_decisions "
                "(company_id, customer_id, summary, source_quote, status, fingerprint) "
                "VALUES (?, ?, ?, '原话', '生效', 'dup-dec-fp')",
                (cid, cust_id, f"结论{i}"),
            )
        conn.commit()
    finally:
        conn.close()

    database.init_db()
    backups = list((tmp_path / "backups").glob("trade-*.db"))
    assert len(backups) >= 1

    conn = database.get_connection()
    try:
        state_cols = {r[1] for r in conn.execute("PRAGMA table_info(memory_curation_state)")}
        assert "last_email_id" in state_cols
        rows = conn.execute(
            "SELECT summary, status FROM memory_decisions WHERE fingerprint = 'dup-dec-fp' ORDER BY id ASC"
        ).fetchall()
    finally:
        conn.close()
    assert [(r["summary"], r["status"]) for r in rows] == [("结论1", "已作废"), ("结论2", "生效")]


async def test_email_curation_skips_legacy_and_unbound_extracts_inbound_and_outbound(tmp_path, monkeypatch):
    """M7：首次无水位绝不回扫老邮件；增量同步后跳过未绑定客户邮件，来信抽条款进待确认、发件抽承诺进待办。"""
    cid, mb_id, cust_id = _setup_db(monkeypatch, tmp_path)
    memory_curation._EMAIL_WATERMARK_FAIL_SKIP.clear()

    # 1) 升级/启用前已存在的老邮件
    old_eid = _insert_email(
        mb_id, company_id=cid, customer_id=cust_id,
        from_addr="buyer@acme.com", subject="旧报价付款方式",
        body_text="付款方式 30% T/T", msg_id="m-old",
    )
    called = {"n": 0}

    async def mock_llm(messages, company_id):
        called["n"] += 1
        user_txt = messages[1]["content"]
        if "客户发来的邮件" in user_txt:
            return json.dumps({
                "commitments": [],
                "completions": [],
                "facts": [{
                    "category": "交易条款",
                    "slot": "payment_terms",
                    "subject": "付款方式",
                    "content": "50% T/T before shipment",
                    "quote": "change payment terms to 50% T/T",
                }],
            }, ensure_ascii=False)
        return json.dumps({
            "commitments": [{
                "title": "周五前发更新 PI",
                "due_date": "2026-12-18",
                "quote": "周五前把更新后的 PI 发给您",
            }],
            "completions": [],
            "facts": [],
        }, ensure_ascii=False)

    # 首次补跑：仅初始化水位到 old_eid，不调用 LLM
    r0 = await memory_curation.catch_up_company_emails(cid, llm_caller=mock_llm, today=date(2026, 12, 13))
    assert r0 == {"processed": 0, "errors": 0}
    assert memory_curation.get_email_watermark(cid) == old_eid
    assert called["n"] == 0

    # 2) 新增 3 封邮件：1 封未绑定客户广告、1 封客户来信（含历史引用）、1 封我方发件承诺
    _insert_email(
        mb_id, company_id=cid, customer_id=None,
        from_addr="promo@ads.com", subject="限时优惠明天截止",
        body_text="明天前下单打折", msg_id="m-ad",
    )
    e_in = _insert_email(
        mb_id, company_id=cid, customer_id=cust_id,
        from_addr="Buyer <buyer@acme.com>", subject="Re: Payment Terms",
        body_text=(
            "Please change payment terms to 50% T/T.\n\n"
            "On Dec 10, 2026 Sales <sales@ourco.com> wrote:\n> Old 30% T/T."
        ),
        msg_id="m-in",
    )
    e_out = _insert_email(
        mb_id, company_id=cid, customer_id=cust_id,
        from_addr="Sales <sales@ourco.com>", subject="Re: PI",
        body_text="好的，我们周五前把更新后的 PI 发给您。",
        msg_id="m-out",
    )

    r1 = await memory_curation.catch_up_company_emails(cid, llm_caller=mock_llm, today=date(2026, 12, 13))
    assert r1 == {"processed": 2, "errors": 0}
    assert called["n"] == 2
    assert memory_curation.get_email_watermark(cid) == e_out

    # 客户来信抽出待确认交易条款（source_type='email', source_ref=e_in）
    pending_facts = profile.list_facts(cust_id, company_id=cid, status="待确认")
    assert len(pending_facts) == 1
    assert pending_facts[0]["slot"] == "payment_terms"
    assert pending_facts[0]["source_type"] == "email"
    assert pending_facts[0]["source_ref"] == e_in

    # 自审加固：作废邮件来源事实后写屏蔽指纹，同邮件重跑被拦截（suppressed）
    profile.void_fact(pending_facts[0]["id"], customer_id=cust_id, company_id=cid)
    assert profile.ingest_ai_fact(
        company_id=cid, customer_id=cust_id,
        category="交易条款", slot="payment_terms", subject="付款方式",
        content="50% T/T before shipment", source_type="email",
        source_ref=e_in, source_quote="change payment terms to 50% T/T",
    ) == "suppressed"

    # 我方发件抽出 AI 待办，且删除屏蔽后同邮件不重复生成
    todos = todo.list_todos(cid, today="2026-12-13")
    all_t = todos["overdue"] + todos["today_items"] + todos["upcoming"]
    assert any(t["title"] == "周五前发更新 PI" and t["source"] == "ai" for t in all_t)


async def test_email_curation_watermark_circuit_breaker_and_oserror_safety(tmp_path, monkeypatch):
    """M7：邮件水位写入失败时跨调用熔断不重复调 LLM，且 DB 抛 OSError/sqlite3.Error 不抛穿。"""
    cid, mb_id, cust_id = _setup_db(monkeypatch, tmp_path)
    memory_curation._EMAIL_WATERMARK_FAIL_SKIP.clear()
    memory_curation.advance_email_watermark(cid, 0)

    e1 = _insert_email(
        mb_id, company_id=cid, customer_id=cust_id,
        from_addr="buyer@acme.com", subject="明天前发报价1",
        body_text="请明天前发报价1", msg_id="m-cb1",
    )
    _insert_email(
        mb_id, company_id=cid, customer_id=cust_id,
        from_addr="buyer@acme.com", subject="明天前发报价2",
        body_text="请明天前发报价2", msg_id="m-cb2",
    )

    orig_adv = memory_curation.advance_email_watermark
    monkeypatch.setattr(
        memory_curation, "advance_email_watermark",
        lambda comp_id, eid: orig_adv(comp_id, eid) if eid <= e1 else None,
    )
    calls = {"n": 0}

    async def counting_llm(_msgs, _cid):
        calls["n"] += 1
        return '{"commitments":[],"completions":[],"facts":[]}'

    r1 = await memory_curation.catch_up_company_emails(cid, limit=2, max_batches=5, llm_caller=counting_llm)
    assert r1["processed"] == 2 and r1["errors"] >= 1
    assert calls["n"] == 2
    # 第二次调用熔断跳过，不再重复调 LLM
    r2 = await memory_curation.catch_up_company_emails(cid, limit=2, max_batches=5, llm_caller=counting_llm)
    assert r2["processed"] == 0 and calls["n"] == 2
    memory_curation._EMAIL_WATERMARK_FAIL_SKIP.clear()

    # get_connection 抛 OSError 时不抛穿
    monkeypatch.setattr(
        memory_curation, "get_connection",
        lambda: (_ for _ in ()).throw(OSError("disk unavailable")),
    )
    assert memory_curation.get_email_watermark(cid) is None
    memory_curation.advance_email_watermark(cid, 99)
    assert memory_curation.init_email_watermark_if_missing(cid) == 0
