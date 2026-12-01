"""W6：候选入库自动离线制裁与 UFLPA 筛查（只警告、永不拦截、范围守卫）。"""

from __future__ import annotations

import json
import socket
import sys
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trade import agent_context
from trade import company as company_mod
from trade import database as db_mod
from trade import license as license_mod
from trade import supplier as supplier_mod
from trade.api import deps as deps_mod
from trade.api import router as trade_router
from trade.hermes_chat_memory_plugin import tools as plugin_tools
from trade.osint.sanctions import store as sanctions_store
from trade.osint.sanctions.sources import SOURCES, ParsedList, Source


@pytest.fixture
def env(monkeypatch, tmp_path):
    trade_home = tmp_path / "trade_home"
    trade_home.mkdir(parents=True, exist_ok=True)
    db_path = trade_home / "data" / "trade.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    sanctions_path = trade_home / "data" / "sanctions.db"

    monkeypatch.setenv("TRADE_HOME", str(trade_home))
    monkeypatch.setattr(db_mod, "_get_db_path", lambda: db_path)
    monkeypatch.setattr(sanctions_store, "db_path", lambda: sanctions_path)
    monkeypatch.setattr(company_mod.crud, "TRADE_HOME", trade_home)
    monkeypatch.setattr(license_mod, "license_state", lambda: ("active", ""))

    def _fake_work_dir(name, slug, suggested_name=""):
        wd = tmp_path / "work" / (slug or "co")
        wd.mkdir(parents=True, exist_ok=True)
        return wd, True

    monkeypatch.setattr(company_mod.workdir, "_setup_work_directory", _fake_work_dir)
    monkeypatch.setattr(company_mod.crud, "_setup_work_directory", _fake_work_dir, raising=False)
    db_mod.init_db()

    co = company_mod.create(name="Screening Test Co", slug="screen-test")

    app = FastAPI()
    app.include_router(trade_router, prefix="/api/trade")
    token = "test-screen-token"
    deps_mod.set_session_token(token)
    client = TestClient(app)

    def _headers(cid: int) -> dict[str, str]:
        return {
            "X-Hermes-Session-Token": token,
            "X-Company-ID": str(cid),
        }

    yield {"co": co, "client": client, "headers": _headers, "sanctions_path": sanctions_path}
    deps_mod._ACTIVE_COMPANY.clear()


def _seed_uflpa_entry(entity_name: str = "Example Forced Labor Co., Ltd.") -> None:
    conn = sanctions_store._connect(write=True)
    try:
        sanctions_store.ensure_writable_db(conn)
        src = Source("UFLPA", "美国 DHS UFLPA 实体清单", "uflpa", ("https://www.dhs.gov/uflpa-entity-list",))
        parsed = ParsedList(
            label=src.label,
            source_url=src.urls[0],
            primary=1,
            aliases=0,
            rows_total=1,
            rows=[(entity_name, "China", "entity")],
        )
        sanctions_store.save_list(conn, src, parsed)
        sanctions_store.rebuild_fts(conn)
        conn.commit()
    finally:
        conn.close()


def _seed_ready_lists(names: set[str] | None = None, entity: str = "Unrelated Healthy Entity Ltd.") -> None:
    """把指定名单灌成「有条目且未过期」。names 为空则灌全部。"""
    conn = sanctions_store._connect(write=True)
    try:
        sanctions_store.ensure_writable_db(conn)
        for src in SOURCES:
            if names is not None and src.name not in names:
                continue
            parsed = ParsedList(
                label=src.label,
                source_url=src.urls[0],
                primary=1,
                aliases=0,
                rows_total=1,
                rows=[(entity, "", "entity")],
            )
            sanctions_store.save_list(conn, src, parsed)
        sanctions_store.rebuild_fts(conn)
        conn.commit()
    finally:
        conn.close()


def _save_candidate(cid: int, name: str, name_en: str = "") -> dict:
    payload: dict = {"name": name}
    if name_en:
        payload["name_en"] = name_en
    with agent_context.bind_company(company_id=cid):
        return json.loads(plugin_tools.handle_supplier_candidate_save(payload))


def test_candidate_save_hits_uflpa_warns_without_blocking(env):
    """W6：命中 UFLPA 时候选入库照常成功、状态仍为「候选」、返回人工核对提示。"""
    _seed_uflpa_entry("Example Forced Labor Co., Ltd.")
    cid = env["co"]["id"]

    with agent_context.bind_company(company_id=cid):
        res = json.loads(plugin_tools.handle_supplier_candidate_save({
            "name": "示例纺织科技有限公司",
            "name_en": "Example Forced Labor Co., Ltd.",
        }))

    assert res["created"] is True
    assert res["supplier"]["status"] == "候选"
    assert any(h["list"] == "UFLPA" for h in res["screening"]["hits"])
    assert "人工核对" in res["screening_notice"]


def test_candidate_save_degrades_when_check_sanctions_raises(env, monkeypatch):
    """W6：check_sanctions 抛异常时候选入库照常成功，status='unavailable' 且不出现「通过」。"""
    cid = env["co"]["id"]
    import trade.osint.sanctions as sanctions_pkg

    def _boom(*_a, **_kw):
        raise RuntimeError("sanctions db broken")

    monkeypatch.setattr(sanctions_pkg, "check_sanctions", _boom)

    with agent_context.bind_company(company_id=cid):
        raw = plugin_tools.handle_supplier_candidate_save({"name": "降级测试厂"})

    res = json.loads(raw)
    assert res["created"] is True
    assert res["screening"]["status"] == "unavailable"
    # F1 文案含「或通过官方渠道」，去掉这句固定用语后仍不得把筛查说成「通过」。
    assert "通过" not in raw.replace("或通过官方渠道", "")


def test_manual_create_csv_and_rename_do_not_trigger_screening(env, monkeypatch):
    """W6 范围守卫：手工新建、CSV 导入、改名均不得自动调用 check_sanctions。"""
    cid = env["co"]["id"]
    import trade.osint.sanctions as sanctions_pkg

    calls = []
    monkeypatch.setattr(sanctions_pkg, "check_sanctions", lambda *a, **kw: calls.append(a) or {"hits": [], "risk_level": "none", "coverage": {"lists": {}}})

    # 1. 手工新建 API
    r1 = env["client"].post(
        "/api/trade/suppliers",
        json={"name": "手工建档厂"},
        headers=env["headers"](cid),
    )
    assert r1.status_code == 200
    assert "screening" not in json.loads(r1.json()["extra2"] or "{}")

    # 2. CSV 批量导入
    csv_text = "供应商全称,简称,供应商类型,主营品类,省份,城市,地址,状态,可开专票,开票加点,结算方式,常规交期天,备注,联系人姓名,联系人角色,联系电话,联系微信,联系邮箱,联系QQ,产品名称,规格型号,计量单位,是否自产,质量备注,交期天,MOQ,不含税价,含税价,币种,报价日期,有效期至\nCSV导入厂,,工厂,LED,,,,,,,,,,,,,,,,,,,,,,,,,,,,\n"
    supplier_mod.bulk_import_csv(cid, csv_text)

    # 3. 改名
    sup_id = r1.json()["id"]
    supplier_mod.update_supplier(sup_id, cid, name="手工建档厂（改名）")

    assert len(calls) == 0


def test_screening_is_completely_offline(env, monkeypatch):
    """W6：禁用网络 socket/urllib 与 LLM 时，候选入库与手动重筛仍可离线完成。"""
    _seed_uflpa_entry("Sample Polysilicon Holdings Ltd.")
    cid = env["co"]["id"]

    def _no_net(*_a, **_kw):
        raise AssertionError("禁止联网")

    monkeypatch.setattr(urllib.request, "urlopen", _no_net)
    monkeypatch.setattr(socket, "create_connection", _no_net)

    with agent_context.bind_company(company_id=cid):
        res = json.loads(plugin_tools.handle_supplier_candidate_save({
            "name": "离线测试厂",
            "name_en": "Sample Polysilicon Holdings Ltd.",
        }))
    assert res["created"] is True
    # 只灌了 UFLPA，其余 6 份为空：F1 起这是 partial，不再当成无命中的 ok。
    assert res["screening"]["status"] == "partial"

    r_screen = env["client"].post(
        f"/api/trade/suppliers/{res['supplier_id']}/screen",
        headers=env["headers"](cid),
    )
    assert r_screen.status_code == 200
    assert r_screen.json()["screening"]["status"] == "partial"


def test_edit_supplier_payload_preserves_extra2_screening(env, monkeypatch):
    """W6：编辑弹窗不传 extra2 且同时改名时，extra2.screening 原样保留且不重复筛查。"""
    _seed_uflpa_entry("Example Forced Labor Co., Ltd.")
    cid = env["co"]["id"]

    with agent_context.bind_company(company_id=cid):
        res = json.loads(plugin_tools.handle_supplier_candidate_save({
            "name": "保留筛查测试厂",
            "name_en": "Example Forced Labor Co., Ltd.",
        }))
    sup_id = res["supplier_id"]

    import trade.osint.sanctions as sanctions_pkg

    with patch.object(sanctions_pkg, "check_sanctions", side_effect=AssertionError("改名不应重筛")):
        updated = supplier_mod.update_supplier(sup_id, cid, name="保留筛查测试厂（新名）", short_name="新简称")
    e2 = json.loads(updated["extra2"])
    assert "screening" in e2
    assert any(h["list"] == "UFLPA" for h in e2["screening"]["hits"])


def test_screen_endpoint_blocked_in_trial_mode(env, monkeypatch):
    """W6：试用态下 POST /suppliers/{id}/screen 返回 402。"""
    cid = env["co"]["id"]
    sup = supplier_mod.create_supplier(cid, name="试用拦截测试厂")
    monkeypatch.setattr(license_mod, "license_state", lambda: ("trial", "trial"))

    resp = env["client"].post(
        f"/api/trade/suppliers/{sup['id']}/screen",
        headers=env["headers"](cid),
    )
    assert resp.status_code == 402


def test_screen_all_lists_unavailable_not_reported_as_no_hit(env):
    """F1：名单库为空时不得报无命中，status=unavailable 且列出 7 份名单。"""
    cid = env["co"]["id"]
    res = _save_candidate(cid, "某测试厂", "Test Factory Co., Ltd.")
    scr = res["screening"]
    assert res["created"] is True
    assert res["supplier"]["status"] == "候选"
    assert scr["status"] == "unavailable"
    assert sorted(scr["unavailable_lists"]) == sorted(src.name for src in SOURCES)
    assert len(scr["unavailable_lists"]) == 7
    notice = res["screening_notice"]
    assert "不构成" in notice
    assert "未能完成筛查" in notice
    assert "未发现命中" not in notice
    assert "通过" not in notice.replace("或通过官方渠道", "")
    assert "安全" not in notice


def test_screen_partial_lists_reports_partial(env):
    """F1：只有 UFLPA 不可用时 status=partial，并点名未就绪名单。"""
    ready = {src.name for src in SOURCES if src.name != "UFLPA"}
    _seed_ready_lists(ready)
    cid = env["co"]["id"]
    res = _save_candidate(cid, "部分名单测试厂", "Partial Lists Factory Ltd.")
    scr = res["screening"]
    assert scr["status"] == "partial"
    assert scr["unavailable_lists"] == ["UFLPA"]
    notice = res["screening_notice"]
    assert "UFLPA" in notice
    assert "不构成" in notice
    assert scr["hits"] == []


def test_screen_all_lists_ready_no_hit_omits_notice(env):
    """F1：7 份都可用且无命中时 status=ok，不返回 screening_notice。"""
    _seed_ready_lists()
    cid = env["co"]["id"]
    res = _save_candidate(cid, "名单齐全测试厂", "Fully Covered Factory Ltd.")
    assert res["screening"]["status"] == "ok"
    assert res["screening"]["unavailable_lists"] == []
    assert "screening_notice" not in res


def test_screen_partial_hit_notice_names_unready_lists(env):
    """F1：有命中且部分名单未就绪时，notice 保留人工核对并附上未就绪名单。"""
    ready = {src.name for src in SOURCES if src.name != "UK"}
    _seed_ready_lists(ready, entity="Unrelated Healthy Entity Ltd.")
    _seed_uflpa_entry("Example Forced Labor Co., Ltd.")
    cid = env["co"]["id"]
    res = _save_candidate(cid, "命中且部分名单厂", "Example Forced Labor Co., Ltd.")
    assert res["screening"]["status"] == "partial"
    assert res["screening"]["unavailable_lists"] == ["UK"]
    assert any(h["confirmation"] == "confirmed" for h in res["screening"]["hits"])
    notice = res["screening_notice"]
    assert "人工核对" in notice
    assert "UK" in notice
    assert "未就绪" in notice


def test_candidate_save_returns_notice_when_unavailable(env):
    """F1：候选入库在名单不可用时仍建档，并带回「不构成」提示。"""
    cid = env["co"]["id"]
    res = _save_candidate(cid, "空库提示测试厂")
    assert res["created"] is True
    assert res["screening"]["status"] == "unavailable"
    assert "不构成" in res["screening_notice"]


def test_candidate_saved_even_if_screening_write_fails(env, monkeypatch):
    """F3：筛查写入失败时供应商已入库，不得报「保存候选供应商失败」。"""
    cid = env["co"]["id"]

    def _boom(*_a, **_kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(supplier_mod, "screen_supplier", _boom)
    with agent_context.bind_company(company_id=cid):
        raw = plugin_tools.handle_supplier_candidate_save({"name": "写入失败测试厂"})
    res = json.loads(raw)
    assert "error" not in res
    assert "保存候选供应商失败" not in raw
    assert res["created"] is True
    assert res["supplier_id"]
    assert res["supplier"]["status"] == "候选"
    assert res["screening"]["status"] == "unavailable"
    assert res["screening"]["error"] == "筛查结果未能保存"
    assert res["screening_saved"] is False
    notice = res["screening_notice"]
    assert "已保存" in notice
    assert "重新筛查" in notice
    names = [s["name"] for s in supplier_mod.list_suppliers(cid)]
    assert names.count("写入失败测试厂") == 1


def test_retry_after_screening_failure_reports_already_exists(env, monkeypatch):
    """F3：筛查失败后用同样参数再保存，返回 already_exists，库里仍只有 1 条。"""
    cid = env["co"]["id"]

    def _boom(*_a, **_kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(supplier_mod, "screen_supplier", _boom)
    with agent_context.bind_company(company_id=cid):
        first = json.loads(plugin_tools.handle_supplier_candidate_save({"name": "重试去重测试厂"}))
        second = json.loads(plugin_tools.handle_supplier_candidate_save({"name": "重试去重测试厂"}))
    assert first["created"] is True
    assert first["screening_saved"] is False
    assert second["already_exists"] is True
    assert second["created"] is False
    names = [s["name"] for s in supplier_mod.list_suppliers(cid)]
    assert names.count("重试去重测试厂") == 1


def test_uflpa_nested_alias_candidate_save_confirmed(env):
    """F4：嵌套括号拆出的主名和别名，候选入库都要 confirmed。"""
    from trade.osint.sanctions.sources import parse_source

    fix = Path(__file__).resolve().parent / "fixtures" / "osint" / "sanctions" / "uflpa_sample.html"
    src = Source(
        "UFLPA", "美国 DHS UFLPA 实体清单", "uflpa",
        ("https://www.dhs.gov/uflpa-entity-list",),
    )
    parsed = parse_source(src, [fix.read_bytes()])
    conn = sanctions_store._connect(write=True)
    try:
        sanctions_store.ensure_writable_db(conn)
        sanctions_store.save_list(conn, src, parsed)
        sanctions_store.rebuild_fts(conn)
        conn.commit()
    finally:
        conn.close()

    cid = env["co"]["id"]
    main = "Fictional Silicon Industry (Shanshan) Co., Ltd"
    alias = "Fictional Hesheng Silicon Industry (Shanshan) Co."
    saved = _save_candidate(cid, "虚构硅业测试厂", main)
    assert any(
        hit.get("confirmation") == "confirmed" and hit.get("matched_value") == main
        for hit in saved["screening"]["hits"]
    )
    saved_alias = _save_candidate(cid, "虚构硅业别名厂", alias)
    assert any(hit.get("confirmation") == "confirmed" for hit in saved_alias["screening"]["hits"])


def test_create_supplier_failure_still_reports_save_error(env, monkeypatch):
    """F3：建档本身失败时仍返回「保存候选供应商失败」。"""
    cid = env["co"]["id"]

    def _boom(*_a, **_kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(supplier_mod, "create_supplier", _boom)
    with agent_context.bind_company(company_id=cid):
        raw = plugin_tools.handle_supplier_candidate_save({"name": "建档失败厂"})
    res = json.loads(raw)
    assert "保存候选供应商失败" in res["error"]
    assert supplier_mod.list_suppliers(cid) == []
