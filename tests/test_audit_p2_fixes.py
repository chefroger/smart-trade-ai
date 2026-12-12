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

    msg = backup_mod.restore_trade(str(tar_path))
    assert msg.startswith("✗")
    assert "数据目录还原失败" in msg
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
