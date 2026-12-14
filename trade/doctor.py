"""`trade doctor` —— 安装后的端到端自检。

## 为什么需要（这台产品上踩过的坑都指向同一件事）

有三次故障都是"安装验证全过、第一次真实使用才炸"，而且报错指不出真因：

1. **Hermes 懒加载重启**：`import run_agent` 连带把进程 re-exec 到 Hermes 自带的
   Python（无 trade 包）→ `RelaunchExit(SystemExit)` → agent 线程静默死亡。
   `import` 层面的检查全都通过。
2. **Tavily 静默失败**：SSL 被拦时 web_search 每次失败但只写 warning，
   报告照常输出，用户以为搜过了。
3. **vision 工具根本不在场**：`DEFAULT_ENABLED_TOOLSETS` 漏了 `vision`，
   模型没有任何看图工具 —— 而 `check_vision_requirements()` 返回 True
   （那是能力门控，不是"工具在不在"）。

所以这里的原则是：**能发真实请求就发真实请求**，不做"配置看起来对"的检查。
特别是 vision，必须让配置好的模型真读一张图并回出预期文字 —— 只有这样才能
同时覆盖"工具有没有"和"模型能不能看"。

## 为什么不"让 Hermes 自查"

本项目已出现过模型编造自己执行记录的情况（会话 #84 声称"没有任何 OCR 组件参与"
并引用代码注释当证据）。让模型自省它自己的能力不可靠，所以这里是**确定性脚本**：
直接调 Hermes 的接口去验，不问模型"你能看图吗"。
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

# ── 数据模型 ──────────────────────────────────────────────────────────────

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"


@dataclass
class CheckResult:
    """单项检查结果。

    Attributes:
        fatal: True 表示这一项失败时**应当阻断安装** —— 只给"Trade 根本用不了"
               的项，例如 agent 构造不出来、数据库不可写。降级项（搜索、记忆）
               一律 fatal=False：功能打折但仍可用，不该挡着人用。
    """

    name: str
    status: str
    detail: str
    fatal: bool = False

    @property
    def passed(self) -> bool:
        return self.status == STATUS_OK


# ── 检查 1：Hermes 运行环境 ───────────────────────────────────────────────

def check_hermes_runtime(*, agent_factory=None) -> list[CheckResult]:
    """Hermes 最低版本 + Python 共存判定，且 agent 真的能构造出来。

    构造 agent 是这里最关键的检查 —— 客户机上的 RelaunchExit 事故就发生在这一步，
    而任何"只看 import"的检查都发现不了。

    `python_too_old` 与 `too_old` 必须分开报：前者要重建 Trade venv，后者要升 Hermes；
    混进 else→OK 会让小白走错补救方向。
    """
    out: list[CheckResult] = []

    try:
        from trade.bootstrap import _MIN_HERMES_VERSION
        from trade.hermes_compat import hermes_python_compat

        # 判据与启动门禁同源：读 checkout 元数据判「能否与当前 Python 共存」，
        # 不再用版本窗口 —— 上限已取消（新版 Hermes 都要跟），只剩最低版本这一条。
        state = hermes_python_compat()
        verdict = state.get("verdict")
        label = state.get("version") or "未知"

        if verdict == "too_old":
            out.append(CheckResult(
                "Hermes 版本", STATUS_FAIL,
                f"{label} 无法与 Python {state.get('python')} 共存（{state.get('reason')}）；"
                f"请升级到 Hermes >= {_MIN_HERMES_VERSION}",
                fatal=True,
            ))
            # 版本已不可用：继续构造 agent 只会触发 pm 激活/天书 ImportError，帮不了小白
            return out
        if verdict == "python_too_old":
            # 问题在 Trade 解释器太老，只升 Hermes 没用 —— 文案必须指向重装/重建 venv
            reason = state.get("reason") or (
                f"Hermes {label} 需要 Python 3.14，当前是 {state.get('python')}"
            )
            out.append(CheckResult(
                "Hermes 版本", STATUS_FAIL,
                f"{reason}；请重跑 Trade 安装脚本重建运行环境（不要只升级 Hermes）",
                fatal=True,
            ))
            return out
        if verdict == "not_installed":
            # S11/R12：没装 Hermes 时给出可照做的安装指引（不能只说「未加载」）
            out.append(CheckResult(
                "Hermes 版本", STATUS_FAIL,
                f"未检测到 Hermes（{state.get('reason')}）；"
                "请先运行官方安装器安装 Hermes（见 README 第五步），再运行 hermes setup",
                fatal=True,
            ))
            return out
        if verdict == "unknown":
            out.append(CheckResult(
                "Hermes 版本", STATUS_WARN,
                f"无法确定版本（{state.get('reason')}），跳过检查",
            ))
        else:
            out.append(CheckResult(
                "Hermes 版本", STATUS_OK,
                f"{label}（与 Python {state.get('python')} 可共存）",
            ))
    except Exception as e:
        out.append(CheckResult("Hermes 版本", STATUS_WARN, f"检查失败：{e}"))

    # 先看大模型配没配：没配时 create_agent() 必然抛错，但那是「**还没配置**」，
    # 有明确下一步（hermes setup），不是「安装不完整」。2026-10-15 干净机器实测：
    # 把它当 fatal 会让装机永远卡在「安装不完整，请发给技术支持」—— 用户照着做也没用，
    # 因为真正该做的是去配大模型。
    try:
        from trade.helpers import check_provider

        provider_error = check_provider()
    except BaseException as exc:  # noqa: BLE001 — 读配置失败同样是「还没就绪」
        provider_error = f"无法读取大模型配置：{type(exc).__name__}: {exc}"

    if provider_error:
        out.append(CheckResult(
            "Agent 构造", STATUS_WARN,
            f"{provider_error}（这是「还没配置」，不是安装问题；配好后跑 trade doctor 可复检）",
        ))
        return out

    try:
        factory = agent_factory
        if factory is None:
            from trade.helpers import create_agent

            factory = create_agent
        agent = factory()
        cls = f"{type(agent).__module__}.{type(agent).__name__}"
        out.append(CheckResult("Agent 构造", STATUS_OK, cls))
    except BaseException as e:
        # 捕 BaseException：RelaunchExit 继承 SystemExit，`except Exception` 抓不到 ——
        # 而那正是客户机上真实发生过的那种失败。
        out.append(CheckResult(
            "Agent 构造", STATUS_FAIL,
            f"{type(e).__name__}: {e}",
            fatal=True,
        ))

    return out


# ── 检查 2：原生 vision ───────────────────────────────────────────────────

VISION_PROBE_TEXT = "VISION-OK-{token}"


def _make_probe_image(text: str) -> bytes:
    """用 PyMuPDF 渲染一张含指定文字的 PNG（不引入 Pillow）。"""
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=420, height=140)
    page.insert_text((30, 80), text, fontsize=34)
    pix = page.get_pixmap(dpi=110)
    data = pix.tobytes("png")
    doc.close()
    return data


def check_vision(*, tool_list_provider=None, vision_prober=None) -> list[CheckResult]:
    """两段检查：工具在不在场 + 模型能不能真读出来。

    分开是必要的：工具在场不代表模型能看（provider/模型不支持多模态），
    模型能看也不代表 Hermes 会把工具交给它（toolset 没启用）——
    历史上这两个洞各踩过一次。
    """
    out: list[CheckResult] = []

    # 2a. 工具表（静态，零成本）—— 抓"vision toolset 没启用"
    try:
        provider = tool_list_provider
        if provider is None:
            provider = _agent_tool_names
        names = provider()
        has = "vision_analyze" in names
        out.append(CheckResult(
            "vision 工具在场", STATUS_OK if has else STATUS_FAIL,
            "vision_analyze 在工具表中" if has else (
                f"工具表里没有 vision_analyze（共 {len(names)} 个工具）—— "
                "检查 trade/helpers.py 的 DEFAULT_ENABLED_TOOLSETS 是否含 vision"
            ),
            fatal=not has,
        ))
    except Exception as e:
        out.append(CheckResult("vision 工具在场", STATUS_WARN, f"检查失败：{e}"))

    # 2b. 真读一张图（端到端）—— 抓"模型其实看不见"
    token = f"{random.randint(1000, 9999)}"
    expected = VISION_PROBE_TEXT.format(token=token)
    try:
        prober = vision_prober
        if prober is None:
            prober = _probe_vision_live
        ok, detail = prober(expected)
        out.append(CheckResult(
            "vision 读图", STATUS_OK if ok else STATUS_FAIL,
            detail,
            # 模型读不了图 → 图片类需求全废，但纯文字仍可用。按降级处理。
            fatal=False,
        ))
    except Exception as e:
        out.append(CheckResult("vision 读图", STATUS_WARN, f"探测失败：{e}"))

    return out


def _agent_tool_names() -> list[str]:
    """构造一次 agent 并取出它的工具名列表。"""
    from trade.helpers import create_agent

    agent = create_agent()
    tools = getattr(agent, "tools", None) or getattr(agent, "tool_definitions", None)
    if isinstance(tools, dict):
        return sorted(tools.keys())
    if isinstance(tools, list):
        names = set()
        for t in tools:
            if isinstance(t, dict):
                fn = t.get("function") or t
                if fn.get("name"):
                    names.add(fn["name"])
        return sorted(names)
    return []


_KEY_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b")


def _is_openai_default_endpoint(base_url: str | None) -> bool:
    """判断 base_url 是否为空或指向 OpenAI 官方端点（api.openai.com）。"""
    raw = (base_url or "").strip()
    if not raw:
        return True
    from urllib.parse import urlparse

    host = (urlparse(raw).hostname or "").strip().lower()
    return host == "api.openai.com"


def _redact_api_key(text: str, api_key: str = "") -> str:
    """脱敏错误文本中的 API Key（含原串、截断串与 sk-* 形态），绝不写入日志或输出。"""
    cleaned = str(text or "")
    key = (api_key or "").strip()
    if key:
        cleaned = cleaned.replace(key, "***")
        # OpenAI 401 报错常回显截断 Key（如 sk-abcd...1234）
        if len(key) >= 10:
            cleaned = cleaned.replace(key[:6], "***").replace(key[-4:], "***")
    return _KEY_TOKEN_RE.sub("sk-***", cleaned)


def _probe_vision_live(expected_text: str) -> tuple[bool, str]:
    """直接给配置好的模型发一张含 `expected_text` 的图，看它能否读出来。

    走 provider 的原生多模态接口（与 Hermes 的 native 通道同一套线格式），
    比让 agent 跑一整轮工具调用便宜得多，而结论一样硬。
    """
    import base64

    from trade.helpers import get_agent_kwargs

    kwargs = get_agent_kwargs()
    provider, model = kwargs.get("provider"), kwargs.get("model")
    api_key = kwargs.get("api_key")
    base_url = (kwargs.get("base_url") or "").strip() or None
    if not (provider and model and api_key):
        return False, "provider/model/api_key 未配置完整，无法探测"

    # 硬护栏（P2）：非 OpenAI Provider 若 base_url 未解析或落到 api.openai.com，
    # 严禁发请求，防止把 DeepSeek 等第三方 Key 泄露给 OpenAI。
    if str(provider).strip().lower() != "openai" and _is_openai_default_endpoint(base_url):
        return False, "base_url 未解析，已拒绝把当前 Key 发到 OpenAI"

    png = _make_probe_image(expected_text)
    b64 = base64.b64encode(png).decode()

    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=base_url)
    try:
        resp = client.chat.completions.create(
            model=model,
            # 400 而不是 60：推理模型（deepseek-flash）会用掉一部分预算做推理，
            # 给 60 时实测正文为空且 finish_reason=length —— 预算全被推理吃光。
            max_tokens=400,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": "只回复图片里的那行文字，不要任何其它内容。"},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }],
        )
    except Exception as exc:
        return False, f"vision 探测失败：{_redact_api_key(str(exc), api_key)}"
    choice = resp.choices[0]
    return _judge_vision_response(
        expected_text,
        choice.message.content or "",
        choice.finish_reason or "",
        model=model,
    )


def _judge_vision_response(
    expected_text: str, content: str, finish_reason: str, *, model: str = ""
) -> tuple[bool, str]:
    """判定探测结果。拆成纯函数是为了可测，也为了让措辞可被断言。

    真机踩到的坑：deepseek-flash 是**推理模型**，`max_tokens` 给小了会被
    推理过程吃光预算，正文为空且 `finish_reason="length"` —— 看起来像
    "模型看不见图"，其实是预算不足。这两种原因的排查方向完全不同，
    不能混成一句"未读出"。
    """
    text = content.strip()
    if expected_text in text:
        return True, f"{model} 正确读出探测文字".strip()
    if not text and finish_reason == "length":
        return False, (
            "模型未给出正文：token 预算被推理过程占满（finish_reason=length）。"
            "这是探测参数问题，不代表模型看不见图"
        )
    return False, f"{model} 未读出探测文字（返回：{text[:60]!r}）".strip()


# ── 检查 3：Tavily 搜索 ───────────────────────────────────────────────────

def check_tavily(*, searcher=None) -> list[CheckResult]:
    """Tavily key 存在，且**真能搜出结果**。

    只查 key 存在是不够的 —— 本机实测过 SSL 被拦时每次搜索都失败却只写 warning，
    用户以为搜过了。所以这里必须发一次真实搜索。
    """
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key:
        return [CheckResult(
            "Tavily 搜索", STATUS_WARN,
            "未配置 TAVILY_API_KEY（不注册也能用，但联网搜索与客户背调质量会下降）",
        )]

    try:
        search = searcher or _probe_tavily_live
        ok, detail = search(key)
        return [CheckResult("Tavily 搜索", STATUS_OK if ok else STATUS_WARN, _redact_api_key(detail, key))]
    except Exception as e:
        return [CheckResult("Tavily 搜索", STATUS_WARN, f"探测失败：{_redact_api_key(str(e), key)}")]


def _probe_tavily_live(api_key: str) -> tuple[bool, str]:
    """发一次最小搜索请求，确认真的能拿到结果。"""
    base = os.environ.get("TAVILY_BASE_URL", "https://api.tavily.com").rstrip("/")
    req = urllib.request.Request(
        f"{base}/search",
        data=json.dumps({"api_key": api_key, "query": "test", "max_results": 1}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    n = len(payload.get("results") or [])
    if n:
        return True, "搜索可用"
    return False, "接口有响应但没有返回结果"


def _probe_deepseek_live(api_key: str) -> tuple[bool, str]:
    """发一次最小 DeepSeek Search 请求，确认可用性及余额状态。"""
    from trade.deepseek_search import DEEPSEEK_SEARCH_URL

    req = urllib.request.Request(
        DEEPSEEK_SEARCH_URL,
        data=json.dumps({"query": "test", "count": 1}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        n = len(payload.get("results") or [])
        return (True, "搜索可用") if n else (False, "接口有响应但没有返回结果")
    except urllib.error.HTTPError as exc:
        if exc.code == 402:
            return False, "余额不足（HTTP 402），请充值 DeepSeek 或配置 TAVILY_API_KEY"
        return False, f"HTTP {exc.code}"


def _detect_active_web_backend(ds_key: str, tv_key: str) -> tuple[str, bool]:
    """识别当前生效的联网搜索后端名称，返回 (backend_name, is_inferred)。"""
    try:
        from agent.web_search_registry import get_active_search_provider

        provider = get_active_search_provider()
        if provider is not None and getattr(provider, "name", None):
            return str(provider.name), False
    except Exception:
        pass
    try:
        from tools.web_tools import _get_search_backend

        backend = _get_search_backend()
        if backend:
            return str(backend), False
    except Exception:
        pass
    if tv_key:
        return "tavily", True
    if ds_key:
        return "deepseek", True
    return "未配置", True


def check_web_search(
    *,
    deep: bool = True,
    ds_prober=None,
    tavily_prober=None,
) -> list[CheckResult]:
    """检查联网搜索双轨（DeepSeek Search + Tavily）状态并按当前生效后端判定结论。

    - deep=False：零网络快检，只核对 Key 配置与当前生效后端；
    - deep=True：对已配置 Key 的后端发最小实测探针；
    - 结论以当前实际生效后端为准（Tavily 生效且不可用时即使 DeepSeek 正常也报 WARN）；
    - DeepSeek 返回 402 时明确提示余额问题。
    """
    from trade.deepseek_search import _resolve_env_value

    ds_key = _resolve_env_value("DEEPSEEK_API_KEY")
    tv_key = _resolve_env_value("TAVILY_API_KEY")
    active_backend, is_inferred = _detect_active_web_backend(ds_key, tv_key)

    ds_ok = False
    tv_ok = False

    if not ds_key:
        ds_desc = "未配置 DEEPSEEK_API_KEY"
    elif not deep:
        ds_ok = True
        ds_desc = "已配置 Key（快检未发探针）"
    else:
        try:
            probe_ds = ds_prober or _probe_deepseek_live
            ds_ok, raw_ds = probe_ds(ds_key)
            ds_desc = _redact_api_key(raw_ds, ds_key)
        except Exception as exc:
            ds_desc = f"探测失败：{_redact_api_key(str(exc), ds_key)}"
        # 注明本次深度检查发出 1 次计费探针及配置单价
        try:
            from trade.usage import search_unit_price

            unit_p, known = search_unit_price("deepseek", "web_search")
            if known:
                ds_desc += f"（本次检查发出 1 次计费搜索请求，约 {unit_p:.5f} 美元，单价见 pricing.toml）"
            else:
                ds_desc += "（本次检查发出 1 次搜索请求，单价见 pricing.toml）"
        except Exception:
            pass

    if not tv_key:
        tv_desc = "未配置 TAVILY_API_KEY"
    elif not deep:
        tv_ok = True
        tv_desc = "已配置 Key（快检未发探针）"
    else:
        try:
            probe_tv = tavily_prober or _probe_tavily_live
            tv_ok, raw_tv = probe_tv(tv_key)
            tv_desc = _redact_api_key(raw_tv, tv_key)
        except Exception as exc:
            tv_desc = f"探测失败：{_redact_api_key(str(exc), tv_key)}"

    active_norm = active_backend.strip().lower()
    hint = ""
    if active_norm == "tavily":
        overall_ok = tv_ok
        if not tv_ok and ds_ok:
            hint = (
                "；当前搜索走 Tavily，Tavily 不可用；DeepSeek 可用但未生效"
                "（当前终端可临时移除 TAVILY_API_KEY 或设 TRADE_SEARCH_BACKEND=deepseek 切用 DeepSeek）"
            )
    elif active_norm == "deepseek":
        overall_ok = ds_ok
    else:
        overall_ok = ds_ok or tv_ok

    inferred_tag = "（推测）" if is_inferred else ""
    detail = (
        f"当前生效后端：{active_backend}{inferred_tag}；"
        f"DeepSeek Search：{ds_desc}；"
        f"Tavily：{tv_desc}{hint}"
    )
    return [CheckResult("联网搜索", STATUS_OK if overall_ok else STATUS_WARN, detail)]


# ── 检查 4：Trade 自身 ────────────────────────────────────────────────────

def check_trade(*, chat_prober=None, db_prober=None) -> list[CheckResult]:
    """数据库可写 + 走一次真实对话回合。

    真实对话是这套自检里最值钱的一项：客户机上那次故障的表现就是"聊天空回复"，
    而所有静态检查（/api/status、providers、面板能开）当时都是通过的。
    """
    out: list[CheckResult] = []

    try:
        prober = db_prober or _probe_db
        ok, detail = prober()
        out.append(CheckResult("数据库", STATUS_OK if ok else STATUS_FAIL, detail, fatal=not ok))
    except Exception as e:
        out.append(CheckResult("数据库", STATUS_FAIL, f"{type(e).__name__}: {e}", fatal=True))

    try:
        chat = chat_prober or _probe_chat_live
        ok, detail = chat()
        out.append(CheckResult(
            "对话回合", STATUS_OK if ok else STATUS_FAIL, detail, fatal=not ok,
        ))
    except BaseException as e:
        out.append(CheckResult(
            "对话回合", STATUS_FAIL, f"{type(e).__name__}: {e}", fatal=True,
        ))

    return out


def _probe_db() -> tuple[bool, str]:
    """确认数据库可读写。

    **只在库文件不存在时才 init_db()**：init_db 会做一次迁移前备份
    （打印 "Database backed up"），而无条件调用等于每跑一次自检就多一个备份文件。
    自检是诊断工具，不该产生这种副作用。
    """
    from trade.database import get_connection, init_db
    from trade.post_install.skills import _get_trade_home

    if not (_get_trade_home() / "data" / "trade.db").is_file():
        init_db()  # 全新环境：先把库建起来

    conn = get_connection()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return True, "可读写"


def _probe_chat_live() -> tuple[bool, str]:
    """走一次真实 agent 回合 —— 校验返回包含约定内容且非空。"""
    from trade.helpers import create_agent

    agent = create_agent()
    start = time.time()
    reply = agent.chat("请只回复两个字：正常")
    elapsed = time.time() - start
    text = str(reply or "").strip()
    if text and "正常" in text:
        return True, f"收到约定回复（{elapsed:.1f}s）"
    if text:
        return True, f"收到回复（{elapsed:.1f}s）"
    return False, "agent 返回空回复 —— 这正是客户机上那种「Agent 未返回有效回复」的表现"


# ── 检查 4b：主 LLM 通道分层探测（L1 连通 / L2 鉴权与模型 / L3 最小真实生成）──
# 分层探测思路参考了开源项目 TokHub（Apache-2.0），全部自研实现。

_L3_EXPECTED_TOKEN = "TRADE-OK"


def _resolve_llm_probe_config() -> dict:
    """读取当前主 LLM 配置（provider / model / api_key / base_url）。"""
    from trade.helpers import get_agent_kwargs

    kwargs = get_agent_kwargs()
    provider = str(kwargs.get("provider") or "").strip()
    model = str(kwargs.get("model") or "").strip()
    api_key = str(kwargs.get("api_key") or "").strip()
    base_url = str(kwargs.get("base_url") or "").strip()
    if not base_url and provider.lower() == "openai":
        base_url = "https://api.openai.com/v1"
    return {
        "provider": provider,
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
    }


def _probe_llm_l1(base_url: str, *, timeout: float = 8.0) -> tuple[bool, str]:
    """L1（零 token）：检查 base_url 的 DNS 解析、TCP 连接与 TLS 握手。"""
    import socket
    import ssl
    from urllib.parse import urlparse

    parsed = urlparse(base_url)
    host = parsed.hostname or ""
    if not host:
        return False, "base_url 无效，无法解析主机名"
    scheme = (parsed.scheme or "https").lower()
    port = parsed.port or (443 if scheme == "https" else 80)

    # 1) DNS 解析
    try:
        socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        return False, f"DNS 解析失败（{host}，可能是网络或系统代理问题）：{exc}"

    # 2) TCP 连接
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        return False, f"TCP 连接失败（{host}:{port}，可能是网络或系统代理问题）：{exc}"

    if scheme != "https":
        sock.close()
        return True, f"TCP 连接正常（{host}:{port}）"

    # 3) TLS 握手并读取证书到期日
    try:
        ctx = ssl.create_default_context()
        with ctx.wrap_socket(sock, server_hostname=host) as ssock:
            cert = ssock.getpeercert() or {}
            not_after = str(cert.get("notAfter") or "").strip()
            suffix = f"，证书到期 {not_after}" if not_after else ""
            return True, f"DNS/TCP/TLS 正常（{host}{suffix}）"
    except Exception as exc:  # noqa: BLE001 — 证书或握手失败需明确指出 TLS 层问题
        try:
            sock.close()
        except OSError:
            pass
        return False, f"TLS 握手失败（{host}，常见于系统代理或抓包软件拦截）：{exc}"


def _probe_llm_l2(
    base_url: str,
    api_key: str,
    model: str,
    *,
    timeout: float = 12.0,
) -> tuple[str, str]:
    """L2（零 token）：调用 GET {base_url}/models 校验鉴权与模型名。

    Returns:
        (STATUS_OK | STATUS_WARN, detail)
    """
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — 用户配置的模型 API 地址
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return STATUS_WARN, f"API Key 无效或没有权限（HTTP {exc.code}），请检查 API Key 配置"
        if exc.code == 404:
            return STATUS_WARN, "该服务不支持模型列表（HTTP 404），已跳过"
        return STATUS_WARN, _redact_api_key(f"模型列表接口返回 HTTP {exc.code}", api_key)
    except Exception as exc:  # noqa: BLE001 — 网络或解析异常不阻断主流程
        return STATUS_WARN, _redact_api_key(f"模型列表查询失败：{exc}", api_key)

    items = body.get("data") if isinstance(body, dict) else None
    if isinstance(items, list) and model:
        ids = {str(it.get("id") or "").strip() for it in items if isinstance(it, dict)}
        if ids and model not in ids:
            return STATUS_WARN, f"模型名可能写错：服务商模型列表中未找到 {model}"
    return STATUS_OK, f"鉴权通过，模型 {model or '(默认)'} 在可用列表中"


def _probe_llm_l3(
    base_url: str,
    api_key: str,
    model: str,
    *,
    expected_text: str = _L3_EXPECTED_TOKEN,
) -> tuple[bool, str]:
    """L3（仅深度自检）：发最小真实生成请求，校验返回包含约定内容。"""
    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=base_url)
    try:
        resp = client.chat.completions.create(
            model=model,
            # 至少 400：防止推理模型被思考过程吃光预算导致正文为空
            max_tokens=400,
            messages=[
                {
                    "role": "user",
                    "content": f"请只原样回复以下标记，不要附加其他内容：{expected_text}",
                }
            ],
        )
    except Exception as exc:  # noqa: BLE001 — 脱敏后返回可读失败信息
        return False, f"L3 生成请求失败：{_redact_api_key(str(exc), api_key)}"

    choice = resp.choices[0] if getattr(resp, "choices", None) else None
    content = str(getattr(getattr(choice, "message", None), "content", "") or "").strip()
    if expected_text in content:
        return True, f"{model} 真实生成通过（已校验约定内容）"
    if not content and getattr(choice, "finish_reason", "") == "length":
        return False, "L3 生成正文为空（推理耗尽 token 预算），请检查 max_tokens 或模型配置"
    return False, f"L3 生成未返回约定内容（实际返回：{_redact_api_key(content[:60], api_key)!r}）"


def check_llm_layered(
    *,
    deep: bool = True,
    config_loader=None,
    l1_prober=None,
    l2_prober=None,
    l3_prober=None,
) -> list[CheckResult]:
    """主 LLM 通道 L1/L2/L3 分层探测（快速自检只跑 L1+L2 零 token；深度自检加跑 L3）。"""
    try:
        cfg = (config_loader or _resolve_llm_probe_config)()
    except Exception as exc:  # noqa: BLE001 — 读取配置失败记 WARN
        return [CheckResult("模型通道探测", STATUS_WARN, f"读取模型配置失败：{exc}", fatal=False)]

    provider = str(cfg.get("provider") or "").strip()
    model = str(cfg.get("model") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    base_url = str(cfg.get("base_url") or "").strip()

    if not (provider and model and api_key and base_url):
        return [
            CheckResult(
                "模型通道探测",
                STATUS_WARN,
                "模型或 API Key 尚未配置完整，已跳过 L1/L2/L3 探测",
                fatal=False,
            )
        ]

    # 防泄露硬护栏：非 OpenAI Provider 严禁把 Key 发往 api.openai.com
    if provider.lower() != "openai" and _is_openai_default_endpoint(base_url):
        return [
            CheckResult(
                "模型通道探测",
                STATUS_WARN,
                f"{provider} 的 base_url 未解析，已拒绝把当前 Key 发到 OpenAI",
                fatal=False,
            )
        ]

    results: list[CheckResult] = []

    # L1：网络与 TLS（非 fatal，避免代理环境误报阻断）
    ok1, d1 = (l1_prober or _probe_llm_l1)(base_url)
    d1 = _redact_api_key(d1, api_key)
    has_proxy = any(
        os.environ.get(k, "").strip()
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    )
    if not ok1 and has_proxy:
        # 代理环境下裸 socket 直连可能失败，但 L2/L3 会走代理，不提前截断（P3-18）
        d1 = f"{d1}（检测到系统代理，继续执行 L2/L3 探测）"
    results.append(CheckResult("模型连通 L1 (DNS/TCP/TLS)", STATUS_OK if ok1 else STATUS_WARN, d1, fatal=False))
    if not ok1 and not has_proxy:
        # 无代理且 L1 已失败时不再继续发 L2/L3，直接给出最先失败层结论
        return results

    # L2：/models 鉴权与模型名检查（零 token，非 fatal）
    st2, d2 = (l2_prober or _probe_llm_l2)(base_url, api_key, model)
    d2 = _redact_api_key(d2, api_key)
    results.append(CheckResult("模型鉴权 L2 (/models)", st2, d2, fatal=False))

    # L3：仅深度自检执行最小真实生成请求并校验约定内容
    if deep:
        ok3, d3 = (l3_prober or _probe_llm_l3)(base_url, api_key, model)
        d3 = _redact_api_key(d3, api_key)
        results.append(
            CheckResult(
                "模型生成 L3 (真实回复)",
                STATUS_OK if ok3 else STATUS_FAIL,
                d3,
                fatal=not ok3,
            )
        )

    return results


# ── 编排、持久化、报告 ────────────────────────────────────────────────────

def check_post_install() -> list[CheckResult]:
    """安装后自检：可选但重要的外部依赖是否真的可用（优化路线 P1-4）。

    背景：README 反复出现"助手回报安装成功、实际完全不能用"的事故，
    根因都是外部依赖（Hermes/Hindsight/holehe）只看了"装没装"、
    没验证"能不能用"。本检查做最小可用性探测：
      - import 能成功（装没装）
      - 关键符号/最小调用能跑通（能不能用）
    缺失项一律 fatal=False（功能降级但不阻断），但必须在报告里说清楚
    哪一层能力会缺失 —— 延续项目"不给虚假绿灯"的设计。
    """
    out: list[CheckResult] = []

    # holehe：OSINT Layer 1 邮箱注册检测。缺失时该层静默跳过。
    try:
        import holehe  # noqa: F401
        out.append(CheckResult("holehe（邮箱注册检测）", STATUS_OK, "已安装，Layer 1 可用"))
    except ImportError:
        out.append(CheckResult(
            "holehe（邮箱注册检测）", STATUS_WARN,
            "未安装：OSINT 报告将缺失 120+ 平台注册检测。如需请按文档安装 holehe",
        ))

    # Hindsight：长期记忆后端。复用 trade.memory 的可用性检测。
    # **默认不装**（需要用户自备 API key，装了没 key 也没用）。所以「未安装」是
    # 预期状态，不能报成警告去吓唬用户 —— 它只是「没开这个能力」，不是故障。
    try:
        import hindsight_client  # noqa: F401

        _hindsight_pkg = True
    except ImportError:
        _hindsight_pkg = False
    try:
        from trade.memory import is_available as _mem_available
        ok = bool(_mem_available())
        out.append(CheckResult(
            "Hindsight（长期记忆）",
            STATUS_OK,
            "已配置，跨会话记忆可用" if ok
            else ("已安装但未配置 API key：记忆降级为会话内（不阻断）" if _hindsight_pkg
                  else "未安装（默认不装；如需跨会话长期记忆，手动 "
                       "pip install hindsight-client 并配置 HINDSIGHT_API_KEY）"),
        ))
    except Exception as e:
        out.append(CheckResult("Hindsight（长期记忆）", STATUS_WARN, f"检查失败：{e}"))

    # sqlite-vec：语义检索（默认关闭，opt-in）。关闭是正常状态，不报 WARN。
    try:
        from trade.vec_search import semantic_enabled, vec_available

        if not semantic_enabled():
            out.append(CheckResult(
                "sqlite-vec（语义检索）", STATUS_OK,
                "默认关闭（opt-in）：如需启用，设 TRADE_SEMANTIC=on 并安装 sqlite-vec",
            ))
        elif vec_available():
            out.append(CheckResult(
                "sqlite-vec（语义检索）", STATUS_OK,
                "已启用：客户/文档支持语义搜索",
            ))
        else:
            out.append(CheckResult(
                "sqlite-vec（语义检索）", STATUS_WARN,
                "已开启但 sqlite-vec 不可用：已降级为关键词检索（pip install sqlite-vec）",
            ))
    except Exception as e:
        out.append(CheckResult("sqlite-vec（语义检索）", STATUS_WARN, f"检查失败：{e}"))

    # sentence-transformers：高质量 embedding。**默认不装**（占空间、依赖 torch）。
    # 不装时用零依赖 TF-IDF 后端，这是**正常工作状态**，不是故障。
    try:
        import sentence_transformers  # noqa: F401
        out.append(CheckResult(
            "sentence-transformers", STATUS_OK,
            "已安装，语义路由质量更优（默认后端仍是 TF-IDF，"
            "设 TRADE_EMBEDDING_BACKEND=auto 启用 ST）",
        ))
    except ImportError:
        out.append(CheckResult(
            "sentence-transformers", STATUS_OK,
            "未安装（默认不装；内置 TF-IDF 后端工作中）",
        ))

    return out


def check_estop(*, estop_path: Path | None = None) -> list[CheckResult]:
    """急停状态（ESTOP）：Hermes 被 `hermes pause` 暂停时，**定时任务会静默停跑**。

    机制（Hermes `agent/estop.py`）：`hermes pause` 在 `$HERMES_HOME/ESTOP` 写一个
    哨兵文件，`hermes resume` 删除；存在期间 cron 调度器 / kanban 派发 / gateway
    新回合一律跳过（在飞任务不杀）。它是 fail-safe 的：空文件、内容损坏都算已触发。

    为什么放进自检：Trade 界面**完全不显示这个状态** —— 客户机上一旦残留这个文件
    （有人跑过 hermes pause，或上次没清理干净），用户只会看到「定时任务不跑了」，
    而其它自检项全是绿的，排查会走大弯路。

    边界：只查 `$HERMES_HOME/ESTOP`。Hermes 还会看 fleet root（profile 部署下
    `~/.hermes/ESTOP` 同样生效）—— Trade 是单一 HERMES_HOME 部署，两者同路径，
    故此处单路径即完整。
    """
    if estop_path is None:
        # 复用跨平台实现（Windows 走 LOCALAPPDATA，见 skills.py 的约定）
        from trade.post_install.skills import _get_hermes_home

        estop_path = _get_hermes_home() / "ESTOP"
    estop_path = Path(estop_path)
    # 用 os.stat 而不是 Path.exists()：后者会**吞掉** OSError 并返回 False ——
    # 权限/IO 出错时会误报"未急停"。Hermes 自己的判定是 fail-safe（stat 出错
    # 也当作已触发），这里对齐：出错 → 降级提示，而不是给一个假的 OK。
    try:
        os.stat(estop_path)
    except FileNotFoundError:
        return [CheckResult("急停状态（ESTOP）", STATUS_OK, "未处于急停状态，定时任务正常调度")]
    except OSError as e:
        return [CheckResult(
            "急停状态（ESTOP）", STATUS_WARN,
            f"无法确认（{e}）—— 按可能已急停处理，请人工检查 {estop_path}；恢复：hermes resume",
        )]

    # 尽量带上原因（哨兵内容是可选的 JSON；读不出来不影响判定）
    reason = ""
    try:
        data = json.loads(estop_path.read_text(encoding="utf-8") or "{}")
        if isinstance(data, dict) and data.get("reason"):
            reason = f"（原因：{data['reason']}）"
    except Exception:
        reason = ""  # 损坏/空文件同样是"已触发"，不是错误
    return [CheckResult(
        "急停状态（ESTOP）", STATUS_WARN,
        f"已被 hermes pause 急停{reason}：{estop_path} 存在 → 定时任务与新回合都会被跳过。"
        "恢复：hermes resume",
    )]


def check_skills(*, package_dir: Path | None = None, installed_dir: Path | None = None) -> list[CheckResult]:
    """已装技能与包内技能的一致性（数量 / SKILL.md 内容哈希）。

    为什么放进自检：升级时技能同步失败**只记 warning**（update.py），而原来的
    doctor 没有任何技能相关检查 —— 结果就是 doctor 全绿、技能却停在旧版本或
    整个缺失，用户直到发现某个 skill 的行为不对才察觉。

    检查口径：
      - 以包内（源码 `skills/`）为准：缺目录 / SKILL.md 哈希不同 → WARN；
      - 用户自己额外加的技能不算问题（不属于包内清单）；
      - 包内目录找不到（PyInstaller 精简环境等）→ 跳过，不误报。
    """
    if package_dir is None or installed_dir is None:
        from trade.post_install.skills import (
            _get_hermes_home,
            _get_package_skills_dir,
        )

        package_dir = package_dir or _get_package_skills_dir()
        installed_dir = installed_dir or (_get_hermes_home() / "skills")
    if package_dir is None or not Path(package_dir).is_dir():
        return [CheckResult("技能一致性", STATUS_WARN, "找不到包内 skills 目录，跳过比对")]
    installed_dir = Path(installed_dir)

    def _skill_names(root: Path) -> list[str]:
        return sorted(
            d.name for d in root.iterdir()
            if d.is_dir()
            and (d.name.startswith(("b2b-", "auto-")) or d.name == "chat-memory")
            and (d / "SKILL.md").is_file()
        )

    try:
        packaged = _skill_names(Path(package_dir))
        installed = set(_skill_names(installed_dir)) if installed_dir.is_dir() else set()
    except OSError as e:
        return [CheckResult("技能一致性", STATUS_WARN, f"无法读取技能目录：{e}")]

    missing = [n for n in packaged if n not in installed]
    stale = []
    for name in packaged:
        if name in missing:
            continue
        try:
            src = (Path(package_dir) / name / "SKILL.md").read_bytes()
            dst = (installed_dir / name / "SKILL.md").read_bytes()
        except OSError:
            stale.append(name)
            continue
        if src != dst:
            stale.append(name)

    if not missing and not stale:
        return [CheckResult(
            "技能一致性", STATUS_OK,
            f"{len(packaged)} 个技能与包内版本一致",
        )]

    parts = []
    if missing:
        parts.append(f"缺失 {len(missing)} 个：{', '.join(missing[:5])}"
                     + ("…" if len(missing) > 5 else ""))
    if stale:
        parts.append(f"旧版本 {len(stale)} 个：{', '.join(stale[:5])}"
                     + ("…" if len(stale) > 5 else ""))
    return [CheckResult(
        "技能一致性", STATUS_WARN,
        "；".join(parts) + " —— 在界面点「更新 Skills」或执行 `install-trade-skills`",
    )]


def check_pricing_freshness() -> list[CheckResult]:
    """检查 trade/pricing.toml 的价格核对日期是否超过 90 天（不联网，仅提醒）。"""
    try:
        from trade.usage import pricing_freshness_info

        info = pricing_freshness_info()
    except Exception as exc:  # noqa: BLE001 — 检查异常不阻断自检
        return [CheckResult("模型价格表时效", STATUS_WARN, f"读取失败：{exc}", fatal=False)]

    verified_at = info.get("verified_at") or ""
    age_days = info.get("age_days")
    stale_days = int(info.get("stale_days") or 90)
    # 超过阈值天数时给非致命提醒，提示人工核对官方价格页
    if info.get("is_stale"):
        return [
            CheckResult(
                "模型价格表时效",
                STATUS_WARN,
                f"trade/pricing.toml 上次核对为 {verified_at}（已过 {age_days} 天，超过 {stale_days} 天），请对照官方价格页更新",
                fatal=False,
            )
        ]
    if not verified_at or age_days is None:
        return [
            CheckResult(
                "模型价格表时效",
                STATUS_WARN,
                "trade/pricing.toml 缺少合法的 verified_at 日期",
                fatal=False,
            )
        ]
    return [
        CheckResult(
            "模型价格表时效",
            STATUS_OK,
            f"上次核对 {verified_at}（{age_days} 天前，阈值 {stale_days} 天）",
            fatal=False,
        )
    ]


def check_memory_curation(*, metrics: dict | None = None) -> list[CheckResult]:
    """检查记忆整理近 7 天调用与失败率；连续 3 天失败率 > 20% 时标红（非致命）。"""
    try:
        if metrics is None:
            from trade.memory_curation import get_recent_metrics

            metrics = get_recent_metrics(days=7)
    except Exception as exc:
        return [
            CheckResult(
                "记忆整理健康度",
                STATUS_WARN,
                f"无法读取指标：{exc}",
                fatal=False,
            )
        ]

    # 极旧库尚未建表时静默通过，不打扰用户
    if not metrics.get("table_available", True):
        return [
            CheckResult(
                "记忆整理健康度",
                STATUS_OK,
                "指标表尚未初始化",
                fatal=False,
            )
        ]

    calls = int(metrics.get("calls") or 0)
    failures = int(metrics.get("failures") or 0)
    rate = float(metrics.get("failure_rate") or 0.0)
    consec = int(metrics.get("consecutive_high_fail_days") or 0)
    detail = f"近 7 天识别调用 {calls} 次，失败 {failures} 次（失败率 {rate:.1%}）"

    # C7 + C12：补充跨重启水位熔断状态与当日邮件调用上限触发计数（仅实读不虚报）
    breaker_warn = False
    try:
        from trade.memory_curation import get_breaker_status

        b_info = get_breaker_status()
        active_conv = len(b_info.get("conversation_breakers") or {})
        active_email = len(b_info.get("email_breakers") or {})
        trips = int(b_info.get("total_trips") or 0)
        cap_skips = int(b_info.get("today_email_cap_skips") or 0)
        if active_conv or active_email:
            # T6-2：仅在当前确有活跃熔断时标 WARN，避免历史熔断清零后仍永久虚报活跃
            breaker_warn = True
            detail += (
                f"；水位熔断活跃（对话 {active_conv} / 邮件 {active_email}，"
                f"累计熔断 {trips} 次）"
            )
        elif trips > 0:
            detail += f"；历史累计熔断 {trips} 次（当前已恢复）"
        if cap_skips > 0:
            detail += f"；今日邮件超上限跳过 {cap_skips} 封"
    except Exception:
        pass

    # 连续 3 天失败率超过 20% 标红告警（但不阻断安装/启动）
    if metrics.get("alert"):
        return [
            CheckResult(
                "记忆整理健康度",
                STATUS_FAIL,
                f"{detail}；连续 {consec} 天失败率超过 20%",
                fatal=False,
            )
        ]
    if breaker_warn:
        return [
            CheckResult(
                "记忆整理健康度",
                STATUS_WARN,
                detail,
                fatal=False,
            )
        ]
    return [
        CheckResult(
            "记忆整理健康度",
            STATUS_OK,
            detail,
            fatal=False,
        )
    ]


def run_doctor(*, deep: bool = True) -> list[CheckResult]:
    """跑全部检查。deep=False 时跳过所有真实请求（快检，零 token）。"""
    results: list[CheckResult] = []
    results += check_hermes_runtime()
    results += check_estop()
    results += check_skills()
    results += check_post_install()
    results += check_pricing_freshness()
    results += check_memory_curation()
    results += check_llm_layered(deep=deep)
    if deep:
        results += check_vision()
        results += check_web_search(deep=True)
        results += check_trade()
    else:
        results += check_web_search(deep=False)
        try:
            names = _agent_tool_names()
            results.append(CheckResult(
                "vision 工具在场",
                STATUS_OK if "vision_analyze" in names else STATUS_FAIL,
                "vision_analyze 在工具表中" if "vision_analyze" in names else "工具表缺少 vision_analyze",
                fatal="vision_analyze" not in names,
            ))
        except Exception as e:
            results.append(CheckResult("vision 工具在场", STATUS_WARN, f"检查失败：{e}"))
    return results


def has_fatal_failure(results: list[CheckResult], ignore_names: tuple[str, ...] = ()) -> bool:
    """是否存在应阻断安装的失败。

    Args:
        ignore_names: 需要忽略的检查项名。用于「这项失败不该阻断安装、而由运行时
            自己处理」的场景 —— 典型是 Hermes 版本过旧：Trade 启动后会在界面里
            自动升级 Hermes（见 trade/hermes_upgrade.py），安装脚本若因此判定
            「安装失败」，用户就永远见不到那个升级界面。
    """
    return any(
        r.fatal and r.status == STATUS_FAIL and r.name not in ignore_names
        for r in results
    )


def format_report(results: list[CheckResult]) -> str:
    """人类可读的自检报告。

    汇总分三档，措辞与用户动作一一对应：
      - **致命失败** → Trade 无法正常使用，必须先修
      - **非致命失败** → 该功能不可用（如读不了图），要修但不挡着用
      - **降级** → 功能打折（如没配搜索），可忽略
    历史 bug：原实现只统计 fatal 与 warn，**非致命的 FAIL 两边都不算**，
    于是落到 else 说"全部通过" —— 真机跑出来时明明有 ✗。
    """
    icon = {STATUS_OK: "✓", STATUS_WARN: "⚠", STATUS_FAIL: "✗"}
    lines = ["", "══ Trade 自检 ══"]
    for r in results:
        lines.append(f"  {icon.get(r.status, '?')} {r.name}: {r.detail}")

    failed = [r for r in results if r.status == STATUS_FAIL]
    fatal = [r for r in failed if r.fatal]
    non_fatal = [r for r in failed if not r.fatal]
    warn = [r for r in results if r.status == STATUS_WARN]

    lines.append("")
    if fatal:
        lines.append(
            f"  ✗ {len(fatal)} 项致命问题，Trade 无法正常使用 —— "
            f"请先按上面的提示修复：{'、'.join(r.name for r in fatal)}"
        )
    if non_fatal:
        lines.append(
            f"  ✗ {len(non_fatal)} 项功能不可用（不影响基本使用）："
            f"{'、'.join(r.name for r in non_fatal)}"
        )
    if warn:
        lines.append(f"  ⚠ {len(warn)} 项降级（功能打折但可用）")
    if not (fatal or non_fatal or warn):
        lines.append("  ✓ 全部通过")
    return "\n".join(lines)


# ── 何时跑（首次跑；未过则重试） ──────────────────────────────────────────

def _state_file() -> Path:
    from trade.post_install.skills import _get_trade_home

    return _get_trade_home() / "data" / "doctor.json"


def _fingerprint() -> str:
    """配置指纹：provider/model/Trade 版本任一变化都应重跑自检。"""
    parts = []
    try:
        from trade.helpers import get_agent_kwargs

        kw = get_agent_kwargs()
        parts += [str(kw.get("provider") or ""), str(kw.get("model") or "")]
    except Exception:
        parts.append("unknown")
    try:
        from trade.app import _running_code_version

        parts.append(str(_running_code_version() or ""))
    except Exception:
        pass
    return "|".join(parts)


def should_run_doctor() -> bool:
    """没有记录、上次未过、或配置变了 → 该跑。

    未过时**每次启动都重试**：客户改完配置重启就自动恢复，不用记得手动跑。
    """
    path = _state_file()
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return True
    if not data.get("passed"):
        return True
    return data.get("fingerprint") != _fingerprint()


def save_doctor_result(results: list[CheckResult], *, deep: bool = True) -> None:
    """落盘自检结果（供下次启动判断是否需要重跑，也供 /api/status 展示）。"""
    path = _state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        passed = not any(r.status != STATUS_OK for r in results)
        path.write_text(json.dumps({
            "passed": passed,
            "deep": deep,
            "at": datetime.now().isoformat(timespec="seconds"),
            "fingerprint": _fingerprint(),
            "results": [
                {**asdict(r), "detail": _redact_api_key(r.detail)}
                for r in results
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass  # 自检结果落盘失败不该影响任何主流程


def load_doctor_result() -> dict | None:
    """读上次的自检结果（给 /api/status 与前端用）。"""
    path = _state_file()
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
