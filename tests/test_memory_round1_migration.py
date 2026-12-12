"""记忆进化第一轮 M1 回归测试：数据库迁移、老数据无损、导入重映射与简报快照。"""

from __future__ import annotations

import json
import sqlite3
import uuid
import zipfile
from pathlib import Path

import pytest

from trade import database, profile
from trade.company import crud
from trade.company.transfer.exporter import export_company
from trade.company.transfer.importer import import_company


def _patch_db(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    """将数据库路径隔离到 tmp_path/data/trade.db，使自动备份落在 tmp_path/backups。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "trade.db"
    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
    profile.invalidate_table_cache()
    return db_path, backup_dir


def _build_legacy_db_pre_v11(db_path: Path) -> dict[str, int]:
    """构造一个升级前（无 v11 新列、无三张记忆新表）的旧数据库并灌入代表性旧数据。"""
    # 先用现行 init_db 建基础表，再将 customer_facts 还原为升级前 17 列结构、
    # 删除三张新表并回退 schema_migrations 到 v9（模拟老用户升级前状态）。
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(database.SCHEMA_SQL)
    conn.executescript("""
        DROP TABLE IF EXISTS memory_curation_state;
        DROP TABLE IF EXISTS memory_ai_suppressions;
        DROP TABLE IF EXISTS memory_curation_metrics;
        DROP TABLE IF EXISTS customer_facts;
        CREATE TABLE customer_facts (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id    INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            customer_id   INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
            attach_to     TEXT    NOT NULL DEFAULT 'none',
            contact_id    INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
            category      TEXT    NOT NULL,
            subject       TEXT    NOT NULL DEFAULT '',
            content       TEXT    NOT NULL,
            source_type   TEXT    NOT NULL DEFAULT 'manual',
            source_ref    INTEGER,
            source_quote  TEXT    NOT NULL DEFAULT '',
            status        TEXT    NOT NULL DEFAULT '待确认',
            ai_visible    INTEGER NOT NULL DEFAULT 0,
            fingerprint   TEXT    NOT NULL,
            created_at    TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at    TEXT DEFAULT (datetime('now', 'localtime')),
            confirmed_at  TEXT
        );
        CREATE INDEX idx_facts_customer ON customer_facts(company_id, customer_id, status);
        CREATE UNIQUE INDEX uq_facts_fingerprint ON customer_facts(customer_id, fingerprint);
    """)
    for ver, name in (
        (1, "backfill_order_items"),
        (2, "order_logistics_and_events"),
        (3, "scrub_visit_plan_profile_reminders"),
        (4, "osint_facts_verified"),
        (5, "todos_reason"),
        (6, "usage_ledger_cache_and_window"),
        (7, "supplier_quote_drafts_moq"),
        (8, "usage_ledger_duration_ms"),
        (9, "osint_facts_status"),
    ):
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (?, ?)",
            (ver, name),
        )

    # 写入代表性旧数据：公司、客户、对话、订单、手动待办、各状态事实
    cur = conn.execute(
        "INSERT INTO companies (name, slug) VALUES (?, ?)",
        ("老外贸公司", "legacy-co"),
    )
    company_id = int(cur.lastrowid)

    cur = conn.execute(
        "INSERT INTO customers (company_id, name, contact, note) VALUES (?, ?, ?, ?)",
        (company_id, "Hans GmbH", "Hans", "德国老客户"),
    )
    customer_id = int(cur.lastrowid)

    cur = conn.execute(
        "INSERT INTO conversations (company_id, customer_id, query, response, context) "
        "VALUES (?, ?, ?, ?, ?)",
        (company_id, customer_id, "老报价是多少", "上次报 $4.5/pcs", "daily"),
    )
    conv_id = int(cur.lastrowid)

    conn.execute(
        "INSERT INTO orders (company_id, customer_id, order_no, product_name, "
        "quantity, unit, unit_price, currency, total_amount, payment_terms, incoterm) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (company_id, customer_id, "PO-2025-01", "铝型材", 1000, "pcs", 4.5, "USD", 4500, "30% T/T", "FOB Ningbo"),
    )

    conn.execute(
        "INSERT INTO todos (company_id, title, due_date, customer_id, done, source, reason) "
        "VALUES (?, ?, ?, ?, 0, 'manual', '手工记录')",
        (company_id, "回访 Hans 样品反馈", "2026-12-20", customer_id),
    )

    legacy_facts = [
        ("禁忌", "包装", "外箱不要出现中文标识", "已确认", 1, "fp-taboo-1"),
        ("喜好", "沟通", "偏好周一上午发邮件", "已确认", 1, "fp-pref-1"),
        ("家庭", "子女", "有两个女儿", "已确认", 0, "fp-family-1"),
        ("重要日期", "展会", "每年 4 月参加汉诺威展", "待确认", 0, "fp-date-1"),
        ("其他供应商或竞品", "竞品", "曾用过宁波某厂", "已作废", 0, "fp-comp-1"),
    ]
    for cat, subj, cont, status, ai_vis, fp in legacy_facts:
        conn.execute(
            "INSERT INTO customer_facts "
            "(company_id, customer_id, attach_to, category, subject, content, "
            "source_type, source_ref, source_quote, status, ai_visible, fingerprint) "
            "VALUES (?, ?, 'none', ?, ?, ?, 'chat', ?, ?, ?, ?, ?)",
            (company_id, customer_id, cat, subj, cont, conv_id, cont, status, ai_vis, fp),
        )

    conn.commit()
    conn.close()
    return {
        "company_id": company_id,
        "customer_id": customer_id,
        "conversation_id": conv_id,
    }


def _snapshot_old_columns(db_path: Path) -> dict[str, list[dict]]:
    """读取升级前各表旧列快照，用于升级后逐字比对。"""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        facts = [
            dict(r)
            for r in conn.execute(
                "SELECT id, company_id, customer_id, attach_to, contact_id, category, "
                "subject, content, source_type, source_ref, source_quote, status, "
                "ai_visible, fingerprint, created_at, updated_at, confirmed_at "
                "FROM customer_facts ORDER BY id"
            ).fetchall()
        ]
        todos = [dict(r) for r in conn.execute("SELECT * FROM todos ORDER BY id").fetchall()]
        orders = [dict(r) for r in conn.execute("SELECT * FROM orders ORDER BY id").fetchall()]
        convs = [dict(r) for r in conn.execute("SELECT * FROM conversations ORDER BY id").fetchall()]
        return {"facts": facts, "todos": todos, "orders": orders, "convs": convs}
    finally:
        conn.close()


class TestM1LegacyUpgradeSafety:
    """M1 老用户升级安全：旧数据不丢失、逐字不变、自动备份、幂等与快照稳定。"""

    def test_legacy_upgrade_preserves_data_backups_and_briefing_snapshot(self, tmp_path, monkeypatch):
        """老库升级后旧数据逐字不变、新列取默认值、已生成备份、简报输出不变。"""
        db_path, backup_dir = _patch_db(monkeypatch, tmp_path)
        ids = _build_legacy_db_pre_v11(db_path)

        before_rows = _snapshot_old_columns(db_path)
        before_briefing = profile.briefing_profile_section(
            ids["customer_id"], company_id=ids["company_id"]
        )
        assert "外箱不要出现中文标识" in before_briefing
        assert "偏好周一上午发邮件" in before_briefing
        assert "有两个女儿" not in before_briefing  # 家庭红线

        # 执行升级
        database.init_db()

        # 1. 升级前必须生成自动备份
        backups = list(backup_dir.glob("trade-*.db"))
        assert len(backups) == 1, f"期望迁移前生成 1 份备份，实际: {backups}"

        # 2. 旧数据行数与旧列值逐字不变
        after_rows = _snapshot_old_columns(db_path)
        assert after_rows == before_rows

        # 3. 校验 v10/v11 登记、新列默认值与三张新表存在
        conn = database.get_connection()
        try:
            versions = {
                r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            assert {10, 11} <= versions

            fact_rows = conn.execute(
                "SELECT slot, expires_at, supersedes, superseded_by FROM customer_facts"
            ).fetchall()
            assert len(fact_rows) == 5
            for r in fact_rows:
                assert r["slot"] == ""
                assert r["expires_at"] is None
                assert r["supersedes"] is None
                assert r["superseded_by"] is None

            tables = {
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert {
                "memory_curation_state",
                "memory_ai_suppressions",
                "memory_curation_metrics",
            } <= tables

            indexes = {
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            assert "idx_facts_slot" in indexes
            assert "uq_memory_ai_suppressions" in indexes
        finally:
            conn.close()

        # 4. 仅含旧数据的客户简报输出逐字不变
        after_briefing = profile.briefing_profile_section(
            ids["customer_id"], company_id=ids["company_id"]
        )
        assert after_briefing == before_briefing

    def test_idempotent_reinit_and_schema_parity_with_fresh_db(self, tmp_path, monkeypatch):
        """重复 init_db 幂等不增备份；老库迁移后列集合与新库建表完全一致。"""
        legacy_dir = tmp_path / "legacy"
        legacy_dir.mkdir()
        db_legacy, backup_dir = _patch_db(monkeypatch, legacy_dir)
        _build_legacy_db_pre_v11(db_legacy)

        database.init_db()
        backups_after_first = list(backup_dir.glob("trade-*.db"))
        assert len(backups_after_first) == 1

        # 第二次 init_db：schema 已最新，不再触发新备份且不报错
        database.init_db()
        assert list(backup_dir.glob("trade-*.db")) == backups_after_first

        conn_legacy = sqlite3.connect(db_legacy)
        legacy_cols = {
            r[1] for r in conn_legacy.execute("PRAGMA table_info(customer_facts)").fetchall()
        }
        legacy_gift_cols = {
            r[1] for r in conn_legacy.execute("PRAGMA table_info(customer_gifts)").fetchall()
        }
        conn_legacy.close()

        # 全新空库执行 init_db
        fresh_dir = tmp_path / "fresh"
        fresh_dir.mkdir()
        db_fresh, _ = _patch_db(monkeypatch, fresh_dir)
        database.init_db()

        conn_fresh = sqlite3.connect(db_fresh)
        fresh_cols = {
            r[1] for r in conn_fresh.execute("PRAGMA table_info(customer_facts)").fetchall()
        }
        fresh_gift_cols = {
            r[1] for r in conn_fresh.execute("PRAGMA table_info(customer_gifts)").fetchall()
        }
        conn_fresh.close()

        assert legacy_cols == fresh_cols
        # P3-8 / P2-13：新老库 customer_gifts 列集同样必须完全一致，禁止无出处夹带列
        assert legacy_gift_cols == fresh_gift_cols
        assert not ({"slot", "expires_at", "supersedes", "superseded_by"} & fresh_gift_cols)

    def test_recovery_after_partial_v11_migration(self, tmp_path, monkeypatch):
        """模拟 v11 迁移中途中断（只加了部分列且未写 schema_migrations），重启后可恢复。"""
        db_path, _ = _patch_db(monkeypatch, tmp_path)
        _build_legacy_db_pre_v11(db_path)

        # 模拟半途失败：只添加了 slot 和 expires_at，未写 v11 版本号
        conn = sqlite3.connect(db_path)
        conn.execute("ALTER TABLE customer_facts ADD COLUMN slot TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE customer_facts ADD COLUMN expires_at TEXT")
        conn.commit()
        conn.close()

        # 重新启动 init_db 必须成功补齐剩余列并完成 v11 登记
        database.init_db()

        conn = database.get_connection()
        try:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(customer_facts)").fetchall()
            }
            assert {"slot", "expires_at", "supersedes", "superseded_by"} <= cols
            versions = {
                r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            assert 11 in versions
        finally:
            conn.close()


class TestM1TransferCompatibility:
    """M1 公司导出/导入包兼容与覆盖链 ID 重映射。"""

    @pytest.fixture()
    def isolated_transfer_env(self, tmp_path, monkeypatch):
        """隔离数据库、工作目录与备份目录，避免影响本机。"""
        _patch_db(monkeypatch, tmp_path)
        database.init_db()
        desktop_root = tmp_path / "Desktop"
        desktop_root.mkdir(parents=True, exist_ok=True)

        def fake_setup(name, slug, suggested_name=""):
            path = desktop_root / f"{name}-{slug}"
            path.mkdir(parents=True, exist_ok=True)
            return path, True

        monkeypatch.setattr("trade.company.workdir._setup_work_directory", fake_setup)
        monkeypatch.setattr("trade.company.workdir._get_desktop_path", lambda: desktop_root)
        return tmp_path

    def test_import_legacy_package_and_remap_supersedes_chain(self, isolated_transfer_env):
        """验证：① 旧包缺新列能正常导入；② 新包覆盖链 ID 重映射且悬空引用置 NULL；③ exporter 排除三张本机表。"""
        tmp_path = isolated_transfer_env
        src_co = crud.create("源公司", slug=f"src-{uuid.uuid4().hex[:6]}")
        src_cid = src_co["id"]

        # 在源公司插入客户与带覆盖链的事实
        conn = database.get_connection()
        try:
            cur = conn.execute(
                "INSERT INTO customers (company_id, name, contact) VALUES (?, ?, ?)",
                (src_cid, "Acme Trading", "Alice"),
            )
            src_cust_id = int(cur.lastrowid)

            cur = conn.execute(
                "INSERT INTO customer_facts "
                "(company_id, customer_id, attach_to, category, subject, content, "
                "source_type, status, ai_visible, fingerprint, slot) "
                "VALUES (?, ?, 'none', '交易条款', '付款方式', '30% T/T', 'manual', "
                "'已作废', 0, 'fp-pay-old', 'payment_terms')",
                (src_cid, src_cust_id),
            )
            old_f1_id = int(cur.lastrowid)

            cur = conn.execute(
                "INSERT INTO customer_facts "
                "(company_id, customer_id, attach_to, category, subject, content, "
                "source_type, status, ai_visible, fingerprint, slot, supersedes) "
                "VALUES (?, ?, 'none', '交易条款', '付款方式', '100% L/C', 'manual', "
                "'已确认', 1, 'fp-pay-new', 'payment_terms', ?)",
                (src_cid, src_cust_id, old_f1_id),
            )
            old_f2_id = int(cur.lastrowid)

            # 回填 old_f1 的 superseded_by 指向 old_f2
            conn.execute(
                "UPDATE customer_facts SET superseded_by = ? WHERE id = ?",
                (old_f2_id, old_f1_id),
            )

            # 第 3 条事实：带一个不存在的悬空 supersedes 引用，导入后应被清空为 NULL
            conn.execute(
                "INSERT INTO customer_facts "
                "(company_id, customer_id, attach_to, category, subject, content, "
                "source_type, status, ai_visible, fingerprint, slot, expires_at, supersedes) "
                "VALUES (?, ?, 'none', '交易条款', '交期', '35 天', 'manual', "
                "'待确认', 0, 'fp-lead-1', 'lead_time', '2027-01-31', 999999)",
                (src_cid, src_cust_id),
            )
            conn.commit()
        finally:
            conn.close()

        # 导出新版包
        zip_new = tmp_path / "src-new.zip"
        export_company(src_cid, zip_new)

        # 校验 manifest.excluded 声明了三张本机表
        with zipfile.ZipFile(zip_new, "r") as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            excluded_text = "\n".join(manifest.get("excluded") or [])
            assert "memory_curation_state" in excluded_text
            assert "memory_ai_suppressions" in excluded_text
            assert "memory_curation_metrics" in excluded_text

        # 1) 导入新版包到新公司（force_new=True 强制新建，ID 必然重新编号）
        report_new = import_company(zip_new, force_new=True)
        new_co_id = report_new["target"]["id"]
        assert new_co_id != src_cid

        conn = database.get_connection()
        try:
            imported = {
                r["fingerprint"]: dict(r)
                for r in conn.execute(
                    "SELECT * FROM customer_facts WHERE company_id = ?",
                    (new_co_id,),
                ).fetchall()
            }
            assert set(imported.keys()) == {"fp-pay-old", "fp-pay-new", "fp-lead-1"}
            f1 = imported["fp-pay-old"]
            f2 = imported["fp-pay-new"]
            f3 = imported["fp-lead-1"]

            # ID 已重编号且覆盖链互相指向新 ID
            assert f1["id"] != old_f1_id
            assert f2["id"] != old_f2_id
            assert f1["superseded_by"] == f2["id"]
            assert f2["supersedes"] == f1["id"]
            # 悬空引用映射不到 → 置 NULL，而不是保留 999999
            assert f3["supersedes"] is None
            assert f3["slot"] == "lead_time"
            assert f3["expires_at"] == "2027-01-31"
        finally:
            conn.close()

        # 2) 构造旧版导出包（从 db/customer_facts.json 中移除 4 个新列并重算 checksum）
        import hashlib

        zip_legacy = tmp_path / "src-legacy.zip"
        stripped_facts_file = False
        new_facts_hash = ""
        facts_rel_name = ""
        entries: list[tuple[str, bytes]] = []
        with zipfile.ZipFile(zip_new, "r") as zin:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename.endswith("customer_facts.json"):
                    rows = json.loads(raw.decode("utf-8"))
                    for row in rows:
                        for col in ("slot", "expires_at", "supersedes", "superseded_by"):
                            row.pop(col, None)
                    raw = json.dumps(rows, ensure_ascii=False).encode("utf-8")
                    new_facts_hash = hashlib.sha256(raw).hexdigest()
                    facts_rel_name = item.filename
                    stripped_facts_file = True
                entries.append((item.filename, raw))
        assert stripped_facts_file, "导出包中未找到 customer_facts.json"

        with zipfile.ZipFile(zip_legacy, "w") as zout:
            for fname, raw in entries:
                if fname == "checksums.sha256":
                    lines = []
                    for line in raw.decode("utf-8").splitlines():
                        if line.endswith(f"  {facts_rel_name}"):
                            lines.append(f"{new_facts_hash}  {facts_rel_name}")
                        else:
                            lines.append(line)
                    raw = ("\n".join(lines) + "\n").encode("utf-8")
                zout.writestr(fname, raw)

        report_legacy = import_company(zip_legacy, force_new=True)
        legacy_co_id = report_legacy["target"]["id"]
        assert report_legacy["tables"]["customer_facts"]["inserted"] == 3

        conn = database.get_connection()
        try:
            rows = conn.execute(
                "SELECT slot, expires_at, supersedes, superseded_by "
                "FROM customer_facts WHERE company_id = ?",
                (legacy_co_id,),
            ).fetchall()
            assert len(rows) == 3
            for r in rows:
                assert r["slot"] == ""
                assert r["expires_at"] is None
                assert r["supersedes"] is None
                assert r["superseded_by"] is None
        finally:
            conn.close()
