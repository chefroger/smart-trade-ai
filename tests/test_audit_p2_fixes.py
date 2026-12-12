"""复审老 P2 收口回归测试：backup 还原异常捕获、C3 计数、深色请求码与简报 todo_alerts。"""

from __future__ import annotations

import shutil
import sqlite3
import tarfile
from pathlib import Path

from trade import customer, database
from trade.post_install import backup as backup_mod


def test_restore_copytree_error_aborts_and_restarts_service(tmp_path, monkeypatch):
    """老 P2-1：步骤 6 还原目录抛 OSError 时应走 _abort_restore 清理临时目录并尝试重启服务。"""
    trade_home = tmp_path / "trade_home"
    hermes_home = tmp_path / "hermes_home"
    (trade_home / "data").mkdir(parents=True)
    hermes_home.mkdir(parents=True)

    # 构造一个最小合法备份 tar.gz（含 trade.db 与 companies/）
    stage = tmp_path / "stage"
    (stage / ".trade" / "data").mkdir(parents=True)
    (stage / ".trade" / "companies").mkdir(parents=True)
    (stage / ".trade" / "companies" / "demo.txt").write_text("hi", encoding="utf-8")
    src_db = stage / ".trade" / "data" / "trade.db"
    conn = sqlite3.connect(str(src_db))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    tar_path = tmp_path / "backup.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(stage / ".trade", arcname=".trade")

    restarted = {"called": False}
    monkeypatch.setattr(backup_mod, "_get_trade_home", lambda: trade_home)
    monkeypatch.setattr(backup_mod, "_get_hermes_home", lambda: hermes_home)
    monkeypatch.setattr(backup_mod, "_stop_trade_service", lambda _h: (True, "", True))
    monkeypatch.setattr(
        backup_mod, "_restart_trade_service",
        lambda: restarted.__setitem__("called", True),
    )

    def _boom(*_args, **_kwargs):
        raise PermissionError("simulated copytree permission denied")

    monkeypatch.setattr(shutil, "copytree", _boom)

    # 预置一个旧库以触发步骤 4 的 before-restore 快照
    existing_db = trade_home / "data" / "trade.db"
    e_conn = sqlite3.connect(str(existing_db))
    e_conn.execute("CREATE TABLE old_t (id INTEGER PRIMARY KEY)")
    e_conn.commit()
    e_conn.close()

    msg = backup_mod.restore_trade(str(tar_path))
    assert msg.startswith("✗")
    assert "数据目录还原失败" in msg
    assert "已完成还原：database" in msg
    assert "trade-before-restore-" in msg
    assert restarted["called"] is True


def test_customer_list_includes_total_order_count_and_contact_count(tmp_path, monkeypatch):
    """老 P2-4（C3 计数）：客户列表返回全部订单数（含报价中/已取消）与总联系人数。"""
    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    database.init_db()

    conn = database.get_connection()
    try:
        cur = conn.execute("INSERT INTO companies (name, slug) VALUES ('Co', 'co')")
        cid = int(cur.lastrowid)
        cur_c = conn.execute(
            "INSERT INTO customers (company_id, name, contact) VALUES (?, 'Acme', 'Alice')",
            (cid,),
        )
        cust_id = int(cur_c.lastrowid)
        # 附加联系人 2 位 + 主联系人 Alice = 共 3 位联系人
        conn.execute(
            "INSERT INTO contacts (company_id, customer_id, name, email) VALUES (?, ?, 'Bob', 'b@acme.com')",
            (cid, cust_id),
        )
        conn.execute(
            "INSERT INTO contacts (company_id, customer_id, name, email) VALUES (?, ?, 'Carol', 'c@acme.com')",
            (cid, cust_id),
        )
        # 1 笔已下单 + 1 笔报价中 + 1 笔已取消 = order_count=1，但 total_order_count=3
        for no, st in (("PO-1", "已下单"), ("QT-1", "报价中"), ("CN-1", "已取消")):
            conn.execute(
                "INSERT INTO orders (company_id, customer_id, order_no, product_name, status) "
                "VALUES (?, ?, ?, 'Widget', ?)",
                (cid, cust_id, no, st),
            )
        conn.commit()
    finally:
        conn.close()

    rows = customer.list_by_company(cid)
    assert len(rows) == 1
    assert rows[0]["order_count"] == 1
    assert rows[0]["total_order_count"] == 3
    assert rows[0]["contact_count"] == 3


def test_dark_license_code_contrast_and_brief_todo_alerts_present():
    """老 P2-5 & P2-8：深色模式请求码具备高对比度规则，且前端 chat.js 消费 todo_alerts。"""
    root = Path(__file__).resolve().parent.parent
    css = (root / "static" / "trade_chat.css").read_text(encoding="utf-8")
    assert 'html[data-theme="dark"] #license-bar code' in css
    assert "#F8FAFC" in css

    chat_js = (root / "static" / "js" / "chat.js").read_text(encoding="utf-8")
    assert "data.todo_alerts" in chat_js
    assert "rail-brief-todo-alerts" in chat_js


def test_probe_deepseek_key_respects_custom_base_url_and_http_codes(monkeypatch):
    """新 P2-2 & P3-7：探测尊重自定义 base_url（绝不把中转 Key 发给官方），403 降级 unverified。"""
    import io
    import urllib.error
    import urllib.request

    from trade.api import api_keys

    captured: list[tuple[str, float]] = []

    def _make_err(code: int):
        def _opener(req, timeout=None):
            captured.append((req.full_url, timeout))
            raise urllib.error.HTTPError(req.full_url, code, "err", {}, io.BytesIO(b""))
        return _opener

    monkeypatch.delenv("TRADE_SKIP_API_KEY_PROBE", raising=False)
    # 1) 官方域名 401 → auth_failed
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setattr(urllib.request, "urlopen", _make_err(401))
    st, msg = api_keys._probe_deepseek_key("sk-bad", base_url="https://api.deepseek.com", timeout=5.0)
    assert st == "auth_failed" and "校验失败" in msg
    assert captured[-1] == ("https://api.deepseek.com/models", 5.0)

    # 2) 官方域名 403 → unverified（防 WAF/地区拦截误导用户改 Key）
    monkeypatch.setattr(urllib.request, "urlopen", _make_err(403))
    st403, _ = api_keys._probe_deepseek_key("sk-ok", base_url="https://api.deepseek.com")
    assert st403 == "unverified"

    # 3) 自定义中转 base_url → 请求发往中转域名，绝不发往 api.deepseek.com，401 降级 unverified
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://relay.example.com/v1")
    monkeypatch.setattr(urllib.request, "urlopen", _make_err(401))
    st_relay, _ = api_keys._probe_deepseek_key("sk-relay-key")
    assert st_relay == "unverified"
    assert captured[-1][0] == "https://relay.example.com/v1/models"

    # 4) 超时 → unverified
    def _timeout_opener(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", _timeout_opener)
    st_to, _ = api_keys._probe_deepseek_key("sk-timeout")
    assert st_to == "unverified"

    # 5) TRADE_SKIP_API_KEY_PROBE=1 kill-switch 不触发任何网络请求
    before_len = len(captured)
    monkeypatch.setenv("TRADE_SKIP_API_KEY_PROBE", "1")
    st_skip, _ = api_keys._probe_deepseek_key("sk-any")
    assert st_skip == "unverified"
    assert len(captured) == before_len


def test_brief_excludes_no_due_date_todos(tmp_path, monkeypatch):
    """新 P2-4：无截止日（due_date=''）的待办不进入今日简报 todo_alerts，不标今天到期。"""
    from datetime import date

    from trade import brief, todo

    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    database.init_db()
    conn = database.get_connection()
    try:
        cid = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('Co', 'co')").lastrowid)
        conn.commit()
    finally:
        conn.close()

    today_str = date.today().isoformat()
    todo.create_todo(cid, title="今天要做的事", due_date=today_str, source="manual")
    todo.create_todo(cid, title="随手记无日期", due_date="", source="manual")

    b = brief.get_today_brief(cid)
    titles = [x["title"] for x in b["todo_alerts"]]
    assert "今天要做的事" in titles
    assert "随手记无日期" not in titles
    assert b["todo_alert_count"] == 1


def test_importer_merge_dedups_voided_facts_and_preserves_chain(tmp_path, monkeypatch):
    """新 P2-1：含已作废历史行的导出包连续 merge 导入两次，事实总数不翻倍且覆盖链不交叉污染。"""
    from trade import profile
    from trade.company.transfer import exporter, importer

    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    database.init_db()

    conn = database.get_connection()
    try:
        src_cid = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('SrcCo', 'srcco')").lastrowid)
        cust_id = int(conn.execute(
            "INSERT INTO customers (company_id, name) VALUES (?, 'Acme')", (src_cid,)
        ).lastrowid)
        conn.commit()
    finally:
        conn.close()

    # 制造一条 30% → 50% → 30% → 50% 的覆盖链（同包内含 2 条同秒创建的 30% 已作废行 + 1 条 50% 已作废行 + 1 条 50% 生效行，共 4 行）
    for idx, val in enumerate(("30% T/T", "50% T/T", "30% T/T", "50% T/T"), start=1):
        assert profile.ingest_ai_fact(
            company_id=src_cid, customer_id=cust_id,
            category="交易条款", slot="payment_terms", subject="付款方式",
            content=val, source_type="chat", source_ref=idx, source_quote=val,
        ) == "inserted"
        pending = profile.list_facts(cust_id, company_id=src_cid, status="待确认")[0]
        profile.confirm_fact(pending["id"], customer_id=cust_id, company_id=src_cid)

    pkg_path = tmp_path / "src_export.zip"
    exporter.export_company(src_cid, dest_zip=pkg_path)

    # 导入到全新隔离库：第 1 次新建公司完整写入 4 行（不误吞同包内第 2 条同秒 30% 作废行），第 2 次同包 merge 必须全部跳过
    dst_db = tmp_path / "dst" / "data" / "trade.db"
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: dst_db)
    monkeypatch.setenv("TRADE_HOME", str(tmp_path / "dst"))
    database.init_db()

    r1 = importer.import_company(pkg_path)
    assert r1["tables"]["customer_facts"]["inserted"] == 4
    dst_cid = int(r1["target"]["id"])
    r2 = importer.import_company(pkg_path, target_company_id=dst_cid)
    assert r2["tables"]["customer_facts"]["inserted"] == 0

    conn = database.get_connection()
    try:
        cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM customer_facts WHERE company_id = ?", (dst_cid,)
        ).fetchone()["c"]
    finally:
        conn.close()
    assert cnt == 4


async def test_curation_db_down_and_partial_watermark_stop(tmp_path, monkeypatch):
    """新 P2-6 & P2-7：DB 持续不可用不抛穿；水位部分推进（只推进第一条）时立即止损不重复调 LLM。"""
    from datetime import date

    from trade import memory_curation

    # 1) get_connection 持续抛 sqlite3.OperationalError 时各辅助函数不抛穿
    def _boom_conn():
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(memory_curation, "get_connection", _boom_conn)
    assert memory_curation.get_watermark(1) is None
    memory_curation.advance_watermark(1, 10)
    memory_curation.record_metric(failed=True, day="2026-12-12")
    assert memory_curation.is_suppressed(1, "todo", "abc") is False
    memory_curation.add_suppression(1, "todo", "abc")

    # 2) 恢复正常 DB，验证水位部分推进（只推进 c1、c2 静默失败）时 catch_up 立即止损只跑 1 批
    monkeypatch.undo()
    db_file = tmp_path / "data" / "trade.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(database, "_get_db_path", lambda: db_file)
    database.init_db()
    conn = database.get_connection()
    try:
        cid = int(conn.execute("INSERT INTO companies (name, slug) VALUES ('Co', 'co')").lastrowid)
        c1 = int(conn.execute(
            "INSERT INTO conversations (company_id, query, response) VALUES (?, '明天前发报价1', 'ok')", (cid,)
        ).lastrowid)
        c2 = int(conn.execute(
            "INSERT INTO conversations (company_id, query, response) VALUES (?, '明天前发报价2', 'ok')", (cid,)
        ).lastrowid)
        conn.execute(
            "INSERT INTO conversations (company_id, query, response) VALUES (?, '明天前发报价3', 'ok')", (cid,)
        )
        conn.commit()
    finally:
        conn.close()

    memory_curation.advance_watermark(cid, 0)
    orig_adv = memory_curation.advance_watermark

    def _partial_adv(comp_id, conv_id):
        # 故意只推进 c1，c2 及之后静默失败
        if conv_id <= c1:
            orig_adv(comp_id, conv_id)

    monkeypatch.setattr(memory_curation, "advance_watermark", _partial_adv)
    llm_calls = {"n": 0}

    async def counting_llm(_msgs, _cid):
        llm_calls["n"] += 1
        return '{"commitments":[],"completions":[]}'

    res = await memory_curation.catch_up_company(
        cid, limit=2, max_batches=5, llm_caller=counting_llm, today=date(2026, 12, 12)
    )
    assert res["processed"] == 2
    assert llm_calls["n"] == 2
    assert memory_curation.get_watermark(cid) == c1
    assert c2 > c1
