"""提示词泄漏改进第 3 步单元测试：路径 3 客户画像清洗 + 路径 2 文档抽取脱敏。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from trade.doc_extract import (
    extract_document,
    sanitize_document_facts,
    sanitize_document_text,
)
from trade.pii_redact import REDACTED_PLACEHOLDER
from trade.profile import clean_email_body

# ==== 1. 路径 3：客户画像邮件清洗 ====


class TestCleanEmailBody:
    """验证去引用链、去签名档、强 PII 脱敏与 2000 字纯正文上限。"""

    def test_strips_quote_chain_and_disclaimer_keeps_structured_signature_identity(self):
        """Q8 场景：长英文询盘后半段需求与签名档结构化身份全部保留，引用链与免责声明被剥离。"""
        intro = "Hello team, we are looking for a reliable LED lighting supplier. " * 20
        requirements = (
            "Here are our exact requirements for the new project:\n"
            "- MOQ: 5000 pcs\n"
            "- CCT: 4000K\n"
            "- Protection: IP65\n"
            "- Lead time: 45 days\n"
            "- Target price: $18.50/unit\n"
        )
        signature = (
            "Best regards,\n"
            "John Smith\n"
            "Purchasing Manager\n"
            "ABC Imports LLC\n"
            "123 Fake Street, New York, NY 10001, USA\n"
            "Website: www.example-abc-imports.com\n"
            "Email: john.smith@example.com\n"
            "Tel: +1-212-555-0147\n"
            "Fax: +1-212-555-0148\n"
            "Confidentiality Notice: This email and any attachments are confidential.\n"
        )
        quoted = (
            "On Mon, Dec 7, 2026 at 10:00 AM Sales <sales@vendor.example> wrote:\n"
            "> Previous quote was $22.00 with MOQ 1000 pcs.\n"
            "> -----Original Message-----\n"
            "> Old thread content that should not enter profile.\n"
        )
        raw = f"{intro}\n\n{requirements}\n{signature}\n{quoted}"

        cleaned = clean_email_body(raw, max_chars=2000)
        # 后半段核心需求（在 1000 字之后、2000 字之内）必须全部保留
        assert "5000 pcs" in cleaned
        assert "4000K" in cleaned
        assert "IP65" in cleaned
        assert "45 days" in cleaned
        assert "$18.50" in cleaned
        # 签名档身份字段必须结构化保留（支撑 Q8/Q9 归属确认）
        assert "[发件人签名档身份信息]" in cleaned
        assert "ABC Imports LLC" in cleaned
        assert "John Smith" in cleaned
        assert "Purchasing Manager" in cleaned
        assert "123 Fake Street, New York, NY 10001, USA" in cleaned
        assert "www.example-abc-imports.com" in cleaned
        assert "john.smith@example.com" in cleaned
        assert "+1-212-555-0147" in cleaned
        assert "+1-212-555-0148" in cleaned
        # 法律免责声明与引用链必须剥离
        assert "Confidentiality Notice" not in cleaned
        assert "Previous quote was $22.00" not in cleaned
        assert "Old thread content" not in cleaned

    def test_strips_original_message_and_gt_lines(self):
        raw = (
            "请按上月确认的 6063 铝合金规格安排打样。\n"
            "> 这是引用的上一封邮件内容，不应算作本封诉求\n"
            "-----Original Message-----\n"
            "From: old@example.com\n"
            "旧邮件正文"
        )
        cleaned = clean_email_body(raw)
        assert "6063 铝合金" in cleaned
        assert "引用的上一封邮件" not in cleaned
        assert "旧邮件正文" not in cleaned
        assert "old@example.com" not in cleaned

    def test_max_chars_defaults_to_2000(self):
        body = "A" * 1800 + "TAIL_REQ_IP65"
        cleaned = clean_email_body(body)
        assert "TAIL_REQ_IP65" in cleaned
        assert len(cleaned) <= 2000

    def test_from_addr_injected_when_signature_has_no_email_and_quote_stripped(self):
        """Q8 补丁：签名档无邮箱且引用链被剥离时，从邮件元数据 from_addr 补齐结构化邮箱。"""
        raw = (
            "Hello team, please quote 5000 pcs IP65 4000K LED fixtures.\n\n"
            "Best regards,\n"
            "John Smith\n"
            "Purchasing Manager\n"
            "ABC Imports LLC\n"
            "Tel: +1-212-555-0147\n"
            "On Nov 10, 2026 John Smith <john.smith@example.com> wrote:\n"
            "> Old quoted thread content\n"
        )
        cleaned = clean_email_body(raw, from_addr="john.smith@example.com")
        assert "[发件人签名档身份信息]" in cleaned
        assert "- 邮箱: john.smith@example.com" in cleaned
        assert "ABC Imports LLC" in cleaned
        assert "Old quoted thread content" not in cleaned

        # 无 from_addr 且签名档无邮箱时，不编造邮箱
        cleaned_no_from = clean_email_body(raw, from_addr="")
        assert "john.smith@example.com" not in cleaned_no_from
        assert "Old quoted thread content" not in cleaned_no_from

    def test_collect_email_sources_passes_from_addr(self):
        """验证 _collect_email_sources 把 emails.from_addr 传入结构化身份块。"""
        from trade.profile import _collect_email_sources

        fake_emails = [
            {
                "id": 1,
                "from_addr": "John Smith <john.smith@example.com>",
                "subject": "LED Inquiry",
                "body_text": (
                    "We need MOQ 5000 pcs IP65 4000K.\n\n"
                    "Best regards,\nJohn Smith\nABC Imports LLC\n"
                ),
                "received_at": "2026-12-07 10:00:00",
            }
        ]
        with patch("trade.mailbox_store.list_customer_emails", return_value=fake_emails):
            sources = _collect_email_sources(customer_id=1, company_id=1, limit=10)
        assert len(sources) == 1
        assert "- 邮箱: john.smith@example.com" in sources[0]["text"]
        assert "ABC Imports LLC" in sources[0]["text"]


# ==== 2. 路径 2：文档抽取脱敏 ====


class TestDocExtractSanitization:
    """验证报价单编码零误杀、PI 收款账号例外、跳过表格按列过滤。"""

    def test_quote_preserves_codes_and_redacts_contact_pii(self):
        """Q6 场景：SKU/PO/HS/多币种全部保留，邮箱与带标签电话脱敏。"""
        quote_text = (
            "Quotation PO-2026-0317\n"
            "Item 1: SKU-LED-8842 | HS 9405.40.90 | Qty 1000 | USD 12.50\n"
            "Item 2: SKU-LED-9107 | HS 9405.10.20 | Qty 500 | EUR 11.20 / CNY 89.00\n"
            "Sales Contact: Tel: +1-212-555-0147, Email: john.smith@example.com\n"
        )
        cleaned = sanitize_document_text(quote_text, filename="quote-A.txt")
        assert "PO-2026-0317" in cleaned
        assert "SKU-LED-8842" in cleaned
        assert "SKU-LED-9107" in cleaned
        assert "HS 9405.40.90" in cleaned
        assert "HS 9405.10.20" in cleaned
        assert "USD 12.50" in cleaned
        assert "EUR 11.20" in cleaned
        assert "CNY 89.00" in cleaned
        assert "212-555-0147" not in cleaned
        assert "john.smith@example.com" not in cleaned
        assert REDACTED_PLACEHOLDER in cleaned

    def test_pi_preserves_bank_account_but_redacts_phone(self):
        """Q7 场景：PI 收款账号必须保留，带标签电话必须脱敏。"""
        pi_text = (
            "Proforma Invoice PI-2026-009\n"
            "Total Amount: USD 25,000.00\n"
            "Bank Account: 6222 0012 3456 7890\n"
            "SWIFT: BKCHCNBJ110\n"
            "Tel: +86-138-0013-8000\n"
        )
        cleaned = sanitize_document_text(pi_text, filename="pi-B.txt")
        assert "6222 0012 3456 7890" in cleaned
        assert "BKCHCNBJ110" in cleaned
        assert "USD 25,000.00" in cleaned
        assert "138-0013-8000" not in cleaned

    def test_sanitize_document_facts_keeps_all_columns(self):
        """跳过表格按列过滤：价格列与规格列都保留，仅脱敏字符串里的强 PII。"""
        facts = [
            {
                "item": "SKU-LED-8842",
                "unit_price": "USD 12.50",
                "remark": "联系人 john.smith@example.com",
            }
        ]
        cleaned = sanitize_document_facts(facts, preserve_bank_account=False)
        assert cleaned[0]["item"] == "SKU-LED-8842"
        assert cleaned[0]["unit_price"] == "USD 12.50"
        assert "john.smith@example.com" not in cleaned[0]["remark"]

    @pytest.mark.asyncio
    async def test_extract_document_sends_sanitized_prompt_to_model(self, tmp_path):
        """端到端验证 extract_document 发往模型的 prompt 已脱敏且保留编码。"""
        doc = tmp_path / "quote-A.txt"
        doc.write_text(
            "SKU-LED-8842 HS 9405.40.90 USD 12.50\n"
            "Tel: +1-212-555-0147\n"
            "Email: john.smith@example.com\n",
            encoding="utf-8",
        )
        captured_messages = []

        async def _fake_call(messages, **kwargs):  # noqa: ARG001
            captured_messages.extend(messages)
            return (
                json.dumps(
                    {
                        "doc_kind": "money",
                        "kind_reason": "quotation",
                        "summary": "LED quote",
                        "facts": [],
                    }
                ),
                None,
            )

        with (
            patch("trade.doc_extract.resolve_extraction_model", return_value=("deepseek", "deepseek-chat", "k")),
            patch("trade.doc_extract._call_model_with_usage", side_effect=AsyncMock(side_effect=_fake_call)),
        ):
            res = await extract_document(doc, company_id=1)

        assert res.status == "complete"
        sent = captured_messages[0]["content"]
        assert "SKU-LED-8842" in sent
        assert "HS 9405.40.90" in sent
        assert "USD 12.50" in sent
        assert "john.smith@example.com" not in sent
        assert "212-555-0147" not in sent
