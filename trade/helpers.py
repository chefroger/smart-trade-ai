"""
Trade AI Assistant — 共享辅助函数。

集中了 Provider 校验和 Agent 构造参数逻辑，避免 /chat 和 /chat/stream
两个端点各自重复约 90 行代码。
"""

import inspect
import json
import os
import re
from pathlib import Path

from trade import chat_memory as _cm
from trade import company as _company
from trade import customer as _cust
from trade import library as _lib
from trade import prompts as _prompts
from trade import skill_router as _skill_router
from trade.order import search_orders

# ── 一致性温度分流 ────────────────────────────────────────────────────────────
# 创作类 skill 豁免清单：输出需要多样性（A/B 变体、内容创意），保持 provider 默认温度。
# 其余 skill（分析/提取/清单类）与无匹配的通用对话 → 低温，减少数据漂移。
_CREATIVE_SKILLS = frozenset({
    "b2b-cold-outreach", "b2b-email-imitation", "b2b-social-media",
    "b2b-seo-aeo", "b2b-short-video", "b2b-kol-imitation",
    "b2b-linkedin-marketing", "b2b-product-description",
    "b2b-guarantee-proposal", "b2b-sales-playbook",
    "b2b-inquiry-training", "b2b-sales-pipeline",
})

# 支持自定义 temperature 的 provider 白名单（常规 chat-completions 类，传了确实生效）。
# 白名单外有两种情况，都不能传 temperature：
#   1. 会报错型：Kimi/Moonshot（服务端管理温度）与 Anthropic 新模型（拒绝非默认采样参数）
#      在 Hermes 内有 OMIT_TEMPERATURE / fixed_temperature 契约，且主对话路径没有
#      "参数不支持时自动降级重试"（error_classifier 判为不可重试的确定性错误），强传即报错。
#   2. 静默忽略型：deepseek-flash 的 thinking mode 默认开启，而 thinking mode 下
#      temperature / presence_penalty / frequency_penalty 被静默忽略（不报错、也不生效）。
#      传 0.1 只会制造"有低温保障"的假象，实际没被消费，故 deepseek 不在白名单内。
_TEMP_SAFE_PROVIDERS = frozenset({
    "openai", "zai", "zhipu", "qwen", "dashscope",
    "ollama", "lmstudio", "minimax", "openrouter", "nous", "groq",
})

# 分析/提取类任务的默认温度（可用 TRADE_CONSISTENCY_TEMPERATURE 环境变量覆盖）
_DEFAULT_CONSISTENCY_TEMPERATURE = "0.1"

# 长报告类技能（P8）：推理模型（如 deepseek-flash）会先消耗输出预算做思考，
# 需要显式提供更高的 max_tokens 避免报告中途 finish_reason=length 截断。
_LONG_REPORT_SKILLS = frozenset({
    "b2b-osint",
    "b2b-market-analysis",
    "b2b-guarantee-proposal",
    "b2b-doc-generation",
    "b2b-sales-playbook",
    "b2b-china-leads",
})
_DEFAULT_LONG_REPORT_MAX_TOKENS = 8192


def _consistency_request_overrides(skill_name: str | None, provider: str) -> dict | None:
    """按 skill 类型与 provider 决定是否注入一致性 temperature 及长报告 max_tokens。

    - 创作类 skill（_CREATIVE_SKILLS）→ 不注入低温（用 provider 默认温度，保多样性）
    - 白名单内 provider + 非创作类 → 注入 {"temperature": 低温}
    - 长报告类 skill（_LONG_REPORT_SKILLS）→ 额外注入较高 max_tokens，降低
      deepseek-flash 等推理模型 finish_reason=length 截断概率（P8）
    """
    overrides: dict[str, float | int] = {}
    if (
        skill_name not in _CREATIVE_SKILLS
        and (provider or "").strip().lower() in _TEMP_SAFE_PROVIDERS
    ):
        try:
            temp = float(os.environ.get(
                "TRADE_CONSISTENCY_TEMPERATURE", _DEFAULT_CONSISTENCY_TEMPERATURE))
        except ValueError:
            temp = 0.1  # 环境变量值非法时回退默认
        overrides["temperature"] = temp

    if skill_name in _LONG_REPORT_SKILLS:
        try:
            max_tok = int(os.environ.get(
                "TRADE_LONG_REPORT_MAX_TOKENS", str(_DEFAULT_LONG_REPORT_MAX_TOKENS)
            ))
        except ValueError:
            max_tok = _DEFAULT_LONG_REPORT_MAX_TOKENS
        if max_tok > 0:
            overrides["max_tokens"] = max_tok

    return overrides or None


def _json_loads(raw):
    """安全解析 JSON 字符串，失败时返回空字典。

    对于非字符串非字典的意外输入类型（如 int/list），返回 {} 并记录 warning，
    帮助调用方发现类型错误而非静默吞掉。
    """
    if not raw or not isinstance(raw, str):
        if isinstance(raw, dict):
            return raw
        # 非空非字符串非字典 → 可能上游传错了类型
        if raw is not None and raw != "":
            import logging
            logging.getLogger(__name__).warning(
                "_json_loads received unexpected type %s, returning {}", type(raw).__name__
            )
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


# ── Config.model compat ───────────────────────────────────────────────────────

def _parse_model_config_str(raw: str) -> tuple[str, str, str]:
    """解析 v0.14 平铺模型配置字符串，返回 (provider, model, base_url)。

    支持两种格式：
      - "provider:model"     (冒号分隔，语义明确)
      - "provider/model/..." (斜杠分隔，例如 openrouter/anthropic/claude-sonnet-4)

    base_url 在该平铺格式中始终返回空字符串。
    """
    if not raw or not raw.strip():
        # 传入空字符串或 None 时返回全部空值
        return "", "", ""
    raw = raw.strip()
    # colon 优先，语义更精确
    if ":" in raw:
        provider, _, model = raw.partition(":")
        return provider.strip(), model.strip(), ""
    elif "/" in raw:
        parts = raw.split("/", 1)
        provider = parts[0].strip()
        model = parts[1].strip() if len(parts) > 1 else ""
        return provider, model, ""
    else:
        # 既无冒号也无斜杠，整个字符串作为 model 名
        return "", raw, ""


class ProviderConfigError(RuntimeError):
    """确定性的模型/API Key 配置缺失错误（聊天重试循环不应对其重试）。"""


def check_provider() -> str | None:
    """检查 LLM provider 和 API key 是否已配置。

    如果缺少配置则返回错误信息字符串，配置正常则返回 None。
    必须在 ``import run_agent``（该操作会触发 .env 加载）之后调用。
    """
    from trade.hermes_compat import current_model_config, provider_is_configured

    provider, model = current_model_config()
    if not provider and not model:
        # 不再提示命令行 hermes setup（Windows exe 打包版无独立 hermes CLI）
        return "未配置 AI 模型或 API Key。请点击左下角「配置 API Key」填入 DeepSeek API Key 后重试。"

    configured = provider_is_configured(provider) if provider else None
    if configured is False:
        # 当前 Provider 非 DeepSeek 时明确指出实际 Provider，避免用户填 DeepSeek 陷入循环
        if provider and provider.lower() != "deepseek":
            return (
                f"未检测到当前 AI 模型（{provider}）的 API Key。"
                "请检查对应 Provider 的认证配置，或切换为 DeepSeek 后在左下角「配置 API Key」填写。"
            )
        return "未检测到当前 AI 模型的 API Key。请点击左下角「配置 API Key」填入 DeepSeek API Key 后重试。"
    if configured is None and not os.getenv("LLM_API_KEY"):
        # 兜底检测不到通用 API Key 时同样引导在页面内配置
        if provider and provider.lower() != "deepseek":
            return (
                f"未检测到当前 AI 模型（{provider}）的 API Key。"
                "请检查对应 Provider 的认证配置，或切换为 DeepSeek 后在左下角「配置 API Key」填写。"
            )
        return "未检测到 API Key。请点击左下角「配置 API Key」填入 DeepSeek API Key 后重试。"

    # 检查 openai SDK 是否可导入 — Hermes 用此 SDK 作为所有 provider 的通用 HTTP 客户端
    try:
        import openai  # noqa: F401
    except ImportError:
        return (
            "OpenAI Python SDK 未安装。所有 LLM Provider 的 HTTP 通信都依赖此包。\n"
            "请运行: pip install openai==2.24.0"
        )

    # 检查 anthropic SDK 是否可导入 — 仅在使用原生 Anthropic provider 时需要
    # 不作为硬错误阻断，因为大多数用户走 OpenAI/OpenRouter/DeepSeek 等 openai 兼容协议
    try:
        import anthropic  # noqa: F401
    except ImportError:
        import logging
        logging.getLogger(__name__).warning(
            "Anthropic SDK not installed. Native Anthropic provider will not work. "
            "Install with: pip install anthropic==0.87.0"
        )

    return None


# 已知非 OpenAI Provider 的默认 OpenAI 兼容推理地址（Hermes 不可用或 registry
# 缺失 inference_base_url 时的兜底，防止 base_url 为空被 OpenAI SDK 误发到 api.openai.com）
_DEFAULT_PROVIDER_BASE_URLS: dict[str, str] = {
    "deepseek": "https://api.deepseek.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "moonshot": "https://api.moonshot.cn/v1",
    "kimi": "https://api.moonshot.cn/v1",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "glm": "https://open.bigmodel.cn/api/paas/v4",
    "dashscope": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "groq": "https://api.groq.com/openai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "xai": "https://api.x.ai/v1",
    "together": "https://api.together.xyz/v1",
}


def get_agent_kwargs() -> dict:
    """从配置文件构建 ``AIAgent.__init__`` 所需的参数。

    解析 provider、model、base_url 和 api_key —— 包括环境变量对 base_url
    的覆盖，缺省时回退到 provider 的默认 inference_base_url，以及通过 auth
    注册表按 provider 查找对应 API key。

    Returns:
        包含 provider、model、base_url、api_key 的字典，所有值均为字符串（可能为空）。
    """
    from hermes_cli.config import load_config

    from trade.hermes_compat import current_model_config

    cfg = load_config()
    provider, model = current_model_config()
    model_cfg = cfg.get("model", {})
    base_url = (model_cfg.get("base_url", "") if isinstance(model_cfg, dict) else "").strip()

    # ── base_url: from PROVIDER_REGISTRY, env var overrides config.yaml ──
    env_url = ""
    registry_default_url = ""
    if provider:
        # 从 PROVIDER_REGISTRY 获取该 provider 的 base_url 环境变量名与默认推理地址
        try:
            from hermes_cli.auth import PROVIDER_REGISTRY
            pconfig = PROVIDER_REGISTRY.get(provider)
            if pconfig:
                brv = getattr(pconfig, 'base_url_env_var', '')
                if brv:
                    env_url = os.getenv(brv, "").strip()
                registry_default_url = (
                    getattr(pconfig, 'inference_base_url', '') or ''
                ).strip()
        except Exception:
            # PROVIDER_REGISTRY 可能不存在或导入失败，忽略异常
            pass
    if env_url:
        # 环境变量中找到了 base_url，用它覆盖 config.yaml 中的值
        base_url = env_url
    elif not base_url and provider:
        # config 与 env 均未配置 base_url 时，回退到 provider 默认推理地址
        base_url = registry_default_url or _DEFAULT_PROVIDER_BASE_URLS.get(
            provider.strip().lower(), ""
        )

    # ── api_key: per-provider via PROVIDER_REGISTRY，严格不跨 provider 兜底 ──
    api_key = ""
    if provider:
        # 从 PROVIDER_REGISTRY 查找该 provider 对应的 API Key 环境变量
        try:
            from hermes_cli.auth import PROVIDER_REGISTRY
            pconfig = PROVIDER_REGISTRY.get(provider)
            if pconfig and pconfig.auth_type == "api_key":
                for env_name in pconfig.api_key_env_vars:
                    api_key = os.getenv(env_name, "").strip()
                    if api_key:
                        # 找到第一个不为空的 key 即停止
                        break
        except Exception:
            # PROVIDER_REGISTRY 可能不存在或导入失败，忽略异常
            pass
        # provider 已知时绝不回退到 LLM_API_KEY，避免错配
    else:
        # 仅在 provider 完全未配置时才用通用 LLM_API_KEY 兜底
        api_key = os.getenv("LLM_API_KEY", "").strip()

    return {"provider": provider, "model": model,
            "base_url": base_url, "api_key": api_key}


# ── Agent factory ─────────────────────────────────────────────────────────────

# 默认启用的 Hermes toolset 组合。Trade 是**显式**传 enabled_toolsets 的，不继承
# config.yaml 里的 toolsets —— 所以这个列表就是 agent 全部能力的边界。
#
# `vision` 必须在列：Hermes 的 `vision_analyze`（唯一的图片识别工具）注册在
# `toolset="vision"` 下。缺了它 agent 拿不到任何看图能力，只能自写 OCR 或直接失败 ——
# 2026-09-29 那次截图识别（会话 20260929_084156_4120c8）正是如此：模型自写 Swift 脚本
# 调 macOS Apple Vision 框架 OCR，因为工具表里根本没有 vision_analyze。
# 注意判断依据要用**工具表**（create_agent() 解析出的工具），不能用
# tools/vision_tools.py 的 check_vision_requirements() —— 那是工具的能力门控
# (check_fn)，只在工具已被 toolset 启用后才会评估，不代表工具在场。
DEFAULT_ENABLED_TOOLSETS = (
    "web", "search", "file", "terminal",
    # 不启用 code_execution：没有技能依赖它。（2026-10-29 守卫默认关闭后，
    # 这里是唯一一道限制；要放开需同时改这里，见给 Muse 的说明「未改、待决」。）
    "browser", "skills", "memory", "cronjob", "todo",
    "vision",
    # chat-memory 是 trade 自带的 Hermes 插件提供的工具集（见
    # trade/hermes_chat_memory_plugin/）。**必须列在这里** —— Hermes 只会把
    # enabled 列表里那些 toolset 的工具放进工具表；插件加载成功但这里没列，
    # 工具就只是躺在注册表里、LLM 完全看不见（2026-10-16 实测踩到：
    # 插件 enabled=True/tools=1，但 agent 工具表里查无此工具）。
    # 插件未加载时 Hermes 只是跳过这个未知 toolset，不会报错。
    "chat-memory",
)


def resolve_enabled_toolsets() -> list[str]:
    """解析本次实际启用的 toolset 列表。

    优先级：`TRADE_ENABLED_TOOLSETS` 环境变量（逗号分隔，空白串按未设置处理）
    → 默认组合 `DEFAULT_ENABLED_TOOLSETS`。

    Returns:
        toolset 名列表（环境变量覆盖时按用户给定的顺序与内容，不做校验）
    """
    raw = os.environ.get("TRADE_ENABLED_TOOLSETS", "").strip()
    if raw:
        # 环境变量存在且非空白时才覆盖；容忍多余空格与空项
        return [t.strip() for t in raw.split(",") if t.strip()]
    return list(DEFAULT_ENABLED_TOOLSETS)


# 「调用方没传预算」与「显式传 None = 关闭预算」必须区分开
_BUDGET_UNSET = object()


def create_agent(
    tool_start_callback=None,
    tool_complete_callback=None,
    *,
    ephemeral_system_prompt: str | None = None,
    skill_name: str | None = None,
    cwd: str | None = None,
    connection_callback=None,
    side_agent: bool | None = None,
    enabled_toolsets: list[str] | None = None,
    run_budget_seconds=_BUDGET_UNSET,
):
    """创建 Hermes AIAgent 实例的统一入口。

    Trade 中所有对 Hermes Agent 的调用都通过此函数，不直接 import AIAgent。
    当 Hermes 升级改变模块路径或构造签名时，只需修改此一处。

    Args:
        tool_start_callback: Hermes 工具开始回调（用于 SSE 流式进度）
        tool_complete_callback: Hermes 工具完成回调
        ephemeral_system_prompt: 临时 system prompt（OSINT 等 skill 的指令，
                                 通过 Hermes 原生 system 层传入，不混入 user message）
        skill_name: 本次匹配到的 skill 名 —— 用于一致性温度分流（分析/提取类低温
                                 保数据稳定，创作类保持默认温度）。见 _consistency_request_overrides。
        cwd: 可选的服务端工作目录，仅显式传入时使用。
        connection_callback: 可选的 Hermes 连接状态回调。
        side_agent: 可选的 Hermes side-agent 标志。
        run_budget_seconds: 单轮运行预算（秒）。不传读 TRADE_RUN_BUDGET_SECONDS
                            （默认 1500）；显式传 None 表示关闭预算。

    Returns:
        AIAgent 实例，已配置好 quiet_mode / max_iterations / provider 等参数。

    Raises:
        ImportError: hermes-agent 未安装
        RuntimeError: provider 未配置或 API key 缺失
    """
    from run_agent import AIAgent

    kwargs = get_agent_kwargs()
    err = check_provider()
    if err:
        raise ProviderConfigError(err)

    # 一致性温度：按 skill 类型 + provider 白名单决定是否注入（None = 不传，用 provider 默认）
    request_overrides = _consistency_request_overrides(skill_name, kwargs["provider"])

    # toolset 组合由 resolve_enabled_toolsets() 决定（环境变量可整体覆盖默认值）；
    # 调用方可显式传空列表 —— 副驾草稿走这条，避免客户消息里的内容触发
    # file/terminal 工具（2026-10-23 审计 P0）。
    resolved_toolsets = (
        enabled_toolsets if enabled_toolsets is not None
        else resolve_enabled_toolsets()
    )

    agent_kwargs = {
        "quiet_mode": True,
        "max_iterations": int(os.environ.get("TRADE_MAX_ITERATIONS", "90")),
        "provider": kwargs["provider"] or None,
        "base_url": kwargs["base_url"] or None,
        "model": kwargs["model"] or None,
        "api_key": kwargs["api_key"] or None,
        "tool_start_callback": tool_start_callback,
        "tool_complete_callback": tool_complete_callback,
        "enabled_toolsets": resolved_toolsets,
        "ephemeral_system_prompt": ephemeral_system_prompt,
        "request_overrides": request_overrides,
    }
    # 仅在调用方显式传入时透传 Hermes 新参数，兼容旧版 AIAgent。
    if cwd is not None:
        agent_kwargs["cwd"] = cwd
    if connection_callback is not None:
        agent_kwargs["connection_callback"] = connection_callback
    if side_agent is not None:
        agent_kwargs["side_agent"] = side_agent
    # 一轮任务的运行预算（秒）：Hermes 会按剩余预算提醒 Agent 收尾，避免
    # 跑到外层 10/30 分钟兜底超时才被动中止（工单 P0-5）。
    # 调用方可显式覆盖（同步端点必须传小于自身超时的值，审计 P2-5）；
    # 不传则读 TRADE_RUN_BUDGET_SECONDS。
    # 旧版 AIAgent 没有这个参数 —— 按签名探测，不支持就不传（绝不硬塞）。
    if run_budget_seconds is _BUDGET_UNSET:
        budget = configured_run_budget_seconds()
    else:
        budget = run_budget_seconds
    if budget is not None:
        try:
            supports_budget = "run_budget_seconds" in inspect.signature(AIAgent).parameters
        except (TypeError, ValueError):
            supports_budget = False
        if supports_budget:
            agent_kwargs["run_budget_seconds"] = budget
    return AIAgent(**agent_kwargs)


def configured_run_budget_seconds() -> int | None:
    """读取一轮任务的运行预算（TRADE_RUN_BUDGET_SECONDS，默认 1500 秒）。

    非法值退回默认值；显式设为 0/负数视为「关闭」并返回 None。
    """
    raw = os.environ.get("TRADE_RUN_BUDGET_SECONDS", "").strip()
    if not raw:
        return 1500
    try:
        value = int(float(raw))
    except ValueError:
        return 1500
    return value if value > 0 else None


# ── Token estimation helpers ──────────────────────────────────────────────────

def _estimate_tokens(text: str) -> int:
    """估算文本的 token 数（用于上下文窗口预算）。

    CJK/日韩/全角：约 1.5 字/token → 系数 0.67
    其他（英文/数字）：约 4 字符/token → 系数 0.25
    优先使用 tiktoken 以获得准确估算（缺包时回退到启发式）。
    """
    if not text:
        return 0

    # 优先用 tiktoken
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        pass

    # fallback 启发式：扩展 CJK 范围（含标点、全角、日韩）
    cjk_ranges = (
        (0x3000, 0x303F),   # CJK 标点
        (0x3040, 0x30FF),   # 日语假名
        (0x3400, 0x4DBF),   # CJK 扩展 A
        (0x4E00, 0x9FFF),   # CJK 基本块
        (0xAC00, 0xD7AF),   # 韩语音节
        (0xFF00, 0xFFEF),   # 全角符号
    )

    def _is_cjk(code: int) -> bool:
        for lo, hi in cjk_ranges:
            if lo <= code <= hi:
                return True
        return False

    cjk_chars = sum(1 for c in text if _is_cjk(ord(c)))
    other_chars = len(text) - cjk_chars
    return int(cjk_chars / 1.5 + other_chars / 4.0)


def _blocks_history_summary(blocks) -> str:
    """把 W10 结构化块压成一行，供下一轮 AI 看到（最长 300 字）。"""
    if not isinstance(blocks, dict):
        return ""
    parts = []
    facts = blocks.get("facts")
    if isinstance(facts, list):
        pairs = [
            f"{str(f.get('label') or '').strip()}={str(f.get('value') or '').strip()}"
            for f in facts[:4]
            if isinstance(f, dict) and (f.get("label") or f.get("value"))
        ]
        if pairs:
            parts.append("facts: " + "; ".join(pairs))
    draft = blocks.get("draft")
    if isinstance(draft, dict) and draft.get("subject"):
        parts.append("draft: " + str(draft.get("subject")))
    actions = blocks.get("next_actions")
    if isinstance(actions, list):
        labels = [
            str(a.get("label") or a.get("action") or "")
            for a in actions[:4] if isinstance(a, dict)
        ]
        labels = [x for x in labels if x]
        if labels:
            parts.append("actions: " + ", ".join(labels))
    return " | ".join(parts).replace("\n", " ").replace("\r", " ")[:300]


def _get_history_block(
    company_id: int | None,
    total_prompt_chars: int,
    customer_id: int | None = None,
) -> tuple[str, int]:
    """根据 prompt 总大小构造历史对话注入块。

    上下文越长，注入的历史条数越少，防止超出 token 预算。
    `customer_id` 给定时只注入该客户的对话 —— 之前只按公司过滤，给 A 客户的
    回答会看到 B 客户的报价/承诺（2026-10-23 审计 P0）。
    当 company_id 为 None 或 0 时 history_block 为空字符串。
    """
    if not company_id:  # None, 0, 空 — company_id 从 1 开始自增，0 不可能有效
        return "", 0

    # Token thresholds (hard-coded, not user-visible)
    if total_prompt_chars < 80_000:      # ~< 20k tokens — 上下文充足，注入最近 20 条
        limit = 20
        hint = None
    elif total_prompt_chars < 200_000:   # ~< 50k tokens — 中等上下文，注入 10 条并提示用户
        limit = 10
        hint = (
            "如需更早的对话历史，请调用 chat_memory_list 工具。"
            "可用 time_range：today / yesterday / this_week / last_week / "
            "this_month / last_month / this_year / last_year / all；"
            "或 recent_days / recent_months 表达上上周三/前几个月等。"
            "company_id 从 system prompt 的 Trade Context 段读取。"
        )
    else:                                # >= 50k tokens — 上下文紧张，仅注入 5 条
        limit = 5
        hint = (
            "当前上下文较长，历史对话已精简。"
            "如需查询更早内容，请调用 chat_memory_list 工具（参数同 50k 档提示）。"
        )

    rows = _cm.get_recent(company_id, limit=limit, customer_id=customer_id)
    if not rows:
        # 数据库中无历史记录
        return "", 0

    lines = ["## 最近对话历史"]
    for row in rows:
        ts = row.get("created_at", "")[:16]  # YYYY-MM-DD HH:MM — 截断到分钟精度
        lines.append(f"[{ts}] user: {row['query'][:200]}")
        if row.get("response"):
            # 仅在有 response 时注入，避免空内容占用 token
            lines.append(f"[{ts}] assistant: {row['response'][:200]}")
        # 剥掉的 trade-json 块单独补一行，下一轮 AI 才看得到结构化结果
        blocks_summary = _blocks_history_summary(
            (row.get("extra1") or {}).get("trade_blocks")
        )
        if blocks_summary:
            lines.append(f"[{ts}] assistant blocks: {blocks_summary}")
    block = "\n".join(lines) + "\n"

    if hint:
        # 在历史块末尾附上引导提示，告知用户如何查询更早的内容
        block += f"\n{hint}\n"

    return block, _estimate_tokens(block)

# OSINT 类 skill 名称列表（使用精简 system prompt）
_OSINT_SKILL_NAMES = frozenset({"b2b-osint", "b2b-email-intel"})


# ── 用户问题中显式文件/目录路径提取 ──────────────────────────────────────

# 匹配常见文件路径模式：绝对路径、带扩展名的文件名、中文文件名
# 正则定义在 read_evidence（零 Trade 依赖）里，供弱证据识别共用，避免两处漂移
from trade.read_evidence import EXPLICIT_PATH_RE as _EXPLICIT_PATH_RE  # noqa: E402


def _allowed_path_roots(company_id: int | None) -> list[Path]:
    """当前公司允许 agent 读取的根目录（显式路径白名单）。

    来源：公司 data_dir、桌面工作目录、本公司文档库根目录。
    任何来源拿不到 → 空列表（显式路径一个都不放行，安全侧）。
    """
    if not company_id or company_id <= 0:
        return []

    roots: list[Path] = []

    # 1. data_dir + 工作目录（工作目录存在 trade_companies.extra1 JSON 里）
    try:
        from trade.database import get_connection

        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT data_dir, extra1 FROM trade_companies WHERE company_id = ?",
                (company_id,),
            ).fetchone()
        finally:
            conn.close()
        if row:
            if row["data_dir"]:
                roots.append(Path(row["data_dir"]))
            try:
                meta = json.loads(row["extra1"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            if meta.get("work_dir"):
                roots.append(Path(meta["work_dir"]))
    except Exception:  # 任何读取失败都按"没有白名单"处理
        pass

    # 2. 本公司文档库根目录
    try:
        for lib in _lib.list_by_company(company_id) or []:
            if lib.get("root_path"):
                roots.append(Path(lib["root_path"]))
    except Exception:
        pass

    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(root.expanduser().resolve())
        except (OSError, ValueError):
            continue
    return resolved


def _path_within(path: Path, roots: list[Path]) -> bool:
    """path 是否落在任一白名单根目录之内（含根本身）。"""
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _extract_explicit_paths(
    query: str, company_id: int | None = None
) -> list[str]:
    """从用户问题中提取明确提到的文件/目录路径。

    安全边界（2026-10-23 审计 P0）：只接受落在**当前公司**白名单根目录内的
    路径。之前只校验 `exists()` —— 客户在消息里写 `~/.trade/data/trade.db`
    就能让 agent 读任意本机文件。
    """
    candidates = _EXPLICIT_PATH_RE.findall(query)
    if not candidates:
        return []

    roots = _allowed_path_roots(company_id)
    if not roots:
        # 没有可用白名单时不放行任何显式路径（fail-closed）
        return []

    verified: list[str] = []
    seen = set()
    for raw in candidates:
        raw = raw.strip().rstrip(',，。；;、')
        if not raw or raw in seen:
            continue
        # 去除前缀标记
        cleaned = re.sub(r'^(?:文件|目录|路径|path|file|dir)\s*[：:]\s*', '', raw, flags=re.IGNORECASE)
        try:
            p = Path(cleaned).expanduser().resolve()
            if not _path_within(p, roots):
                continue
            if p.exists() and str(p) not in seen:
                verified.append(str(p))
                seen.add(str(p))
        except (OSError, ValueError):
            # 路径无效（含非法字符等），跳过
            pass

    # 排序：目录在前，文件在后；各自按字母序
    verified.sort(key=lambda x: (not Path(x).is_dir(), x.lower()))
    return verified


def build_query(
    company_id: int,
    library_id: int | None,
    query: str,
    customer_id: int | None = None,
    *,
    last_skill_name: str | None = None,
    language: str = "zh",
) -> tuple[str, str | None]:
    """组装完整的用户 prompt：公司身份 + 文档库上下文 + Skill 注入。

    返回 (user_message, skill_system_hint)，其中 skill_system_hint 是给 OSINT 等
    场景的辅助系统指令（非 OSINT skill 时为 None），由 chat.py 通过
    agent.run_conversation(system_message=...) 传入，与 user message 分层处理。

    company_id 决定注入哪家公司身份到 system prompt。
    library_id 可选地添加文档库上下文。
    customer_id 可选地添加客户上下文（客户名称、关联文档库）。
    last_skill_name 上次使用的 skill 名称，连续同 skill 时跳过重复注入。
    """

    # 0. Skill auto-detection — 走路由总入口：默认 keyword（行为不变），
    # 显式 TRADE_ROUTER_MODE=hybrid 时才启用语义兜底（2026-11-23 审计 P2-2）
    matched_skill = _skill_router.match_skill_routed(query)
    matched_name = matched_skill["name"] if matched_skill else None

    # 每次请求均创建独立无状态的 AIAgent，且历史对话块只注入原始问答摘要（不含上次
    # SKILL AUGMENTATION 正文）。因此每轮命中技能都必须完整注入规则，避免第 2 轮起
    # 或同公司切换不同客户时模型丢失技能约束。
    _ = last_skill_name  # 保留参数签名以兼容既有调用方与测试
    augmented_query = _skill_router.augment_query(
        query, company_id=company_id
    )

    # 1. Company identity — 根据场景选择不同深度的 system prompt
    company_slug = _company.slug_from_id(company_id) if company_id else None
    db_identity = _company.get_agent_identity(company_id) if company_id else None

    # 检查是否有历史对话记录，用于判断是否首轮（按客户作用域，避免拿别家历史判首轮）
    has_history = bool(
        company_id and _cm.get_recent(company_id, limit=1, customer_id=customer_id)
    )

    # 问题里点名的文件/目录（文档类任务判定要用，后面 doc_context 复用同一份）
    explicit_paths = _extract_explicit_paths(query, company_id)

    if matched_name in _OSINT_SKILL_NAMES:
        # OSINT 背调场景：精简档，去掉文档生成/Cognee 等无关段落
        from trade.prompt import TRADE_SYSTEM_PROMPT_OSINT
        code_fallback = TRADE_SYSTEM_PROMPT_OSINT
    elif _prompts.prompt_tier(
        matched_name=matched_name, library_id=library_id, explicit_paths=explicit_paths
    ) == "full_docgen":
        # 文档**生成**：FULL + 产出规则（PPTX/DOCX/XLSX/PDF 怎么写）
        from trade.prompt import TRADE_SYSTEM_PROMPT_FULL_DOCGEN
        code_fallback = TRADE_SYSTEM_PROMPT_FULL_DOCGEN
    elif _prompts.needs_full_prompt(
        matched_name=matched_name, library_id=library_id, explicit_paths=explicit_paths
    ):
        # 文档**分析**类任务：含文档分析协议，不含产出规则（约 5500 token）
        from trade.prompt import TRADE_SYSTEM_PROMPT_FULL
        code_fallback = TRADE_SYSTEM_PROMPT_FULL
    elif has_history:
        # 非首轮对话：精简档（基础规则与准确规则仍然常驻）
        from trade.prompt import TRADE_SYSTEM_PROMPT_MINIMAL
        code_fallback = TRADE_SYSTEM_PROMPT_MINIMAL
    else:
        # 首轮：完整基础块（基础三块 + 准确规则）
        from trade.prompt import TRADE_SYSTEM_PROMPT_FIRST_TURN
        code_fallback = TRADE_SYSTEM_PROMPT_FIRST_TURN
    is_osint = matched_name in _OSINT_SKILL_NAMES
    system_prompt = _prompts.resolve_system_prompt(
        company_slug=company_slug,
        db_identity=db_identity,
        code_fallback=code_fallback,
        # 背调外部对象：不加载本公司身份/业务范围（2026-11-22 反馈：
        # "化妆品 OEM"被当成目标背景写进个人背调）
        include_custom=not is_osint,
    )

    # 1.4 语言策略：用户选择英文时替换语言策略块
    if language == "en":
        from trade.prompt import LANGUAGE_POLICY_BLOCK, LANGUAGE_POLICY_BLOCK_EN
        system_prompt = system_prompt.replace(LANGUAGE_POLICY_BLOCK, LANGUAGE_POLICY_BLOCK_EN)

    # 1.5 注入当前公司信息 — Agent 需要明确知道自己为哪家公司工作。
    # 公司 ID 这条**特别重要**：chat_memory_list 等公司隔离工具要带 company_id 参数
    # （conversations 表按 company_id 严格隔离，搜错会读到别人的数据），
    # 而 LLM 自身没有"当前是哪个公司"的可靠来源 —— 没有这一行就只能瞎填。
    if company_id:
        co = _company.get(company_id)
        if co:
            # 用户输入字段清理：去除换行、控制字符、prompt 注入标记，限制长度
            def _sanitize_identity(s: str, max_len: int = 200) -> str:
                import re as _re
                s = s.replace('\n', ' ').replace('\r', '')
                # 去除 ASCII 控制字符（0x00-0x1F, 0x7F），保留空格
                s = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', s)
                # 防止 prompt 注入 — 转义 [ 字符，避免被解析为 markdown 指令
                s = s.replace('[', '〔').replace(']', '〕')
                return s[:max_len]
            name = _sanitize_identity(co['name'])
            slug = _sanitize_identity(co.get('slug', ''))
            if is_osint:
                # 背调只需要"数据归属公司 ID"来隔离工具调用；
                # 公司名/业务身份不注入，避免把本公司行业套到外部目标身上。
                system_prompt += (
                    f"\n\n## 当前会话归属\n"
                    f"- 公司 ID：{co['id']}\n\n"
                    "本会话是外部对象背调；不要把本公司的业务范围、产品线或客户关系"
                    "当作背调对象的背景。"
                    + _prompts._build_trade_context_block(co['id'])
                )
            else:
                system_prompt += (
                    f"\n\n## 当前工作公司\n"
                    f"- 公司名称：「{name}」\n"
                    f"- 公司 ID：{co['id']}\n"
                    f"- Slug：「{slug}」\n\n"
                    "**所有数据操作（记忆读取、客户查询、文档搜索）必须限定在上述公司范围内。**"
                    # 紧跟其后**强绑定**"带 company_id 参数的 trade 工具必须传这个数字"——
                    # 不然 LLM 看到 ID 也未必会联想到工具调用。文案来源：
                    # trade/prompts._build_trade_context_block，**共用同一段文案**避免漂移。
                    + _prompts._build_trade_context_block(co['id'])
                )

    # 1.6 品牌安全护栏 — 所有对外内容生成都需遵守（外部背调不生成对外内容，跳过）
    if company_slug and not is_osint:
        brand_safety = _prompts.get_brand_safety(company_slug)
        if brand_safety:
            system_prompt += f"\n\n{brand_safety}"

    # 2. Customer context — AI 客户简报（默认剥离强 PII 联系方式，命中外联/单据词表时补回）
    from trade.pii_redact import redact_pii, should_inject_contact

    customer_context = ""
    # 背调外部对象时不注入本公司客户简报/订单（与本公司的业务上下文无关）
    if customer_id and not is_osint:
        include_contact = should_inject_contact(query)
        briefing = _cust.build_briefing(
            customer_id, company_id=company_id, include_contact=include_contact,
            decision_query=query if os.getenv("TRADE_DECISION_RECALL") == "on" else "",
        )
        if briefing:
            customer_context = briefing
        # 追加关联文档库信息
        linked_libs = _cust.get_libraries(customer_id, company_id=company_id)
        if linked_libs:
            lib_names = "、".join(l["name"] for l in linked_libs)
            customer_context += f"\n关联文档库：{lib_names}。"

    # 3. Order context — 按 3 层优先级搜索订单并注入
    order_context = ""
    if company_id and not is_osint:
        order_text = search_orders(company_id, query, customer_id=customer_id)
        if order_text:
            order_context = order_text
            if "[报价中]" in order_context:
                # 订单上下文含报价单时补齐汇总口径，防止模型把报价单算进已成交合计
                order_context += (
                    "\n（口径说明：状态为「报价中」的是报价单/未下单，"
                    "应单列为报价中，不得计入已成交订单合计；不同币种金额不可直接相加。）"
                )

    # 4. Library document context — 所有栏目均告知可用文档库，Agent 自行判断是否读取
    #    读取时必须遵守完整扫描规则：逐个文件、不跳过、不截断
    doc_context = ""

    # 4.0 用户问题中明确提到了文件路径或目录 → 强制读取
    #     （explicit_paths 已在档位选择前算好，此处复用）
    if explicit_paths:
        path_lines = "\n".join(
            f"  - {p}" + (" (目录)" if Path(p).is_dir() else " (文件)")
            for p in explicit_paths
        )
        doc_context += (
            f"\n## 用户指定文件（强制读取 — 最高优先级）\n"
            f"用户在问题中明确提到了以下文件/目录，**你必须先全部读取完毕才能回答**：\n"
            f"{path_lines}\n\n"
            f"**强制规则：**\n"
            f"1. 对每个目录使用 search_files（target=\"files\", pattern=\"*\", path=<目录绝对路径>）"
            f"列出所有文件，对每个文件使用 read_file 完整读取\n"
            f"2. 每个文件必须读到末尾，截断则用 offset 继续，多 sheet Excel 读全部 sheet\n"
            f"3. **禁止跳过任何一个**——用户明确指定了就说明需要\n"
            f"4. 全部读取完成后，综合所有文件内容回答用户问题\n\n"
        )

    if library_id and not is_osint:
        # 用户明确选择了文档库 → 强制完整读取，并保留用户指定路径的更高优先级指令
        # （外部背调不加载本公司文档库）
        lib = _lib.get(library_id, company_id=company_id)
        if lib:
            doc_context += (
                f"\n## 文档库上下文（强制扫描）\n"
                f"用户正在文档库「{lib['name']}」({lib['root_path']}) 中提问。\n"
                f"**你必须先扫描此目录中的所有文件：**\n"
                f"1. 使用 search_files（target=\"files\", pattern=\"*\", path=\"{lib['root_path']}\"）"
                f"列出 {lib['root_path']} 下的所有文件\n"
                f"2. 逐个使用 read_file 完整读取每个文件，不允许跳过任何文件\n"
                f"3. 每个文件必须读到末尾，如果被截断则用 offset 继续读取\n"
                f"4. 全部读完后才能开始回答用户问题\n"
            )
    elif company_id and not is_osint:
        # 收集工作目录 + 所有文档库，告知 Agent 可用目录，Agent 自行判断是否需要读取
        # （外部背调不加载公司目录，避免目录路径里带出公司名）
        dirs_to_scan: list[str] = []
        tc = _company.get_trade_company(company_id)
        if tc:
            data_dir = tc.get("data_dir", "")
            if data_dir and Path(data_dir).is_dir():
                dirs_to_scan.append(data_dir)
            if tc.get("extra1"):
                extra = _json_loads(tc["extra1"])
                wd = extra.get("work_dir", "")
                if wd and Path(wd).is_dir() and wd not in dirs_to_scan:
                    dirs_to_scan.append(wd)
        company_libs = _lib.list_by_company(company_id)
        for l in company_libs:
            rp = l.get("root_path", "")
            if rp and Path(rp).is_dir() and rp not in dirs_to_scan:
                dirs_to_scan.append(rp)

        if dirs_to_scan:
            dir_lines = "\n".join(f"  - {d}" for d in dirs_to_scan)
            # 必须用 += 追加：用 = 会把上面「用户指定文件（强制读取 — 最高优先级）」
            # 整块覆盖掉 —— 用户点名文件时那条最强指令会被静默丢弃
            doc_context += (
                f"\n## 可用文档目录\n"
                f"当前公司有以下数据目录，你**可以根据用户问题自行判断**是否需要读取：\n"
                f"{dir_lines}\n\n"
                f"**如果决定读取文件，必须遵守以下规则：**\n"
                f"1. 使用 search_files（target=\"files\", pattern=\"*\", path=<目录绝对路径>）"
                f"列出目录中的所有文件，**不跳过任何文件**\n"
                f"2. 逐个使用 read_file **完整读取每个文件**，文件名不等于内容\n"
                f"3. 每个文件必须读到末尾，如果被截断则用 offset 继续读取\n"
                f"4. 多 sheet 的 Excel 必须读每个 sheet，多页 PDF 必须读每一页\n"
                f"5. **禁止跳过文件或中途截断**——一个被跳过的文件可能就是答案所在\n"
            )

    # 6. Skill system hint — OSINT 类 skill 的注入指令作为 system 层独立传入
    #
    # OSINT **不做**「连续同 skill 走简短提示」的省 token 优化：那套机制依赖模型能
    # 从对话历史里读到上一次的规则，而 OSINT 恰恰不注入历史（见下方第 7 步，理由是
    # 每次背调目标独立）。走了简短提示就等于整个三阶段协议丢失 —— 第二次背调起
    # agent 自由发挥：不查 WHOIS、不查制裁名单、不给来源 URL。
    skill_system_hint: str | None = None
    if matched_name in _OSINT_SKILL_NAMES and matched_skill:
        augment = _skill_router.load_injection_prompt(matched_name)
        if augment is None:
            augment = matched_skill.get("augment_prompt", "")
        if augment:
            skill_system_hint = (
                f"## 当前技能：{matched_name}\n\n{augment}"
            )
        # OSINT skill 的 system hint 已单独抽出，augmented_query 中无需
        # 再拼 [SKILL AUGMENTATION] 块。用原始 query 替代。
        augmented_query = query

    # 7. History & Company Memory block — OSINT 类 skill 不注入历史/内部记忆，每次背调目标独立
    #    非 OSINT 场景注入最近对话历史 + 公司专属 MEMORY.md（跳过与最近历史重复的轮次）
    history_block = ""
    company_memory_block = ""
    if matched_name not in _OSINT_SKILL_NAMES:
        # 估算已有 prompt 长度，动态决定注入多少条历史
        pre_history_chars = (
            len(system_prompt) + len(customer_context) + len(doc_context) +
            len(augmented_query) + 200
        )
        history_block, _ = _get_history_block(
            company_id, pre_history_chars, customer_id=customer_id
        )
        if company_slug:
            # 收集最近历史中已出现的提问前缀，避免同一轮问答重复注入两遍
            recent_q_prefixes: set[str] = set()
            if company_id and history_block:
                for r in _cm.get_recent(company_id, limit=20, customer_id=customer_id) or []:
                    q_txt = (r.get("query") or "").strip()
                    if q_txt:
                        recent_q_prefixes.add(q_txt[:120])
            active_customer_name = ""
            if customer_id and company_id:
                cust_obj = _cust.get(customer_id, company_id=company_id)
                if cust_obj:
                    active_customer_name = str(cust_obj.get("name") or "")
            from trade import memory as _mem_mod

            company_memory_block = _mem_mod.read_company_hermes_memory(
                company_slug,
                customer_name=active_customer_name,
                customer_id=customer_id if active_customer_name else None,
                exclude_queries=recent_q_prefixes,
            )

    # 8. Assemble final user message：system → 客户 → 订单 → 文档库 → 公司记忆 → 历史 → 查询
    # 记忆块与历史块仅做低误伤的强 PII 清洗，保持既有条数与字数上限不变（防多轮失忆）
    final_prompt = system_prompt + customer_context + order_context + doc_context
    if company_memory_block:
        # 注入公司专属 MEMORY.md 中未与最近历史重复的跨会话/导入记忆（经强 PII 清洗）
        final_prompt = f"{final_prompt}\n\n{redact_pii(company_memory_block)}"
    if history_block:
        # 有历史时才注入，避免多余空行（经强 PII 清洗）
        final_prompt = f"{final_prompt}\n\n{redact_pii(history_block)}"

    return f"{final_prompt}\n\n{augmented_query}", skill_system_hint
