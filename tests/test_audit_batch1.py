"""批次 1 审计收尾回归测试：许可安全（P1-1/P1-2/P2-1~P2-4）与订单口径（P1-3/P2-9）。"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta


class TestLicenseAuditBatch1:
    """许可模块 P1-1 / P1-2 / P2-1 / P2-3 / P2-4 回归测试。"""

    def test_p1_1_days_remaining_and_status_survive_invalid_dates(self, tmp_path, monkeypatch):
        """P1-1：损坏的 expires_at / first_launch_at 不得让 days_remaining/status 抛 ValueError。"""
        from trade import license as lic

        monkeypatch.setattr(lic, "_license_file_path", lambda: tmp_path / "license.json")
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: tmp_path / "anchor.txt")

        # 情况 1：已激活但 expires_at 非法
        (tmp_path / "license.json").write_text(
            json.dumps({"activated": True, "expires_at": "not-a-date", "signature": "bad"}),
            encoding="utf-8",
        )
        assert lic.days_remaining() == 0
        st = lic.status()
        assert st["status"] == "tampered"
        assert st["days_remaining"] == 0

        # 情况 2：试用起点非法且无锚点
        (tmp_path / "license.json").write_text(
            json.dumps({"first_launch_at": "garbage!!!"}),
            encoding="utf-8",
        )
        assert lic.days_remaining() == 0
        st2 = lic.status()
        assert st2["days_remaining"] == 0

    def test_p1_2_and_p2_4_corrupt_json_never_overwritten(self, tmp_path, monkeypatch):
        """P1-2 & P2-4：截断 JSON 或非 UTF-8 文件在只读/写盘辅助调用后原样保留，绝不重置为 30 天试用。"""
        from trade import license as lic

        lic_file = tmp_path / "license.json"
        monkeypatch.setattr(lic, "_license_file_path", lambda: lic_file)
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: tmp_path / "anchor.txt")
        monkeypatch.setattr(lic, "_read_hardware_machine_id", lambda: "hw:test-machine")

        # 截断的付费 JSON
        broken_json = '{"activated": true, "expires_at": "2027-06-01", "signature": "abc'
        lic_file.write_text(broken_json, encoding="utf-8")

        st = lic.status()
        assert st["status"] == "tampered"
        assert st["days_remaining"] == 0
        assert lic_file.read_text(encoding="utf-8") == broken_json

        # _machine_id / _save_activate_attempts / check_license 均不得覆盖损坏文件
        assert lic._machine_id() == "hw:test-machine"
        lic._save_activate_attempts([1.0, 2.0])
        ok, _msg = lic.check_license()
        assert ok is False
        assert lic_file.read_text(encoding="utf-8") == broken_json

        # P2-4：非 UTF-8 文件调用 _get_license_data 不抛 UnicodeDecodeError
        bad_bytes = b"\xff\xfe\x00broken"
        lic_file.write_bytes(bad_bytes)
        assert lic._get_license_data() == {}
        assert lic.days_remaining() == 0
        assert lic_file.read_bytes() == bad_bytes

    def test_p2_1_future_first_launch_clamped(self, tmp_path, monkeypatch):
        """P2-1：未来时间 first_launch_at 必须被钳制为当前 UTC 时间，且锚点不写入未来值。"""
        from trade import license as lic

        lic_file = tmp_path / "license.json"
        anchor_file = tmp_path / "anchor.txt"
        monkeypatch.setattr(lic, "_license_file_path", lambda: lic_file)
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: anchor_file)

        lic_file.write_text(
            json.dumps({"first_launch_at": "2099-01-01T00:00:00+00:00"}),
            encoding="utf-8",
        )
        data = lic._get_license_data()
        assert not data["first_launch_at"].startswith("2099")
        assert lic.days_remaining() <= 30
        if anchor_file.is_file():
            assert not anchor_file.read_text(encoding="utf-8").startswith("2099")

    def test_p2_3_activate_rejects_downgrade(self, tmp_path, monkeypatch):
        """P2-3：现有本机有效付费许可期限更长时，拒绝被更早到期的旧激活码覆盖。"""
        from trade import license as lic

        lic_file = tmp_path / "license.json"
        monkeypatch.setattr(lic, "_license_file_path", lambda: lic_file)
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: tmp_path / "anchor.txt")
        monkeypatch.setattr(lic, "_machine_id", lambda: "hw:same-machine")
        monkeypatch.setattr(lic, "_read_hardware_machine_id", lambda: "hw:same-machine")
        monkeypatch.setattr(lic, "_check_activate_rate_limit", lambda: True)
        monkeypatch.setattr(lic, "_verify_license", lambda data: True)

        now = datetime.now(UTC)
        far_future = (now + timedelta(days=365)).strftime("%Y-%m-%d")
        near_future = (now + timedelta(days=30)).strftime("%Y-%m-%d")
        lic_file.write_text(
            json.dumps({
                "activated": True,
                "expires_at": far_future,
                "signature": "valid-sig",
                "_machine_id": "hw:same-machine",
            }),
            encoding="utf-8",
        )
        mh = hashlib.sha256(b"hw:same-machine").hexdigest().upper()
        monkeypatch.setattr(
            lic,
            "_decode_activation_code",
            lambda code: {"machine_hash": mh, "expires_at": near_future, "signature": b"\x01"},
        )

        ok, msg = lic.activate("TRADE-OLDER-CODE")
        assert ok is False
        assert "更长有效期" in msg
        # 原许可未被覆盖
        saved = json.loads(lic_file.read_text(encoding="utf-8"))
        assert saved["expires_at"] == far_future


class TestPaidGateUsesEnsureLicenseState:
    """P2-2：四处付费门禁统一使用 ensure_license_state() 支持自恢复。"""

    def test_p2_2_all_four_gates_call_ensure_license_state(self, monkeypatch):
        """四处门禁在 ensure_license_state 返回 active 时均放行。"""
        from trade import license as lic

        called: list[str] = []

        def _fake_ensure(company_id=None):
            called.append("ensure")
            return "active", ""

        monkeypatch.setattr(lic, "ensure_license_state", _fake_ensure)
        # 若误调只读 license_state 则直接返回 tampered，测试即可抓出
        monkeypatch.setattr(lic, "license_state", lambda cid=None: ("tampered", "bad"))

        from trade.api.chat import _require_paid_chat_skill
        from trade.api.suppliers import require_paid_supplier
        from trade.api.transfer import _require_paid_feature
        from trade.hermes_chat_memory_plugin.tools import _check_supplier_license

        require_paid_supplier()
        _require_paid_feature()
        _require_paid_chat_skill("帮我背调一下这家公司", "osint", company_id=1)
        assert _check_supplier_license() is None
        assert len(called) == 4


class TestOrderTotalsAuditBatch1:
    """P1-3 & P2-9：订单总额排除报价中/已取消；简报按全量订单汇总。"""

    def test_p1_3_and_p2_9_order_totals_and_full_briefing(self, tmp_path, monkeypatch):
        """三处汇总均排除报价中与已取消；7 笔成交订单时简报汇总全部 7 笔。"""
        from trade import customer, database, order

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()

        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO companies (id, name, slug, is_active) VALUES (1, 'TestCo', 'testco', 1)"
            )
            conn.commit()
        finally:
            conn.close()

        cust = customer.create(company_id=1, name="Alpha Corp", contact="Alice")
        cid = cust["id"]

        # 创建 7 笔已成交订单（每笔 100 USD）+ 1 笔报价中（9999 USD）+ 1 笔已取消（8888 USD）
        for i in range(7):
            order.create(
                company_id=1,
                customer_id=cid,
                product_name=f"Widget-{i}",
                total_amount=100.0,
                currency="USD",
                status="已下单",
            )
        order.create(
            company_id=1,
            customer_id=cid,
            product_name="Quote-Only",
            total_amount=9999.0,
            currency="USD",
            status="报价中",
        )
        order.create(
            company_id=1,
            customer_id=cid,
            product_name="Cancelled-Order",
            total_amount=8888.0,
            currency="USD",
            status="已取消",
        )

        # 1) 公司顶栏汇总（P1-3）
        summary = customer.get_company_summary(1)
        assert summary["order_totals_by_currency"].get("USD") == 700.0

        # 2) 客户列表聚合（P1-3）
        rows = customer.list_by_company(1)
        alpha = next(r for r in rows if r["id"] == cid)
        assert alpha["order_total_amount"] == 700.0
        assert alpha["order_count"] == 7

        # 3) 客户概览卡片墙（P1-3）
        ov = customer.get_overview(cid, company_id=1)
        assert ov["stats"]["order_total_amount"] == 700.0
        assert ov["stats"]["quote_count"] == 1

        # 4) 客户简报全量汇总（P2-9）
        brief = customer.build_briefing(cid, company_id=1)
        assert "共 7 笔" in brief
        assert "USD 700.00（7 笔）" in brief
        assert "展示最近 5 笔明细" in brief
        assert "9,999.00" in brief  # 报价单仍单独列出
