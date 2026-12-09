"""复审残留修复工单回归测试（任务 1–6 & 8）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tarfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestRecheckTask1ImportIsolation:
    """任务 1：导入新建不得继承 purge 残留目录（走导入全链路）。"""

    def test_force_new_import_isolates_purge_residual_dir(self, tmp_path, monkeypatch):
        """purge 后同 slug 残留文件存在时 force_new 导入，新公司目录不含残留文件。"""
        from trade import database
        from trade.company import crud as company_crud
        from trade.company.transfer import exporter, importer

        db_path = tmp_path / "trade.db"
        trade_home = tmp_path / ".trade"
        desktop = tmp_path / "Desktop"
        trade_home.mkdir(parents=True)
        desktop.mkdir(parents=True)

        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        monkeypatch.setattr(company_crud, "TRADE_HOME", trade_home)
        monkeypatch.setattr("trade.company.workdir._get_desktop_path", lambda: desktop)
        database.init_db()

        src = company_crud.create("Alpha Co", slug="alpha")
        zip_path = tmp_path / "alpha.zip"
        exporter.export_company(src["id"], zip_path)

        # 物理删除公司并模拟 purge 目录删除失败留下的旧公司残留文件
        assert company_crud.purge(src["id"]) is True
        residual_dir = trade_home / "alpha" / "companies" / "alpha"
        residual_dir.mkdir(parents=True, exist_ok=True)
        (residual_dir / "old-company-secret.md").write_text("OLD-SECRET", encoding="utf-8")

        report = importer.import_company(zip_path, force_new=True)
        assert report["mode"] == "created"
        new_data_dir = Path(trade_home / "alpha")
        assert not (new_data_dir / "companies" / "alpha" / "old-company-secret.md").exists()
        orphans = list(trade_home.glob("alpha.orphan-*"))
        assert len(orphans) == 1
        assert (orphans[0] / "companies" / "alpha" / "old-company-secret.md").read_text(
            encoding="utf-8"
        ) == "OLD-SECRET"


class TestRecheckTask2RestoreStopAndExclusive:
    """任务 2：还原期间不得有活服务写库。"""

    @staticmethod
    def _make_backup_tar(tmp_path: Path) -> Path:
        pkg_root = tmp_path / "pkg"
        (pkg_root / ".trade" / "data").mkdir(parents=True)
        good_db = pkg_root / ".trade" / "data" / "trade.db"
        gconn = sqlite3.connect(str(good_db))
        gconn.execute("CREATE TABLE items (name TEXT)")
        gconn.execute("INSERT INTO items VALUES ('restored-clean')")
        gconn.commit()
        gconn.close()

        tar_path = tmp_path / "backup.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(pkg_root / ".trade", arcname=".trade")
        return tar_path

    def test_restore_aborts_when_live_writer_holds_db_lock(self, tmp_path, monkeypatch):
        """存在活动写连接占用目标库时，restore_trade 必须明确失败并中止，不得在线硬写。"""
        from trade.post_install import backup

        trade_home = tmp_path / ".trade"
        data_dir = trade_home / "data"
        data_dir.mkdir(parents=True)
        current_db = data_dir / "trade.db"

        live_conn = sqlite3.connect(str(current_db), isolation_level=None)
        live_conn.execute("CREATE TABLE items (name TEXT)")
        live_conn.execute("INSERT INTO items VALUES ('live-before')")
        # 模拟活服务正在写事务（持写锁未提交）
        live_conn.execute("BEGIN IMMEDIATE")
        live_conn.execute("INSERT INTO items VALUES ('live-uncommitted')")

        tar_path = self._make_backup_tar(tmp_path)
        monkeypatch.setattr(backup, "_get_trade_home", lambda: trade_home)
        monkeypatch.setattr(backup, "_get_hermes_home", lambda: tmp_path / ".hermes")
        monkeypatch.setattr(backup, "_restart_trade_service", lambda: None)

        try:
            res = backup.restore_trade(str(tar_path))
            assert res.startswith("✗")
            assert "占用" in res
        finally:
            live_conn.execute("ROLLBACK")
            live_conn.close()

    def test_restore_aborts_when_stop_service_fails(self, tmp_path, monkeypatch):
        """停服失败时直接中止还原并报错。"""
        from trade.post_install import backup

        trade_home = tmp_path / ".trade"
        (trade_home / "data").mkdir(parents=True)
        tar_path = self._make_backup_tar(tmp_path)

        monkeypatch.setattr(backup, "_get_trade_home", lambda: trade_home)
        monkeypatch.setattr(backup, "_get_hermes_home", lambda: tmp_path / ".hermes")
        monkeypatch.setattr(
            backup,
            "_stop_trade_service",
            lambda _h: (False, "无法停止 Trade 服务（PID=9999）", False),
        )

        res = backup.restore_trade(str(tar_path))
        assert res.startswith("✗")
        assert "无法停止" in res

    def test_restore_aborts_on_idle_wal_connection_and_restarts_stopped_service(
        self, tmp_path, monkeypatch
    ):
        """无 PID 文件 + 空闲 WAL 活连接必须被拒绝；若此前已停服，失败时必须拉起服务避免停死。"""
        from trade.post_install import backup

        trade_home = tmp_path / ".trade"
        data_dir = trade_home / "data"
        data_dir.mkdir(parents=True)
        current_db = data_dir / "trade.db"

        # 建立 WAL 库并保持一个仅做过查询的空闲活连接（不持有写事务）
        idle_conn = sqlite3.connect(str(current_db))
        idle_conn.execute("PRAGMA journal_mode=WAL")
        idle_conn.execute("CREATE TABLE items (name TEXT)")
        idle_conn.execute("INSERT INTO items VALUES ('live-before')")
        idle_conn.commit()
        idle_conn.execute("SELECT COUNT(*) FROM items").fetchone()

        tar_path = self._make_backup_tar(tmp_path)
        restarted: list[bool] = []
        monkeypatch.setattr(backup, "_get_trade_home", lambda: trade_home)
        monkeypatch.setattr(backup, "_get_hermes_home", lambda: tmp_path / ".hermes")
        monkeypatch.setattr(backup, "_stop_trade_service", lambda _h: (True, "", True))
        monkeypatch.setattr(backup, "_restart_trade_service", lambda: restarted.append(True))

        try:
            res = backup.restore_trade(str(tar_path))
            assert res.startswith("✗")
            assert "占用" in res
            # 停服后中止还原时，必须尝试拉回服务
            assert restarted == [True]
        finally:
            idle_conn.close()

    def test_stop_service_rejects_in_process_and_skips_unrelated_reused_pid(
        self, tmp_path, monkeypatch
    ):
        """服务进程内调用拒绝还原；陈旧 PID 指向无关进程时只删 PID 文件绝不误杀。"""
        import os

        from trade.post_install import backup

        trade_home = tmp_path / ".trade"
        data_dir = trade_home / "data"
        data_dir.mkdir(parents=True)
        pid_file = data_dir / "trade.pid"

        # 场景 1：在服务进程自身内部调用
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        ok, err, stopped = backup._stop_trade_service(trade_home)
        assert ok is False and stopped is False
        assert "进程内部" in err

        # 场景 2：陈旧 PID 指向无关进程（系统复用了 PID）
        pid_file.write_text("999991", encoding="utf-8")
        killed: list[int] = []
        monkeypatch.setattr(backup, "_is_trade_process", lambda _pid: False)
        monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
        ok2, err2, stopped2 = backup._stop_trade_service(trade_home)
        assert ok2 is True and err2 == "" and stopped2 is False
        assert killed == []
        assert not pid_file.exists()


class TestRecheckTask3InstallerWideDirGuard:
    """任务 3：卸载自定义目录宽目录护栏静态检查。"""

    def test_inno_script_has_wide_dir_and_marker_guard(self):
        """卸载脚本包含盘符根/用户主目录/系统目录护栏与特征文件校验，并保留默认不删。"""
        iss = (ROOT / "installer" / "smart-trade-ai.iss").read_text(encoding="utf-8")
        assert "function IsSafeCustomDataDir" in iss
        assert "GetEnv('USERPROFILE')" in iss
        assert "GetEnv('SYSTEMROOT')" in iss
        assert "data\\trade.db" in iss
        assert "data\\license.json" in iss
        assert "未删除" in iss
        assert "MB_DEFBUTTON2" in iss
        assert "if UninstallSilent then" in iss


class TestRecheckTask4LicenseRecoverAndAnchor:
    """任务 4：license 损坏恢复、锚点未来值回写与非 UTF-8 锚点容错。"""

    def test_corrupt_license_can_recover_with_valid_code_and_preserves_on_invalid(
        self, tmp_path, monkeypatch
    ):
        """截断 JSON 遇非法码原样保留；遇合法激活码成功恢复覆盖。"""
        from trade import license as lic

        lic_file = tmp_path / "license.json"
        broken = '{"activated": true, "expires_at": "2027-06-01"'
        lic_file.write_text(broken, encoding="utf-8")
        monkeypatch.setattr(lic, "_license_file_path", lambda: lic_file)
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: tmp_path / "anchor.txt")
        monkeypatch.setattr(lic, "_machine_id", lambda: "hw:recover-test")
        monkeypatch.setattr(lic, "_check_activate_rate_limit", lambda: True)

        # 非法激活码：失败且原损坏文件保持不动
        ok_bad, _ = lic.activate("INVALID-CODE-123456")
        assert ok_bad is False
        assert lic_file.read_text(encoding="utf-8") == broken

        # 合法激活码：成功覆盖恢复为有效 JSON
        mh = hashlib.sha256(b"hw:recover-test").hexdigest().upper()
        monkeypatch.setattr(
            lic,
            "_decode_activation_code",
            lambda _c: {"machine_hash": mh, "expires_at": "2099-12-31", "signature": b"\x02"},
        )
        ok_good, msg_good = lic.activate("TRADE-VALID-RECOVERY")
        assert ok_good is True
        assert "激活成功" in msg_good
        restored = json.loads(lic_file.read_text(encoding="utf-8"))
        assert restored["activated"] is True
        assert restored["expires_at"] == "2099-12-31"

    def test_future_anchor_written_back_clamped_and_trial_decrements(self, tmp_path, monkeypatch):
        """锚点 2099-01-01 被钳制并回写磁盘，后续试用天数随时间正常递减。"""
        from trade import license as lic

        lic_file = tmp_path / "license.json"
        anchor_file = tmp_path / "anchor.txt"
        anchor_file.write_text("2099-01-01T00:00:00+00:00", encoding="utf-8")
        monkeypatch.setattr(lic, "_license_file_path", lambda: lic_file)
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: anchor_file)

        data = lic._get_license_data()
        assert not data["first_launch_at"].startswith("2099")
        # 锚点文件已被回写为钳制值
        persisted_anchor = anchor_file.read_text(encoding="utf-8").strip()
        assert not persisted_anchor.startswith("2099")

        # 模拟 10 天后（将回写后的锚点前移 10 天），剩余天数应递减为 20
        ten_days_ago = (datetime.now(UTC) - timedelta(days=10)).isoformat()
        anchor_file.write_text(ten_days_ago, encoding="utf-8")
        assert lic.days_remaining() == 20

    def test_non_utf8_anchor_does_not_block_check_license(self, tmp_path, monkeypatch):
        """非 UTF-8 锚点文件被优雅忽略，不锁死起草。"""
        from trade import license as lic

        lic_file = tmp_path / "license.json"
        anchor_file = tmp_path / "anchor.txt"
        anchor_file.write_bytes(b"\xff\xfe\x00invalid-anchor")
        monkeypatch.setattr(lic, "_license_file_path", lambda: lic_file)
        monkeypatch.setattr(lic, "_trial_anchor_path", lambda: anchor_file)

        assert lic._read_trial_anchor() is None
        ok, _msg = lic.check_license()
        assert ok is True


class TestRecheckTask5WarmCacheReservation:
    """任务 5：暖缓存预留式计数（并发不超限、异常文件不无限重试）。"""

    def test_concurrent_warm_cache_never_exceeds_daily_limit(self, tmp_path, monkeypatch):
        """上限 2、6 线程并发调用，严格只预热 2 个文件。"""
        from trade import database, doc_cache, doc_extract

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()
        monkeypatch.setattr(doc_cache, "cache_enabled", lambda: True)
        monkeypatch.setattr(doc_extract, "resolve_extraction_model", lambda: ("deepseek", "m", "deepseek:m"))
        monkeypatch.setattr(doc_extract, "_is_daily_budget_exceeded", lambda _cid: False)
        monkeypatch.setenv("TRADE_WARM_DAILY_LIMIT", "2")
        doc_extract._WARM_DAILY_COUNTS.clear()
        doc_extract._WARM_INFLIGHT.clear()

        extract_calls = 0
        call_lock = threading.Lock()

        async def _slow_extract(path, *, company_id=0):
            nonlocal extract_calls
            time.sleep(0.05)
            with call_lock:
                extract_calls += 1
            return doc_extract.ExtractionResult(
                status=doc_cache.STATUS_COMPLETE,
                doc_kind=doc_cache.KIND_INFO,
                summary="ok",
                facts=[],
            )

        monkeypatch.setattr(doc_extract, "extract_document", _slow_extract)

        files = []
        for i in range(6):
            p = tmp_path / f"f{i}.txt"
            p.write_text(f"unique-{i}", encoding="utf-8")
            files.append(p)

        results: list[int] = []

        def _worker(file_path):
            results.append(doc_extract.warm_cache([file_path], tenant_id=301, limit=5))

        threads = [threading.Thread(target=_worker, args=(f,)) for f in files]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert sum(results) == 2
        assert extract_calls == 2

    def test_failing_file_counts_against_quota_and_stops_after_max_attempts(self, tmp_path, monkeypatch):
        """异常文件计入当日额度且落库 failed，超过 MAX_CACHE_ATTEMPTS 不再无限重试。"""
        from trade import database, doc_cache, doc_extract

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()
        monkeypatch.setattr(doc_cache, "cache_enabled", lambda: True)
        monkeypatch.setattr(doc_extract, "resolve_extraction_model", lambda: ("deepseek", "m", "deepseek:m"))
        monkeypatch.setattr(doc_extract, "_is_daily_budget_exceeded", lambda _cid: False)
        monkeypatch.setenv("TRADE_WARM_DAILY_LIMIT", "20")
        doc_extract._WARM_DAILY_COUNTS.clear()
        doc_extract._WARM_INFLIGHT.clear()

        attempts_seen = 0

        async def _boom(_path, *, company_id=0):
            nonlocal attempts_seen
            attempts_seen += 1
            raise RuntimeError("boom")

        monkeypatch.setattr(doc_extract, "extract_document", _boom)

        bad_file = tmp_path / "bad.txt"
        bad_file.write_text("bad-content", encoding="utf-8")

        for _ in range(doc_extract.MAX_CACHE_ATTEMPTS + 3):
            doc_extract.warm_cache([bad_file], tenant_id=302, limit=5)

        assert attempts_seen == doc_extract.MAX_CACHE_ATTEMPTS


class TestRecheckTask6CronPostHookWiring:
    """任务 6：经插件 transform_tool_result hook 模拟宿主 dispatch 过滤 cron list 返回体。"""

    def test_plugin_transform_tool_result_filters_cross_company_cron_list_via_host_dispatch(
        self, tmp_path, monkeypatch
    ):
        """模拟真实 Hermes 宿主 dispatch：post_tool_call 忽略返回值，transform_tool_result 替换字符串。"""
        from trade import cron_binding as cb
        from trade import database
        from trade.hermes_chat_memory_plugin import register

        db_path = tmp_path / "trade.db"
        monkeypatch.setattr(database, "_get_db_path", lambda: db_path)
        database.init_db()
        conn = database.get_connection()
        try:
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (1, 'Co1', 'co1', 1)")
            conn.execute("INSERT INTO companies (id, name, slug, is_active) VALUES (2, 'Co2', 'co2', 1)")
            conn.commit()
        finally:
            conn.close()

        cb.bind_job("job-1", 1)
        cb.bind_job("job-2", 2)

        hooks: dict[str, list] = {}

        class _FakeCtx:
            def register_tool(self, **_kw):
                pass

            def register_hook(self, event, fn):
                hooks.setdefault(event, []).append(fn)

        register(_FakeCtx())

        def _host_dispatch(tool_name: str, args: dict, raw_result: str) -> str:
            """模拟 Hermes tools/calls.py 宿主分发：post_tool_call 丢弃返回值，transform 取首个字符串。"""
            for fn in hooks.get("post_tool_call") or []:
                fn(tool_name=tool_name, args=args, result=raw_result)
            final = raw_result
            for fn in hooks.get("transform_tool_result") or []:
                replaced = fn(tool_name=tool_name, args=args, result=final)
                if isinstance(replaced, str):
                    final = replaced
                    break
            return final

        assert cb.on_transform_tool_result in (hooks.get("transform_tool_result") or [])

        raw_str = json.dumps({"jobs": [{"id": "job-1", "name": "A"}, {"id": "job-2", "name": "B"}]})

        # 绑定公司 1：经宿主 dispatch 后，送入模型的 JSON 字符串不含他司 job-2
        monkeypatch.setattr(cb, "_current_company_id", lambda: 1)
        model_bound = _host_dispatch("cronjob_manage", {"action": "list"}, raw_str)
        assert [j["id"] for j in json.loads(model_bound)["jobs"]] == ["job-1"]

        # cid is None（Gateway 独立执行）：原样放行
        monkeypatch.setattr(cb, "_current_company_id", lambda: None)
        unbound_out = _host_dispatch("cronjob_manage", {"action": "list"}, raw_str)
        assert [j["id"] for j in json.loads(unbound_out)["jobs"]] == ["job-1", "job-2"]
