"""记忆进化第一轮 M3 回归测试：交易条款槽位、分档生效、覆盖链、30天过期、临时约束与手自动去重。"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from trade import database, memory_curation, profile


def _setup_db(monkeypatch, tmp_path: Path) -> tuple[int, int]:
    """初始化隔离 SQLite，返回 (company_id, customer_id)。"""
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
                ("M3 外贸公司", "m3-test-co"),
            ).lastrowid
        )
        cust_id = int(
            conn.execute(
                "INSERT INTO customers (company_id, name, contact) VALUES (?, ?, ?)",
                (cid, "Hans GmbH", "Hans"),
            ).lastrowid
        )
        conn.commit()
        return cid, cust_id
    finally:
        conn.close()


def _add_conv(cid: int, cust_id: int, query: str, response: str = "收到") -> int:
    """写入一条对话记录返回 conversation_id。"""
    conn = database.get_connection()
    try:
        conv_id = int(
            conn.execute(
                "INSERT INTO conversations (company_id, customer_id, query, response, context) "
                "VALUES (?, ?, ?, ?, 'daily')",
                (cid, cust_id, query, response),
            ).lastrowid
        )
        conn.commit()
        return conv_id
    finally:
        conn.close()


class TestSlotWhitelistAndTieredActivation:
    """槽位白名单与分档生效规则（决策 #7 / #9）。"""

    def test_whitelist_and_tiered_activation(self, tmp_path, monkeypatch):
        cid, cust_id = _setup_db(monkeypatch, tmp_path)

        # 1. 白名单外槽位直接丢弃
        out_bad = profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="credit_limit", subject="授信额度",
            content="50 万美元", source_type="chat", source_ref=1, source_quote="授信 50 万",
        )
        assert out_bad == "dropped"

        # 2. 白名单内槽位 → 进「待确认」且 ai_visible=0，subject 留空自动补中文标签
        out_term = profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="",
            content="30% T/T", source_type="chat", source_ref=1, source_quote="30% T/T",
        )
        assert out_term == "inserted"

        # 3. 禁忌 / 喜好（非家庭非礼物）→ 直接「已确认」且 ai_visible=1
        out_taboo = profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="禁忌", slot="ignored_slot", subject="包装",
            content="外箱不要印中文", source_type="chat", source_ref=1, source_quote="外箱不要印中文",
        )
        assert out_taboo == "inserted"

        # 4. 内容含家庭称谓却被误标为「喜好」→ 不得自动生效，保持待确认且 ai_visible=0
        out_fam = profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="喜好", slot="", subject="家庭",
            content="女儿喜欢弹钢琴", source_type="chat", source_ref=1, source_quote="女儿喜欢弹钢琴",
        )
        assert out_fam == "inserted"

        facts = {f["content"]: f for f in profile.list_facts(cust_id, company_id=cid)}
        assert facts["30% T/T"]["status"] == "待确认"
        assert facts["30% T/T"]["ai_visible"] == 0
        assert facts["30% T/T"]["subject"] == "付款方式"
        assert facts["30% T/T"]["slot"] == "payment_terms"

        assert facts["外箱不要印中文"]["status"] == "已确认"
        assert facts["外箱不要印中文"]["ai_visible"] == 1
        assert facts["外箱不要印中文"]["slot"] == ""  # 非交易条款强制清空 slot

        assert facts["女儿喜欢弹钢琴"]["status"] == "待确认"
        assert facts["女儿喜欢弹钢琴"]["ai_visible"] == 0


class TestSupersessionChainAndSuppression:
    """覆盖链原子确认、同槽最多一条待确认、作废屏蔽与换对话重识别（决策 #10 + Muse 补丁 #1/#2）。"""

    def test_supersession_confirm_single_pending_and_void_suppression(self, tmp_path, monkeypatch):
        cid, cust_id = _setup_db(monkeypatch, tmp_path)

        # 插入并确认第一版付款方式
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="30% T/T", source_type="chat", source_ref=10, source_quote="30% T/T",
        ) == "inserted"
        f1 = profile.list_facts(cust_id, company_id=cid)[0]
        f1 = profile.confirm_fact(f1["id"], customer_id=cust_id, company_id=cid)
        assert f1["status"] == "已确认"

        # 同槽来第二个新值（未确认）→ f2 待确认且 supersedes=f1，f1 保持已确认
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="50% T/T", source_type="chat", source_ref=11, source_quote="改成 50% T/T",
        ) == "inserted"
        pending_after_f2 = profile.list_facts(cust_id, company_id=cid, status="待确认")
        assert len(pending_after_f2) == 1
        f2 = pending_after_f2[0]
        assert f2["supersedes"] == f1["id"]
        assert profile.get_fact(f1["id"], customer_id=cust_id, company_id=cid)["status"] == "已确认"

        # 同槽又来第三个新值 → f2 自动作废，同槽只保留 f3 一条待确认（Muse 补丁 #1）
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="100% L/C", source_type="chat", source_ref=12, source_quote="改成 100% L/C",
        ) == "inserted"
        pending_after_f3 = profile.list_facts(cust_id, company_id=cid, status="待确认")
        assert len(pending_after_f3) == 1
        f3 = pending_after_f3[0]
        assert f3["content"] == "100% L/C"
        assert f3["supersedes"] == f1["id"]
        assert profile.get_fact(f2["id"], customer_id=cust_id, company_id=cid)["status"] == "已作废"

        # 确认 f3 → 同一事务内 f1 变为已作废且 superseded_by=f3
        f3_confirmed = profile.confirm_fact(f3["id"], customer_id=cust_id, company_id=cid)
        assert f3_confirmed["status"] == "已确认"
        assert f3_confirmed["ai_visible"] == 1
        f1_after = profile.get_fact(f1["id"], customer_id=cust_id, company_id=cid)
        assert f1_after["status"] == "已作废"
        assert f1_after["superseded_by"] == f3["id"]

        # 作废路径 + 屏蔽指纹验证：新来一条交期 → 用户作废 → 同对话不再生成，换新对话可再生成
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="lead_time", subject="交期",
            content="45 天", source_type="chat", source_ref=20, source_quote="交期 45 天",
        ) == "inserted"
        lt = profile.list_facts(cust_id, company_id=cid, status="待确认")[0]
        profile.void_fact(lt["id"], customer_id=cust_id, company_id=cid)

        # 同对话（source_ref=20）被屏蔽
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="lead_time", subject="交期",
            content="45 天", source_type="chat", source_ref=20, source_quote="交期 45 天",
        ) == "suppressed"

        # 换新对话（source_ref=21）说完全相同的「45 天」→ P1-2 原地复活成功，不被旧对话屏蔽
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="lead_time", subject="交期",
            content="45 天", source_type="chat", source_ref=21, source_quote="交期 45 天",
        ) == "inserted"
        revived = [f for f in profile.list_facts(cust_id, company_id=cid, status="待确认") if f["slot"] == "lead_time"]
        assert len(revived) == 1
        assert revived[0]["content"] == "45 天"
        assert revived[0]["source_ref"] == 21

        # P1-2：同槽换回历史已作废旧值（30% T/T → 已确认 100% L/C → 先来待确认 50% T/T → 又换回 30% T/T）
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="60% T/T", source_type="chat", source_ref=30, source_quote="60% T/T",
        ) == "inserted"
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="30% T/T", source_type="chat", source_ref=31, source_quote="还是改回 30% T/T",
        ) == "inserted"
        pay_pending = [
            f for f in profile.list_facts(cust_id, company_id=cid, status="待确认")
            if f["slot"] == "payment_terms"
        ]
        # 队列绝不被清空：30% T/T 原地复活为唯一待确认，60% T/T 被作废
        assert len(pay_pending) == 1
        assert pay_pending[0]["content"] == "30% T/T"
        assert pay_pending[0]["supersedes"] == f3["id"]


class TestExpirationAndSharedDedup:
    """30 天待确认过期、临时约束读时过滤、手自动共用去重与原话守卫。"""

    def test_stale_pending_expires_after_30_days(self, tmp_path, monkeypatch):
        cid, cust_id = _setup_db(monkeypatch, tmp_path)

        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="target_price", subject="目标价",
            content="$4.2/pcs", source_type="chat", source_ref=1, source_quote="目标价 $4.2",
        ) == "inserted"
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="moq", subject="起订量",
            content="5000 pcs", source_type="chat", source_ref=2, source_quote="MOQ 5000",
        ) == "inserted"

        # 同时插入一条 35 天前的旧式「重要日期」待确认事实（slot=''），验证 P1-1 绝不越界改写
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="重要日期", slot="", subject="展会",
            content="每年 4 月汉诺威展", source_type="chat", source_ref=3, source_quote="4 月汉诺威展",
        ) == "inserted"

        # 把目标价和重要日期的 created_at 都回拨到 35 天前
        old_ts = (datetime.now() - timedelta(days=35)).strftime("%Y-%m-%d %H:%M:%S")
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE customer_facts SET created_at = ? WHERE slot = 'target_price' OR category = '重要日期'",
                (old_ts,),
            )
            conn.commit()
        finally:
            conn.close()

        # 聊天读路径 briefing_profile_section 绝不触发过期清理写事务（P1-1）
        profile.briefing_profile_section(cust_id, company_id=cid)
        conn = database.get_connection()
        try:
            st_before = conn.execute(
                "SELECT status FROM customer_facts WHERE slot = 'target_price'"
            ).fetchone()["status"]
        finally:
            conn.close()
        assert st_before == "待确认"

        # list_facts 触发 30 天过期清理：仅清理交易条款 target_price，旧式「重要日期」保持待确认
        active_list = profile.list_facts(cust_id, company_id=cid)
        assert {f["subject"] for f in active_list} == {"起订量", "展会"}
        assert any(f["category"] == "重要日期" and f["status"] == "待确认" for f in active_list)

        expired_rows = profile.list_facts(cust_id, company_id=cid, status="已作废·过期")
        assert len(expired_rows) == 1
        assert expired_rows[0]["slot"] == "target_price"
        assert expired_rows[0]["superseded_by"] is None

    def test_temporary_fact_filtered_on_read_but_visible_in_detail(self, tmp_path, monkeypatch):
        cid, cust_id = _setup_db(monkeypatch, tmp_path)
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()

        # 两条自动生效的禁忌/喜好：一条已过期，一条未过期
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="禁忌", slot="", subject="本月暂停",
            content="本月休假不要打电话", source_type="chat", source_ref=1,
            source_quote="本月休假", expires_at=yesterday,
        ) == "inserted"
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="喜好", slot="", subject="联系时间",
            content="本周只看邮件", source_type="chat", source_ref=2,
            source_quote="本周只看邮件", expires_at=tomorrow,
        ) == "inserted"

        # 注入简报过滤掉已过期事实，未过期照常注入
        section = profile.briefing_profile_section(cust_id, company_id=cid)
        assert "本月休假不要打电话" not in section
        assert "本周只看邮件" in section

        # 详情页 list_facts 仍可见两条记录，且状态未被修改，过期项标 is_expired=True
        detail_map = {f["content"]: f for f in profile.list_facts(cust_id, company_id=cid)}
        assert detail_map["本月休假不要打电话"]["status"] == "已确认"
        assert detail_map["本月休假不要打电话"]["is_expired"] is True
        assert detail_map["本周只看邮件"]["is_expired"] is False

    def test_auto_and_manual_extract_share_dedup_and_block_ai_reply_hallucination(self, tmp_path, monkeypatch):
        cid, cust_id = _setup_db(monkeypatch, tmp_path)
        conv_id = _add_conv(
            cid, cust_id,
            query="Hans 说以后付款方式改成 100% L/C",
            response="好的，我建议也可以谈谈 FOB 宁波和目标价 $3.8。",
        )

        # 1) 自动识别返回两条：一条来自业务员原话，一条误抽自 AI 回复（原话不在 query 中）
        async def fake_auto_llm(messages, company_id):
            return json.dumps({
                "commitments": [],
                "completions": [],
                "facts": [
                    {
                        "category": "交易条款",
                        "slot": "payment_terms",
                        "subject": "付款方式",
                        "content": "100% L/C",
                        "expires_at": "",
                        "quote": "付款方式改成 100% L/C",
                    },
                    {
                        # 这句只在 AI response 里，不在业务员 query 里，必须被拦截
                        "category": "交易条款",
                        "slot": "target_price",
                        "subject": "目标价",
                        "content": "$3.8",
                        "expires_at": "",
                        "quote": "目标价 $3.8",
                    },
                ],
            }, ensure_ascii=False)

        res_auto = asyncio.run(
            memory_curation.curate_turn(
                cid, conv_id, llm_caller=fake_auto_llm, today=date(2026, 12, 12)
            )
        )
        assert res_auto["created_facts"] == 1

        # 2) 再运行手动提取：对同一条事实必须去重，不能产生第二条
        async def fake_manual_llm(*args, **kwargs):
            return json.dumps({
                "facts": [{
                    "category": "交易条款",
                    "slot": "payment_terms",
                    "subject": "付款方式",
                    "content": "100% L/C",
                    "expires_at": "",
                    "quote": "付款方式改成 100% L/C",
                    "source_id": conv_id,
                }],
                "gifts": [],
            }, ensure_ascii=False)

        with patch("trade.doc_extract.resolve_extraction_model", return_value=("deepseek", "flash", "k")), \
             patch("trade.profile._call_extract_llm", side_effect=fake_manual_llm):
            res_manual = profile.extract_from_sources(
                cust_id, company_id=cid, source="chat", limit=10
            )
        assert res_manual["added_facts"] == 0
        assert res_manual["skipped_duplicate"] == 1

        all_facts = profile.list_facts(cust_id, company_id=cid)
        assert len(all_facts) == 1
        assert all_facts[0]["slot"] == "payment_terms"
        assert all_facts[0]["content"] == "100% L/C"


class TestV12PartialIndexRecoveryAndManualSlots:
    """新 P2-1/P2-2/老 P2-11：v12 受损过期行恢复、重提旧值插新行保历史链无环、手动槽位同槽作废。"""

    def test_v12_recovers_non_slot_expired_facts_with_backup(self, tmp_path, monkeypatch):
        """新 P2-1：v12 迁移把非槽位的「已作废·过期」误伤行恢复为待确认，带槽位交易条款保持过期。"""
        cid, cust_id = _setup_db(monkeypatch, tmp_path)
        conn = database.get_connection()
        try:
            # 模拟 v0.9.76 升级后（仅应用到 v11，尚未应用 v12）留下的 4 条「已作废·过期」行
            conn.execute("DELETE FROM schema_migrations WHERE version = 12")
            conn.execute("DROP INDEX IF EXISTS uq_facts_fingerprint")
            conn.execute(
                "CREATE UNIQUE INDEX uq_facts_fingerprint ON customer_facts(customer_id, fingerprint)"
            )
            rows = [
                ("交易条款", "payment_terms", "付款方式", "30% T/T", "fp-slot-term"),
                ("交易条款", "", "自定义条款", "装柜前拍视频", "fp-noslot-term"),
                ("重要日期", "", "展会", "每年4月汉诺威展", "fp-date"),
                ("喜好", "", "爱好", "喜欢喝绿茶", "fp-pref"),
            ]
            for cat, slot, subj, cont, fp in rows:
                conn.execute(
                    "INSERT INTO customer_facts "
                    "(company_id, customer_id, category, slot, subject, content, status, fingerprint) "
                    "VALUES (?, ?, ?, ?, ?, ?, '已作废·过期', ?)",
                    (cid, cust_id, cat, slot, subj, cont, fp),
                )
            conn.commit()
        finally:
            conn.close()

        # 重新 init_db() 触发 v12 迁移（含迁移前自动备份）
        database.init_db()
        backups = list((tmp_path / "backups").glob("trade-*.db"))
        assert len(backups) >= 1, "v12 迁移前应生成自动备份文件"
        conn = database.get_connection()
        try:
            st_map = {
                r["fingerprint"]: r["status"]
                for r in conn.execute("SELECT fingerprint, status FROM customer_facts").fetchall()
            }
        finally:
            conn.close()

        assert st_map["fp-slot-term"] == "已作废·过期"
        assert st_map["fp-noslot-term"] == "待确认"
        assert st_map["fp-date"] == "待确认"
        assert st_map["fp-pref"] == "待确认"

    def test_re_ingesting_old_term_inserts_new_row_preserves_history_without_cycle(self, tmp_path, monkeypatch):
        """新 P2-2：30% → 50% → 30% 插入新行不原地复活，supersedes 无环且两段旧任期完整保留。"""
        cid, cust_id = _setup_db(monkeypatch, tmp_path)

        # 第 1 任：30% T/T
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="30% T/T", source_type="chat", source_ref=1, source_quote="30% T/T",
        ) == "inserted"
        f1 = profile.list_facts(cust_id, company_id=cid, status="待确认")[0]
        profile.confirm_fact(f1["id"], customer_id=cust_id, company_id=cid)

        # 第 2 任：50% T/T
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="50% T/T", source_type="chat", source_ref=2, source_quote="50% T/T",
        ) == "inserted"
        f2 = profile.list_facts(cust_id, company_id=cid, status="待确认")[0]
        profile.confirm_fact(f2["id"], customer_id=cust_id, company_id=cid)

        # 第 3 任：改回 30% T/T -> 必须插入新 id，不复用 f1
        assert profile.ingest_ai_fact(
            company_id=cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content="30% T/T", source_type="chat", source_ref=3, source_quote="改回 30% T/T",
        ) == "inserted"
        f3 = profile.list_facts(cust_id, company_id=cid, status="待确认")[0]
        assert f3["id"] != f1["id"]
        assert f3["supersedes"] == f2["id"]
        profile.confirm_fact(f3["id"], customer_id=cust_id, company_id=cid)

        # 校验无环且历史链包含 50% 与原始 30% 两段任期
        hist = profile.list_trade_term_history(cust_id, company_id=cid)
        assert len(hist) == 2
        assert {h["id"] for h in hist} == {f1["id"], f2["id"]}
        assert {h["content"] for h in hist} == {"30% T/T", "50% T/T"}

    def test_manual_create_and_update_trade_term_slot_supersedes_old_active(self, tmp_path, monkeypatch):
        """老 P2-11：手工建/改带槽位交易条款同事务作废同槽旧已确认值，且不阻断空槽自定义条款。"""
        cid, cust_id = _setup_db(monkeypatch, tmp_path)

        f1 = profile.create_fact_manual(
            cust_id, company_id=cid,
            category="交易条款", slot="incoterm", subject="贸易术语", content="FOB Shanghai",
        )
        assert f1["slot"] == "incoterm"
        assert f1["status"] == "已确认"

        f2 = profile.create_fact_manual(
            cust_id, company_id=cid,
            category="交易条款", slot="incoterm", subject="贸易术语", content="CIF Hamburg",
        )
        assert f2["supersedes"] == f1["id"]
        old_f1 = profile.get_fact(f1["id"], customer_id=cust_id, company_id=cid)
        assert old_f1["status"] == "已作废"
        assert old_f1["superseded_by"] == f2["id"]

        # 允许无槽自定义条款（不强制拦空槽），并通过 update_fact 归入槽位时自动作废同槽旧已确认值
        f_custom = profile.create_fact_manual(
            cust_id, company_id=cid,
            category="交易条款", slot="", subject="验货", content="DDP Berlin",
        )
        assert f_custom["slot"] == ""
        assert f_custom["status"] == "已确认"

        f_updated = profile.update_fact(
            f_custom["id"], customer_id=cust_id, company_id=cid,
            updates={"slot": "incoterm"},
        )
        assert f_updated["slot"] == "incoterm"
        old_f2 = profile.get_fact(f2["id"], customer_id=cust_id, company_id=cid)
        assert old_f2["status"] == "已作废"
        assert old_f2["superseded_by"] == f_custom["id"]

        # 非白名单槽位报错
        try:
            profile.create_fact_manual(
                cust_id, company_id=cid,
                category="交易条款", slot="bad_slot", subject="错槽", content="abc",
            )
            raise AssertionError("应拒绝非法槽位")
        except profile.ProfileError:
            pass
