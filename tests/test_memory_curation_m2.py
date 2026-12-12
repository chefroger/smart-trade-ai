"""记忆进化第一轮 M2 回归测试：粗筛、承诺识别、屏蔽指纹、完成信号、水位补跑与 doctor 指标。"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path

from trade import brief, database, doctor, memory_curation, todo


def _setup_isolated_db(monkeypatch, tmp_path: Path) -> tuple[int, int, int]:
    """初始化隔离 SQLite，并创建 1 家公司与 2 个客户返回 (company_id, cust_a, cust_b)。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "trade.db"
    monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
    database.init_db()

    conn = database.get_connection()
    try:
        cid = int(
            conn.execute(
                "INSERT INTO companies (name, slug) VALUES (?, ?)",
                ("测试外贸公司", "m2-test-co"),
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


def _insert_conv(
    company_id: int,
    query: str,
    response: str = "好的，已记录。",
    *,
    customer_id: int | None = None,
    context: str = "daily",
) -> int:
    """向 conversations 插入一条对话记录并返回其 ID。"""
    conn = database.get_connection()
    try:
        conv_id = int(
            conn.execute(
                "INSERT INTO conversations (company_id, customer_id, query, response, context) "
                "VALUES (?, ?, ?, ?, ?)",
                (company_id, customer_id, query, response, context),
            ).lastrowid
        )
        conn.commit()
        return conv_id
    finally:
        conn.close()


class TestPrefilter:
    """本地关键词粗筛：命中、跳过、日志记录与自定义词表扩展。"""

    def test_prefilter_hit_skip_and_logging(self, caplog, tmp_path):
        caplog.set_level(logging.INFO, logger="trade.memory_curation")

        hit_time, cats_time = memory_curation.prefilter("下周四前给 Hans 发更新后的 PI")
        assert hit_time is True
        assert "time" in cats_time

        hit_done, cats_done = memory_curation.prefilter("刚把样品寄出了")
        assert hit_done is True
        assert "completion" in cats_done

        hit_terms, cats_terms = memory_curation.prefilter("客户说付款方式改成 100% L/C")
        assert hit_terms is True
        assert "terms_and_prefs" in cats_terms

        hit_skip, cats_skip = memory_curation.prefilter("帮我把这段英文润色一下")
        assert hit_skip is False
        assert cats_skip == []

        # P3-12：英文词边界校验，price / service 不得误命中 ce，独立 CE 才命中
        hit_en_skip, _ = memory_curation.prefilter("Please check the service and price list")
        assert hit_en_skip is False
        hit_en_ce, cats_en_ce = memory_curation.prefilter("Client needs CE certification")
        assert hit_en_ce is True
        assert "terms_and_prefs" in cats_en_ce
        # P3-12：数字日期正则覆盖「12月20号发PI」
        hit_num_date, cats_num_date = memory_curation.prefilter("12月20号发PI给客户")
        assert hit_num_date is True
        assert "time" in cats_num_date

        # 命中与跳过均写入日志
        logs = "\n".join(r.message for r in caplog.records)
        assert "memory_prefilter: hit" in logs
        assert "memory_prefilter: skip" in logs

        # 用户自定义词表扩展生效
        custom_toml = tmp_path / "memory_keywords.toml"
        custom_toml.write_text('[time]\nkeywords = ["下个季度初"]\n', encoding="utf-8")
        merged = memory_curation.load_keywords(custom_path=custom_toml)
        hit_custom, _ = memory_curation.prefilter("下个季度初联系客户", keywords=merged)
        assert hit_custom is True


class TestCommitmentAndSuppression:
    """承诺识别 → 待办、去重、删除屏蔽与换对话重新识别。"""

    async def test_commitment_creates_ai_todo_and_handles_unbound_customer(self, tmp_path, monkeypatch):
        cid, cust_a, _ = _setup_isolated_db(monkeypatch, tmp_path)
        conv_id = _insert_conv(cid, "下周四前给 Hans 发更新后的 PI", customer_id=cust_a)
        seen_prompts: list[str] = []

        async def fake_llm(messages, company_id):
            seen_prompts.append(messages[1]["content"])
            return json.dumps({
                "commitments": [
                    {
                        "title": "给 Hans 发更新后的 PI",
                        "due_date": "2026-12-17",
                        "quote": "下周四前给 Hans 发更新后的 PI",
                    },
                    {
                        # 泛泛愿望（无合法日期）必须被过滤
                        "title": "改天研究南美市场",
                        "due_date": "",
                        "quote": "改天研究南美市场",
                    },
                    {
                        # P2-6：编造或来自 AI 回复的 quote（不在业务员 query 中）必须被拦截
                        "title": "给 Hans 寄目录册",
                        "due_date": "2026-12-18",
                        "quote": "建议下周五寄目录册",
                    },
                ],
                "completions": [],
            }, ensure_ascii=False)

        res = await memory_curation.curate_turn(
            cid, conv_id, llm_caller=fake_llm, today=date(2026, 12, 11)
        )
        assert res["status"] == "ok"
        assert res["created_todos"] == 1
        # 当天日期必须传入 prompt 用于相对日期换算
        assert "2026-12-11" in seen_prompts[0]

        listed = todo.list_todos(cid, today="2026-12-11")
        assert len(listed["upcoming"]) == 1
        item = listed["upcoming"][0]
        assert item["source"] == "ai"
        assert item["customer_id"] == cust_a
        assert item["due_date"] == "2026-12-17"
        assert item["ai_meta"]["conversation_id"] == conv_id
        assert "下周四前给 Hans 发更新后的 PI" in item["ai_meta"]["quote"]

        # 同一对话重复运行：去重不重复生成
        res_dup = await memory_curation.curate_turn(
            cid, conv_id, llm_caller=fake_llm, today=date(2026, 12, 11)
        )
        assert res_dup["created_todos"] == 0

        # 未绑定客户的对话也能识别，待办不挂客户
        conv_unbound = _insert_conv(cid, "明天前把展会样品清单发给工厂", customer_id=None)

        async def fake_llm_unbound(messages, company_id):
            return json.dumps({
                "commitments": [{
                    "title": "把展会样品清单发给工厂",
                    "due_date": "2026-12-12",
                    "quote": "明天前把展会样品清单发给工厂",
                }],
                "completions": [],
            }, ensure_ascii=False)

        res_u = await memory_curation.curate_turn(
            cid, conv_unbound, llm_caller=fake_llm_unbound, today=date(2026, 12, 11)
        )
        assert res_u["created_todos"] == 1
        listed_u = todo.list_todos(cid, today="2026-12-11")
        tomorrow_items = [x for x in listed_u["upcoming"] if x["due_date"] == "2026-12-12"]
        assert len(tomorrow_items) == 1
        assert tomorrow_items[0]["customer_id"] is None
        assert tomorrow_items[0]["urgency"] == "tomorrow"

    async def test_deleted_ai_todo_suppressed_same_conv_but_allowed_in_new_conv(self, tmp_path, monkeypatch):
        """Muse 补丁 #2：删除后同对话不再生成；同一原话换新对话 id 必须能再次生成。"""
        cid, cust_a, _ = _setup_isolated_db(monkeypatch, tmp_path)
        quote = "下周四前给 Hans 发更新后的 PI"
        conv_1 = _insert_conv(cid, quote, customer_id=cust_a)

        async def fake_llm(messages, company_id):
            return json.dumps({
                "commitments": [{"title": "给 Hans 发更新后的 PI", "due_date": "2026-12-17", "quote": quote}],
                "completions": [],
            }, ensure_ascii=False)

        r1 = await memory_curation.curate_turn(cid, conv_1, llm_caller=fake_llm, today=date(2026, 12, 11))
        assert r1["created_todos"] == 1

        # 用户一键删除该 AI 待办 → 写入屏蔽指纹
        todo_id = todo.list_todos(cid, today="2026-12-11")["upcoming"][0]["id"]
        assert todo.delete_todo(todo_id, company_id=cid) is True

        # 同对话再跑 → 被屏蔽，不再生成
        r1_again = await memory_curation.curate_turn(cid, conv_1, llm_caller=fake_llm, today=date(2026, 12, 11))
        assert r1_again["created_todos"] == 0

        # 过两周在新的对话里再次说出完全相同的原话 → 换了 conversation_id，必须能再次生成
        conv_2 = _insert_conv(cid, quote, customer_id=cust_a)
        r2 = await memory_curation.curate_turn(cid, conv_2, llm_caller=fake_llm, today=date(2026, 12, 25))
        assert r2["created_todos"] == 1


class TestCompletionSignals:
    """完成信号：只自动勾同客户 AI 待办且可撤销；手动待办只提示不改 done。"""

    async def test_completion_marks_ai_todo_undoable_and_only_hints_manual_todo(self, tmp_path, monkeypatch):
        cid, cust_a, cust_b = _setup_isolated_db(monkeypatch, tmp_path)

        # 准备 3 条待办：cust_a 的 AI 待办、cust_a 的手动待办、cust_b 的 AI 待办
        ai_todo_a = todo.create_todo(
            cid, title="给 Hans 发更新后的 PI", due_date="2026-12-17",
            customer_id=cust_a, source="ai", reason="下周四前发 PI",
        )
        manual_todo_a = todo.create_todo(
            cid, title="核对 Hans 的收货地址", due_date="2026-12-15",
            customer_id=cust_a, source="manual", reason="手写",
        )
        ai_todo_b = todo.create_todo(
            cid, title="给 Bob 发 PI", due_date="2026-12-17",
            customer_id=cust_b, source="ai", reason="其他客户",
        )

        conv_done = _insert_conv(
            cid, "刚把更新后的 PI 发给 Hans 了，地址也确认好了", customer_id=cust_a
        )

        async def fake_llm(messages, company_id):
            # 故意把三个 todo_id 都吐出来，验证跨客户 cust_b 被拦截
            return json.dumps({
                "commitments": [],
                "completions": [
                    {"todo_id": ai_todo_a["id"], "quote": "刚把更新后的 PI 发给 Hans 了"},
                    {"todo_id": manual_todo_a["id"], "quote": "地址也确认好了"},
                    {"todo_id": ai_todo_b["id"], "quote": "误匹配其他客户"},
                ],
            }, ensure_ascii=False)

        res = await memory_curation.curate_turn(
            cid, conv_done, llm_caller=fake_llm, today=date(2026, 12, 11)
        )
        assert res["completed_ai"] == 1
        assert res["hinted_manual"] == 1

        # 核验数据库状态
        conn = database.get_connection()
        try:
            row_ai_a = todo._fetch_todo(conn, ai_todo_a["id"], cid)
            row_man_a = todo._fetch_todo(conn, manual_todo_a["id"], cid)
            row_ai_b = todo._fetch_todo(conn, ai_todo_b["id"], cid)
        finally:
            conn.close()

        assert row_ai_a["done"] == 1
        assert row_ai_a["ai_meta"]["ai_done"] is True
        assert "PI 发给 Hans" in row_ai_a["ai_meta"]["ai_done_quote"]

        # 手动待办绝不自动改 done，只写提示
        assert row_man_a["done"] == 0
        assert "地址也确认好了" in row_man_a["ai_meta"]["ai_done_hint"]["quote"]

        # 跨客户 AI 待办不受影响
        assert row_ai_b["done"] == 0

        # 一键撤销 AI 完成
        undone = todo.undo_ai_complete(ai_todo_a["id"], company_id=cid)
        assert undone["done"] == 0
        assert undone["done_at"] is None
        assert undone["ai_meta"]["ai_done"] is False


class TestWatermarkResilienceAndDoctor:
    """Muse 补丁 #3 & #4：失败跳过且水位照常推进、补跑不回扫老历史、doctor 7 天指标与标红。"""

    async def test_catch_up_skips_errors_advances_watermark_and_does_not_backfill_legacy(self, tmp_path, monkeypatch):
        cid, cust_a, _ = _setup_isolated_db(monkeypatch, tmp_path)

        # 老用户升级前已存在的历史对话
        old_conv = _insert_conv(cid, "明天前发老报价", customer_id=cust_a)
        called_ids: list[int] = []

        async def mock_llm(messages, company_id):
            called_ids.append(1)
            return '{"commitments":[],"completions":[]}'

        # 首次无水位：初始化水位到 old_conv，绝不回扫老历史
        r0 = await memory_curation.catch_up_company(cid, llm_caller=mock_llm, today=date(2026, 12, 11))
        assert r0 == {"processed": 0, "errors": 0}
        assert memory_curation.get_watermark(cid) == old_conv
        assert called_ids == []

        # 升级后新产生 3 条对话：第 1 条抛异常、第 2 条返回乱码、第 3 条成功
        _insert_conv(cid, "明天前发报价1", customer_id=cust_a)
        _insert_conv(cid, "明天前发报价2", customer_id=cust_a)
        c3 = _insert_conv(cid, "明天前发报价3", customer_id=cust_a)
        step = {"n": 0}

        async def flaky_llm(messages, company_id):
            step["n"] += 1
            if step["n"] == 1:
                raise TimeoutError("simulated timeout")
            if step["n"] == 2:
                return "not valid json !!!"
            return json.dumps({
                "commitments": [{"title": "发报价3", "due_date": "2026-12-12", "quote": "明天前发报价3"}],
                "completions": [],
            }, ensure_ascii=False)

        r1 = await memory_curation.catch_up_company(cid, llm_caller=flaky_llm, today=date(2026, 12, 11))
        assert r1 == {"processed": 3, "errors": 2}
        # 水位必须推进到 c3，不能被 c1/c2 卡住
        assert memory_curation.get_watermark(cid) == c3

        # c3 照常成功写入待办
        listed = todo.list_todos(cid, today="2026-12-11")
        assert any(t["title"] == "发报价3" for t in listed["upcoming"])

        # 再跑一次补跑：无漏跑对话，不重复处理
        r2 = await memory_curation.catch_up_company(cid, llm_caller=flaky_llm, today=date(2026, 12, 11))
        assert r2 == {"processed": 0, "errors": 0}

        # P2-7：单轮意外异常不中断整批，且 limit=2 分批循环追平 4 条对话
        c4 = _insert_conv(cid, "明天前发报价4", customer_id=cust_a)
        _insert_conv(cid, "明天前发报价5", customer_id=cust_a)
        _insert_conv(cid, "明天前发报价6", customer_id=cust_a)
        c7 = _insert_conv(cid, "明天前发报价7", customer_id=cust_a)
        orig_curate = memory_curation.curate_turn

        async def crashing_on_c4(comp_id, conv_id, **kwargs):
            if conv_id == c4:
                raise RuntimeError("unexpected crash in curate_turn")
            return await orig_curate(comp_id, conv_id, **kwargs)

        monkeypatch.setattr(memory_curation, "curate_turn", crashing_on_c4)

        async def ok_llm(messages, company_id):
            return '{"commitments":[],"completions":[]}'

        r_batch = await memory_curation.catch_up_company(
            cid, limit=2, max_batches=5, llm_caller=ok_llm, today=date(2026, 12, 11)
        )
        assert r_batch == {"processed": 4, "errors": 1}
        assert memory_curation.get_watermark(cid) == c7

        # 指标记录验证：前 3 轮（2 失败）+ 后 4 轮（1 意外崩溃失败）= 7 次调用、3 次失败
        m = memory_curation.get_recent_metrics(days=7, today=date(2026, 12, 11))
        assert m["calls"] == 7
        assert m["failures"] == 3
        assert m["alert"] is False  # 只有 1 天高失败，不标红

    def test_doctor_alerts_red_when_three_consecutive_days_exceed_20_percent(self, tmp_path, monkeypatch):
        _setup_isolated_db(monkeypatch, tmp_path)
        ref = date(2026, 12, 11)

        # 连续 3 天（12-09, 12-10, 12-11）每天 4 次调用 1 次失败（25% > 20%）
        for offset in (2, 1, 0):
            d_str = (ref - timedelta(days=offset)).isoformat()
            for _ in range(3):
                memory_curation.record_metric(failed=False, day=d_str)
            memory_curation.record_metric(failed=True, day=d_str)

        metrics = memory_curation.get_recent_metrics(days=7, today=ref)
        assert metrics["calls"] == 12
        assert metrics["failures"] == 3
        assert metrics["consecutive_high_fail_days"] == 3
        assert metrics["alert"] is True

        checks = doctor.check_memory_curation(metrics=metrics)
        assert len(checks) == 1
        assert checks[0].status == doctor.STATUS_FAIL
        assert checks[0].fatal is False  # 标红告警，但不阻断安装/启动
        assert "12 次" in checks[0].detail
        assert "失败 3 次" in checks[0].detail

    def test_brief_includes_overdue_today_and_tomorrow_todos(self, tmp_path, monkeypatch):
        cid, cust_a, _ = _setup_isolated_db(monkeypatch, tmp_path)
        today_str = date.today().isoformat()
        yesterday_str = (date.today() - timedelta(days=1)).isoformat()
        tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
        next_week_str = (date.today() + timedelta(days=7)).isoformat()

        todo.create_todo(cid, title="逾期待办", due_date=yesterday_str, customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="今天待办", due_date=today_str, customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="明天待办", due_date=tomorrow_str, customer_id=cust_a, source="ai")
        todo.create_todo(cid, title="下周待办", due_date=next_week_str, customer_id=cust_a, source="ai")

        data = brief.get_today_brief(cid)
        titles = [t["title"] for t in data["todo_alerts"]]
        assert data["todo_alert_count"] == 3
        assert titles == ["逾期待办", "今天待办", "明天待办"]
        assert [t["urgency"] for t in data["todo_alerts"]] == ["overdue", "today", "tomorrow"]


class TestReviewHardening:
    """复审尾项回归：单标点/单字 quote 守卫、数字日期正则收紧、catch_up 水位失败止损。"""

    def test_numeric_date_regex_avoids_spec_and_battery_false_positives(self):
        """P3-12/P3-2：规格/数量/电池型号不误命中 time，真实日期仍正常命中。"""
        for non_date in ("交期1-2天", "3/4英寸接头", "规格 10-20mm", "需要5号电池两节"):
            hit, cats = memory_curation.prefilter(non_date)
            assert "time" not in cats, f"{non_date} 不应误命中 time"

        for real_date in ("12月20号前出货", "2026-12-20 确认", "12/20前回复", "20号前寄样"):
            hit, cats = memory_curation.prefilter(real_date)
            assert hit is True and "time" in cats, f"{real_date} 应命中 time"

    async def test_single_punctuation_or_char_quote_blocked_everywhere(self, tmp_path, monkeypatch):
        """P2-6/P3-7：单标点「。」或单字「好」无法绕过 commitments/completions/facts 原话守卫。"""
        cid, cust_a, _ = _setup_isolated_db(monkeypatch, tmp_path)
        t_ai = todo.create_todo(
            cid, title="发报价单", due_date="2026-12-15", customer_id=cust_a, source="ai",
        )
        conv_id = _insert_conv(cid, "好的，明天再说。", customer_id=cust_a)

        async def bad_quote_llm(messages, company_id):
            return json.dumps({
                "commitments": [{"title": "编造承诺", "due_date": "2026-12-12", "quote": "。"}],
                "completions": [{"todo_id": t_ai["id"], "quote": "好"}],
                "facts": [{
                    "category": "禁忌", "slot": "", "subject": "编造禁忌",
                    "content": "不要发邮件", "quote": "。",
                }],
            }, ensure_ascii=False)

        res = await memory_curation.curate_turn(
            cid, conv_id, llm_caller=bad_quote_llm, today=date(2026, 12, 11)
        )
        assert res["created_todos"] == 0
        assert res["completed_ai"] == 0
        assert res["created_facts"] == 0

    async def test_catch_up_stops_if_watermark_fails_to_advance(self, tmp_path, monkeypatch):
        """P2-7/P3-3：水位推进静默失败时立即止损退出，绝不重复调 LLM 多批。"""
        cid, cust_a, _ = _setup_isolated_db(monkeypatch, tmp_path)
        memory_curation.advance_watermark(cid, 0)
        _insert_conv(cid, "明天前发报价A", customer_id=cust_a)
        _insert_conv(cid, "明天前发报价B", customer_id=cust_a)
        _insert_conv(cid, "明天前发报价C", customer_id=cust_a)

        llm_calls = {"n": 0}

        async def counting_llm(messages, company_id):
            llm_calls["n"] += 1
            return '{"commitments":[],"completions":[]}'

        # 模拟 advance_watermark 静默失败（不改库）
        monkeypatch.setattr(memory_curation, "advance_watermark", lambda *_a, **_kw: None)

        res = await memory_curation.catch_up_company(
            cid, limit=2, max_batches=5, llm_caller=counting_llm, today=date(2026, 12, 11)
        )
        assert res["processed"] == 2
        assert llm_calls["n"] == 2
