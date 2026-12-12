"""记忆进化第一轮 M5 回归测试：读时注入顺序、分栏对照、800 字截断、待办窗口与 14 天提醒。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from trade import database, profile, todo


def _setup_db(monkeypatch, tmp_path: Path) -> tuple[int, int, int]:
    """初始化隔离 SQLite，返回 (company_id, cust_a, cust_b)。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "trade.db"
    monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
    profile.invalidate_table_cache()
    database.init_db()

    conn = database.get_connection()
    try:
        cid = int(
            conn.execute(
                "INSERT INTO companies (name, slug) VALUES (?, ?)",
                ("M5 外贸公司", "m5-test-co"),
            ).lastrowid
        )
        cust_a = int(
            conn.execute(
                "INSERT INTO customers (company_id, name, contact) VALUES (?, ?, ?)",
                (cid, "Hans GmbH", "Hans"),
            ).lastrowid
        )
        cust_b = int(
            conn.execute(
                "INSERT INTO customers (company_id, name, contact) VALUES (?, ?, ?)",
                (cid, "Other Corp", "Bob"),
            ).lastrowid
        )
        conn.commit()
        return cid, cust_a, cust_b
    finally:
        conn.close()


class TestM5ReadTimeInjection:
    """决策 #11 / #17 / #20 + Muse 补丁 #5 读时注入规则验证。"""

    def test_order_split_terms_window_todos_and_14d_pending_reminder(self, tmp_path, monkeypatch):
        """验证：①→②→③→④→⑤ 顺序；成交/谈判分栏且不一致时都给；待办仅限同客户窗口；待确认只给数字。"""
        cid, cust_a, cust_b = _setup_db(monkeypatch, tmp_path)
        ref_today = "2026-12-12"
        ref_now = datetime(2026, 12, 12, 10, 0, 0)

        # 最近订单（成交条款：30% T/T + FOB Ningbo）
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO orders (company_id, customer_id, order_no, product_name, "
                "quantity, unit, unit_price, currency, total_amount, payment_terms, incoterm, "
                "created_at, updated_at) "
                "VALUES (?, ?, 'PO-2026-08', '铝型材', 500, 'pcs', 4.5, 'USD', 2250, "
                "'30% T/T', 'FOB Ningbo', '2026-11-01 10:00:00', '2026-11-01 10:00:00')",
                (cid, cust_a),
            )
            conn.commit()
        finally:
            conn.close()

        # ① 客户要求（与订单不一致：100% L/C）并确认
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="100% L/C", source_type="chat", source_ref=1, source_quote="100% L/C",
        ) == "inserted"
        f_term = profile.list_facts(cust_a, company_id=cid, status="待确认")[0]
        profile.confirm_fact(f_term["id"], customer_id=cust_a, company_id=cid)

        # ② 禁忌（自动生效）
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="禁忌", slot="", subject="包装",
            content="外箱禁印中文", source_type="chat", source_ref=2, source_quote="外箱禁印中文",
        ) == "inserted"

        # ③ 喜好（自动生效）+ 家庭（硬红线，不得注入）
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="喜好", slot="", subject="沟通",
            content="周一上午回邮件", source_type="chat", source_ref=3, source_quote="周一上午回邮件",
        ) == "inserted"
        profile.create_fact_manual(
            cust_a, company_id=cid, category="家庭", subject="子女", content="有两个儿子",
        )

        # ④ 待办：同客户逾期/今天/明天入注入；后天与其他客户的今天待办不入注入
        todo.create_todo(cid, title="发更新后PI", due_date="2026-12-11", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="确认船期", due_date="2026-12-12", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="寄铝材样品", due_date="2026-12-13", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="下周再回访", due_date="2026-12-18", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="给Bob报价", due_date="2026-12-12", customer_id=cust_b, source="ai")

        # ⑤ 待确认条款：1 条近期（计入提醒）+ 1 条 20 天前（超 14 天不计入提醒，且具体内容不展开）
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="target_price", subject="目标价",
            content="$3.99/pcs-秘密草稿", source_type="chat", source_ref=4, source_quote="$3.99",
        ) == "inserted"
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="moq", subject="起订量",
            content="8000 pcs", source_type="chat", source_ref=5, source_quote="8000",
        ) == "inserted"
        old_20d = (ref_now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S")
        conn = database.get_connection()
        try:
            conn.execute("UPDATE customer_facts SET created_at = ? WHERE slot = 'moq'", (old_20d,))
            conn.commit()
        finally:
            conn.close()

        out = profile.briefing_profile_section(
            cust_a, company_id=cid, today=ref_today, now=ref_now
        )

        # 成交条款与客户要求分栏并同时出现
        assert "成交条款（PO-2026-08，2026-11-01）" in out
        assert "30% T/T" in out
        assert "客户要求·付款方式" in out
        assert "100% L/C" in out

        # 严格顺序：① 交易条款 < ② 禁忌 < ③ 喜好 < ④ 待办 < ⑤ 待确认提醒
        pos_term = out.index("客户要求·付款方式")
        pos_taboo = out.index("外箱禁印中文")
        pos_pref = out.index("周一上午回邮件")
        pos_todo = out.index("发更新后PI")
        pos_pending = out.index("有 1 条条款变更待你确认")
        assert pos_term < pos_taboo < pos_pref < pos_todo < pos_pending

        # 待办窗口：逾期/今天/明天都在；下周与别家客户都不在
        assert "确认船期" in out
        assert "寄铝材样品" in out
        assert "下周再回访" not in out
        assert "给Bob报价" not in out

        # 待确认只给数字（1 条，20 天前的不算），绝不展开具体内容；家庭红线生效
        assert "$3.99/pcs-秘密草稿" not in out
        assert "有两个儿子" not in out

    def test_budget_truncates_preferences_first_never_terms_or_taboos(self, tmp_path, monkeypatch):
        """超 800 字上限时先砍喜好与重要日期，交易条款与禁忌绝不被砍。"""
        cid, cust_a, _ = _setup_db(monkeypatch, tmp_path)

        # ① 交易条款
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="交易条款", slot="incoterm", subject="贸易术语",
            content="CIF Hamburg", source_type="chat", source_ref=1, source_quote="CIF Hamburg",
        ) == "inserted"
        f_term = profile.list_facts(cust_a, company_id=cid, status="待确认")[0]
        profile.confirm_fact(f_term["id"], customer_id=cust_a, company_id=cid)

        # ② 禁忌
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_a,
            category="禁忌", slot="", subject="核验禁忌",
            content="绝不使用红白配色标签", source_type="chat", source_ref=2, source_quote="绝不使用红白配色标签",
        ) == "inserted"

        # ③ 塞入 5 条超长喜好，每条 ~220 字，总计 > 1100 字
        for idx in range(5):
            long_text = f"喜好条目{idx}-" + ("详尽描述" * 50)
            profile.create_fact_manual(
                cust_a, company_id=cid, category="喜好", subject=f"喜好{idx}", content=long_text
            )

        out = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-12")
        assert "CIF Hamburg" in out
        assert "绝不使用红白配色标签" in out
        # 超长喜好被截断（至少有部分被砍掉），且正文控制在 800 字上限附近
        kept_prefs = sum(1 for idx in range(5) if f"喜好条目{idx}-" in out)
        assert kept_prefs < 5
        body_part = out.split("\n", 1)[1]
        assert len(body_part) <= 800
