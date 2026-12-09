"""
Trade AI Assistant — DeepSeek Web Search / Fetch 后端实现与 Hermes Provider 适配。

通过 Hermes 插件接口 ``ctx.register_web_search_provider()`` 在 Trade 进程内注册为 ``deepseek`` 后端，
工具名（``web_search`` / ``web_extract``）保持不变；未配置 Tavily 等搜索 key 的用户会自动使用
按次计费的 DeepSeek Search（2026-11-30 Roger 确认的预期行为）：
  - search(): POST https://api.deepseek.com/v1/tools/search
  - extract(): POST https://api.deepseek.com/v1/tools/fetch（单 URL 接口，批量逐一请求）
  - 客户端自动拆分超过 128 字符的 query，并将 count 钳制在 1–50
  - 遇到 402 / 429 / 5xx / 超时时，在 Provider 内部自动 fallback 到 Tavily（若可用）
  - 仅在 HTTP 200 且结果非空时向 usage_ledger 记账（单价读自 pricing.toml，fail-open）
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# ==== 模块常量 ================================================================

DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
DEEPSEEK_FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"
DEEPSEEK_QUERY_MAX_LEN = 128
DEEPSEEK_COUNT_MIN = 1
DEEPSEEK_COUNT_MAX = 50

_FALLBACK_HTTP_CODES = frozenset({402, 429})
_DEFAULT_SEARCH_TIMEOUT = 20.0
_DEFAULT_FETCH_TIMEOUT = 25.0


def _is_linkedin_target(text: str) -> bool:
    """判断查询或 URL 是否涉及 LinkedIn（评测显示 DeepSeek 0% 命中，优先路由 Tavily）。"""
    return "linkedin.com" in (text or "").lower()


# ==== 异常与环境读取 ==========================================================

class DeepSeekSearchError(Exception):
    """DeepSeek Search/Fetch 调用异常，携带 HTTP 状态码与是否需要 fallback 标记。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        should_fallback: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.should_fallback = should_fallback

    @property
    def is_balance_error(self) -> bool:
        """是否为 402 余额不足错误。"""
        return self.status_code == 402


def _resolve_env_value(name: str) -> str:
    """按优先级解析环境变量：os.environ → hermes_cli.config → HERMES_HOME/.env。"""
    val = os.environ.get(name, "").strip()
    if val:
        return val
    # 尝试从 Hermes config/.env 层读取（用户在 hermes config 中配置 Key 的场景）
    try:
        from hermes_cli.config import get_env_value

        cfg_val = get_env_value(name)
        if cfg_val and str(cfg_val).strip():
            return str(cfg_val).strip()
    except Exception:
        pass
    # 兜底直接读取 HERMES_HOME/.env 文件
    try:
        from trade.post_install.skills import _get_hermes_home

        env_path = _get_hermes_home() / ".env"
        if env_path.is_file():
            prefix = f"{name}="
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith(prefix):
                    return stripped[len(prefix):].strip().strip("\"'")
    except Exception:
        pass
    return ""


def _current_company_id_safe() -> int:
    """从当前请求上下文获取 company_id；不可用时降级返回 0。"""
    try:
        from trade.agent_context import current_company_id

        cid = current_company_id()
        return int(cid) if cid is not None else 0
    except Exception:
        return 0


# ==== 参数规范化（长度拆分 & count 钳制） =====================================

def clamp_search_count(count: Any) -> int:
    """将请求结果条数钳制在 [1, 50] 区间内，非法输入回退为 5。"""
    try:
        val = int(count)
    except (TypeError, ValueError):
        val = 5
    return max(DEEPSEEK_COUNT_MIN, min(val, DEEPSEEK_COUNT_MAX))


def split_search_query(query: str, max_len: int = DEEPSEEK_QUERY_MAX_LEN) -> list[str]:
    """将超过 128 字符的查询拆分为多段 <= max_len 的子查询，避免触发 DeepSeek 400。

    优先按空白分词打包，单个超长 token（如长 URL）再按定长硬切分。
    """
    text = " ".join((query or "").split())
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current = ""
    for token in text.split(" "):
        # 单个 token 自身超长时，先提交当前累计块再对 token 做定长切分
        if len(token) > max_len:
            if current:
                chunks.append(current)
                current = ""
            for idx in range(0, len(token), max_len):
                chunks.append(token[idx:idx + max_len])
            continue
        candidate = f"{current} {token}" if current else token
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = token
    if current:
        chunks.append(current)
    return chunks


# ==== HTTP 调用层 =============================================================

def _default_http_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    """使用标准库 urllib 发送 JSON POST 请求，返回 (status_code, parsed_json)。"""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            return int(resp.status), data if isinstance(data, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        try:
            data = json.loads(raw) if raw.strip() else {}
        except Exception:
            data = {"raw": raw[:300]}
        return int(exc.code), data if isinstance(data, dict) else {}


def _extract_error_message(status: int, data: dict[str, Any]) -> str:
    """从 DeepSeek 或通用 JSON 错误体中提取可读错误信息。"""
    err = data.get("error")
    if isinstance(err, dict) and err.get("message"):
        return f"HTTP {status}: {err['message']}"
    if isinstance(err, str) and err:
        return f"HTTP {status}: {err}"
    if data.get("detail"):
        return f"HTTP {status}: {data['detail']}"
    return f"HTTP {status}"


def _should_fallback_status(status: int) -> bool:
    """判断 HTTP 状态码是否应触发向 Tavily 的自动 fallback。"""
    return status in _FALLBACK_HTTP_CODES or 500 <= status < 600


def deepseek_search_raw(
    query: str,
    count: int = 5,
    *,
    api_key: str | None = None,
    timeout: float = _DEFAULT_SEARCH_TIMEOUT,
    budget_seconds: float | None = None,
    clock: Callable[[], float] | None = None,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """调用 DeepSeek /v1/tools/search；超长 query 自动拆分合并并去重，受总预算约束。"""
    import time as _time

    key = (api_key if api_key is not None else _resolve_env_value("DEEPSEEK_API_KEY")).strip()
    if not key:
        raise DeepSeekSearchError("DEEPSEEK_API_KEY 未配置", status_code=None, should_fallback=True)

    clamped = clamp_search_count(count)
    chunks = split_search_query(query, DEEPSEEK_QUERY_MAX_LEN)
    if not chunks:
        return {"results": [], "queries_sent": 0, "billable_calls": 0}

    now_fn = clock or _time.monotonic
    if budget_seconds is None:
        from trade.tool_timeouts import resolve_search_provider_budget

        budget = resolve_search_provider_budget()
    else:
        budget = float(budget_seconds)
    deadline = now_fn() + max(0.0, budget)

    post_fn = http_post or _default_http_post
    headers = {"Authorization": f"Bearer {key}"}

    merged: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    billable_calls = 0
    partial_timeout = False

    for chunk in chunks:
        rem = deadline - now_fn()
        if rem <= 0:
            partial_timeout = True
            break
        req_timeout = min(timeout, rem)
        try:
            status, data = post_fn(
                DEEPSEEK_SEARCH_URL,
                {"query": chunk, "count": clamped},
                headers,
                req_timeout,
            )
        except TimeoutError:
            partial_timeout = True
            continue
        except (urllib.error.URLError, OSError) as exc:
            if "timed out" in str(exc).lower():
                partial_timeout = True
                continue
            raise DeepSeekSearchError(
                f"DeepSeek 搜索网络异常: {exc}", status_code=None, should_fallback=True
            ) from exc

        if status != 200:
            msg = _extract_error_message(status, data)
            raise DeepSeekSearchError(
                f"DeepSeek 搜索失败（{msg}）",
                status_code=status,
                should_fallback=_should_fallback_status(status),
            )

        items = data.get("results") or []
        if isinstance(items, list) and len(items) > 0:
            billable_calls += 1
            for item in items:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                dedup_key = url or str(item.get("title") or "").strip()
                # 按 URL 去重合并多段子查询结果，保留首次命中排序
                if dedup_key and dedup_key in seen_urls:
                    continue
                if dedup_key:
                    seen_urls.add(dedup_key)
                merged.append(item)

    if partial_timeout and not merged:
        raise DeepSeekSearchError("DeepSeek 搜索超时", status_code=None, should_fallback=True)

    out: dict[str, Any] = {
        "results": merged[:clamped],
        "queries_sent": len(chunks),
        "billable_calls": billable_calls,
    }
    if partial_timeout:
        out["partial"] = True
        out["note"] = "部分子查询超时未返回"
    return out


def deepseek_fetch_raw(
    url: str,
    *,
    api_key: str | None = None,
    timeout: float = _DEFAULT_FETCH_TIMEOUT,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """调用 DeepSeek /v1/tools/fetch 抓取单个 URL 正文。"""
    key = (api_key if api_key is not None else _resolve_env_value("DEEPSEEK_API_KEY")).strip()
    if not key:
        raise DeepSeekSearchError("DEEPSEEK_API_KEY 未配置", status_code=None, should_fallback=True)

    post_fn = http_post or _default_http_post
    headers = {"Authorization": f"Bearer {key}"}

    try:
        status, data = post_fn(
            DEEPSEEK_FETCH_URL,
            {"url": url},
            headers,
            timeout,
        )
    except TimeoutError as exc:
        raise DeepSeekSearchError(
            f"DeepSeek 抓取超时: {exc}", status_code=None, should_fallback=True
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DeepSeekSearchError(
            f"DeepSeek 抓取网络异常: {exc}", status_code=None, should_fallback=True
        ) from exc

    if status != 200:
        msg = _extract_error_message(status, data)
        raise DeepSeekSearchError(
            f"DeepSeek 抓取失败（{msg}）",
            status_code=status,
            should_fallback=_should_fallback_status(status),
        )

    content = str(data.get("content") or "")
    title = str(data.get("title") or "")
    return {
        "url": url,
        "title": title,
        "content": content,
        "billable": bool(content.strip()),
    }


# ==== Tavily Fallback 与记账 ==================================================

def _record_search_usage_safe(
    *,
    provider: str,
    tool_name: str,
    call_count: int = 1,
    cost_usd: float | None = None,
    duration_ms: int = 0,
    company_id: int | None = None,
) -> None:
    """将成功且非空的搜索/抓取调用记入 usage_ledger（单价读自 pricing.toml，fail-open）。"""
    if call_count <= 0:
        return
    try:
        from trade.database import get_connection
        from trade.usage import record_search_usage

        cid = _current_company_id_safe() if company_id is None else int(company_id)
        conn = get_connection()
        try:
            record_search_usage(
                conn,
                provider=provider,
                tool_name=tool_name,
                company_id=cid,
                call_count=call_count,
                cost_usd=cost_usd,
                duration_ms=duration_ms,
            )
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("搜索用量记账失败（已忽略，不影响主流程）: %s", exc)


def _tavily_direct_search(
    query: str,
    limit: int,
    *,
    timeout: float = 30.0,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """当已配置 TAVILY_API_KEY 时直调 Tavily /search（支持测试注入 http_post）。"""
    tkey = _resolve_env_value("TAVILY_API_KEY")
    if not tkey or timeout <= 0:
        return None
    base = (_resolve_env_value("TAVILY_BASE_URL") or "https://api.tavily.com").rstrip("/")
    post_fn = http_post or _default_http_post
    try:
        status, data = post_fn(
            f"{base}/search",
            {
                "query": query,
                "max_results": max(1, min(int(limit or 5), 20)),
                "include_raw_content": False,
                "include_images": False,
            },
            {"Authorization": f"Bearer {tkey}", "X-Client-Name": "trade-assistant"},
            timeout,
        )
    except Exception as exc:
        logger.warning("Tavily fallback 搜索异常: %s", exc)
        return None
    if status != 200:
        logger.warning("Tavily fallback 搜索返回 HTTP %s", status)
        return None
    items = data.get("results") or []
    web = [
        {
            "title": str(r.get("title") or ""),
            "url": str(r.get("url") or ""),
            "description": str(r.get("content") or ""),
            "position": idx + 1,
        }
        for idx, r in enumerate(items)
        if isinstance(r, dict)
    ]
    return {"success": True, "data": {"web": web}}


def _tavily_direct_extract(
    urls: list[str],
    *,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> list[dict[str, Any]] | None:
    """当已配置 TAVILY_API_KEY 时直调 Tavily /extract。"""
    tkey = _resolve_env_value("TAVILY_API_KEY")
    if not tkey:
        return None
    base = (_resolve_env_value("TAVILY_BASE_URL") or "https://api.tavily.com").rstrip("/")
    post_fn = http_post or _default_http_post
    try:
        status, data = post_fn(
            f"{base}/extract",
            {"urls": urls, "include_images": False},
            {"Authorization": f"Bearer {tkey}", "X-Client-Name": "trade-assistant"},
            30.0,
        )
    except Exception as exc:
        logger.warning("Tavily fallback 抓取异常: %s", exc)
        return None
    if status != 200:
        logger.warning("Tavily fallback 抓取返回 HTTP %s", status)
        return None
    docs: list[dict[str, Any]] = []
    for r in data.get("results") or []:
        if not isinstance(r, dict):
            continue
        u = str(r.get("url") or "")
        body = str(r.get("raw_content") or r.get("content") or "")
        docs.append({
            "url": u,
            "title": str(r.get("title") or ""),
            "content": body,
            "raw_content": body,
            "metadata": {"sourceURL": u, "provider": "tavily", "fallback_from": "deepseek"},
        })
    return docs


def _fallback_to_tavily_search(
    query: str,
    limit: int,
    *,
    timeout: float = 30.0,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """优先委托已注册的 Hermes tavily provider，其次直调 Tavily API。"""
    if timeout <= 0:
        return None
    # 若注入了测试桩 http_post，直接走 _tavily_direct_search 以便离线单测覆盖
    if http_post is None:
        try:
            from agent.web_search_registry import get_provider

            tavily = get_provider("tavily")
            if tavily is not None and tavily.is_available():
                res = tavily.search(query, limit)
                if isinstance(res, dict) and res.get("success"):
                    res["provider"] = "tavily"
                    res["fallback_from"] = "deepseek"
                    return res
        except Exception as exc:
            logger.debug("注册表 tavily fallback 未命中: %s", exc)
    res = _tavily_direct_search(query, limit, timeout=timeout, http_post=http_post)
    if res and res.get("success"):
        res["provider"] = "tavily"
        res["fallback_from"] = "deepseek"
        return res
    return None


def _fallback_to_tavily_extract(
    urls: list[str],
    *,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
    **kwargs: Any,
) -> list[dict[str, Any]] | None:
    """抓取失败时优先委托已注册的 Hermes tavily provider，其次直调 Tavily API。"""
    if http_post is None:
        try:
            from agent.web_search_registry import get_provider

            tavily = get_provider("tavily")
            if tavily is not None and tavily.is_available():
                docs = tavily.extract(urls, **kwargs)
                if isinstance(docs, list) and docs:
                    for d in docs:
                        if isinstance(d, dict):
                            meta = d.setdefault("metadata", {})
                            if isinstance(meta, dict):
                                meta["provider"] = "tavily"
                                meta["fallback_from"] = "deepseek"
                    return docs
        except Exception as exc:
            logger.debug("注册表 tavily extract fallback 未命中: %s", exc)
    return _tavily_direct_extract(urls, http_post=http_post)


# ==== Hermes WebSearchProvider 实现 ===========================================

class DeepSeekWebSearchImpl:
    """DeepSeek Web Search / Fetch 核心逻辑（可独立测试，不强依赖 Hermes 导入）。"""

    def __init__(
        self,
        *,
        http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
        budget_seconds: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._http_post = http_post
        self._budget_seconds = budget_seconds
        self._clock = clock

    @property
    def name(self) -> str:
        """Hermes web_search_registry 中的稳定后端标识。"""
        return "deepseek"

    @property
    def display_name(self) -> str:
        """面向配置界面的展示名称。"""
        return "DeepSeek Search"

    def is_available(self) -> bool:
        """仅检查 Key 是否存在（无网络请求）。"""
        return bool(_resolve_env_value("DEEPSEEK_API_KEY"))

    def supports_search(self) -> bool:
        """支持 web_search。"""
        return True

    def supports_extract(self) -> bool:
        """支持 web_extract。"""
        return True

    def is_keyless_available(self) -> bool:
        """DeepSeek Search 必须携带 API Key，不支持匿名免密模式。"""
        return False

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        """执行联网搜索；LinkedIn 查询优先走 Tavily，其余走 DeepSeek（受总预算约束）。"""
        import time as _time

        now_fn = self._clock or _time.monotonic
        if self._budget_seconds is None:
            from trade.tool_timeouts import resolve_search_provider_budget

            budget = resolve_search_provider_budget()
        else:
            budget = float(self._budget_seconds)
        t0 = now_fn()
        deadline = t0 + max(0.0, budget)

        # LinkedIn dork 优先路由至 Tavily（无 Tavily 或返回空结果时降级回 DeepSeek，审计 P2-32）
        if _is_linkedin_target(query):
            rem = deadline - now_fn()
            tv_res = _fallback_to_tavily_search(
                query, limit, timeout=rem, http_post=self._http_post
            )
            if tv_res is not None:
                tv_items = (tv_res.get("data") or {}).get("web") or []
                if tv_items:
                    tv_res.pop("fallback_from", None)
                    tv_res["routed_by"] = "deepseek"
                    tv_res["route_reason"] = "linkedin"
                    _record_search_usage_safe(
                        provider="tavily",
                        tool_name="web_search",
                        call_count=1,
                        duration_ms=int((now_fn() - t0) * 1000),
                    )
                    return tv_res
                logger.info("LinkedIn 路由 Tavily 返回空结果，继续尝试 DeepSeek 后端")

        try:
            rem = max(0.0, deadline - now_fn())
            raw = deepseek_search_raw(
                query,
                limit,
                budget_seconds=rem,
                clock=now_fn,
                http_post=self._http_post,
            )
            dur_ms = int((now_fn() - t0) * 1000)
            items = raw.get("results") or []
            billable = int(raw.get("billable_calls") or 0)
            if billable > 0:
                _record_search_usage_safe(
                    provider="deepseek",
                    tool_name="web_search",
                    call_count=billable,
                    duration_ms=dur_ms,
                )
            web_items = [
                {
                    "title": str(r.get("title") or ""),
                    "url": str(r.get("url") or ""),
                    "description": str(
                        r.get("summary") or r.get("snippet") or r.get("content") or ""
                    ),
                    "position": idx + 1,
                }
                for idx, r in enumerate(items)
            ]
            out: dict[str, Any] = {
                "success": True,
                "provider": "deepseek",
                "data": {"web": web_items},
            }
            if raw.get("partial"):
                out["partial"] = True
                out["note"] = raw.get("note", "部分子查询超时未返回")
            return out
        except DeepSeekSearchError as exc:
            logger.warning("DeepSeek search 触发异常（fallback=%s）: %s", exc.should_fallback, exc)
            rem = deadline - now_fn()
            if exc.should_fallback and rem > 0:
                fb = _fallback_to_tavily_search(
                    query, limit, timeout=rem, http_post=self._http_post
                )
                if fb is not None:
                    dur_ms = int((now_fn() - t0) * 1000)
                    fb_items = (fb.get("data") or {}).get("web") or []
                    if fb_items:
                        _record_search_usage_safe(
                            provider="tavily",
                            tool_name="web_search",
                            call_count=1,
                            duration_ms=dur_ms,
                        )
                        return fb
                    # 审计 P2-32：DeepSeek 失败且 Tavily 兜底也为空结果时明确标注无命中
                    fb["note"] = "DeepSeek 搜索异常且 Tavily 备用搜索未返回结果"
                    return fb
            return {
                "success": False,
                "provider": "deepseek",
                "error": str(exc),
            }
        except Exception as exc:
            logger.warning("DeepSeek search 未预期异常: %s", exc)
            return {
                "success": False,
                "provider": "deepseek",
                "error": f"DeepSeek 搜索异常: {exc}",
            }

    def extract(self, urls: list[str], **kwargs: Any) -> list[dict[str, Any]]:
        """逐一抓取 URL 正文；遇 402/429/5xx/超时时尝试 fallback 到 Tavily。"""
        import time as _time

        if not urls:
            return []

        docs: list[dict[str, Any]] = []
        fallback_urls: list[str] = []
        fallback_errors: dict[str, str] = {}
        t0 = _time.monotonic()
        billable = 0

        for url in urls:
            try:
                res = deepseek_fetch_raw(url, http_post=self._http_post)
                content = res.get("content") or ""
                if res.get("billable"):
                    billable += 1
                docs.append({
                    "url": url,
                    "title": res.get("title") or "",
                    "content": content,
                    "raw_content": content,
                    "metadata": {"sourceURL": url, "provider": "deepseek"},
                })
            except DeepSeekSearchError as exc:
                logger.warning("DeepSeek fetch 失败 (%s): %s", url, exc)
                if exc.should_fallback:
                    fallback_urls.append(url)
                    fallback_errors[url] = str(exc)
                else:
                    docs.append({
                        "url": url,
                        "title": "",
                        "content": "",
                        "raw_content": "",
                        "error": str(exc),
                        "metadata": {"sourceURL": url, "provider": "deepseek"},
                    })
            except Exception as exc:
                docs.append({
                    "url": url,
                    "title": "",
                    "content": "",
                    "raw_content": "",
                    "error": str(exc),
                    "metadata": {"sourceURL": url, "provider": "deepseek"},
                })

        if billable > 0:
            dur_ms = int((_time.monotonic() - t0) * 1000)
            _record_search_usage_safe(
                provider="deepseek",
                tool_name="web_extract",
                call_count=billable,
                duration_ms=dur_ms,
            )

        if fallback_urls:
            fb_docs = _fallback_to_tavily_extract(
                fallback_urls, http_post=self._http_post, **kwargs
            )
            if fb_docs:
                # 仅当 Tavily 返回了有效内容时按「每 5 个成功 URL 计 1 credit」记账
                non_empty = [d for d in fb_docs if isinstance(d, dict) and (d.get("content") or "").strip()]
                if non_empty:
                    from trade.usage import tavily_extract_credits

                    _record_search_usage_safe(
                        provider="tavily",
                        tool_name="web_extract",
                        call_count=tavily_extract_credits(len(non_empty)),
                        duration_ms=int((_time.monotonic() - t0) * 1000),
                    )
                docs.extend(fb_docs)
            else:
                for u in fallback_urls:
                    docs.append({
                        "url": u,
                        "title": "",
                        "content": "",
                        "raw_content": "",
                        "error": fallback_errors.get(u, "DeepSeek 抓取失败且无可用 fallback"),
                        "metadata": {"sourceURL": u, "provider": "deepseek"},
                    })

        return docs


def build_deepseek_provider(
    *,
    http_post: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> Any:
    """构建继承自 Hermes WebSearchProvider 的实例；若当前环境无 Hermes 则回退普通实现。"""
    try:
        from agent.web_search_provider import WebSearchProvider

        class _HermesDeepSeekProvider(DeepSeekWebSearchImpl, WebSearchProvider):
            """同时满足 Hermes WebSearchProvider ABC 契约的适配器。"""

        return _HermesDeepSeekProvider(http_post=http_post)
    except Exception:
        return DeepSeekWebSearchImpl(http_post=http_post)


# ==== post_tool_call 钩子（补记纯 Tavily 流量） ==============================

def on_web_post_tool_call(tool_name: str = "", args: Any = None, result: Any = None, **_kw: Any) -> None:
    """拦截 web_search / web_extract 调用结果，补记非 DeepSeek 后端（如纯 Tavily）用量。

    必须 fail-open：任何异常只记日志，绝不影响工具返回结果。
    """
    if tool_name not in ("web_search", "web_extract"):
        return
    try:
        if not isinstance(result, str) or not result.strip():
            return
        data = json.loads(result)
        if not isinstance(data, dict):
            return
        # DeepSeek Provider（含其内部 fallback / LinkedIn 路由）已在 Provider 内记账，此处跳过防重复
        if (
            data.get("provider") == "deepseek"
            or data.get("fallback_from") == "deepseek"
            or data.get("routed_by") == "deepseek"
        ):
            return

        if tool_name == "web_search":
            if not data.get("success"):
                return
            web_items = (data.get("data") or {}).get("web") or []
            if not web_items:
                return
            _record_search_usage_safe(
                provider=str(data.get("provider") or "tavily"),
                tool_name="web_search",
                call_count=1,
            )
        else:
            # web_extract 返回 {"results": [...]}
            results = data.get("results") or []
            if not isinstance(results, list):
                return
            # 检查是否已由 DeepSeek Provider 记过账
            non_empty = 0
            for item in results:
                if not isinstance(item, dict):
                    continue
                meta = item.get("metadata") or {}
                if isinstance(meta, dict) and (
                    meta.get("provider") == "deepseek"
                    or meta.get("fallback_from") == "deepseek"
                    or meta.get("routed_by") == "deepseek"
                ):
                    return
                if (item.get("content") or "").strip():
                    non_empty += 1
            if non_empty > 0:
                from trade.usage import tavily_extract_credits

                _record_search_usage_safe(
                    provider="tavily",
                    tool_name="web_extract",
                    call_count=tavily_extract_credits(non_empty),
                )
    except Exception as exc:
        logger.warning("web post_tool_call 记账钩子异常（已忽略）: %s", exc)
