"""
终审工单 P2 验收测试：双重角色大买家域名（无路径官网不跳过、清单移入 platform_domains.toml 支持覆盖）。

所有网络调用均使用桩函数，测试用目标除内置清单覆盖外其余为虚构域名。
"""

from __future__ import annotations

import asyncio

import pytest

from trade.osint import domain_class as dc_mod
from trade.osint import orchestrator as orch


def _stub_osint_network(monkeypatch):
    """桩住所有外部网络调用，记录 WHOIS 是否实际执行。"""
    called: list[str] = []

    def _fake_whois(dom: str):
        called.append(dom)
        return {"domain": dom, "registered": True, "days_old": 4000, "age_category": "old"}

    monkeypatch.setattr(orch, "domain_whois", _fake_whois)
    monkeypatch.setattr(
        orch.email_intel,
        "email_background_check",
        lambda _t: {"checked_count": 1, "found_count": 0, "results": []},
    )
    monkeypatch.setattr(
        orch,
        "verify_corporate_email",
        lambda _t: {"is_corporate": True, "is_personal": False, "mx_found": True, "risk_flags": []},
    )
    monkeypatch.setattr(orch, "sources_enabled", lambda: False)
    return called


@pytest.mark.parametrize(
    "target,expect_whois",
    [
        # 双重角色域名：邮箱、裸域名、无路径首页（含尾斜杠/query/fragment）均应跑 WHOIS
        ("buyer@walmart.com", True),
        ("walmart.com", True),
        ("https://www.walmart.com", True),
        ("https://www.walmart.com/", True),
        ("https://www.walmart.com/?ref=nav#top", True),
        ("http://amazon.com", True),
        ("https://www.amazon.de/", True),
        ("https://www.ebay.com", True),
        ("etsy.com", True),
        # 双重角色域名带店铺/商品路径：仍按平台跳过
        ("https://www.walmart.com/ip/123456", False),
        ("https://www.amazon.com/stores/FictionalBrand/page/ABC", False),
        ("walmart.com/store/123", False),
        # 纯 B2B 撮合平台与免费邮箱：仍跳过
        ("alibaba.com", False),
        ("https://abc.en.alibaba.com/", False),
        ("user@gmail.com", False),
        # 普通虚构企业官网：正常跑 WHOIS
        ("https://fictional-buyer.example-corp.org/", True),
    ],
)
def test_dual_role_buyer_matrix(target: str, expect_whois: bool, monkeypatch):
    """覆盖 16 种目标形态：无路径官网首页不跳过、带路径店铺页跳过、报告无误标平台提示。"""
    called = _stub_osint_network(monkeypatch)
    rep = asyncio.run(
        orch.osint_full_check(
            target,
            include_tech_stack=False,
            include_sanctions=False,
            include_linkedin=False,
        )
    )
    assert bool(called) is expect_whois, f"target={target!r} called={called}"
    if expect_whois:
        assert "platform_domain_notice" not in rep
        assert rep["layers"]["domain_intel"].get("registered") is True
    else:
        assert rep["layers"]["domain_intel"].get("status") == "not_applicable"


def test_dual_role_user_override_add_and_remove(tmp_path, monkeypatch):
    """用户覆盖文件支持 [remove] 移除与 [add] 新增 dual_role_buyer。"""
    override = tmp_path / "platform_domains.toml"
    override.write_text(
        '[add]\n'
        'b2b_marketplace = ["fictional-mega-retail.org"]\n'
        'dual_role_buyer = ["fictional-mega-retail.org"]\n'
        '[remove]\n'
        'dual_role_buyer = ["etsy.com"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("TRADE_PLATFORM_DOMAINS_FILE", str(override))
    called = _stub_osint_network(monkeypatch)

    # etsy.com 被移除后恢复按平台跳过
    rep_etsy = asyncio.run(
        orch.osint_full_check("etsy.com", include_tech_stack=False, include_sanctions=False, include_linkedin=False)
    )
    assert called == []
    assert rep_etsy["layers"]["domain_intel"].get("status") == "not_applicable"

    # 新增的虚构域名无路径官网不跳过
    rep_custom = asyncio.run(
        orch.osint_full_check(
            "https://fictional-mega-retail.org/",
            include_tech_stack=False,
            include_sanctions=False,
            include_linkedin=False,
        )
    )
    assert called == ["fictional-mega-retail.org"]
    assert rep_custom["layers"]["domain_intel"].get("registered") is True


def test_dual_role_corrupt_toml_falls_back_to_builtin(tmp_path):
    """内置 toml 损坏时仍自动回退 _FALLBACK_DOMAINS，不抛异常。"""
    bad = tmp_path / "broken.toml"
    bad.write_text("{{{not valid toml", encoding="utf-8")
    assert dc_mod.is_dual_role_domain("www.walmart.com", builtin_path=bad) is True
    assert dc_mod.is_dual_role_domain("alibaba.com", builtin_path=bad) is False


def test_retry_single_source_consistent_with_full_check(monkeypatch):
    """retry_single_source 与 osint_full_check 对无路径大买家 URL 判定完全一致。"""
    called = _stub_osint_network(monkeypatch)
    res = asyncio.run(orch.retry_single_source("https://www.walmart.com/", "domain_intel"))
    assert res.get("registered") is True
    assert called == ["walmart.com"]
