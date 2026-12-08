"""提示词泄漏改进第 2 步单元测试：统一脱敏铁律 + 主循环瘦身 + 中断总结筛选。"""

from __future__ import annotations

import pytest

from trade.partial_report import CompletedToolTracker, build_summary_prompt
from trade.pii_redact import (
    REDACTED_PLACEHOLDER,
    redact_pii,
    should_inject_contact,
    trim_followup_note,
)

# ==== 1. 工单 4.1 统一脱敏铁律验收用例（8 项全覆盖） ====


class TestRedactPiiIronRules:
    """验证统一脱敏铁律：脱强 PII，绝不误伤业务编码与裸数字。"""

    def test_email_is_redacted(self):
        out = redact_pii("联系人邮箱：john.smith@example.com，请抄送")
        assert "john.smith@example.com" not in out
        assert REDACTED_PLACEHOLDER in out

    def test_labeled_phone_and_intl_phone_are_redacted(self):
        out1 = redact_pii("电话：13812345678")
        assert "13812345678" not in out1
        assert "电话：" in out1 and REDACTED_PLACEHOLDER in out1

        out2 = redact_pii("Tel: +1-212-555-0147")
        assert "212-555-0147" not in out2
        assert REDACTED_PLACEHOLDER in out2

        out3 = redact_pii("WhatsApp: +49-30-555-0182 / 微信：roger_trade")
        assert "555-0182" not in out3
        assert "roger_trade" not in out3

    def test_hs_codes_are_preserved(self):
        text = "商品编码 HS 9405.40.90 和 HS 9405.10.20"
        assert redact_pii(text) == text

    def test_sku_and_po_codes_are_preserved(self):
        text = "型号 SKU-LED-8842 / SKU-LED-9107，订单 PO-2026-0317 / LED-2026-1108"
        assert redact_pii(text) == text

    def test_currency_amounts_are_preserved(self):
        text = "报价 USD 12.50 / EUR 11.20 / CNY 89.00"
        assert redact_pii(text) == text

    def test_bare_digits_are_preserved(self):
        text = "客户说新换了手机号 13812345678 还没核对"
        assert redact_pii(text) == text

    def test_bank_account_preserve_exception_and_default_redaction(self):
        text = "收款账号：6222 0012 3456 7890，请核对"
        # 默认场景（非 PI 收款提取）：带标签银行账号被脱敏
        redacted = redact_pii(text)
        assert "6222 0012 3456 7890" not in redacted
        assert REDACTED_PLACEHOLDER in redacted

        # PI 抽取收款信息例外：企业银行账号必须保留
        preserved = redact_pii(text, preserve_bank_account=True)
        assert "6222 0012 3456 7890" in preserved


# ==== 2. 跟进备注：先正则、再 800 字头尾保留 ====


class TestTrimFollowupNote:
    """验证跟进备注脱敏与头尾 300+500 保留。"""

    def test_short_note_keeps_full_text_after_redaction(self):
        raw = "长期约束：6063铝合金、账期60天。邮箱 john.smith@example.com，裸号 13812345678"
        out = trim_followup_note(raw)
        assert "6063铝合金" in out
        assert "john.smith@example.com" not in out
        assert "13812345678" in out
        assert "中间记录已省略" not in out

    def test_long_note_keeps_head_300_and_tail_500(self):
        head_marker = "【开头硬约束：材质6063铝合金、账期OA60天】"
        tail_marker = "【最新进展：灯带报价$3.20/米待确认】"
        raw = head_marker + ("甲" * 600) + ("乙" * 600) + tail_marker
        out = trim_followup_note(raw)
        assert head_marker in out
        assert tail_marker in out
        assert "中间记录已省略" in out
        assert len(out) <= 830


# ==== 3. 联系方式注入词表（宁宽勿严） ====


class TestShouldInjectContact:
    """验证确定性词表命中：覆盖 Q1-Q5 与 Q10，且短英文词不误伤常见词。"""

    @pytest.mark.parametrize(
        "query",
        [
            "帮客户A写封催款邮件",           # Q3
            "给德国 Müller GmbH 的 PI 写个抬头",  # Q4
            "回一下客户A问交期的那封邮件",     # Q5
            "帮我拟一封开发信发给对方",
            "查一下他的联系方式和收件人地址",
            "Please draft an invoice and cc the buyer",
            "Send quotation to contact email",
            "写个PI抬头",
        ],
    )
    def test_contact_queries_trigger_injection(self, query):
        assert should_inject_contact(query) is True

    @pytest.mark.parametrize(
        "query",
        [
            "帮我催一下他上次的报价，问问什么时候能定",  # Q1
            "他上次说价格太高，后来怎么样了？",         # Q2
            "客户A最近下了哪些订单，状态怎么样？",       # Q10
            "check shipping account and hotel topic",    # 不误伤 pi / cc / tel
        ],
    )
    def test_non_contact_queries_do_not_trigger_injection(self, query):
        assert should_inject_contact(query) is False


# ==== 4. build_briefing & build_query 集成 ====


@pytest.fixture
def isolated_company_and_customer(monkeypatch, tmp_path):
    """创建隔离测试库、公司与客户（含完整联系方式、地址、备注）。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    import trade.database as _db

    monkeypatch.setattr(_db, "_get_db_path", lambda: tmp_path / "trade.db")
    _db.init_db()

    import trade.company as co
    import trade.customer as cust_mod

    def _setup(name, slug, suggested_name=""):
        wd = tmp_path / (suggested_name or name)
        wd.mkdir(parents=True, exist_ok=True)
        return wd, True

    monkeypatch.setattr(co, "_setup_work_directory", _setup)
    company = co.create(name="Example Trading Co., Ltd.", slug="example-co")
    customer = cust_mod.create(
        name="ABC Imports LLC",
        contact="John Smith",
        note="长期约束：6063铝合金、账期60天。备注邮箱 secret@example.com，裸号 13812345678",
        company_id=company["id"],
        country="US",
        tier="A",
        email="john.smith@example.com",
        phone="+1-212-555-0147",
        whatsapp="+1-212-555-0199",
        wechat="jsmith_led",
    )
    # 写入 address 到 extra2（模拟已有地址字段），验证 include_contact=True 时补回、False 时剥离
    import json
    with _db.get_connection() as conn:
        row = conn.execute("SELECT extra2 FROM customers WHERE id = ?", (customer["id"],)).fetchone()
        ex2 = json.loads(row["extra2"] or "{}")
        ex2["address"] = "123 Fifth Ave, New York, NY"
        conn.execute(
            "UPDATE customers SET extra2 = ? WHERE id = ?",
            (json.dumps(ex2, ensure_ascii=False), customer["id"]),
        )
        conn.commit()
    return company, customer


def test_build_query_strips_contact_on_order_status_query(isolated_company_and_customer):
    """Q10 类提问：简报剥离邮箱/电话/社媒/地址，保留业务事实与防幻觉提示。"""
    from trade.helpers import build_query

    company, customer = isolated_company_and_customer
    prompt, _ = build_query(
        company_id=company["id"],
        library_id=None,
        query="客户A最近下了哪些订单，状态怎么样？",
        customer_id=customer["id"],
    )
    assert "ABC Imports LLC" in prompt
    assert "John Smith" in prompt
    assert "6063铝合金" in prompt
    assert "john.smith@example.com" not in prompt
    assert "212-555-0147" not in prompt
    assert "212-555-0199" not in prompt
    assert "jsmith_led" not in prompt
    assert "123 Fifth Ave" not in prompt
    assert "secret@example.com" not in prompt
    assert "13812345678" in prompt  # 裸数字按铁律保留
    assert "留空或问用户，严禁编造" in prompt


def test_build_query_injects_contact_on_email_or_pi_query(isolated_company_and_customer):
    """Q3/Q4/Q5 类提问：命中词表后完整补回邮箱、电话、地址。"""
    from trade.helpers import build_query

    company, customer = isolated_company_and_customer
    prompt, _ = build_query(
        company_id=company["id"],
        library_id=None,
        query="帮客户A写封催款邮件",
        customer_id=customer["id"],
    )
    assert "john.smith@example.com" in prompt
    assert "+1-212-555-0147" in prompt
    assert "123 Fifth Ave, New York, NY" in prompt
    assert "留空或问用户，严禁编造" not in prompt


# ==== 5. partial_report 按相关性筛选并脱敏 ====


def test_partial_report_summary_filters_relevant_tools_and_redacts():
    """超过 3 条工具结果时只附与问题直接相关的条目，并脱敏邮箱。"""
    tracker = CompletedToolTracker()
    tracker.on_complete("web_search", {"query": "unrelated weather"}, "今天晴天")
    tracker.on_complete("read_file", {"path": "/docs/other.md"}, "其他客户资料")
    tracker.on_complete("read_file", {"path": "/docs/led_quote.md"}, "LED灯带报价 $3.20，邮箱 a@b.com")
    tracker.on_complete("web_search", {"query": "misc news"}, "无关新闻")

    prompt = build_summary_prompt("帮我查一下 LED灯带报价", tracker)
    assert "LED灯带报价" in prompt
    assert "a@b.com" not in prompt
    assert REDACTED_PLACEHOLDER in prompt
    assert "无关新闻" not in prompt
    assert "今天晴天" not in prompt


# ==== 6. Q10 订单汇总口径：报价单不计入已成交合计，分币种预计算 ====


def test_q10_briefing_excludes_quotes_from_confirmed_totals(isolated_company_and_customer):
    """Q10 场景：4 笔已成交（USD 26,010 + EUR 45,000）与 1 笔报价中（6,400 USD）严格分离。"""
    import trade.order as order_mod
    from trade.helpers import build_query

    company, customer = isolated_company_and_customer
    cid = company["id"]
    cust_id = customer["id"]

    order_mod.create(
        customer_id=cust_id, product_name="LED Panel A", company_id=cid,
        order_no="PO-2026-0317", total_amount=9800.0, currency="USD", status="已出货",
    )
    order_mod.create(
        customer_id=cust_id, product_name="LED Panel B", company_id=cid,
        order_no="PO-2026-0422", total_amount=6250.0, currency="USD", status="已下单",
    )
    order_mod.create(
        customer_id=cust_id, product_name="LED Panel C", company_id=cid,
        order_no="PO-2026-0110", total_amount=9960.0, currency="USD", status="已完成",
    )
    order_mod.create(
        customer_id=cust_id, product_name="LED Outdoor EU", company_id=cid,
        order_no="PO-2026-0218", total_amount=45000.0, currency="EUR", status="已完成",
    )
    order_mod.create(
        customer_id=cust_id, product_name="LED Strip Quote", company_id=cid,
        order_no="LED-2026-1108", total_amount=6400.0, currency="USD", status="报价中",
    )

    prompt, _ = build_query(
        company_id=cid,
        library_id=None,
        query="客户A最近下了哪些订单，状态怎么样？",
        customer_id=cust_id,
    )
    assert "已成交订单汇总" in prompt
    assert "共 4 笔" in prompt
    assert "USD 26,010.00（3 笔）" in prompt
    assert "EUR 45,000.00（1 笔）" in prompt
    assert "不同币种不可直接相加" in prompt
    assert "32,410" not in prompt
    assert "报价中（报价单/未下单，不计入上述成交合计）" in prompt
    assert "LED-2026-1108" in prompt
    assert "6,400.00 USD" in prompt

