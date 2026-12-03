"""W1 搜客方法论：买家角色收敛 + 硬过滤规则与 3 条模拟查询验收测试。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trade.osint.domain_class import classify_urls_batch  # noqa: E402
from trade.skill_registry import get_skill_by_name  # noqa: E402

_BUYER_ROLES_ZH = ("进口商", "分销商", "批发商", "零售商", "私牌品牌", "采购负责人")
_BUYER_ROLES_EN = ("importer", "distributor", "wholesaler", "retailer", "private label brand", "procurement manager")
_FILTER_CATEGORIES = ("目录站", "聚合站", "市场研究/报告站", "媒体", "招聘页", "帖子页", "同行供应商")


def _load_skill(name: str) -> tuple[str, str]:
    raw = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", raw, re.S)
    assert m, f"{name}/SKILL.md 缺少 frontmatter"
    fm = yaml.safe_load(m.group(1)) or {}
    return fm.get("injection_prompt") or "", m.group(2)


def test_china_leads_three_places_and_reference_cover_w1():
    """b2b-china-leads 三处同步提示词与参考文件必须完整覆盖 W1 三项规则。"""
    inj, body = _load_skill("b2b-china-leads")
    reg = (get_skill_by_name("b2b-china-leads") or {}).get("augment_prompt") or ""
    ref = (ROOT / "skills" / "b2b-china-leads" / "references" / "buyer_roles_and_filter.md").read_text(
        encoding="utf-8"
    )

    for label, text in (("injection_prompt", inj), ("body", body), ("registry", reg), ("ref", ref)):
        for role in _BUYER_ROLES_ZH:
            assert role in text, f"b2b-china-leads {label} 缺少买家角色 {role!r}"
        for cat in _FILTER_CATEGORIES:
            assert cat in text, f"b2b-china-leads {label} 缺少硬过滤类别 {cat!r}"
        assert "不静默吞" in text, f"b2b-china-leads {label} 缺少「不静默吞」约束"
        assert "5 组" in text, f"b2b-china-leads {label} 缺少扩展上限「5 组」"
        assert "4" in text, f"b2b-china-leads {label} 缺少阈值「4」"

    for en_role in _BUYER_ROLES_EN:
        assert en_role in ref, f"b2b-china-leads ref 缺少英文买家角色 {en_role!r}"


def test_osint_skill_and_reference_cover_w1():
    """b2b-osint 注入、正文与参考文件必须完整覆盖 W1 三项规则。"""
    inj, body = _load_skill("b2b-osint")
    ref = (ROOT / "skills" / "b2b-osint" / "references" / "buyer_roles_and_filter.md").read_text(
        encoding="utf-8"
    )

    for label, text in (("injection_prompt", inj), ("body", body), ("ref", ref)):
        for role in _BUYER_ROLES_ZH:
            assert role in text, f"b2b-osint {label} 缺少买家角色 {role!r}"
        for cat in _FILTER_CATEGORIES:
            assert cat in text, f"b2b-osint {label} 缺少硬过滤类别 {cat!r}"
        assert "不静默吞" in text, f"b2b-osint {label} 缺少「不静默吞」约束"
        assert "5 组" in text, f"b2b-osint {label} 缺少扩展上限「5 组」"

    for en_role in _BUYER_ROLES_EN:
        assert en_role in ref, f"b2b-osint ref 缺少英文买家角色 {en_role!r}"


def _filter_and_expand(queries_results: list[list[dict[str, str]]], *, threshold: int = 4, max_groups: int = 5):
    """按 W1 口径执行硬过滤 + 去重 + 扩展判断（仅作验收逻辑验证）。"""
    seen_hosts: set[str] = set()
    accepted: list[str] = []
    rejected: list[tuple[str, str]] = []
    groups_run = 0

    for batch in queries_results[:max_groups]:
        groups_run += 1
        urls = [item["url"] for item in batch]
        classified = classify_urls_batch(urls, purpose="customer")
        by_url = {c["url"]: c for c in classified["items"]}

        for item in batch:
            url = item["url"]
            if item.get("is_peer_supplier"):
                rejected.append((url, "同行供应商"))
                continue
            cls = by_url[url]
            cat = cls["category"]
            if cat in (
                "directory",
                "b2b_marketplace",
                "trade_data",
                "research_press",
                "recruitment_page",
                "social_content",
            ):
                rejected.append((url, cat))
                continue
            host = cls.get("domain") or ""
            if host and host not in seen_hosts:
                seen_hosts.add(host)
                accepted.append(host)
        if len(accepted) >= threshold:
            break

    return accepted, rejected, groups_run


def test_three_queries_filter_and_expansion_acceptance():
    """验收：3 条测试查询（含 1 条故意召回目录站/同行）验证硬过滤可解释且扩展逻辑不超上限。"""
    # 第 1 条查询：故意召回大量目录站、聚合站、研究报告、招聘页、帖子页与同行供应商，仅 1 家有效买家
    q1_directory_heavy = [
        {"url": "https://www.yellowpages.com/search?terms=packaging"},
        {"url": "https://www.dnb.com/business-directory/company.html"},
        {"url": "https://www.alibaba.com/showroom/packaging.html"},
        {"url": "https://www.statista.com/topics/packaging-market"},
        {"url": "https://www.indeed.com/q-packaging-buyer-jobs.html"},
        {"url": "https://www.linkedin.com/posts/someone-packaging-123"},
        {"url": "https://www.peer-factory-example.com/oem", "is_peer_supplier": True},
        {"url": "https://www.buyer-alpha.com/about"},
    ]
    # 第 2 条查询（换备用买家角色词 distributor）：召回 2 家新买家（累计 3 < 4，继续扩展）
    q2_distributor = [
        {"url": "https://www.buyer-alpha.com/contact"},  # 与第 1 条同域名去重
        {"url": "https://www.buyer-beta.com/"},
        {"url": "https://www.buyer-gamma.com/products"},
    ]
    # 第 3 条查询（换备用买家角色词 wholesaler）：召回 2 家新买家（累计 5 >= 4，停止扩展）
    q3_wholesaler = [
        {"url": "https://www.buyer-delta.com/"},
        {"url": "https://www.buyer-epsilon.com/"},
    ]
    q4_extra = [{"url": "https://www.buyer-zeta.com/"}]

    accepted, rejected, groups_run = _filter_and_expand(
        [q1_directory_heavy, q2_distributor, q3_wholesaler, q4_extra]
    )

    assert groups_run == 3, "第 1 组过滤后仅 1 家（不能拿被剔除结果充数），应继续跑满第 3 组达 5 家后停止"
    assert accepted == [
        "www.buyer-alpha.com",
        "www.buyer-beta.com",
        "www.buyer-gamma.com",
        "www.buyer-delta.com",
        "www.buyer-epsilon.com",
    ]
    rejected_urls = {u for u, _ in rejected}
    assert "https://www.yellowpages.com/search?terms=packaging" in rejected_urls
    assert "https://www.dnb.com/business-directory/company.html" in rejected_urls
    assert "https://www.peer-factory-example.com/oem" in rejected_urls
    assert all(len(reason) > 0 for _, reason in rejected)

    # 极端场景：全都不达标时，最多跑 5 组即止
    sparse = [[{"url": f"https://www.yellowpages.com/p/{i}"}] for i in range(8)]
    acc2, rej2, groups2 = _filter_and_expand(sparse)
    assert acc2 == []
    assert len(rej2) == 5
    assert groups2 == 5
