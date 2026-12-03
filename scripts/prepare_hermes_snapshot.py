"""
构建期工具：准备并裁剪内置 Hermes 冻结快照，生成 ``HERMES_VERSION`` 清单。

遵循「不把 Hermes 源码长期复制进 Trade 仓库」原则：
  - 构建时从指定本地目录、本地 tar.gz 归档，或按精确 commit SHA 从 GitHub 下载归档；
  - 按裁剪清单移除 tests / .git / apps / website / optional-skills 等非运行目录；
  - 在输出目录写入 ``HERMES_VERSION``（JSON），供打包版关于/诊断页读取；
  - 打印裁剪前后文件数与体积（MB），直接作为构建日志与 A6 实测依据。
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# 允许直接作为脚本运行（python scripts/prepare_hermes_snapshot.py）
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from trade.packaged import (  # noqa: E402
    FROZEN_HERMES_COMMIT,
    FROZEN_HERMES_TAG,
    FROZEN_HERMES_VERSION,
)

# ==== 裁剪清单 ================================================================

# 顶层或任意层级中与 Trade 运行时无关的目录（按目录名整棵剔除）
PRUNE_DIRS: frozenset[str] = frozenset({
    ".git",
    ".github",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "apps",
    "assets",
    "contributors",
    "docker",
    "docs",
    "evals",
    "examples",
    "locales",
    "nix",
    "node_modules",
    "optional-mcps",
    "optional-skills",
    "plugin-catalog",
    "scripts",
    "tests",
    "tests-js",
    "tui_gateway",
    "ui-tui",
    "web",
    "website",
})

# 仓库根目录的非运行文件
PRUNE_ROOT_FILES: frozenset[str] = frozenset({
    ".coderabbit.yaml",
    ".dockerignore",
    ".envrc",
    ".gitattributes",
    ".gitignore",
    ".hadolint.yaml",
    ".mailmap",
    ".npmrc",
    ".nvmrc",
    ".prettierignore",
    ".prettierrc",
    ".python-version",
    "AGENTS.md",
    "CONTRIBUTING.es.md",
    "CONTRIBUTING.md",
    "Dockerfile",
    "README.es.md",
    "README.md",
    "README.ur-pk.md",
    "README.zh-CN.md",
    "SECURITY.es.md",
    "SECURITY.md",
    "activate",
    "activate.fish",
    "activate.ps1",
    "docker-compose.windows.yml",
    "docker-compose.yml",
    "eslint.config.shared.mjs",
    "flake.lock",
    "flake.nix",
    "justfile",
    "lefthook.yml",
    "package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "ruff.toml",
    "setup-hermes.ps1",
    "setup-hermes.sh",
    "uv.lock",
})

PRUNE_SUFFIXES: frozenset[str] = frozenset({".pyc", ".pyo", ".pyd"})


# ==== 快照提取与裁剪 ==========================================================


def should_prune(rel_parts: tuple[str, ...], is_dir: bool) -> bool:
    """判断相对路径是否命中裁剪清单。"""
    if not rel_parts:
        return False
    # 任意层级命中 PRUNE_DIRS 即整棵裁剪
    if any(part in PRUNE_DIRS for part in rel_parts):
        return True
    if not is_dir:
        # 顶层非运行配置文件/文档裁剪
        if len(rel_parts) == 1 and rel_parts[0] in PRUNE_ROOT_FILES:
            return True
        # 跳过 Python 字节码缓存文件
        if Path(rel_parts[-1]).suffix.lower() in PRUNE_SUFFIXES:
            return True
    return False


def _dir_size_bytes(root: Path) -> int:
    """统计目录下所有普通文件的总字节数（用于裁剪前体积对比）。"""
    total = 0
    for item in root.rglob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def prune_snapshot_dir(
    source_dir: Path,
    output_dir: Path,
    *,
    version: str = FROZEN_HERMES_VERSION,
    tag: str = FROZEN_HERMES_TAG,
    commit: str = FROZEN_HERMES_COMMIT,
    source_label: str = "",
) -> dict[str, Any]:
    """将 ``source_dir`` 中的 Hermes 源码按裁剪清单复制到 ``output_dir`` 并写入 ``HERMES_VERSION``。

    Returns:
        包含版本、commit、裁剪前后字节数与文件数的构建摘要字典。
    """
    if not (source_dir / "hermes_cli").is_dir():
        raise ValueError(f"源目录不是有效的 Hermes 快照（缺少 hermes_cli/）：{source_dir}")

    bytes_before = _dir_size_bytes(source_dir)
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    bytes_after = 0
    files_kept = 0
    files_pruned = 0

    for item in source_dir.rglob("*"):
        rel = item.relative_to(source_dir)
        parts = rel.parts
        if item.is_symlink():
            # 跳过符号链接，避免跨平台打包失效或指向宿主机路径
            files_pruned += 1
            continue
        if item.is_dir():
            continue
        if should_prune(parts, is_dir=False):
            files_pruned += 1
            continue
        dst = output_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dst)
        try:
            bytes_after += dst.stat().st_size
        except OSError:
            pass
        files_kept += 1

    # 校验裁剪结果：核心入口必须健在
    for required in ("hermes_cli", "run_agent.py"):
        if not (output_dir / required).exists():
            raise RuntimeError(f"裁剪后快照缺少关键文件/目录：{required}")

    meta = {
        "version": version,
        "tag": tag,
        "commit": commit,
        "source": source_label or str(source_dir),
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "files_kept": files_kept,
        "files_pruned": files_pruned,
    }
    (output_dir / "HERMES_VERSION").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return meta


def _extract_tarball(archive_bytes: bytes, dest: Path) -> Path:
    """将 GitHub/本地 tar.gz 解压到临时目录并返回顶层源码目录。"""
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
        # 使用 data filter 防止路径穿越（Python 3.12+ 原生支持）
        tf.extractall(dest, filter="data")
    subdirs = [p for p in dest.iterdir() if p.is_dir()]
    if len(subdirs) == 1 and (subdirs[0] / "hermes_cli").is_dir():
        return subdirs[0]
    if (dest / "hermes_cli").is_dir():
        return dest
    raise RuntimeError(f"无法在归档中定位 hermes_cli/ 目录：{dest}")


def fetch_github_tarball(commit: str, *, timeout: float = 120.0) -> bytes:
    """按精确 commit SHA 从 GitHub 下载不可变 tar.gz 归档（无需 git）。"""
    url = f"https://github.com/NousResearch/hermes-agent/archive/{commit}.tar.gz"
    req = urllib.request.Request(url, headers={"User-Agent": "smart-trade-ai-builder"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def main(argv: list[str] | None = None) -> int:
    """命令行入口：准备裁剪版 Hermes 快照。"""
    # Windows CI 默认 stdout 为 cp1252，输出中文进度会抛 UnicodeEncodeError；统一重设为 UTF-8
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(
        description="准备并裁剪 Smart Trade AI 内置 Hermes 冻结快照"
    )
    parser.add_argument(
        "--source",
        default="",
        help="本地 Hermes 源码目录或 .tar.gz 归档路径；不填且指定 --fetch 时从 GitHub 下载冻结 commit",
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="按冻结 commit SHA 从 GitHub 下载不可变归档",
    )
    parser.add_argument(
        "--output",
        default=str(_REPO_ROOT / "build" / "hermes-snapshot"),
        help="裁剪后快照输出目录（默认 build/hermes-snapshot）",
    )
    parser.add_argument("--version", default=FROZEN_HERMES_VERSION)
    parser.add_argument("--tag", default=FROZEN_HERMES_TAG)
    parser.add_argument("--commit", default=FROZEN_HERMES_COMMIT)
    args = parser.parse_args(argv)

    output_dir = Path(args.output).resolve()

    if args.source:
        src_path = Path(args.source).expanduser().resolve()
        if src_path.is_file() and src_path.name.endswith((".tar.gz", ".tgz")):
            # 从本地归档解压后裁剪
            with tempfile.TemporaryDirectory(prefix="hermes_snap_") as tmp:
                extracted = _extract_tarball(src_path.read_bytes(), Path(tmp))
                meta = prune_snapshot_dir(
                    extracted,
                    output_dir,
                    version=args.version,
                    tag=args.tag,
                    commit=args.commit,
                    source_label=str(src_path),
                )
        elif src_path.is_dir():
            meta = prune_snapshot_dir(
                src_path,
                output_dir,
                version=args.version,
                tag=args.tag,
                commit=args.commit,
                source_label=str(src_path),
            )
        else:
            print(f"错误：--source 不存在或格式不支持：{src_path}", file=sys.stderr)
            return 2
    elif args.fetch:
        print(f"正在下载 Hermes 冻结快照 {args.tag} ({args.commit[:10]})...")
        raw = fetch_github_tarball(args.commit)
        with tempfile.TemporaryDirectory(prefix="hermes_snap_") as tmp:
            extracted = _extract_tarball(raw, Path(tmp))
            meta = prune_snapshot_dir(
                extracted,
                output_dir,
                version=args.version,
                tag=args.tag,
                commit=args.commit,
                source_label=f"github:NousResearch/hermes-agent@{args.commit}",
            )
    else:
        print("错误：请提供 --source <目录/归档> 或 --fetch", file=sys.stderr)
        return 2

    mb_before = meta["bytes_before"] / (1024 * 1024)
    mb_after = meta["bytes_after"] / (1024 * 1024)
    print(
        f"Hermes 快照准备完成: {meta['tag']} ({meta['commit'][:10]})\n"
        f"  输出目录: {output_dir}\n"
        f"  裁剪前: {mb_before:.2f} MB  ->  裁剪后: {mb_after:.2f} MB\n"
        f"  保留文件: {meta['files_kept']}  剔除文件: {meta['files_pruned']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
