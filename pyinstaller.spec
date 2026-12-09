# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec — Smart Trade AI (onedir, UPX disabled, bundled Hermes snapshot)
#
# Build (Windows):
#   1. python scripts/prepare_hermes_snapshot.py --fetch --output build/hermes-snapshot
#   2. pyinstaller --clean --noconfirm pyinstaller.spec
#
# Output:
#   Windows: dist/SmartTradeAI/SmartTradeAI.exe  (onedir, ready for Inno Setup)
#   macOS:   dist/SmartTradeAI.app

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

_block_cipher = None

ROOT = Path(SPECPATH)  # noqa: F821 — PyInstaller 注入的 spec 所在目录

# 版本号从 pyproject.toml 读取，避免与主工程漂移
_app_version = "0.0.0"
try:
    import tomllib

    with open(ROOT / "pyproject.toml", "rb") as _pf:
        _app_version = tomllib.load(_pf)["project"]["version"]
except Exception:
    pass


def _collect_tree(src_root: Path, dest_prefix: str, *, skip_pyc: bool = True) -> list[tuple[str, str]]:
    """递归收集目录下的所有文件为 PyInstaller datas 列表。"""
    items: list[tuple[str, str]] = []
    if not src_root.is_dir():
        return items
    for file_path in src_root.rglob("*"):
        if not file_path.is_file():
            continue
        if skip_pyc and (
            "__pycache__" in file_path.parts or file_path.suffix.lower() in {".pyc", ".pyo"}
        ):
            continue
        rel_parent = file_path.parent.relative_to(src_root)
        dest_dir = dest_prefix if str(rel_parent) == "." else f"{dest_prefix}/{rel_parent.as_posix()}"
        items.append((str(file_path), dest_dir))
    return items


# ── 资源文件收集 ──────────────────────────────────────────────────────────

_datas: list[tuple[str, str]] = []

# 1. pyproject.toml（供 /api/status 读取当前版本号）
if (ROOT / "pyproject.toml").is_file():
    _datas.append((str(ROOT / "pyproject.toml"), "."))

# 2. 整个 static/ 目录（HTML / JS / CSS / 图标）
_datas.extend(_collect_tree(ROOT / "static", "static"))

# 3. skills/ 目录（b2b-* / auto-* / chat-memory，跳过已停用的 auto-smtp-email）
_blocked_skills = {"auto-smtp-email"}
_skills_dir = ROOT / "skills"
if _skills_dir.is_dir():
    for _skill_d in sorted(_skills_dir.iterdir()):
        if not _skill_d.is_dir() or _skill_d.name in _blocked_skills:
            continue
        if (
            _skill_d.name.startswith("b2b-")
            or _skill_d.name.startswith("auto-")
            or _skill_d.name == "chat-memory"
        ):
            _skill_md = _skill_d / "SKILL.md"
            if _skill_md.is_file():
                _datas.append((str(_skill_md), f"skills/{_skill_d.name}"))
            # 审计 P2-28：配套 references/ 目录一并进包（共约 316 KB），保持与开发态行为一致
            _refs_dir = _skill_d / "references"
            if _refs_dir.is_dir():
                _datas.extend(_collect_tree(_refs_dir, f"skills/{_skill_d.name}/references"))

# 4. .trade-template/ 公司工作目录模板
_datas.extend(_collect_tree(ROOT / ".trade-template", ".trade-template"))

# 5. trade 自带的 Hermes 插件源码（供 sync_chat_memory_plugin 幂等部署到 ~/.hermes/plugins/）
_datas.extend(
    _collect_tree(
        ROOT / "trade" / "hermes_chat_memory_plugin",
        "trade/hermes_chat_memory_plugin",
    )
)

# 6. 内置裁剪版 Hermes 冻结快照（构建前由 scripts/prepare_hermes_snapshot.py 生成）
# 审计 P2-34：默认强制要求快照存在，防止静默打出不带 Hermes 的残废包；
# 仅本地调试显式设置 TRADE_ALLOW_MISSING_HERMES_SNAPSHOT=1 时允许跳过。
_hermes_snapshot = Path(
    os.environ.get("TRADE_HERMES_SNAPSHOT_DIR", str(ROOT / "build" / "hermes-snapshot"))
).resolve()
_allow_missing_snapshot = (
    os.environ.get("TRADE_ALLOW_MISSING_HERMES_SNAPSHOT", "").strip().lower()
    in {"1", "true", "yes"}
)
if (_hermes_snapshot / "hermes_cli").is_dir():
    _datas.extend(_collect_tree(_hermes_snapshot, "hermes-agent"))
elif not _allow_missing_snapshot:
    raise SystemExit(
        f"缺少内置 Hermes 快照目录（{_hermes_snapshot}），"
        "请先运行 python scripts/prepare_hermes_snapshot.py --fetch"
        "（仅本地调试可设 TRADE_ALLOW_MISSING_HERMES_SNAPSHOT=1 跳过）"
    )

# ── Hidden imports ───────────────────────────────────────────────────────

# 把 Hermes 快照加入 pathex 与 hiddenimports，让 PyInstaller 静态分析自动追踪
# run_agent / agent / hermes_cli / tools 的全部第三方依赖（避免打包后 ModuleNotFoundError）
_pathex = [str(ROOT)]
_hermes_hidden: set[str] = set()
if (_hermes_snapshot / "hermes_cli").is_dir():
    _pathex.append(str(_hermes_snapshot))
    _hermes_hidden.update({
        "run_agent",
        "hermes_constants",
        "hermes_cli",
        "hermes_cli.config",
        "hermes_cli.auth",
        "hermes_cli.env_loader",
        "hermes_cli.models",
        "hermes_cli.provider_catalog",
        "hermes_cli.version_info",
        "hermes_cli.gateway",
        "hermes_cli.plugins",
        "hermes_cli.plugins_context",
        "hermes_cli.plugins_discovery",
        "hermes_cli.plugins_dispatch",
        "agent",
        "agent.auxiliary_client",
        "agent.web_search_provider",
        "agent.web_search_registry",
        "agent.estop",
        "tools",
        "tools.web_tools",
        "tools.toolsets",
        "approval",
        "approval.gate",
    })

_hidden_imports = sorted(
    set(collect_submodules("trade"))
    | _hermes_hidden
    | {
        # 桌面 WebView（Windows Edge WebView2 / pythonnet）
        "webview",
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "clr",
        "clr_loader",
        "pythonnet",
        # FastAPI / Uvicorn
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "anyio",
        "uvicorn",
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        # LLM & HTTP & 文档解析 & Hermes 核心第三方依赖
        "openai",
        "anthropic",
        "httpx",
        "httpx_sse",
        "socksio",
        "aiohttp",
        "requests",
        "urllib3",
        "certifi",
        "charset_normalizer",
        "idna",
        "websockets",
        "jinja2",
        "markupsafe",
        "croniter",
        "dateutil",
        "fire",
        "termcolor",
        "PIL",
        "PIL.Image",
        "qrcode",
        "browser_harness",
        "cdp_use",
        "fetch_use",
        "mcp",
        "anydoc",
        "pypdfium2",
        "fitz",
        "pymupdf",
        "bs4",
        "docx",
        "openpyxl",
        "psutil",
        "dns",
        "dns.resolver",
        "cryptography",
        "cffi",
        "yaml",
        "packaging",
        "packaging.version",
        "packaging.specifiers",
        "holehe",
        "rich",
        "markdown_it",
        "pygments",
        "prompt_toolkit",
        "wcwidth",
        "tiktoken",
        "tiktoken_ext",
        "tiktoken_ext.openai_public",
        "tenacity",
        "jsonschema",
        "dotenv",
        "distro",
        "jiter",
        "regex",
        "attrs",
        "yarl",
        "multidict",
        "frozenlist",
        "aiosignal",
        "propcache",
    }
)

# Windows / macOS 图标自动选用
_icon_path: str | None = None
if sys.platform == "win32":
    if (ROOT / "static" / "icon.ico").is_file():
        _icon_path = str(ROOT / "static" / "icon.ico")
elif sys.platform == "darwin":
    if (ROOT / "static" / "icon.icns").is_file():
        _icon_path = str(ROOT / "static" / "icon.icns")

a = Analysis(
    [str(ROOT / "tradewin.py")],
    pathex=_pathex,
    binaries=[],
    datas=_datas,
    hiddenimports=_hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "pandas",
        "numpy",
        "scipy",
        "cv2",
        "tensorflow",
        "torch",
        "sklearn",
        "jedi",
        "ipython",
        "IPython",
        "jupyter",
        "notebook",
        "pytest",
        "coverage",
        "flake8",
        "ruff",
        "pillow_heif",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "wx",
        "pip",
        "wheel",
        "setuptools",
        "unittest",
        "test",
        "lib2to3",
        "pydoc_data",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=_block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=_block_cipher)

# onedir 模式（exclude_binaries=True）+ 关 UPX + 无终端窗口（console=False）
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SmartTradeAI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon_path,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SmartTradeAI",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="SmartTradeAI.app",
        icon=_icon_path,
        bundle_identifier="com.smart-trade-ai.desktop",
        info_plist={
            "NSHighResolutionCapable": True,
            "CFBundleShortVersionString": _app_version,
            "CFBundleName": "Smart Trade AI",
            "LSBackgroundOnly": False,
            "NSSupportsAutomaticGraphicsSwitching": True,
        },
    )
