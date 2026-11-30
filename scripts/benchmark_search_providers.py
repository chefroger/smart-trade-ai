#!/usr/bin/env python3
"""
阶段 0 离线 A/B 评测脚本：并发对比 DeepSeek Search/Fetch 与 Tavily。

仅用于离线评测，绝不进入正式运行时。
支持：
  1. --dry-run：校验题集结构与数量，不发网络请求；
  2. 并发跑题集：输出原始 JSONL + 盲评包（隐藏来源标识）+ 映射表；
  3. --score <blind_scored.jsonl>：根据盲评打分生成 Markdown 对比报告，
     包含分品类/总体 Top-3 召回率、误报率、成对胜负、P50/P95 延迟、
     超时/失败率、单次成本及 §3.4 场景判定（只给建议，不自动切换）。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import random
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# 允许直接从仓库根目录运行
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from trade.deepseek_search import (  # noqa: E402
    _resolve_env_value,
    deepseek_fetch_raw,
    deepseek_search_raw,
)
from trade.usage import search_unit_price  # noqa: E402

# Tavily credit 标价折算（basic=1 credit, advanced=2 credits；从 pricing.toml 读取）
_TAVILY_CREDIT_USD = search_unit_price("tavily", "web_extract")[0] or 0.008
DEEPSEEK_SEARCH_COST_USD = search_unit_price("deepseek", "web_search")[0] or 0.00075


def _direct_post_no_proxy(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    """国内直连 POST（显式绕过系统代理），返回 (status_code, json_dict)。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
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


def _run_deepseek_item(item: dict[str, Any], api_key: str) -> dict[str, Any]:
    """执行单题 DeepSeek Search 或 Fetch，记录耗时、结果与计费次数。"""
    t0 = time.monotonic()
    action = item.get("action", "search")
    query = item["query"]
    try:
        if action == "extract":
            res = deepseek_fetch_raw(query, api_key=api_key, http_post=_direct_post_no_proxy)
            dur_ms = round((time.monotonic() - t0) * 1000, 1)
            hits = [{"title": res["title"], "url": res["url"], "snippet": res["content"][:500]}] if res["content"] else []
            billable = 1 if res.get("billable") else 0
        else:
            res = deepseek_search_raw(query, count=5, api_key=api_key, http_post=_direct_post_no_proxy)
            dur_ms = round((time.monotonic() - t0) * 1000, 1)
            hits = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": (r.get("summary") or r.get("snippet") or r.get("content") or "")[:500],
                }
                for r in (res.get("results") or [])[:5]
            ]
            billable = int(res.get("billable_calls") or 0)
        return {
            "ok": True,
            "error": "",
            "latency_ms": dur_ms,
            "hits": hits,
            "billable_calls": billable,
            "cost_usd": round(billable * DEEPSEEK_SEARCH_COST_USD, 6),
        }
    except Exception as exc:
        dur_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "ok": False,
            "error": str(exc),
            "latency_ms": dur_ms,
            "hits": [],
            "billable_calls": 0,
            "cost_usd": 0.0,
        }


def _run_tavily_item(
    item: dict[str, Any],
    api_key: str,
    *,
    search_depth: str = "basic",
) -> dict[str, Any]:
    """执行单题 Tavily Search 或 Extract，记录耗时、结果与 credit 成本。"""
    t0 = time.monotonic()
    action = item.get("action", "search")
    query = item["query"]
    base = (_resolve_env_value("TAVILY_BASE_URL") or "https://api.tavily.com").rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}", "X-Client-Name": "trade-benchmark"}
    credits_per_call = 2 if search_depth == "advanced" else 1
    try:
        if action == "extract":
            status, data = _direct_post_no_proxy(
                f"{base}/extract",
                {"urls": [query], "include_images": False},
                headers,
                30.0,
            )
            dur_ms = round((time.monotonic() - t0) * 1000, 1)
            if status != 200:
                raise RuntimeError(f"HTTP {status}: {data}")
            hits = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", query),
                    "snippet": (r.get("raw_content") or r.get("content") or "")[:500],
                }
                for r in (data.get("results") or [])
            ]
            billable = 1 if hits else 0
        else:
            status, data = _direct_post_no_proxy(
                f"{base}/search",
                {
                    "query": query,
                    "max_results": 5,
                    "search_depth": search_depth,
                    "include_raw_content": False,
                    "include_images": False,
                },
                headers,
                30.0,
            )
            dur_ms = round((time.monotonic() - t0) * 1000, 1)
            if status != 200:
                raise RuntimeError(f"HTTP {status}: {data}")
            hits = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": (r.get("content") or "")[:500],
                }
                for r in (data.get("results") or [])[:5]
            ]
            billable = credits_per_call if hits else 0
        return {
            "ok": True,
            "error": "",
            "latency_ms": dur_ms,
            "hits": hits,
            "billable_calls": billable,
            "cost_usd": round(billable * _TAVILY_CREDIT_USD, 6),
        }
    except Exception as exc:
        dur_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "ok": False,
            "error": str(exc),
            "latency_ms": dur_ms,
            "hits": [],
            "billable_calls": 0,
            "cost_usd": 0.0,
        }


def _percentile(values: list[float], p: float) -> float:
    """计算百分位数（线性插值）。"""
    if not values:
        return 0.0
    sorted_v = sorted(values)
    k = (len(sorted_v) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_v) - 1)
    if f == c:
        return round(sorted_v[f], 1)
    return round(sorted_v[f] * (c - k) + sorted_v[c] * (k - f), 1)


def validate_questions(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """校验题集结构、品类分布与负对照数量。"""
    cats = Counter(q.get("category", "") for q in questions)
    neg_count = sum(1 for q in questions if q.get("is_negative"))
    return {
        "total": len(questions),
        "categories": dict(cats),
        "negative_count": neg_count,
    }


def run_benchmark(
    questions: list[dict[str, Any]],
    out_dir: Path,
    *,
    tavily_depth: str = "basic",
    max_workers: int = 4,
    seed: int = 20261130,
) -> tuple[Path, Path, Path]:
    """并发运行两家搜索并落盘原始 JSONL、盲评 JSONL 与盲评映射表。"""
    ds_key = _resolve_env_value("DEEPSEEK_API_KEY")
    tv_key = _resolve_env_value("TAVILY_API_KEY")
    if not ds_key or not tv_key:
        raise RuntimeError("运行完整 A/B 评测需同时配置 DEEPSEEK_API_KEY 与 TAVILY_API_KEY")

    out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = out_dir / "ab_raw_results.jsonl"
    blind_path = out_dir / "ab_blind_eval.jsonl"
    key_path = out_dir / "ab_blind_key.json"

    rng = random.Random(seed)
    blind_map: dict[str, dict[str, str]] = {}

    def _run_pair(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pair_pool:
            f_ds = pair_pool.submit(_run_deepseek_item, item, ds_key)
            f_tv = pair_pool.submit(_run_tavily_item, item, tv_key, search_depth=tavily_depth)
            ds_res = f_ds.result()
            tv_res = f_tv.result()
        return item, ds_res, tv_res

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = list(pool.map(_run_pair, questions))

    with (
        raw_path.open("w", encoding="utf-8") as f_raw,
        blind_path.open("w", encoding="utf-8") as f_blind,
    ):
        for item, ds_res, tv_res in results:
            qid = item["id"]
            swap = rng.choice([True, False])
            cand_a = tv_res if swap else ds_res
            cand_b = ds_res if swap else tv_res
            blind_map[qid] = {
                "candidate_a": "tavily" if swap else "deepseek",
                "candidate_b": "deepseek" if swap else "tavily",
            }
            raw_rec = {
                "id": qid,
                "category": item["category"],
                "action": item.get("action", "search"),
                "query": item["query"],
                "expected": item.get("expected", ""),
                "is_negative": bool(item.get("is_negative")),
                "deepseek": ds_res,
                "tavily": tv_res,
            }
            blind_rec = {
                "id": qid,
                "category": item["category"],
                "action": item.get("action", "search"),
                "query": item["query"],
                "expected": item.get("expected", ""),
                "scoring_rule": item.get("scoring_rule", ""),
                "is_negative": bool(item.get("is_negative")),
                "candidate_a_hits": cand_a["hits"],
                "candidate_b_hits": cand_b["hits"],
                # 盲评待填字段：a_top3_hit (bool), b_top3_hit (bool), a_fp (bool), b_fp (bool), winner ("a"|"b"|"tie")
                "a_top3_hit": None,
                "b_top3_hit": None,
                "a_fp": None,
                "b_fp": None,
                "winner": None,
            }
            f_raw.write(json.dumps(raw_rec, ensure_ascii=False) + "\n")
            f_blind.write(json.dumps(blind_rec, ensure_ascii=False) + "\n")

    key_path.write_text(json.dumps(blind_map, indent=2, ensure_ascii=False), encoding="utf-8")
    return raw_path, blind_path, key_path


def generate_report(
    raw_path: Path,
    scored_blind_path: Path,
    key_path: Path,
    report_path: Path,
) -> Path:
    """根据盲评打分 + 原始延迟成本生成 Markdown 对比报告（只给建议，不自动切换）。"""
    blind_map = json.loads(key_path.read_text(encoding="utf-8"))
    raw_by_id: dict[str, dict[str, Any]] = {}
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            raw_by_id[rec["id"]] = rec

    stats: dict[str, dict[str, dict[str, Any]]] = defaultdict(
        lambda: {
            "deepseek": {"n": 0, "hit": 0, "fp": 0, "fail": 0, "lat": [], "cost": 0.0, "wins": 0},
            "tavily": {"n": 0, "hit": 0, "fp": 0, "fail": 0, "lat": [], "cost": 0.0, "wins": 0},
            "ties": {"count": 0},
        }
    )

    for line in scored_blind_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        sc = json.loads(line)
        qid = sc["id"]
        cat = sc["category"]
        mapping = blind_map[qid]
        raw_rec = raw_by_id.get(qid, {})

        for slot in ("candidate_a", "candidate_b"):
            prov = mapping[slot]
            prefix = "a" if slot == "candidate_a" else "b"
            s = stats[cat][prov]
            s["n"] += 1
            if sc.get(f"{prefix}_top3_hit"):
                s["hit"] += 1
            if sc.get(f"{prefix}_fp"):
                s["fp"] += 1
            raw_prov = raw_rec.get(prov) or {}
            if not raw_prov.get("ok", True):
                s["fail"] += 1
            if raw_prov.get("latency_ms"):
                s["lat"].append(float(raw_prov["latency_ms"]))
            s["cost"] += float(raw_prov.get("cost_usd") or 0.0)

        winner = sc.get("winner")
        if winner == "a":
            stats[cat][mapping["candidate_a"]]["wins"] += 1
        elif winner == "b":
            stats[cat][mapping["candidate_b"]]["wins"] += 1
        elif winner == "tie":
            stats[cat]["ties"]["count"] += 1

    # 汇总总体
    overall = {
        "deepseek": {"n": 0, "hit": 0, "fp": 0, "fail": 0, "lat": [], "cost": 0.0, "wins": 0},
        "tavily": {"n": 0, "hit": 0, "fp": 0, "fail": 0, "lat": [], "cost": 0.0, "wins": 0},
        "ties": 0,
    }
    for cat_data in stats.values():
        for prov in ("deepseek", "tavily"):
            for k in ("n", "hit", "fp", "fail", "wins"):
                overall[prov][k] += cat_data[prov][k]
            overall[prov]["lat"].extend(cat_data[prov]["lat"])
            overall[prov]["cost"] += cat_data[prov]["cost"]
        overall["ties"] += cat_data["ties"]["count"]

    def _pct(num: int, den: int) -> str:
        return f"{(num / den * 100):.1f}%" if den else "0.0%"

    ds_recall = (overall["deepseek"]["hit"] / overall["deepseek"]["n"] * 100) if overall["deepseek"]["n"] else 0.0
    ds_fp = (overall["deepseek"]["fp"] / overall["deepseek"]["n"] * 100) if overall["deepseek"]["n"] else 0.0

    if ds_recall >= 85.0:
        scenario = "场景 A（召回 >= 85%）：若误报率达标，建议默认路由切换为 DeepSeek"
    elif ds_recall >= 80.0:
        scenario = "场景 B（80%–85% 区间按 B 判）：建议 DeepSeek 主力 + 复杂/高风险背调保留 Tavily 兜底（需先由 Lau 确认误报率门槛）"
    else:
        scenario = "场景 C（召回 < 80%）：建议暂不切换默认路由，继续保持 Tavily 优先"

    lines = [
        "# 搜索双轨 A/B 评测对比报告",
        "",
        "## 1. 总体指标",
        "",
        "| 指标 | DeepSeek Search/Fetch | Tavily |",
        "| --- | --- | --- |",
        f"| 样本数 | {overall['deepseek']['n']} | {overall['tavily']['n']} |",
        f"| Top-3 召回率 | {_pct(overall['deepseek']['hit'], overall['deepseek']['n'])} | {_pct(overall['tavily']['hit'], overall['tavily']['n'])} |",
        f"| 误报率（张冠李戴） | {_pct(overall['deepseek']['fp'], overall['deepseek']['n'])} | {_pct(overall['tavily']['fp'], overall['tavily']['n'])} |",
        f"| 成对胜场（平局 {overall['ties']}） | {overall['deepseek']['wins']} | {overall['tavily']['wins']} |",
        f"| P50 延迟 (ms) | {_percentile(overall['deepseek']['lat'], 0.5)} | {_percentile(overall['tavily']['lat'], 0.5)} |",
        f"| P95 延迟 (ms) | {_percentile(overall['deepseek']['lat'], 0.95)} | {_percentile(overall['tavily']['lat'], 0.95)} |",
        f"| 超时/失败率 | {_pct(overall['deepseek']['fail'], overall['deepseek']['n'])} | {_pct(overall['tavily']['fail'], overall['tavily']['n'])} |",
        f"| 总成本 (USD) | ${overall['deepseek']['cost']:.4f} | ${overall['tavily']['cost']:.4f} |",
        "",
        "## 2. 分品类明细",
        "",
        "| 品类 | DeepSeek 召回 | DeepSeek 误报 | Tavily 召回 | Tavily 误报 | 胜负平 (DS/TV/Tie) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for cat in sorted(stats.keys()):
        ds_c = stats[cat]["deepseek"]
        tv_c = stats[cat]["tavily"]
        tie_c = stats[cat]["ties"]["count"]
        lines.append(
            f"| {cat} | {_pct(ds_c['hit'], ds_c['n'])} | {_pct(ds_c['fp'], ds_c['n'])} | "
            f"{_pct(tv_c['hit'], tv_c['n'])} | {_pct(tv_c['fp'], tv_c['n'])} | "
            f"{ds_c['wins']}/{tv_c['wins']}/{tie_c} |"
        )

    lines.extend([
        "",
        "## 3. §3.4 场景判定与默认路由建议（仅建议，不自动切换）",
        "",
        f"- **DeepSeek 总体 Top-3 召回率**：{ds_recall:.1f}%",
        f"- **DeepSeek 总体误报率**：{ds_fp:.1f}%（切换门槛由 Lau 根据上表分品类误报率拍板）",
        f"- **判定结论**：{scenario}",
        "",
    ])
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DeepSeek vs Tavily 离线 A/B 评测工具")
    parser.add_argument(
        "--questions",
        type=Path,
        default=_REPO_ROOT / "scripts" / "benchmark_questions_v1.json",
        help="评测题集 JSON 路径",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=_REPO_ROOT / "reports" / "search_benchmark",
        help="本地产物输出目录（不进 git）",
    )
    parser.add_argument(
        "--tavily-depth",
        choices=["basic", "advanced"],
        default="basic",
        help="固定 Tavily search_depth 参数",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅校验题集结构与分布，不发网络请求")
    parser.add_argument("--score", type=Path, default=None, help="输入已盲评打分的 JSONL 生成 Markdown 报告")
    args = parser.parse_args(argv)

    if args.score is not None:
        raw_p = args.out_dir / "ab_raw_results.jsonl"
        key_p = args.out_dir / "ab_blind_key.json"
        rep_p = args.out_dir / "ab_report.md"
        generate_report(raw_p, args.score, key_p, rep_p)
        print(f"Report written to {rep_p}")
        return 0

    questions = json.loads(args.questions.read_text(encoding="utf-8"))
    summary = validate_questions(questions)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0

    raw_p, blind_p, key_p = run_benchmark(questions, args.out_dir, tavily_depth=args.tavily_depth)
    print(f"Done. raw={raw_p} blind={blind_p} key={key_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
