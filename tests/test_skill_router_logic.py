"""技能路由的自然语言回归测试。"""

import pytest


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("帮我查一下公司", "b2b-osint"),
        ("帮我查一下邮箱", "b2b-email-intel"),
        ("查一下公司的背景", "b2b-osint"),
        ("帮我写一封冷邮件", "b2b-cold-outreach"),
        ("write an outreach email", "b2b-cold-outreach"),
        ("Check whether this email is real", "b2b-email-intel"),
        ("Analyze this quotation document", "b2b-document"),
        ("Practice replying to a difficult inquiry", "b2b-inquiry-training"),
        ("分析这份报价单", "b2b-document"),
        ("分析一下买家画像", "b2b-buyer-persona"),
        ("设置每日简报", "b2b-daily-automation"),
        ("分析一个市场", "b2b-market-analysis"),
        ("做一个skill", "b2b-skill-generator"),
        ("帮我查客户资料", "b2b-customer-mgmt"),
        ("分析这家公司的市场", "b2b-market-analysis"),
        ("做一个商业提案", "b2b-guarantee-proposal"),
        ("buyer persona", "b2b-buyer-persona"),
        ("LinkedIn", "b2b-linkedin-marketing"),
        ("领英", "b2b-linkedin-marketing"),
        # 个人背调不能被 LinkedIn 营销劫持（2026-11-22 实测：粘贴个人主页 +
        # 「查一下这个人」被判给 b2b-linkedin-marketing，整层机器判定丢失）
        ("https://www.linkedin.com/in/janedoe/ 帮我查一下这个人", "b2b-osint"),
        ("帮我查一下这个人", "b2b-osint"),
        ("帮我查一下 这个人", "b2b-osint"),
        ("这个人是谁", "b2b-osint"),
        # 2026-11-22 审计 P2-4：含糊查人问法也必须进背调（此前仍被 marketing 劫持）
        ("这个 LinkedIn 上的人靠谱吗？", "b2b-osint"),
        ("查一下这个LinkedIn的人", "b2b-osint"),
        ("这个领英上的人可信吗", "b2b-osint"),
        # 营销意图仍然归 marketing
        ("优化我的 LinkedIn profile", "b2b-linkedin-marketing"),
        ("帮我把这个人加好友", "b2b-linkedin-marketing"),
        ("领英怎么发帖子", "b2b-linkedin-marketing"),
        ("客户分析", "b2b-customer-intel"),
        ("客户跟进", "b2b-sales-pipeline"),
        ("市场调研", "b2b-market-analysis"),
        ("竞争对手分析", "b2b-market-analysis"),
        ("展会邀约", "b2b-exhibition"),
        ("follow-up email", "b2b-cold-outreach"),
        ("商业提案", "b2b-guarantee-proposal"),
        ("客户档案", "b2b-customer-mgmt"),
        ("customer profile", "b2b-customer-mgmt"),
        ("产品介绍", "b2b-product-description"),
        ("展会邀请", "b2b-exhibition"),
        ("市场调研", "b2b-market-analysis"),
        ("竞争对手分析", "b2b-market-analysis"),
        ("end to end lead generation", "auto-trade-customer-development"),
        ("自动化客户开发", "auto-trade-customer-development"),
        # 短 ASCII 缩写 + 中文混排（词边界不能按 UNICODE \w）
        ("DA是什么意思", "b2b-trade-compliance"),
        ("LC是什么", "b2b-trade-compliance"),
        ("BL是什么", "b2b-trade-compliance"),
        ("LC payment terms", "b2b-trade-compliance"),
        ("厂里来验", "b2b-trade-ops"),
        ("来验厂", "b2b-trade-ops"),
        # 单公司进口核查（W8 简易方案；2026-10-28 补激活词）
        ("这个公司是否有从中国进口产品", "b2b-customs-data"),
        ("这家公司有没有从中国进口过", "b2b-customs-data"),
        ("他们进口什么产品", "b2b-customs-data"),
        ("能查到它从中国进口了什么吗", "b2b-customs-data"),
        ("这家公司向谁采购", "b2b-customs-data"),
        ("who imports from china", "b2b-customs-data"),
        ("bill of lading for this company", "b2b-customs-data"),
        # 进口关键词优先于通用公司核查（Batch 4A）
        ("查一下这家公司进口了什么", "b2b-customs-data"),
        ("帮我查一下公司进口过什么", "b2b-customs-data"),
        ("查一下这家公司", "b2b-osint"),
        ("查一下这个公司的背景", "b2b-osint"),
    ],
)
def test_natural_language_routes_to_specialized_skill(query, expected):
    """自然语言查询应命中最具体的业务技能，而不是泛技能或无匹配。"""
    from trade.skill_router import match_skill

    result = match_skill(query)

    assert result is not None
    assert result["name"] == expected


def test_supplier_search_not_stolen_by_customs_triggers():
    """补进口类激活词后，找国内供应商仍归 b2b-china-leads。"""
    from trade.skill_router import match_skill

    result = match_skill("帮我找中国供应商")

    assert result is not None
    assert result["name"] == "b2b-china-leads"


def test_specialized_outreach_beats_generic_lead_generation():
    """开发信写作应由专职冷 outreach 技能处理，而非客户开发总技能。"""
    from trade.skill_router import match_skill

    result = match_skill("写一封开发信给德国客户")

    assert result is not None
    assert result["name"] == "b2b-cold-outreach"


def test_alias_name_explicit_call_resolves_to_registered_skill():
    """显式使用注册表 alias 时，应解析到对应的实际 skill。"""
    from trade.skill_router import match_skill

    result = match_skill("用 memory")

    assert result is not None
    assert result["name"] == "chat-memory"


def test_alias_name_explicit_augmentation_uses_registered_skill():
    """通过 alias 显式注入时，也应加载对应 skill 的规则。"""
    from trade.skill_router import augment_query

    result = augment_query("查询上次讨论", skill_name="memory")

    assert "chat-memory" in result
    assert "SKILL AUGMENTATION" in result


def test_blocked_alias_does_not_resolve_to_another_skill():
    """被禁用的 auto-smtp-email alias 不能绕过封禁解析到自动开发流水线。"""
    from trade.skill_router import match_skill

    assert match_skill("用 auto-smtp-email") is None


def test_document_skill_does_not_include_generation_instructions():
    """文档分析 skill 不应包含与其职责冲突的文档生成指令。"""
    from pathlib import Path

    text = Path("skills/b2b-document/SKILL.md").read_text(encoding="utf-8")

    assert "## Document Generation" not in text
    assert "When the user asks you to create a business document" not in text


def test_qa_cache_reloads_when_reference_file_changes(monkeypatch, tmp_path):
    """QA 文件更新后，mtime 缓存不能继续返回旧内容。"""
    import os
    import time

    import trade.skill_router as router

    skill_dir = tmp_path / "skill"
    qa_path = skill_dir / "references" / "qa_pairs.md"
    qa_path.parent.mkdir(parents=True)
    monkeypatch.setattr(router, "_get_skill_dir", lambda _name: skill_dir)
    router._QA_CACHE.clear()

    qa_path.write_text("## Q1: 旧问题？\n**答案**: 旧答案。\n", encoding="utf-8")
    first = router._load_qa_pairs("test-skill")
    assert first[0]["a"] == "旧答案。"

    qa_path.write_text("## Q1: 新问题？\n**答案**: 新答案。\n", encoding="utf-8")
    future = time.time() + 2
    os.utime(qa_path, (future, future))
    second = router._load_qa_pairs("test-skill")

    assert second[0]["a"] == "新答案。"


class TestChinaLeadsRouting:
    """新技能 b2b-china-leads 的路由：该命中的命中，**别抢别人的活**。

    实测踩过三处（都写进断言了）：
    ① 只写「找厂家/找供应商」这类触发词时，"帮我找浙江的五金厂"**匹配不到任何技能**
       —— 中文没有词边界，口语说法和触发词很难字面重合；
    ② 补触发词时加了"工厂"，结果与 b2b-* 的"工厂视频"**双命中（2 > 1）**，
       把"工厂视频怎么拍"抢了过来 —— 去掉"工厂"、只留单字"厂"后与它打平，
       靠列表顺序让原技能胜出；
    ③ v2.0.0 加"找货源/挖竞品"触发词时，裸"OEM"因 **ASCII 词边界命中得 3 分**，
       把"OEM 合同怎么签""写一封 OEM 合作邮件"这类邻近语义全抢过来；
       裸"贴牌"同理（"贴牌生产的合规要求"开头即词边界）。改成复合词
       （"OEM 厂家"/"贴牌厂家"/"找OEM"…）后只在货源语境命中。
    """

    @pytest.mark.parametrize("query", [
        # 模式③ / 通用
        "帮我找国内做注塑模具的厂家",
        "帮我找浙江的五金厂",
        "找东莞的模具厂",
        "开发国内客户",
        "国内获客",
        "1688 上找供应商",
        "帮我找国内的供应商",
        # 模式① 找货源（v2.0.0）
        "帮我找货源",
        "这批货想找代工厂",
        "找源头厂家",
        "国内代工",
        "想找 OEM 工厂",
        "找OEM供应商",
        "有没有贴牌厂家",
        "找能做贴牌的厂",
        # 模式② 挖竞品国内厂家（v2.0.0）
        "帮我找竞品厂家",
        "国内做同类产品的厂家",
        "同行厂家有哪些",
        "竞争对手厂家名单",
        "竞品工厂分布在哪些地区",
        "找同类厂商",
    ])
    def test_domestic_queries_hit_the_new_skill(self, query):
        from trade.skill_router import match_skill

        matched = match_skill(query)
        assert matched is not None, f"{query!r} 没匹配到任何技能"
        assert matched["name"] == "b2b-china-leads", (
            f"{query!r} 命中了 {matched['name']}，应为 b2b-china-leads"
        )

    @pytest.mark.parametrize("query,expected", [
        ("工厂视频怎么拍", "b2b-short-video"),      # 曾被我方"工厂"双命中抢走
        ("帮我写验厂邀请", "b2b-trade-ops"),
        ("供应商分析怎么做", "b2b-customs-data"),
        ("帮我找德国的客户", "b2b-lead-generation"),  # 海外开发不该被国内技能截胡
        ("帮我做竞品分析", "b2b-market-analysis"),    # 竞品"分析"归 market-analysis，我方只管"找厂家"
        ("竞品分析怎么写", "b2b-market-analysis"),
    ])
    def test_does_not_steal_neighbouring_skills(self, query, expected):
        from trade.skill_router import match_skill

        matched = match_skill(query)
        assert matched is not None and matched["name"] == expected, (
            f"{query!r} 被 {matched and matched['name']} 抢走了，应为 {expected}"
        )

    @pytest.mark.parametrize("query", [
        # 裸"OEM"/"贴牌"曾把这些全抢走（词边界 3 分）——回归防线
        "写一封 OEM 合作邮件",
        "贴牌生产的合规要求",
        "OEM 合同怎么签",
        "外贸 OEM 和 ODM 的区别",
        "贴牌产品怎么写描述",
    ])
    def test_neighbouring_semantics_not_stolen_by_bare_oem_tiezi(self, query):
        """OEM/贴牌 邻近语义（合同/合规/翻译/产品描述）不许被本技能吸走。

        这些语句可能归别的技能、也可能无人认领（None）——两种都行，
        唯一不许的就是落到 b2b-china-leads（它的注入提示词会跑错工作流）。
        """
        from trade.skill_router import match_skill

        matched = match_skill(query)
        assert matched is None or matched["name"] != "b2b-china-leads", (
            f"{query!r} 被抢到了 b2b-china-leads（应为 None 或原技能）"
        )


class TestTriggerConflictConvergence:
    """短词/泛词劫持收敛回归（2026-11-11）。

    精确重复触发词已清零；真实故障是裸短词子串抢走专用 skill。
    本类钉住那次收敛后的归属，新增裸短词前先过这里。
    """

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("招标文件", "b2b-tender-info"),
            ("招标下载", "b2b-tender-download"),
            ("投标匹配", "b2b-tender-doc-match"),
            ("解压招标包", "b2b-tender-archive"),
            ("标书检查", "b2b-trade-compliance"),
            ("投标检查", "b2b-trade-compliance"),
            ("西班牙语怎么说", "b2b-trade-compliance"),
            ("西班牙客户", "b2b-lead-generation"),
            ("SEO优化", "b2b-seo-aeo"),
            ("SEO文章怎么写", "b2b-seo-aeo"),
            ("帮我写开发信", "b2b-cold-outreach"),
            ("生成报价单", "b2b-doc-generation"),
            ("分析报价单", "b2b-document"),
            ("询盘怎么回", "b2b-lead-generation"),
            ("怎么报价", "b2b-lead-generation"),
            ("buyer persona", "b2b-buyer-persona"),
        ],
    )
    def test_converged_queries_route_to_owner(self, query, expected):
        from trade.skill_router import match_skill

        matched = match_skill(query)
        assert matched is not None, f"{query!r} 没命中任何技能"
        assert matched["name"] == expected, (
            f"{query!r} → {matched['name']}，应为 {expected}"
        )

    @pytest.mark.parametrize(
        "query",
        [
            "记录一下",
            "报价",  # 裸词已删；生成走「报价单」，谈判走「报价怎么谈」
            "解压这个文件",  # 裸「解压」已删，不得进 tender-archive
            "记住客户",  # 曾绑 customer-intel，实际是记忆意图
        ],
    )
    def test_removed_bare_triggers_no_longer_hijack(self, query):
        """被删掉的裸短词不应再单独把查询绑到错误技能。"""
        from trade.skill_router import match_skill

        matched = match_skill(query)
        # 允许无命中；若命中也绝不能是曾持有该裸词的泛技能误伤路径
        if matched is not None:
            assert matched["name"] not in {
                "chat-memory",  # 曾靠「记录」劫持
                "b2b-lead-generation",  # 曾靠裸「报价」与 doc-gen 打平
                "b2b-tender-archive",  # 曾靠裸「解压」劫持普通文件
                "b2b-customer-intel",  # 曾靠「记住客户」抢记忆意图
            }, f"{query!r} 仍被 {matched['name']} 劫持"


class TestTriggerMutualExclusivity:
    """跨技能触发词互斥性审计（2026-10-20，意图路由加固第一项）。

    关键词路由的准度完全取决于触发词的互斥性：两个 skill 拥有同一个词时，结果由
    打分/注册顺序决定，等于"谁先注册谁赢"，而赢家未必是对的。审计时实测 15/1074
    条被抢，典型误路由："market research"→customs-data（应 market-analysis）、
    "一键开发客户"→向导（应全自动流水线）、"催单"→lead-generation（应 sales-pipeline）。

    两条不变量（新增 skill / 触发词时若打破，先做归属决策，再改测试）：
    ① 同一触发词（大小写不敏感）只能属于一个 skill；
    ② 每条触发词单独作为查询时，必须路由回它自己的 skill。
    """

    @staticmethod
    def _active_skills():
        from trade.skill_registry import _BLOCKED_SKILLS, _SKILLS

        return [s for s in _SKILLS if s["name"] not in _BLOCKED_SKILLS]

    def test_no_cross_skill_duplicate_triggers(self):
        owners: dict[str, list[str]] = {}
        for skill in self._active_skills():
            # 路由匹配不区分大小写，这里也必须不区分（"Incoterms"/"incoterms" 曾是漏网之鱼）
            for trigger in skill.get("triggers", []):
                owners.setdefault(trigger.lower(), []).append(skill["name"])
        dupes = {t: ns for t, ns in owners.items() if len(ns) > 1}
        assert not dupes, (
            "触发词跨技能重复 —— 路由结果将取决于打分/注册顺序，而不是语义：\n"
            + "\n".join(f"  {t!r} → {ns}" for t, ns in sorted(dupes.items()))
        )

    def test_every_trigger_routes_to_its_owner(self):
        from trade.skill_router import match_skill

        stolen = []
        for skill in self._active_skills():
            for trigger in skill.get("triggers", []):
                matched = match_skill(trigger)
                if matched is None or matched["name"] != skill["name"]:
                    stolen.append((trigger, skill["name"], matched and matched["name"]))
        assert not stolen, (
            "以下触发词单独查询时没有路由回自己的技能（被抢或无命中）：\n"
            + "\n".join(f"  {t!r} 属于 {owner}，实际 → {got}" for t, owner, got in stolen)
        )

    def test_skill_md_triggers_do_not_collide_with_other_registry_owners(self):
        """SKILL.md 里的触发词若不属于本 skill 的 registry，也不得侵占别的 skill。

        Hermes 发现层读 SKILL.md，路由器读 skill_registry。两边漂移时，MD 里残留的
        旧触发词会在文档/发现层宣称错误归属（实测曾有 23 条跨技能抢词）。
        """
        from pathlib import Path

        from trade.skill_registry import _SKILLS
        from trade.skill_router import _parse_frontmatter

        owners: dict[str, list[str]] = {}
        for skill in self._active_skills():
            for trigger in skill.get("triggers", []):
                owners.setdefault(trigger.lower(), []).append(skill["name"])

        collisions = []
        root = Path(__file__).resolve().parent.parent / "skills"
        for skill in _SKILLS:
            name = skill["name"]
            md_path = root / name / "SKILL.md"
            if not md_path.is_file():
                continue
            fm, _ = _parse_frontmatter(md_path.read_text(encoding="utf-8"))
            md_triggers = fm.get("triggers") or []
            if isinstance(md_triggers, str):
                md_triggers = [md_triggers]
            own_reg = {t.lower() for t in skill.get("triggers", [])}
            for trigger in md_triggers:
                key = str(trigger).lower()
                if key in own_reg:
                    continue
                other = [o for o in owners.get(key, []) if o != name]
                if other:
                    collisions.append((name, trigger, other))
        assert not collisions, (
            "SKILL.md 触发词与其他 skill 的 registry 归属冲突：\n"
            + "\n".join(
                f"  {skill} 的 SKILL.md 含 {t!r}，但 registry 归属 {others}"
                for skill, t, others in collisions
            )
        )

    def test_short_ascii_abbreviation_matches_adjacent_cjk(self):
        """短 ASCII 缩写在中文邻接时仍应命中（禁止 UNICODE \\w 边界漏匹配）。"""
        from trade.skill_router import match_skill

        for query in ("DA是什么意思", "什么是LC", "BL怎么写"):
            matched = match_skill(query)
            assert matched is not None, query
            assert matched["name"] == "b2b-trade-compliance", query

    def test_short_ascii_abbreviation_does_not_noise_match_english_words(self):
        """短 ASCII 缩写仍不得子串误伤 today/data/able/table。"""
        from trade.skill_router import match_skill

        for query in (
            "today I need data update",
            "please enable table view",
            "I am able to help",
        ):
            assert match_skill(query) is None, query


class TestPlatformSpecificInjectionIsSelfDetected:
    """平台专属规则必须**由 agent 自己识别**触发，不能要求用户指明。

    背景（2026-10-22）：b2b-platform 的阿里国际站专属规则（约 900 token）原先
    放在 injection_prompt 里 —— 94% 的用户不是阿里站，却每次对话都付这份钱。
    移到正文后，如果写成「仅当用户是阿里国际站」，等于把判断责任推给用户：
    真实提问常常只写「帮我优化下产品页」，不会说自己用的是阿里站。
    正确做法是给 agent **可判定的信号**（URL 域名 / 提到的后台模块名 / 页面特有字段），
    让它自己识别后用 skill_view 加载。
    """

    def _skill_text(self, name="b2b-platform"):
        from pathlib import Path

        return (Path(__file__).resolve().parent.parent
                / "skills" / name / "SKILL.md").read_text(encoding="utf-8")

    def test_injection_does_not_demand_user_confirmation(self):
        """注入里不能出现「仅当用户是阿里站」这类要用户指明的措辞。"""
        import re

        import yaml

        text = self._skill_text()
        fm = yaml.safe_load(re.match(r"^---\n(.*?)\n---\n", text, re.S).group(1))
        ip = fm["injection_prompt"]

        for bad in ("仅当用户是阿里", "只有用户是阿里", "如果用户是阿里国际站",
                    "若用户是阿里国际站", "请用户确认是否阿里"):
            assert bad not in ip, f"注入里出现要用户指明的措辞：{bad!r}"

    def test_injection_carries_detectable_signals(self):
        """注入必须给出可判定的识别信号，让 agent 能自己判断。"""
        import re

        import yaml

        text = self._skill_text()
        fm = yaml.safe_load(re.match(r"^---\n(.*?)\n---\n", text, re.S).group(1))
        ip = fm["injection_prompt"]

        assert "alibaba.com" in ip, "注入里要给出可判定的 URL 域名信号"
        assert "不要问用户" in ip, "注入里要明确「自己判断，不要问用户」"
        assert "skill_view" in ip, "注入里要写清命中后怎么加载（skill_view）"

    def test_body_keeps_the_full_rules(self):
        """下沉到正文的规则必须完整保留（不能为了省 token 丢约束）。"""
        body = self._skill_text().split("---\n", 2)[2]
        for kw in ("P4P 词效分层", "数据参谋", "旺铺", "问鼎", "商家星等级"):
            assert kw in body, f"正文的阿里专属规则丢了：{kw}"


class TestQualityGateIsSelfContained:
    """QA 清单必须在**生效的注入文本**里（2026-10-27 规范，STANDARDS §8）。

    旧做法在注入里写「对照文末 / SKILL.md 文末的 Quality Gate Checklist」，
    但模型只拿到注入文本、没有 SKILL.md 正文 —— 这类指路等于没有 QA。
    """

    def _frontmatter(self, name):
        import re
        from pathlib import Path

        import yaml

        text = (Path(__file__).resolve().parent.parent
                / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        return yaml.safe_load(re.match(r"^---\n(.*?)\n---\n", text, re.S).group(1))

    def _active_prompt(self, skill):
        """运行时真正注入的那份：SKILL.md injection_prompt 优先，否则 registry augment_prompt。"""
        fm = self._frontmatter(skill["name"])
        return fm.get("injection_prompt") or skill.get("augment_prompt") or ""

    def test_no_active_prompt_points_at_body_checklist(self):
        from trade.skill_registry import list_skills

        offenders = []
        for skill in list_skills():
            prompt = self._active_prompt(skill)
            for bad in ("文末", "Quality Gate"):
                if bad in prompt:
                    offenders.append(f"{skill['name']}：{bad}")
        assert not offenders, (
            "生效的注入文本里出现了指向正文的 QA 引用（模型读不到正文）：\n"
            + "\n".join(f"  {o}" for o in offenders)
        )

    def test_high_risk_skills_carry_a_gate(self):
        """高风险输出 skill 必须在生效注入里带自检条目（B 批 10 个）。"""
        from trade.skill_registry import get_skill_by_name

        for name in (
            "b2b-doc-generation",
            "b2b-guarantee-proposal",
            "b2b-trade-ops",
            "b2b-trade-compliance",
            "b2b-cold-outreach",
            "b2b-lead-generation",
            "b2b-inquiry-training",
            "b2b-product-description",
            "b2b-email-imitation",
            "b2b-tech-drawing",
            "auto-trade-customer-development",
        ):
            skill = get_skill_by_name(name)
            assert "自检" in self._active_prompt(skill), f"{name} 的生效注入里没有自检条目"


def test_when_to_use_reaches_the_model():
    """SKILL.md 的 when_to_use 必须作为注入下发（2026-11-11 审计）。

    这个字段原先没有任何代码消费：Trade 只注入 injection_prompt，Hermes 只读
    name + description —— 「什么时候用 / 不要用于」写在文件里却永远到不了模型。
    """
    from trade.skill_router import augment_query, load_when_to_use

    items = load_when_to_use("chat-memory")
    assert items, "chat-memory 的 when_to_use 应能读到"
    assert any("不要用于" in item for item in items), "「不要用于」也要下发"

    out = augment_query("查询上次讨论", skill_name="chat-memory")
    assert "适用场景（用户这样说时启用本技能）" in out
    assert items[0] in out


def test_when_to_use_absent_for_unknown_skill():
    """未知 skill 读不到 when_to_use 时返回空元组，不抛异常。"""
    from trade.skill_router import load_when_to_use

    assert load_when_to_use("__no_such_skill__") == ()


# ── 2026-11-23 工单 P0-C：人名/公司名的自然说法 ─────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        "Jane Doe 是谁",
        "查一下Jane Doe这个人的资料",
        "调查一下 Jane Doe，acmebuyer.com 的创始人",
        "查查张伟这个人",
        "王建国是谁",
        "Who is John Smith of Acme Inc?",
        "这家公司有没有被制裁 Huawei",
        "这个买家是不是骗子",
        "Can you check who owns acme-trading.com?",
        "查一下 Acme Trading 的资料",
    ],
)
def test_person_company_phrasings_route_to_osint(query):
    """工单 P0-C 的 10 条验收说法全部 → b2b-osint。"""
    from trade.skill_router import match_skill

    result = match_skill(query)
    assert result is not None, f"{query!r} 没有匹配任何技能"
    assert result["name"] == "b2b-osint", f"{query!r} 被判给了 {result['name']}"


def test_possessive_or_action_phrasing_does_not_route_to_osint():
    """W6：名字只是所属格/动作主语时，不是个人背调对象。"""
    from trade.skill_router import match_skill

    assert (match_skill("Tim Cook 的苹果最近怎么样") or {}).get("name") != "b2b-osint"
    assert (
        match_skill("这个人是谁写的开发信模板好") or {}
    ).get("name") != "b2b-osint"


def test_customs_data_beats_product_acronym_fallback():
    """W6：LED 是产品缩写不是人名；海关数据查询不能被兜底成背调。"""
    from trade.skill_router import match_skills

    ranked = match_skills("帮我查一下美国海关数据里谁在进口 LED 灯")
    assert ranked, "没有任何匹配"
    assert ranked[0]["skill_name"] == "b2b-customs-data"
    osint_scores = [r["score"] for r in ranked if r["skill_name"] == "b2b-osint"]
    assert all(ranked[0]["score"] > score for score in osint_scores), (
        "具体业务技能必须分数胜出，不能只靠排序稳定"
    )


def test_marketing_and_outreach_still_route_correctly():
    from trade.skill_router import match_skill

    assert match_skill("LinkedIn 营销怎么做")["name"] == "b2b-linkedin-marketing"
    assert match_skill("帮我写一封开发信给德国客户")["name"] == "b2b-cold-outreach"


def test_plain_message_without_name_does_not_fallback_to_osint():
    """没有像人名/公司名的片段时不能兜底成背调。"""
    from trade.skill_router import match_skill

    result = match_skill("帮我写一段产品描述")
    assert result is None or result["name"] != "b2b-osint"


def test_routed_entry_uses_keyword_mode_by_default(monkeypatch):
    """P2-2：match_skill_routed 已接到 helpers；默认 keyword 行为与 match_skill 一致。"""
    monkeypatch.delenv("TRADE_ROUTER_MODE", raising=False)
    from trade.skill_router import match_skill, match_skill_routed

    routed = match_skill_routed("王建国是谁")
    plain = match_skill("王建国是谁")
    assert routed and plain and routed["name"] == plain["name"] == "b2b-osint"


@pytest.mark.parametrize(
    "query",
    [
        "这个询盘是不是真的买家",
        "帮我看一下这个客户的信用风险",
        "帮我分析这个客户的采购习惯",
        "Is this inquiry from a real buyer?",
        "Is this buyer legit?",
        "What is this customer's credit risk?",
        "Analyze this customer's purchasing habits",
        "Tell me their procurement habits",
    ],
)
def test_w6_optional_customer_intel_phrasings(query):
    """W6 可选补全：单客户真实性/信用风险/采购习惯 → 客户深度画像。"""
    from trade.skill_router import match_skill

    result = match_skill(query)
    assert result is not None, f"{query!r} 没有匹配任何技能"
    assert result["name"] == "b2b-customer-intel", f"{query!r} 被判给了 {result['name']}"


# ── S7：路由新误判（2026-11-24）────────────────────────────────────────────


def test_s7_credit_risk_with_sanctions_goes_to_osint():
    """「credit risk」不再是裸触发词；带 sanctions 的问法归背调。"""
    from trade.skill_router import match_skills

    results = match_skills("does this buyer have credit risk, check sanctions too")
    assert results, "应至少命中 b2b-osint"
    assert results[0]["skill_name"] == "b2b-osint"


@pytest.mark.parametrize("query", [
    "sanctions",
    "is this company sanctioned",
    "check sanctions for Acme",
    "sanction check on Rosneft",
    "帮我查一下这家公司的制裁情况",
])
def test_s7_sanctions_triggers_route_to_osint(query):
    from trade.skill_router import match_skill

    result = match_skill(query)
    assert result is not None, f"{query!r} 没有匹配任何技能"
    assert result["name"] == "b2b-osint", f"{query!r} 被判给了 {result['name']}"


def test_s7_nationality_plural_is_not_a_person_name():
    """German importers / Chinese suppliers 不是人名，不能兜底成背调。"""
    from trade.skill_router import extract_osint_name, match_skill

    for query in (
        "what is the ranking of German importers",
        "list Chinese suppliers of led lights",
    ):
        assert extract_osint_name(query) is None, query
        result = match_skill(query)
        assert result is None or result["name"] != "b2b-osint", query


def test_s7_importer_of_record_goes_to_customs_data():
    """裸 importer 收窄为 importer of record，海关数据仍排第一。"""
    from trade.skill_router import match_skills

    results = match_skills("who is the importer of record")
    assert results
    assert results[0]["skill_name"] == "b2b-customs-data"


def test_s7_generic_single_words_are_not_router_triggers():
    """audit / setup / deploy / ranking / tracking / claim / importer / credit risk
    这些泛词不再单独触发对应技能。"""
    from trade.skill_router import match_skill

    for query in ("audit", "setup", "deploy", "tracking", "claim", "importer", "credit risk"):
        result = match_skill(query)
        assert result is None, f"{query!r} 不该再触发 {result and result['name']}"


# ── O-新26：英文疑问句目标清洗（2026-11-25）─────────────────────────────────


@pytest.mark.parametrize("query", [
    "Is Huawei sanctioned?",
    "Can Huawei be sanctioned?",
    "Does Huawei have sanctions?",
    "Was Huawei sanctioned?",
    "Check Huawei for sanctions",
])
def test_o26_english_questions_yield_bare_name(query):
    from trade.skill_router import extract_osint_name

    assert extract_osint_name(query) == "Huawei"


def test_o26_check_point_company_name_is_not_stripped():
    """祈使动词剥离不能吃掉以 Check 开头的公司名。"""
    from trade.skill_router import extract_osint_name

    assert extract_osint_name("Check Point Software") == "Check Point Software"
    assert extract_osint_name("Is Check Point Software sanctioned?") == "Check Point Software"


# ── W4：国内竞品/同行触发词与反例守卫（2026-12-01）─────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        "美国市场有哪些对手",
        "欧洲有哪些对手在卖瑜伽垫",
        "亚马逊上有哪些对手",
    ],
)
def test_w4_overseas_competitor_not_routed_to_china_leads(query):
    """F2：没有国内限定的「有哪些对手」不得派给国内找厂技能。"""
    from trade.skill_router import match_skill

    matched = match_skill(query)
    assert matched is None or matched["name"] != "b2b-china-leads"


@pytest.mark.parametrize(
    "query",
    [
        "帮我找国内的竞品",
        "帮我挖一下同行",
        "国内有哪些对手在出口LED灯",
        "帮我找竞品厂家",
        "国内竞品",
        "国内的竞品",
        "国内同行",
        "国内的同行",
        "国内对手",
        "国内的对手",
        "挖同行",
        "找同行",
        "同行工厂",
    ],
)
def test_w4_china_leads_competitor_triggers(query):
    """W4：国内竞品/同行限定短语命中 b2b-china-leads。"""
    from trade.skill_router import match_skill

    matched = match_skill(query)
    assert matched is not None and matched["name"] == "b2b-china-leads"


@pytest.mark.parametrize(
    ("query", "forbidden_skill", "expected_skill"),
    [
        ("帮我做竞品分析", "b2b-china-leads", "b2b-market-analysis"),
        ("竞争对手分析", "b2b-china-leads", "b2b-market-analysis"),
        ("同行社媒分析", "b2b-china-leads", "b2b-social-media"),
        ("海关数据", "b2b-china-leads", "b2b-customs-data"),
        ("OEM 合同怎么签", "b2b-china-leads", None),
        ("我们在美国市场有哪些对手", "b2b-china-leads", None),
    ],
)
def test_w4_negative_examples_not_hijacked_by_china_leads(query, forbidden_skill, expected_skill):
    """W4：反例不越界到 b2b-china-leads，原有技能归属不变。"""
    from trade.skill_router import match_skill

    matched = match_skill(query)
    if expected_skill is None:
        assert matched is None or matched["name"] != forbidden_skill
    else:
        assert matched is not None and matched["name"] == expected_skill


@pytest.mark.xfail(strict=True, reason="关键词路由器无负向排除机制，且未收录纯描述性长句；记录现状待后续语义/负向路由处理")
@pytest.mark.parametrize(
    "query",
    [
        "谁在国内做和我一样的蓝牙耳机",
        "帮我比一下这几家供应商的价格",
    ],
)
def test_w4_known_keyword_router_gaps_xfail(query):
    """W4：记录关键词路由器尚不能覆盖的语义问句与比价冲突句。"""
    from trade.skill_router import match_skill

    matched = match_skill(query)
    if "蓝牙耳机" in query:
        assert matched is not None and matched["name"] == "b2b-china-leads"
    else:
        assert matched is None or matched["name"] != "b2b-china-leads"
