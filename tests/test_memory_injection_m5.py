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

        # 最近订单：先放一笔已下单成交单，再放一笔更新的「报价中」单，验证 P2-12 排除报价中
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO orders (company_id, customer_id, order_no, product_name, "
                "quantity, unit, unit_price, currency, total_amount, status, payment_terms, incoterm, "
                "created_at, updated_at) "
                "VALUES (?, ?, 'PO-2026-08', '铝型材', 500, 'pcs', 4.5, 'USD', 2250, '已下单', "
                "'30% T/T', 'FOB Ningbo', '2026-11-01 10:00:00', '2026-12-10 10:00:00')",
                (cid, cust_a),
            )
            conn.execute(
                "INSERT INTO orders (company_id, customer_id, order_no, product_name, "
                "quantity, unit, unit_price, currency, total_amount, status, payment_terms, incoterm, "
                "created_at, updated_at) "
                "VALUES (?, ?, 'QT-2026-99', '铝型材', 500, 'pcs', 4.0, 'USD', 2000, '报价中', "
                "'OA 90天', 'EXW', '2026-12-11 10:00:00', '2026-12-11 10:00:00')",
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

        # ④ 待办：同客户逾期/今天/明天入注入；无截止日、后天及别家客户待办均不入注入（P2-9）
        todo.create_todo(cid, title="发更新后PI", due_date="2026-12-11", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="确认船期", due_date="2026-12-12", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="寄铝材样品", due_date="2026-12-13", customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="无期限随手记", due_date="", customer_id=cust_a, source="manual")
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

        # 成交条款与客户要求分栏并同时出现；报价中订单不标为成交条款（P2-12）
        assert "成交条款（PO-2026-08，2026-11-01）" in out
        assert "30% T/T" in out
        assert "QT-2026-99" not in out
        assert "OA 90天" not in out
        assert "客户要求·付款方式" in out
        assert "100% L/C" in out

        # 严格顺序：禁忌红线提权首位 < 交易条款 < 喜好 < 待办 < 待确认提醒（新 P2-3）
        pos_taboo = out.index("外箱禁印中文")
        pos_term = out.index("客户要求·付款方式")
        pos_pref = out.index("周一上午回邮件")
        pos_todo = out.index("发更新后PI")
        pos_pending = out.index("有 1 条条款变更待你确认")
        assert pos_taboo < pos_term < pos_pref < pos_todo < pos_pending

        # 待办窗口：逾期/今天/明天都在；无期限、下周与别家客户都不在（P2-9）
        assert "确认船期" in out
        assert "寄铝材样品" in out
        assert "无期限随手记" not in out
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
        # 超长喜好被截断（至少有部分被砍掉），且整块（含标题行）严格 <= 800 字（P2-10）
        kept_prefs = sum(1 for idx in range(5) if f"喜好条目{idx}-" in out)
        assert kept_prefs < 5
        assert len(out) <= 800

    def test_nine_long_terms_and_taboos_never_exceed_800_chars(self, tmp_path, monkeypatch):
        """P2-10：9 个超长交易条款 + 5 条超长禁忌时，单条截断且整块含标题严格 <= 800 字。"""
        cid, cust_a, _ = _setup_db(monkeypatch, tmp_path)

        for slot in profile.TRADE_TERM_SLOTS:
            long_val = f"{slot}-" + ("超长条款说明" * 25)
            assert profile.ingest_ai_fact(
                company_id=cid, customer_id=cust_a,
                category="交易条款", slot=slot, subject="",
                content=long_val, source_type="chat", source_ref=1, source_quote=long_val[:50],
            ) == "inserted"
        for f in profile.list_facts(cust_a, company_id=cid, status="待确认"):
            profile.confirm_fact(f["id"], customer_id=cust_a, company_id=cid)

        for idx in range(5):
            long_taboo = f"禁忌{idx}-" + ("严禁事项描述" * 25)
            profile.create_fact_manual(
                cust_a, company_id=cid, category="禁忌", subject=f"禁忌{idx}", content=long_taboo
            )

        out = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-12")
        assert len(out) <= 800
        assert "…" in out
        # 新 P2-3 & P3-1：禁忌红线提权首位，且省略提示条数精确等于实际省略的关键条数（不少报 1 条）
        assert "禁忌0-" in out
        import re as _re

        m = _re.search(r"另有 (\d+) 条条款/禁忌因篇幅省略", out)
        assert m is not None
        shown_critical = sum(
            1 for ln in out.splitlines()
            if ln.startswith("- [禁忌]") or ln.startswith("- [客户要求·") or ln.startswith("- [成交条款")
        )
        assert int(m.group(1)) == (9 + 5) - shown_critical

    def test_legacy_path_respects_800_char_hard_cap(self, tmp_path, monkeypatch):
        """P3-1：无交易条款/待办的纯旧数据客户（legacy 路径），含标题总长也严格 <= 800 字。"""
        cid, cust_a, _ = _setup_db(monkeypatch, tmp_path)
        for idx in range(5):
            profile.create_fact_manual(
                cust_a, company_id=cid, category="喜好",
                subject=f"偏好{idx}", content="详细说明" * 45,
            )
        out = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-12")
        assert out.startswith("**客户画像（已确认）**：\n")
        assert len(out) <= 800

    def test_order_terms_shown_even_without_term_facts(self, tmp_path, monkeypatch):
        """P2-12：即使客户没有已确认的交易条款事实，只要有已下单订单仍应展示成交条款行。"""
        cid, cust_a, _ = _setup_db(monkeypatch, tmp_path)
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO orders "
                "(company_id, customer_id, order_no, product_name, status, payment_terms, incoterm, created_at) "
                "VALUES (?, ?, 'PO-ONLY-01', 'LED Lamp', '已下单', '50% T/T', 'FOB Ningbo', '2026-12-01 09:00:00')",
                (cid, cust_a),
            )
            conn.commit()
        finally:
            conn.close()
        out = profile.briefing_profile_section(cust_a, company_id=cid, today="2026-12-12")
        assert "成交条款（PO-ONLY-01，2026-12-01）" in out
        assert "50% T/T" in out
