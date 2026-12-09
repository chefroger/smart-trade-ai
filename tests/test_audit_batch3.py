"""批次 3 审计收尾回归测试：暖缓存护栏、文档抽取、画像隐私、用量透明与软预算兜底。"""

from __future__ import annotations

import asyncio


class TestDocExtractAuditBatch3:
    """P1-5 / P2-16 / P2-17 / P2-23 回归测试。"""

    def test_p2_16_split_value_unit_preserves_codes_and_dates(self):
        """P2-16：HS 码、SKU、PO 号、日期、时间必须原样保留，不能被拆碎。"""
        from trade.doc_extract import _split_value_unit

        for raw in ("8517.12.00", "ABC-123", "PO2024001", "2024-01-15", "10:30", "SN-2024-088"):
            assert _split_value_unit(raw) == (raw, ""), f"{raw} 不应被拆碎"

        # 合法金额/数量/百分比仍正常拆分
        assert _split_value_unit("USD 3.50") == ("3.50", "USD")
        assert _split_value_unit("12%") == ("12", "%")
        assert _split_value_unit("100 pcs") == ("100", "pcs")

    def test_p2_17_pdf_with_blank_page_keeps_extracted_text(self, tmp_path):
        """P2-17：多页 PDF 含空白页时保留有文字页的内容，不再整份判 needs_ocr。"""
        fitz = __import__("fitz")
        from trade.doc_extract import _parse_pdf

        pdf_path = tmp_path / "quote.pdf"
        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((72, 72), "Quotation for Steel Pipe USD 500")
        doc.new_page()  # 空白第 2 页
        doc.save(str(pdf_path))
        doc.close()

        parsed = _parse_pdf(pdf_path)
        assert parsed.needs_ocr is False
        assert "Quotation for Steel Pipe" in parsed.text
        assert "1 页为空白页" in parsed.text

    def test_p1_5_warm_cache_daily_limit_and_budget_guard(self, tmp_path, monkeypatch):
        """P1-5：暖缓存受每公司每日累计上限与当日预算硬拦截约束。"""
        from trade import database, doc_cache, doc_extract

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()

        monkeypatch.setattr(doc_cache, "cache_enabled", lambda: True)
        monkeypatch.setattr(doc_extract, "resolve_extraction_model", lambda: ("deepseek", "m", "deepseek:m"))
        monkeypatch.setenv("TRADE_WARM_DAILY_LIMIT", "2")
        doc_extract._WARM_DAILY_COUNTS.clear()
        doc_extract._WARM_INFLIGHT.clear()

        async def _fake_extract(path, *, company_id=0):
            return doc_extract.ExtractionResult(
                status=doc_cache.STATUS_COMPLETE,
                doc_kind=doc_cache.KIND_INFO,
                summary="ok",
                facts=[],
            )

        monkeypatch.setattr(doc_extract, "extract_document", _fake_extract)

        files = []
        for i in range(4):
            f = tmp_path / f"doc_{i}.txt"
            f.write_text(f"sample content {i}", encoding="utf-8")
            files.append(f)

        # 当日上限 2 个：即使传 4 个文件，最多只预热 2 个
        monkeypatch.setattr(doc_extract, "_is_daily_budget_exceeded", lambda cid: False)
        warmed = doc_extract.warm_cache(files, tenant_id=101, limit=5)
        assert warmed == 2
        # 再次调用命中每日上限，直接返回 0
        assert doc_extract.warm_cache(files[2:], tenant_id=101, limit=5) == 0

        # 当日预算超限时直接拦截返回 0
        monkeypatch.setattr(doc_extract, "_is_daily_budget_exceeded", lambda cid: True)
        assert doc_extract.warm_cache(files, tenant_id=202, limit=5) == 0

    def test_p2_23_extract_document_truncates_oversized_prompt(self, tmp_path, monkeypatch):
        """P2-23：超长原文送入模型前按预算字符上限截断并明示截断。"""
        from trade import doc_extract

        big_file = tmp_path / "long.txt"
        big_file.write_text("A" * 5000, encoding="utf-8")
        monkeypatch.setenv("TRADE_EXTRACT_MAX_PROMPT_CHARS", "500")
        monkeypatch.setattr(doc_extract, "resolve_extraction_model", lambda: ("deepseek", "m", "deepseek:m"))

        captured: list[str] = []

        async def _fake_call(messages, **kwargs):
            captured.append(messages[0]["content"])
            return '{"doc_kind":"info","summary":"ok","facts":[]}', None

        monkeypatch.setattr(doc_extract, "_call_model_with_usage", _fake_call)
        res = asyncio.run(doc_extract.extract_document(big_file, company_id=1))
        assert res.status == "complete"
        assert captured and "已按预算截取前 500 字" in captured[0]


class TestProfileAndBriefingAuditBatch3:
    """P2-10 / P2-11 / P2-19 回归测试。"""

    def test_p2_10_p2_11_p2_19_briefing_and_gift_lock(self, tmp_path, monkeypatch):
        """P2-10 空联系方式防幻觉；P2-11 画像脱敏；P2-19 礼物恒置 ai_visible=0。"""
        from trade import customer, database, profile

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()

        conn = database.get_connection()
        try:
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (1, 'Co', 'co', 1)")
            conn.commit()
        finally:
            conn.close()

        cust = customer.create(company_id=1, name="NoContact Co", contact="Bob")
        cid = cust["id"]

        # P2-10：include_contact=True 但库里无联系方式时，仍须带防幻觉提示
        brief_with = customer.build_briefing(cid, company_id=1, include_contact=True)
        assert "严禁编造" in brief_with

        # P2-19：普通送礼即使显式传 ai_visible=1 也恒锁为 0，且绝不进简报
        gift = profile.create_gift_manual(
            cid,
            company_id=1,
            direction="我方赠送",
            item="景德镇瓷器",
            approx_value=800,
            currency="CNY",
            gift_date="2026-10-01",
            occasion="拜访",
            note="",
        )
        upd = profile.update_gift(gift["id"], customer_id=cid, company_id=1, updates={"ai_visible": 1})
        assert upd["ai_visible"] == 0

        # P2-11：画像 fact 含邮箱/电话，在 include_contact=False 时应被脱敏
        profile.create_fact_manual(
            cid,
            company_id=1,
            category="喜好",
            subject="联系习惯",
            content="偏好发邮件到 secret@buyer.com 或打 电话：13800138000",
        )
        brief_no = customer.build_briefing(cid, company_id=1, include_contact=False)
        assert "景德镇瓷器" not in brief_no
        assert "secret@buyer.com" not in brief_no
        assert "13800138000" not in brief_no


class TestUsageAndSoftBudgetAuditBatch3:
    """P2-38 / P2-39 回归测试。"""

    def test_p2_38_and_p2_39_read_failed_and_soft_budget_fallback(self, monkeypatch):
        """P2-38：用量读库失败返回 read_failed=True；P2-39：软预算读失败不返回无限 None。"""
        from fastapi import Response

        from trade import usage as usage_mod
        from trade.api import chat as chat_api

        chat_api._LAST_SOFT_BUDGET.clear()
        monkeypatch.setattr(chat_api, "get_connection", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
        monkeypatch.setattr(usage_mod, "daily_budget_state_checked", lambda cid: (0, 1000, True))

        # P2-38
        resp = chat_api.usage_today(Response(), cid=1)
        assert resp["read_failed"] is True

        # P2-39：无缓存时回退到保守默认预算，绝不返回 None（无限）
        budget = chat_api._resolve_chat_soft_budget(1, "default")
        assert budget == chat_api._FALLBACK_SOFT_BUDGET_TOKENS
