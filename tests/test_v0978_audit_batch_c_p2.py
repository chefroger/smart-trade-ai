"""v0.9.78 审计批 C（P2 C3–C12）端到端回归测试。"""

from __future__ import annotations

import asyncio
import json
import logging
import zipfile
from datetime import date

from trade import (
    database,
    decisions,
    doctor,
    mailbox_store,
    memory_curation,
    profile,
    todo,
)
from trade.company.transfer import exporter, importer


def _setup_env(monkeypatch, tmp_path):
    """初始化独立临时库与 TRADE_HOME，返回 (cid_a, cust_a, cid_b, cust_b, mb_id)。"""
    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    memory_curation.reload_breaker_state()
    database.init_db()

    conn = database.get_connection()
    try:
        cid_a = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('CoA', 'coa')").lastrowid)
        cid_b = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('CoB', 'cob')").lastrowid)
        cust_a = int(conn.execute(
            "INSERT INTO customers (company_id, name, extra2) VALUES (?, 'Acme', ?)",
            (cid_a, json.dumps({"email": "buyer@acme.com"})),
        ).lastrowid)
        cust_b = int(conn.execute(
            "INSERT INTO customers (company_id, name, extra2) VALUES (?, 'Beta', ?)",
            (cid_b, json.dumps({"email": "beta@other.com"})),
        ).lastrowid)
        mb_id = int(conn.execute(
            "INSERT INTO mailboxes (preset, email_address, host, port, username) "
            "VALUES ('custom', 'sales@ourco.com', 'imap.test', 993, 'sales.alias@ourco.com')"
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()
    return cid_a, cust_a, cid_b, cust_b, mb_id


def test_c3_email_direction_alias_normalization_and_conservative_inbound(tmp_path, monkeypatch):
    """C3（M7-1）：+tag 别名与 username 别名正确识别为 outbound，不确定发件人一律保守判 inbound。"""
    _, _, _, _, mb_id = _setup_env(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        assert memory_curation._detect_email_direction(conn, mb_id, "Sales <SALES+crm@ourco.com>") == "outbound"
        assert memory_curation._detect_email_direction(conn, mb_id, "sales.alias@ourco.com") == "outbound"
        assert memory_curation._detect_email_direction(conn, mb_id, "buyer@acme.com") == "inbound"
        assert memory_curation._detect_email_direction(conn, mb_id, "unknown-no-email") == "inbound"
    finally:
        conn.close()


async def test_c4_watermark_empty_first_pull_rematch_and_inflight_rerun(tmp_path, monkeypatch):
    """C4（M7-2）：空首拉不吞下一封新邮件；补绑旧 ID 邮件可定向识别；在跑期间新触发不丢失。"""
    cid_a, cust_a, _, _, mb_id = _setup_env(monkeypatch, tmp_path)
    monkeypatch.setattr(mailbox_store, "get_secret", lambda _mb: "sec")

    # 1) 空首拉（0 封邮件）也应初始化公司水位，避免下一封增量新邮件被首初始化吞掉
    monkeypatch.setattr(
        mailbox_store, "fetch_new",
        lambda _mb, _sec: ([], {"last_uid": 0, "last_uidvalidity": 1, "is_first_pull": True, "truncated": False}),
    )
    mailbox_store.pull_one(mb_id)
    assert memory_curation.get_email_watermark(cid_a) == 0

    # 下一封真实增量新邮件
    monkeypatch.setattr(memory_curation, "schedule_email_curation", lambda _cid: None)
    monkeypatch.setattr(
        mailbox_store, "fetch_new",
        lambda _mb, _sec: (
            [{
                "message_id": "c4-first-real-new", "uid": 1,
                "from_addr": "buyer@acme.com", "to_addrs": ["sales@ourco.com"],
                "subject": "付款方式确认", "body_text": "请把付款方式改为 50% T/T。",
                "received_at": "2026-12-13 10:00:00",
            }],
            {"last_uid": 1, "last_uidvalidity": 1, "is_first_pull": False, "truncated": False},
        ),
    )
    mailbox_store.pull_one(mb_id)

    calls = {"n": 0}

    async def fake_llm(_msgs, _cid):
        calls["n"] += 1
        return json.dumps({
            "commitments": [], "completions": [],
            "facts": [{
                "category": "交易条款", "slot": "payment_terms",
                "subject": "付款方式", "content": "50% T/T", "quote": "付款方式改为 50% T/T",
            }],
        }, ensure_ascii=False)

    r1 = await memory_curation.catch_up_company_emails(cid_a, llm_caller=fake_llm, today=date(2026, 12, 13))
    assert r1["processed"] == 1 and calls["n"] == 1

    # 2) 补绑邮件 id <= 水位：先插入一封陌生发件人非首拉邮件并推进水位，再改客户邮箱触发 rematch
    conn = database.get_connection()
    try:
        old_unbound_id = int(conn.execute(
            "INSERT INTO emails (mailbox_id, message_id, from_addr, to_addrs, subject, body_text, "
            "received_at, company_id, customer_id, is_backfill) "
            "VALUES (?, 'c4-rematch', 'newbuyer@acme.com', '[]', '交期确认', '请确认付款方式改为 50% T/T', "
            "'2026-12-13 10:05:00', NULL, NULL, 0)",
            (mb_id,),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()
    memory_curation.advance_email_watermark(cid_a, old_unbound_id + 10)

    # 更新客户邮箱包含 newbuyer@acme.com，捕获 schedule_rematched_emails 参数
    rematch_scheduled: list[tuple[int, list[int]]] = []
    monkeypatch.setattr(
        memory_curation, "schedule_rematched_emails",
        lambda c, eids: rematch_scheduled.append((c, list(eids))),
    )
    conn = database.get_connection()
    try:
        conn.execute(
            "UPDATE customers SET extra2 = ? WHERE id = ?",
            (json.dumps({"email": "newbuyer@acme.com"}), cust_a),
        )
        conn.commit()
    finally:
        conn.close()
    assert mailbox_store.rematch_unmatched_emails() == 1
    assert rematch_scheduled == [(cid_a, [old_unbound_id])]
    r_rem = await memory_curation.curate_rematched_emails(
        cid_a, [old_unbound_id], llm_caller=fake_llm, today=date(2026, 12, 13),
    )
    assert r_rem["processed"] == 1 and calls["n"] == 2

    # 3) 调度在跑时触发不丢失：第二次触发被登记到 _PENDING_EMAIL_COMPANIES 并在收尾自动再跑一轮
    monkeypatch.setattr(memory_curation, "_is_auto_curation_disabled", lambda: False)
    run_count = {"n": 0}
    gate = asyncio.Event()

    async def slow_catch_up(_cid, limit=20):
        run_count["n"] += 1
        if run_count["n"] == 1:
            await gate.wait()
        return {"processed": 0, "errors": 0}

    monkeypatch.setattr(memory_curation, "catch_up_company_emails", slow_catch_up)
    # 还原真实 schedule_email_curation
    monkeypatch.undo()
    monkeypatch.setattr(database, "_get_db_path", lambda: tmp_path / "data" / "trade.db")
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    monkeypatch.setattr(memory_curation, "_is_auto_curation_disabled", lambda: False)
    monkeypatch.setattr(memory_curation, "catch_up_company_emails", slow_catch_up)

    memory_curation.schedule_email_curation(cid_a)
    await asyncio.sleep(0.02)
    memory_curation.schedule_email_curation(cid_a)
    gate.set()
    await asyncio.sleep(0.05)
    assert run_count["n"] == 2


async def test_c5_todo_channel_blocks_family_and_gift_at_ingest_and_injection(tmp_path, monkeypatch):
    """C5（M7-3）：含家庭/礼物词的承诺不落 AI 待办，且脏库待办在 briefing 注入时被过滤。"""
    cid_a, cust_a, _, _, _ = _setup_env(monkeypatch, tmp_path)
    conn = database.get_connection()
    try:
        conv_id = int(conn.execute(
            "INSERT INTO conversations (company_id, customer_id, query, response) "
            "VALUES (?, ?, '明天前给客户寄礼物和红包，另外周五前发正式报价单。', '好的')",
            (cid_a, cust_a),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()

    async def mock_llm(_msgs, _cid):
        return json.dumps({
            "commitments": [
                {"title": "给客户寄礼物和红包", "due_date": "2026-12-14", "quote": "明天前给客户寄礼物和红包"},
                {"title": "发正式报价单", "due_date": "2026-12-18", "quote": "周五前发正式报价单"},
            ],
            "completions": [], "facts": [], "decisions": [],
        }, ensure_ascii=False)

    res = await memory_curation.curate_turn(cid_a, conv_id, llm_caller=mock_llm, today=date(2026, 12, 13))
    assert res["created_todos"] == 1
    ts = todo.list_todos(cid_a, today="2026-12-13")
    titles = [t["title"] for t in ts["overdue"] + ts["today_items"] + ts["upcoming"]]
    assert titles == ["发正式报价单"]

    # 直接插脏待办进库验证注入通道独立拦截
    conn = database.get_connection()
    try:
        conn.execute(
            "INSERT INTO todos (company_id, title, due_date, customer_id, source) "
            "VALUES (?, '明天给客户闺女送生日礼物', '2026-12-13', ?, 'manual')",
            (cid_a, cust_a),
        )
        conn.execute(
            "INSERT INTO todos (company_id, title, due_date, customer_id, source) "
            "VALUES (?, '今天发装箱单给客户', '2026-12-13', ?, 'manual')",
            (cid_a, cust_a),
        )
        conn.commit()
    finally:
        conn.close()

    briefing = profile.briefing_profile_section(cust_a, company_id=cid_a, today="2026-12-13")
    assert "闺女" not in briefing and "礼物" not in briefing
    assert "今天发装箱单给客户" in briefing


async def test_c6_quote_stripping_chinese_variants_and_overlong_degrade(tmp_path, monkeypatch, caplog):
    """C6（M7-4）：中文「写道：」/转发头正确剥离，正文「发件人：」不误伤，超 8000 字降级跳过并记日志。"""
    cid_a, cust_a, _, _, mb_id = _setup_env(monkeypatch, tmp_path)

    # 1) 中文「写道：」与「转发的邮件」剥离
    zh_wrote = "同意改 50% T/T。\n2026年12月11日 客户 <buyer@acme.com> 写道：\n旧 30% T/T 方案"
    c1 = memory_curation.strip_email_quoted_reply(zh_wrote)
    assert "50% T/T" in c1 and "30% T/T" not in c1

    zh_fwd = "请查收最新报价。\n--- 转发的邮件 ---\n历史旧报价 100 USD"
    c2 = memory_curation.strip_email_quoted_reply(zh_fwd)
    assert "最新报价" in c2 and "100 USD" not in c2

    # 2) 正文里出现「发件人：...」但无紧随邮件头行，不误伤其后正文
    body_mention = "请核对单据：\n发件人：需与提单一致\n收货港为汉堡港。"
    c3 = memory_curation.strip_email_quoted_reply(body_mention)
    assert "收货港为汉堡港" in c3

    # 3) 超 8000 字邮件整封降级跳过，0 次调模型且留告警日志
    conn = database.get_connection()
    try:
        long_eid = int(conn.execute(
            "INSERT INTO emails (mailbox_id, message_id, from_addr, to_addrs, subject, body_text, "
            "received_at, company_id, customer_id) VALUES (?, 'c6-long', 'buyer@acme.com', '[]', "
            "'长合同', ?, '2026-12-13 10:00:00', ?, ?)",
            (mb_id, "付款方式 50% T/T。" + ("条款明细内容。" * 1500), cid_a, cust_a),
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()

    called = {"n": 0}

    async def should_not_call(_msgs, _cid):
        called["n"] += 1
        return "{}"

    with caplog.at_level(logging.WARNING, logger="trade.memory_curation"):
        res = await memory_curation.curate_email(cid_a, long_eid, llm_caller=should_not_call, today=date(2026, 12, 13))
    assert res["status"] == "too_long"
    assert called["n"] == 0
    assert any("过长" in rec.message for rec in caplog.records)


async def test_c7_daily_email_curation_cap_and_doctor_visibility(tmp_path, monkeypatch):
    """C7（M7-5）：每日邮件 LLM 调用上限封顶，超限跳过并记入 doctor 可见计数。"""
    cid_a, cust_a, _, _, mb_id = _setup_env(monkeypatch, tmp_path)
    monkeypatch.setenv("TRADE_DAILY_EMAIL_CURATION_LIMIT", "2")
    memory_curation.advance_email_watermark(cid_a, 0)

    conn = database.get_connection()
    try:
        for i in range(4):
            conn.execute(
                "INSERT INTO emails (mailbox_id, message_id, from_addr, to_addrs, subject, body_text, "
                "received_at, company_id, customer_id) VALUES (?, ?, 'buyer@acme.com', '[]', "
                "'付款方式', '付款方式改为 50% T/T', '2026-12-13 10:00:00', ?, ?)",
                (mb_id, f"c7-mail-{i}", cid_a, cust_a),
            )
        conn.commit()
    finally:
        conn.close()

    calls = {"n": 0}

    async def counting_llm(_msgs, _cid):
        calls["n"] += 1
        return '{"commitments":[],"completions":[],"facts":[],"decisions":[]}'

    res = await memory_curation.catch_up_company_emails(
        cid_a, llm_caller=counting_llm, today=date(2026, 12, 13),
    )
    assert res["processed"] == 4
    assert calls["n"] == 2
    st = memory_curation.get_breaker_status(day="2026-12-13")
    assert st["today_email_calls"] == 2
    assert st["today_email_cap_skips"] == 2


def test_c8_c9_c10_c11_decisions_import_filter_legacy_dedup_void_suppression_and_owner_check(
    tmp_path, monkeypatch,
):
    """C8–C11（M8-1~4）：导入拦截敏感行、旧指纹双口径去重、作废换 quote 不复活（换源可入）、跨公司校验拒绝。"""
    cid_a, cust_a, cid_b, cust_b, _ = _setup_env(monkeypatch, tmp_path)

    # C11：跨公司 customer_id 被拒
    assert decisions.ingest_ai_decision(
        company_id=cid_a, customer_id=cust_b,
        summary="确认采用中性英文彩盒包装方案",
        source_type="chat", source_ref=1,
        source_quote="确认采用中性英文彩盒包装方案",
    ) == "dropped"

    # C9：存量旧指纹行（含 company_id/customer_id 前缀）+ 同 summary 新入库 → duplicate，只剩 1 条生效
    from trade.profile import norm as _pnorm

    summary_txt = "确认采用中性英文彩盒包装方案"
    import hashlib

    legacy_fp = hashlib.sha256(
        f"dec:{cid_a}:{cust_a}:{_pnorm(summary_txt)}".encode()
    ).hexdigest()[:32]
    conn = database.get_connection()
    try:
        conn.execute(
            "INSERT INTO memory_decisions "
            "(company_id, customer_id, source_type, source_ref, summary, source_quote, status, fingerprint) "
            "VALUES (?, ?, 'chat', 10, ?, ?, '生效', ?)",
            (cid_a, cust_a, summary_txt, summary_txt, legacy_fp),
        )
        conn.commit()
    finally:
        conn.close()
    assert decisions.ingest_ai_decision(
        company_id=cid_a, customer_id=cust_a,
        summary=summary_txt, source_type="chat", source_ref=11, source_quote=summary_txt,
    ) == "duplicate"
    assert len(decisions.list_decisions(cust_a, company_id=cid_a, status="生效")) == 1

    # C10：作废结论后同对话换 quote 仍被 suppressed，换新对话可重新入库
    assert decisions.ingest_ai_decision(
        company_id=cid_a, customer_id=cust_a,
        summary="确认样品通过 CE 认证测试标准",
        source_type="chat", source_ref=20,
        source_quote="原话甲：样品通过 CE 认证测试标准",
    ) == "inserted"
    ce_row = [d for d in decisions.list_decisions(cust_a, company_id=cid_a) if "CE 认证" in d["summary"]][0]
    decisions.void_decision(ce_row["id"], customer_id=cust_a, company_id=cid_a)
    assert decisions.ingest_ai_decision(
        company_id=cid_a, customer_id=cust_a,
        summary="确认样品通过 CE 认证测试标准",
        source_type="chat", source_ref=20,
        source_quote="原话乙：样品确实通过 CE 认证测试标准",
    ) == "suppressed"
    assert decisions.ingest_ai_decision(
        company_id=cid_a, customer_id=cust_a,
        summary="确认样品通过 CE 认证测试标准",
        source_type="chat", source_ref=21,
        source_quote="新对话原话：样品通过 CE 认证测试标准",
    ) == "inserted"

    # C10（邮件事实同构）：作废邮件来源事实后同邮件换 quote 仍被 suppressed，换新邮件可入库
    assert profile.ingest_ai_fact(
        company_id=cid_a, customer_id=cust_a,
        category="交易条款", slot="payment_terms", subject="付款方式",
        content="50% T/T before shipment", source_type="email",
        source_ref=30, source_quote="quote A: 50% T/T before shipment",
    ) == "inserted"
    pf = profile.list_facts(cust_a, company_id=cid_a, status="待确认")[0]
    profile.void_fact(pf["id"], customer_id=cust_a, company_id=cid_a)
    assert profile.ingest_ai_fact(
        company_id=cid_a, customer_id=cust_a,
        category="交易条款", slot="payment_terms", subject="付款方式",
        content="50% T/T before shipment", source_type="email",
        source_ref=30, source_quote="quote B: different wording",
    ) == "suppressed"
    assert profile.ingest_ai_fact(
        company_id=cid_a, customer_id=cust_a,
        category="交易条款", slot="payment_terms", subject="付款方式",
        content="50% T/T before shipment", source_type="email",
        source_ref=31, source_quote="quote C: new email",
    ) == "inserted"

    # C8：构造含家庭/礼物脏行的导入包，导入端必须过滤，库中仅保留正常结论
    from trade.company.transfer.manifest import write_checksums

    pkg = tmp_path / "clean.zip"
    exporter.export_company(cid_a, dest_zip=pkg)
    stage = tmp_path / "dirty_stage"
    stage.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "r") as zin:
        zin.extractall(stage)
    dec_file = stage / "db" / "memory_decisions.json"
    rows = json.loads(dec_file.read_text(encoding="utf-8"))
    rows.append({
        "id": 9991, "company_id": cid_a, "customer_id": cust_a,
        "source_type": "chat", "source_ref": None,
        "summary": "答应给客户回扣和红包", "source_quote": "回扣和红包",
        "happened_at": "2026-12-13 10:00:00", "status": "生效", "fingerprint": "dirty-gift-1",
    })
    rows.append({
        "id": 9992, "company_id": cid_a, "customer_id": cust_a,
        "source_type": "chat", "source_ref": None,
        "summary": "客户闺女在柏林读书", "source_quote": "闺女在柏林读书",
        "happened_at": "2026-12-13 10:00:00", "status": "生效", "fingerprint": "dirty-fam-1",
    })
    dec_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    write_checksums(stage)
    dirty_pkg = tmp_path / "dirty.zip"
    with zipfile.ZipFile(dirty_pkg, "w") as zout:
        for fpath in sorted(stage.rglob("*")):
            if fpath.is_file():
                zout.write(fpath, fpath.relative_to(stage).as_posix())

    dst_db = tmp_path / "dst" / "data" / "trade.db"
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: dst_db)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path / "dst"))
    database.init_db()

    rep = importer.import_company(dirty_pkg)
    dst_cid = int(rep["target"]["id"])
    conn = database.get_connection()
    try:
        imported_summaries = [
            r["summary"]
            for r in conn.execute("SELECT summary FROM memory_decisions WHERE company_id = ?", (dst_cid,)).fetchall()
        ]
    finally:
        conn.close()
    assert not any("回扣" in s or "闺女" in s for s in imported_summaries)
    assert any("CE 认证" in s for s in imported_summaries)


async def test_c12_watermark_circuit_breaker_persists_across_restart_and_reports_to_doctor(tmp_path, monkeypatch):
    """C12：水位推进持续失败时熔断落盘；模拟进程重启重载后不重跑整批，且 trade doctor 可见熔断告警。"""
    cid_a, cust_a, _, _, mb_id = _setup_env(monkeypatch, tmp_path)
    memory_curation.advance_email_watermark(cid_a, 0)

    conn = database.get_connection()
    try:
        conn.execute(
            "INSERT INTO emails (mailbox_id, message_id, from_addr, to_addrs, subject, body_text, "
            "received_at, company_id, customer_id) VALUES (?, 'c12-1', 'buyer@acme.com', '[]', "
            "'付款方式', '付款方式改为 50% T/T', '2026-12-13 10:00:00', ?, ?)",
            (mb_id, cid_a, cust_a),
        )
        conn.commit()
    finally:
        conn.close()

    # 模拟 DB 水位持续不可写
    monkeypatch.setattr(memory_curation, "advance_email_watermark", lambda _c, _e: None)
    calls = {"n": 0}

    async def counting_llm(_msgs, _cid):
        calls["n"] += 1
        return '{"commitments":[],"completions":[],"facts":[],"decisions":[]}'

    r1 = await memory_curation.catch_up_company_emails(cid_a, llm_caller=counting_llm, today=date(2026, 12, 13))
    assert r1["processed"] == 1 and r1["errors"] >= 1 and calls["n"] == 1

    # 模拟进程重启：清空内存 dict 并从磁盘文件重载
    memory_curation._EMAIL_WATERMARK_FAIL_SKIP.clear()
    memory_curation._WATERMARK_FAIL_SKIP.clear()
    memory_curation.reload_breaker_state()

    # 重启后再次补跑：熔断生效，0 次调模型
    r2 = await memory_curation.catch_up_company_emails(cid_a, llm_caller=counting_llm, today=date(2026, 12, 13))
    assert r2["processed"] == 0 and calls["n"] == 1

    # trade doctor 能观测到水位熔断状态与次数
    doc_results = doctor.check_memory_curation(
        metrics={"table_available": True, "calls": 1, "failures": 1, "failure_rate": 1.0, "consecutive_high_fail_days": 1, "alert": False}
    )
    assert len(doc_results) == 1
    assert doc_results[0].status == doctor.STATUS_WARN
    assert "水位熔断活跃" in doc_results[0].detail
    assert "累计熔断 1 次" in doc_results[0].detail
