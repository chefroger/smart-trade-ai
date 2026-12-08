"""P2-3 安装目录与旧数据就地认回（方式 A）完整验收测试。

覆盖工单全部 6 项业务验收场景（含客户、订单、聊天记忆、license 状态条数对照）
以及安装器/卸载器/终端安装脚本静态一致性核查。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from trade.post_install import win_setup

# ==== 辅助：在指定数据根种真实业务数据并返回条数快照 ====


def _seed_real_trade_data(root: Path, monkeypatch) -> dict:
    """在指定目录写入真实的客户、订单、聊天记忆、公司目录与 license.json，返回条数快照。"""
    import trade.chat_memory as cm_mod
    import trade.company as co_mod
    import trade.customer as cust_mod
    import trade.database as db_mod
    import trade.license as lic_mod
    import trade.order as order_mod

    (root / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TRADE_HOME", str(root))
    monkeypatch.setattr(lic_mod, "_LICENSE_FILE", None)
    db_mod.init_db()

    def _setup(name, slug, suggested_name=""):
        wd = root / slug
        wd.mkdir(parents=True, exist_ok=True)
        return wd, True

    monkeypatch.setattr(co_mod, "_setup_work_directory", _setup)

    company = co_mod.create(name="Legacy Export Co.", slug="legacy-co")
    cid = company["id"]
    c1 = cust_mod.create(name="Alpha Buyers LLC", contact="Alice", note="VIP", company_id=cid)
    c2 = cust_mod.create(name="Beta Lighting GmbH", contact="Bob", note="EU", company_id=cid)
    order_mod.create(
        customer_id=c1["id"], product_name="LED Panel", company_id=cid,
        order_no="PO-1001", total_amount=12000.0, currency="USD", status="已下单",
    )
    order_mod.create(
        customer_id=c2["id"], product_name="Flood Light", company_id=cid,
        order_no="PO-1002", total_amount=8500.0, currency="EUR", status="已完成",
    )
    cm_mod.save(
        company_id=cid,
        query="Alpha Buyers 最近报价多少？",
        response="最近报价 12000 USD。",
        customer_id=c1["id"],
    )
    cm_mod.save(
        company_id=cid,
        query="Beta Lighting 交期确认了吗？",
        response="已完成出货。",
        customer_id=c2["id"],
    )

    # 写入真实 license.json（试用起点）
    lic_path = root / "data" / "license.json"
    lic_path.parent.mkdir(parents=True, exist_ok=True)
    lic_path.write_text(
        json.dumps({"first_launch_at": "2026-12-01T00:00:00+00:00"}, ensure_ascii=False),
        encoding="utf-8",
    )

    return _snapshot_counts(root, cid, monkeypatch)


def _snapshot_counts(root: Path, company_id: int, monkeypatch) -> dict:
    """读取指定数据根里的客户数、订单数、聊天记忆数与 license 状态。"""
    import trade.customer as cust_mod
    import trade.database as db_mod
    import trade.license as lic_mod
    import trade.order as order_mod

    monkeypatch.setenv("TRADE_HOME", str(root))
    monkeypatch.setattr(lic_mod, "_LICENSE_FILE", None)

    customers = cust_mod.list_by_company(company_id)
    orders = order_mod.list_by_company(company_id)
    conn = db_mod.get_connection()
    try:
        mem_count = conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE company_id = ?", (company_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    lic_path = lic_mod._license_file_path()
    lic_data = json.loads(lic_path.read_text(encoding="utf-8")) if lic_path.is_file() else {}
    return {
        "company_id": company_id,
        "customers": len(customers),
        "orders": len(orders),
        "chat_memories": mem_count,
        "license_first_launch": lic_data.get("first_launch_at", ""),
    }


# ==== 验收 1–3：覆盖安装 / 终端转 exe / 卸载保留数据后重装 ====


def test_acceptance_1_2_3_overlay_terminal_and_reinstall_preserve_all_data(tmp_path, monkeypatch):
    """验收 1/2/3：数据落在 %LOCALAPPDATA%\\trade，程序目录变化/卸载保留重装后数据条数完全一致。"""
    local_trade = tmp_path / "LocalAppData" / "trade"
    legacy_dot = tmp_path / "UserProfile" / ".trade"
    before = _seed_real_trade_data(local_trade, monkeypatch)
    assert before["customers"] == 2
    assert before["orders"] == 2
    assert before["chat_memories"] == 2
    assert before["license_first_launch"] == "2026-12-01T00:00:00+00:00"

    # 清除显式 TRADE_HOME，模拟新版 exe / 终端转 exe / 卸载保留数据后重装首次启动
    monkeypatch.delenv("TRADE_HOME", raising=False)
    adopted = win_setup.resolve_and_adopt_trade_home(
        apply_env=True,
        default_root=local_trade,
        legacy_candidates=[legacy_dot],
    )
    assert adopted == local_trade
    after = _snapshot_counts(adopted, before["company_id"], monkeypatch)
    assert after == before


# ==== 验收 4：旧数据只在 %USERPROFILE%\.trade → 就地认回 + 重启后仍在 ====


def test_acceptance_4_legacy_only_adopted_in_place_and_persists_across_restart(tmp_path, monkeypatch):
    """验收 4：当前默认根无数据、旧根有数据 → 就地认回不搬文件，写 pointer，重启后仍认回。"""
    local_trade = tmp_path / "LocalAppData" / "trade"
    legacy_dot = tmp_path / "UserProfile" / ".trade"
    before = _seed_real_trade_data(legacy_dot, monkeypatch)

    # 模拟第 1 次启动（未设 TRADE_HOME）
    monkeypatch.delenv("TRADE_HOME", raising=False)
    adopted_1 = win_setup.resolve_and_adopt_trade_home(
        apply_env=True,
        default_root=local_trade,
        legacy_candidates=[legacy_dot],
    )
    assert adopted_1 == legacy_dot
    assert os.environ.get("TRADE_HOME") == str(legacy_dot)
    # 确认没有搬迁文件：新根下没有 trade.db，只有 pointer 文件
    assert not (local_trade / "data" / "trade.db").exists()
    pointer = local_trade / win_setup.DATA_ROOT_POINTER_NAME
    assert pointer.is_file()
    assert pointer.read_text(encoding="utf-8").strip() == str(legacy_dot)
    assert _snapshot_counts(adopted_1, before["company_id"], monkeypatch) == before

    # 模拟重启：清空进程内 TRADE_HOME，再调一次，应经 pointer 仍认回旧根
    monkeypatch.delenv("TRADE_HOME", raising=False)
    adopted_2 = win_setup.resolve_and_adopt_trade_home(
        apply_env=True,
        default_root=local_trade,
        legacy_candidates=[legacy_dot],
    )
    assert adopted_2 == legacy_dot
    assert _snapshot_counts(adopted_2, before["company_id"], monkeypatch) == before

    # 模拟 pointer 文件损坏（乱码字节）：程序自动重探旧候选，照常认回不崩溃
    pointer.write_bytes(b"\xff\xfe\x00invalid-utf8")
    monkeypatch.delenv("TRADE_HOME", raising=False)
    adopted_3 = win_setup.resolve_and_adopt_trade_home(
        apply_env=True,
        default_root=local_trade,
        legacy_candidates=[legacy_dot],
    )
    assert adopted_3 == legacy_dot


# ==== 验收 5：当前根与旧根都有数据 → 优先当前根、不合并、写日志 ====


def test_acceptance_5_both_roots_have_data_prefers_current_logs_warning_no_merge(
    tmp_path, monkeypatch, caplog
):
    """验收 5：两处都有数据时优先当前根，不自动合并，写 warning 日志。"""
    local_trade = tmp_path / "LocalAppData" / "trade"
    legacy_dot = tmp_path / "UserProfile" / ".trade"
    curr_counts = _seed_real_trade_data(local_trade, monkeypatch)
    # 在旧根放一份独立数据（含不同公司目录）
    (legacy_dot / "data").mkdir(parents=True, exist_ok=True)
    (legacy_dot / "data" / "license.json").write_text('{"first_launch_at":"2025-01-01"}', encoding="utf-8")
    (legacy_dot / "old-company-only").mkdir(parents=True, exist_ok=True)

    monkeypatch.delenv("TRADE_HOME", raising=False)
    with caplog.at_level(logging.WARNING, logger="trade.post_install.win_setup"):
        adopted = win_setup.resolve_and_adopt_trade_home(
            apply_env=True,
            default_root=local_trade,
            legacy_candidates=[legacy_dot],
        )

    assert adopted == local_trade
    # 确认没有把旧公司目录合并到当前根
    assert not (local_trade / "old-company-only").exists()
    assert any("不自动合并" in rec.message for rec in caplog.records)
    assert _snapshot_counts(adopted, curr_counts["company_id"], monkeypatch) == curr_counts


# ==== 验收 6：探测失败模拟（候选目录不可读/抛异常）→ fail-open 照常启动 ====


def test_acceptance_6_probe_failure_is_fail_open(tmp_path, monkeypatch, caplog):
    """验收 6：候选目录读取抛 PermissionError/OSError 时 fail-open，程序照常启动。"""
    local_trade = tmp_path / "LocalAppData" / "trade"
    broken_cand = tmp_path / "BrokenLegacy"
    broken_cand.mkdir(parents=True, exist_ok=True)

    orig_iterdir = Path.iterdir

    def _boom_iterdir(self):
        if self == broken_cand:
            raise PermissionError("simulated access denied")
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _boom_iterdir)
    monkeypatch.delenv("TRADE_HOME", raising=False)

    with caplog.at_level(logging.WARNING, logger="trade.post_install.win_setup"):
        adopted = win_setup.resolve_and_adopt_trade_home(
            apply_env=True,
            default_root=local_trade,
            legacy_candidates=[broken_cand],
        )

    assert adopted == local_trade
    assert any("探测数据目录失败" in rec.message for rec in caplog.records)


# ==== 判定边界 + 安装器/脚本一致性核查 ====


def test_has_trade_data_recognizes_company_slug_ignores_system_dirs(tmp_path):
    """系统保留子目录（app/backups/logs）不算旧数据，公司目录 {slug}/ 算旧数据。"""
    root = tmp_path / "trade"
    (root / "app").mkdir(parents=True)
    (root / "backups").mkdir(parents=True)
    (root / "logs").mkdir(parents=True)
    assert win_setup.has_trade_data(root) is False

    (root / "acme-corp").mkdir(parents=True)
    assert win_setup.has_trade_data(root) is True


def test_installer_and_ps1_rules_consistent():
    """核查 Inno Setup 卸载器清理整根 %LOCALAPPDATA%\\trade 且保留 UsePreviousAppDir=yes；install-core.ps1 一致。"""
    repo = Path(__file__).resolve().parent.parent
    iss = (repo / "installer" / "smart-trade-ai.iss").read_text(encoding="utf-8")
    assert "UsePreviousAppDir=yes" in iss
    assert "DisableDirPage=yes" in iss
    assert "AddBackslash(LocalAppDataDir) + 'trade';" in iss
    assert "AddBackslash(LocalAppDataDir) + 'trade\\data'" not in iss
    assert "MB_DEFBUTTON2" in iss

    ps1_core = (repo / "scripts" / "install-core.ps1").read_text(encoding="utf-8")
    assert '$TradeHome = if ($env:TRADE_HOME) { $env:TRADE_HOME } else { "$env:LOCALAPPDATA\\trade" }' in ps1_core
    assert "setx " not in ps1_core.lower()
