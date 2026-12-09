"""批次 2 审计收尾回归测试：公司隔离（P1-4/P2-5/P2-6/P2-7/P2-8）、备份还原（P1-6/P2-20）与 cron 损坏防护（P2-37）。"""

from __future__ import annotations

import json
import sqlite3
import tarfile

import pytest


class TestCompanyIsolationAuditBatch2:
    """P1-4 / P2-5 / P2-6 回归测试。"""

    def test_p1_4_ensure_data_dir_isolates_residual_files(self, tmp_path):
        """P1-4：isolate_nonempty=True 时，非空残留目录会被隔离改名，不随新公司复活。"""
        from trade.company.workdir import _ensure_data_dir

        residual = tmp_path / "acme"
        residual.mkdir(parents=True)
        (residual / "old-secret.txt").write_text("old-company-data", encoding="utf-8")

        new_dir = _ensure_data_dir("acme", tmp_path, isolate_nonempty=True)
        assert new_dir == tmp_path / "acme"
        assert not (new_dir / "old-secret.txt").exists()
        # 旧目录应被隔离到 acme.orphan-* 中，而非静默丢弃或复用
        orphans = list(tmp_path.glob("acme.orphan-*"))
        assert len(orphans) == 1
        assert (orphans[0] / "old-secret.txt").read_text(encoding="utf-8") == "old-company-data"

    def test_p2_5_and_p2_6_purge_cleans_cron_jobs_and_deletes_emails(self, tmp_path, monkeypatch):
        """P2-5 & P2-6：purge() 同时清理 Hermes jobs.json 中的本公司任务，并物理删除本公司邮件。"""
        from trade import database
        from trade.api import cron as cron_api
        from trade.company import crud as company_crud

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        monkeypatch.setattr(company_crud, "TRADE_HOME", tmp_path)
        database.init_db()

        jobs_file = tmp_path / "jobs.json"
        jobs_file.write_text(
            json.dumps({
                "jobs": [
                    {"id": "job-co1", "name": "Co1 Task", "prompt": "company_id: 1"},
                    {"id": "job-co2", "name": "Co2 Task", "prompt": "company_id: 2"},
                ],
                "updated_at": "",
            }),
            encoding="utf-8",
        )
        monkeypatch.setattr(cron_api, "_JOBS_FILE", jobs_file)

        conn = database.get_connection()
        try:
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (1, 'Co1', 'co1', 1)")
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (2, 'Co2', 'co2', 1)")
            conn.execute("INSERT INTO cron_job_companies (job_id, company_id) VALUES ('job-co1', 1)")
            conn.execute("INSERT INTO cron_job_companies (job_id, company_id) VALUES ('job-co2', 2)")
            conn.execute(
                "INSERT INTO mailboxes (id, preset, email_address, host, port, username) "
                "VALUES (1, 'custom', 'a@example.com', 'imap.example.com', 993, 'a@example.com')"
            )
            conn.execute(
                "INSERT INTO emails (mailbox_id, message_id, from_addr, subject, company_id) "
                "VALUES (1, 'm1', 'c@b.com', 'Co1 Mail', 1)"
            )
            conn.execute(
                "INSERT INTO emails (mailbox_id, message_id, from_addr, subject, company_id) "
                "VALUES (1, 'm2', 'd@b.com', 'Co2 Mail', 2)"
            )
            conn.commit()
        finally:
            conn.close()

        assert company_crud.purge(1) is True

        # P2-5：Hermes jobs.json 中 Co1 的任务已删除，Co2 保留
        remaining_jobs = json.loads(jobs_file.read_text(encoding="utf-8"))["jobs"]
        assert [j["id"] for j in remaining_jobs] == ["job-co2"]

        # P2-6：Co1 的邮件被物理删除（而非 company_id=NULL 残留），Co2 邮件不受影响
        conn = database.get_connection()
        try:
            rows = conn.execute("SELECT message_id, company_id FROM emails ORDER BY message_id").fetchall()
            assert [(r["message_id"], r["company_id"]) for r in rows] == [("m2", 2)]
        finally:
            conn.close()


class TestTransferAuditBatch2:
    """P2-7 & P2-8 回归测试。"""

    def test_p2_7_and_p2_8_export_excluded_and_reject_soft_deleted_merge(self, tmp_path, monkeypatch):
        """P2-8：manifest excluded 如实列出待办/背调/邮件；P2-7：导入合并禁止静默复活软删公司。"""
        import zipfile

        from trade import database
        from trade.company import crud as company_crud
        from trade.company.transfer import exporter, importer

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        monkeypatch.setattr(company_crud, "TRADE_HOME", tmp_path)
        database.init_db()

        co_dir = tmp_path / "demo"
        co_dir.mkdir(parents=True)
        conn = database.get_connection()
        try:
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (1, 'DemoCo', 'demo', 1)")
            conn.execute(
                "INSERT INTO trade_companies (company_id, data_dir) VALUES (1, ?)",
                (str(co_dir),),
            )
            conn.commit()
        finally:
            conn.close()

        zip_path = tmp_path / "demo.zip"
        exporter.export_company(1, zip_path)

        with zipfile.ZipFile(zip_path) as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        excluded_text = " ".join(manifest.get("excluded") or [])
        for key in ("todos", "osint_jobs", "osint_facts", "emails"):
            assert key in excluded_text

        # 软删除目标公司后再尝试导入合并，应拒绝静默复活（P2-7）
        company_crud.delete(1)
        with pytest.raises(importer.InvalidPackageError, match="已归档/软删除"):
            importer.import_company(zip_path)


class TestBackupAndCronCorruptAuditBatch2:
    """P1-6 / P2-20 / P2-37 回归测试。"""

    def test_p1_6_and_p2_20_restore_uses_backup_api_and_cleans_wal(self, tmp_path, monkeypatch):
        """P1-6 & P2-20：还原只校验目标 DB、安全备份保留 WAL 事务、还原后清理残留 -wal/-shm。"""
        from trade.post_install import backup

        trade_home = tmp_path / ".trade"
        data_dir = trade_home / "data"
        data_dir.mkdir(parents=True)
        current_db = data_dir / "trade.db"

        # 准备活库（WAL 模式）+ 模拟残留 -wal/-shm
        conn = sqlite3.connect(str(current_db))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE items (name TEXT)")
        conn.execute("INSERT INTO items VALUES ('before-restore')")
        conn.commit()
        conn.close()
        Path_wal = data_dir / "trade.db-wal"
        Path_wal.write_bytes(b"stale-wal-bytes")

        # 准备备份包：内含 data/trade.db（健康库）与一个无关子目录里的损坏 trade.db（测 P2-20）
        pkg_root = tmp_path / "pkg"
        (pkg_root / ".trade" / "data").mkdir(parents=True)
        (pkg_root / ".trade" / "aaa_other").mkdir(parents=True)
        (pkg_root / ".trade" / "aaa_other" / "trade.db").write_bytes(b"not-a-sqlite-db")
        good_db = pkg_root / ".trade" / "data" / "trade.db"
        gconn = sqlite3.connect(str(good_db))
        gconn.execute("CREATE TABLE items (name TEXT)")
        gconn.execute("INSERT INTO items VALUES ('restored-value')")
        gconn.commit()
        gconn.close()

        tar_path = tmp_path / "backup.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(pkg_root / ".trade", arcname=".trade")

        monkeypatch.setattr(backup, "_get_trade_home", lambda: trade_home)
        monkeypatch.setattr(backup, "_get_hermes_home", lambda: tmp_path / ".hermes")
        monkeypatch.setattr(backup, "_restart_trade_service", lambda: "skip")

        result = backup.restore_trade(str(tar_path))
        assert "还原完成" in result or "已还原" in result or "✓" in result
        assert not Path_wal.exists()

        # 验证当前库已被正确还原
        vconn = sqlite3.connect(str(current_db))
        try:
            rows = [r[0] for r in vconn.execute("SELECT name FROM items").fetchall()]
            assert rows == ["restored-value"]
        finally:
            vconn.close()

    def test_p2_37_corrupt_jobs_json_refuses_write(self, tmp_path, monkeypatch):
        """P2-37：jobs.json 损坏时，创建/删除定时任务必须拒绝覆写，保住原文件。"""
        from fastapi import HTTPException

        from trade.api import cron as cron_api

        jobs_file = tmp_path / "jobs.json"
        broken = '{"jobs": [{"id": "keep-me"'
        jobs_file.write_text(broken, encoding="utf-8")
        monkeypatch.setattr(cron_api, "_JOBS_FILE", jobs_file)

        with pytest.raises(RuntimeError, match="已损坏"):
            cron_api._create_single_cron_job(
                1,
                cron_api.CronTaskSpec(name="New", schedule="0 9 * * *", prompt="hi"),
            )
        with pytest.raises(HTTPException) as exc_info:
            cron_api.delete_cron_job("keep-me", cid=1)
        assert exc_info.value.status_code == 500
        with pytest.raises(HTTPException) as exc_info2:
            cron_api.clear_company_cron_jobs(cid=1)
        assert exc_info2.value.status_code == 500

        # 原损坏文件保持原样不被覆盖
        assert jobs_file.read_text(encoding="utf-8") == broken
