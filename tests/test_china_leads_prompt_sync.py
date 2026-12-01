"""W5：b2b-china-leads 三处提示词同步、产业带外置、删掉月销量估算与竞品存档建议。"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trade.skill_registry import get_skill_by_name  # noqa: E402


def _load_three_china_leads_texts() -> tuple[str, str, str]:
    skill_md = (ROOT / "skills" / "b2b-china-leads" / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", skill_md, re.S)
    assert m, "SKILL.md 缺少 frontmatter"
    fm = yaml.safe_load(m.group(1)) or {}
    injection = fm.get("injection_prompt") or ""
    body = m.group(2)
    reg = (get_skill_by_name("b2b-china-leads") or {}).get("augment_prompt") or ""
    assert injection and body and reg
    return injection, body, reg


def test_three_prompts_contain_required_tokens():
    """三处提示词必须包含 W5 规定的关键工具与边界词。"""
    required = (
        "classify_urls",
        "supplier_candidate_save",
        "possible_duplicates",
        "≤ 3",
        "≤ 10",
        "未检索到",
    )
    for idx, text in enumerate(_load_three_china_leads_texts()):
        for token in required:
            assert token in text, f"第 {idx + 1} 处提示词缺少 {token!r}"


def test_three_prompts_exclude_forbidden_phrases():
    """三处提示词不得再出现竞品存档与不可执行承诺。"""
    forbidden = (
        "competitors.md",
        "反查同码出口商",
        "最接近付费竞品数据",
        "每月复查竞品",
    )
    for idx, text in enumerate(_load_three_china_leads_texts()):
        for token in forbidden:
            assert token not in text, f"第 {idx + 1} 处提示词仍含禁用词 {token!r}"


def test_industry_clusters_externalized_and_not_hardcoded_in_prompts():
    """产业带从 references/industry_clusters.toml 读取，且地名不出现在 injection_prompt 与 registry。"""
    toml_path = ROOT / "skills" / "b2b-china-leads" / "references" / "industry_clusters.toml"
    data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    clusters = data.get("clusters") or []
    assert len(clusters) >= 1

    # 从配置动态提取地名，测试代码本身不写死任何地名
    locations: list[str] = []
    for row in clusters:
        for loc in row.get("locations") or []:
            clean = re.sub(r"（.*?）", "", str(loc)).strip()
            for part in clean.split("/"):
                part = part.strip()
                if len(part) >= 2:
                    locations.append(part)

    assert locations
    injection, _body, reg = _load_three_china_leads_texts()
    for loc in locations:
        assert loc not in injection, f"injection_prompt 不应硬编码产业带地名 {loc!r}"
        assert loc not in reg, f"registry augment_prompt 不应硬编码产业带地名 {loc!r}"


def test_industry_cluster_table_is_not_described_as_overridable():
    """产业带表是内置参考，三处说明不得再写用户文件可覆盖。"""
    rels = (
        "skills/b2b-china-leads/SKILL.md",
        "skills/b2b-china-leads/references/industry_clusters.toml",
        "skills/b2b-china-leads/references/qa_pairs.md",
    )
    for rel in rels:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "~/.trade/industry_clusters" not in text, f"{rel} 仍指向用户覆盖文件"
        assert "可被" not in text, f"{rel} 仍说产业带表可被覆盖"
        assert "内置参考表" in text, f"{rel} 应写明这是内置参考表"


def test_market_analysis_removed_monthly_sales_estimation():
    """b2b-market-analysis 不再包含「月销量估算」与「SimilarWeb」反推。"""
    for rel in (
        "skills/b2b-market-analysis/SKILL.md",
        "skills/b2b-market-analysis/references/qa_pairs.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "月销量估算" not in text, f"{rel} 仍含「月销量估算」"
        assert "SimilarWeb" not in text, f"{rel} 仍含「SimilarWeb」"
