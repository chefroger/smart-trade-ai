"""
Trade AI Assistant — 公司数据层 CRUD。

管理两张表：
  - companies: 公司基本信息（名称、slug、联系方式、激活状态）
  - trade_companies: Trade 业务扩展信息（数据目录、Agent 身份、会话状态）
"""

from __future__ import annotations

import json as _json
import os
import shutil
from datetime import datetime as _dt
from pathlib import Path

from trade.database import get_connection

# ── 模块级常量 ────────────────────────────────────────────────────────────────

# Trade 用户数据目录
# 优先级: TRADE_HOME 环境变量 > 当前默认根（Windows %LOCALAPPDATA%\trade）> pointer/旧候选（%USERPROFILE%\.trade）
def get_trade_home() -> Path:
    """动态解析 Trade 用户数据根目录（支持启动时就地认回旧数据目录）。"""
    raw = os.environ.get("TRADE_HOME", "").strip()
    if raw:
        # 显式设置了 TRADE_HOME 环境变量（含启动就地认回写入的进程内变量），直接使用
        return Path(raw)
    try:
        from trade.post_install.win_setup import resolve_and_adopt_trade_home

        return resolve_and_adopt_trade_home(apply_env=False)
    except Exception:
        # fail-open 回退到平台默认路径
        if os.name == "nt":
            local_appdata = os.environ.get(
                "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
            )
            return Path(local_appdata) / "trade"
        return Path.home() / ".trade"


TRADE_HOME = get_trade_home()


# ── 数据库辅助函数 ────────────────────────────────────────────────────────────

def _db_get_one(sql: str, args: tuple = ()) -> tuple | None:
    """执行单行查询并返回结果行（sqlite3.Row），未找到时返回 None。

    每次调用都从连接池获取新连接，用完即关闭，避免长连接泄漏。
    """
    conn = get_connection()
    try:
        row = conn.execute(sql, args).fetchone()
        return row
    finally:
        conn.close()


def _row_to_company(row) -> dict:
    """将 companies 表的数据库行转换为业务字典。

    所有字段一一映射，is_active 转为 Python bool 类型。
    """
    return {
        "id": row["id"],
        "name": row["name"],
        "slug": row["slug"],
        "logo_url": row["logo_url"],
        "website": row["website"],
        "contact_name": row["contact_name"],
        "contact_email": row["contact_email"],
        "address": row["address"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_tc(row) -> dict:
    """将 trade_companies 表的数据库行转换为业务字典。

    is_active 转为 Python bool，其余字段原样返回。
    """
    return {
        "company_id": row["company_id"],
        "data_dir": row["data_dir"],
        "agent_identity_md": row["agent_identity_md"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
    }


# ── companies 表 CRUD ─────────────────────────────────────────────────────────

def list_all(include_inactive: bool = False) -> list[dict]:
    """返回未软删除的公司列表（脱敏版），按名称排序。

    脱敏：仅返回 id/name/slug/is_active，不暴露 contact_email/address 等 PII。
    详情通过 get() 获取完整字段。

    Args:
        include_inactive: True 时包含 is_active=0 的软删除公司
    """
    conn = get_connection()
    try:
        if include_inactive:
            # 包含所有公司（管理员视图）
            sql = "SELECT id, name, slug, is_active FROM companies ORDER BY name"
            rows = conn.execute(sql).fetchall()
        else:
            # 默认仅返回活跃公司（用户视图），软删除的公司不出现
            sql = (
                "SELECT id, name, slug, is_active FROM companies "
                "WHERE is_active = 1 ORDER BY name"
            )
            rows = conn.execute(sql).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "slug": r["slug"],
                "is_active": bool(r["is_active"]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def get(company_id: int) -> dict | None:
    """返回公司完整字典（含所有字段），未找到时返回 None。"""
    row = _db_get_one("SELECT * FROM companies WHERE id = ?", (company_id,))
    return _row_to_company(row) if row else None


def slug_from_id(company_id: int) -> str | None:
    """根据公司 ID 返回 slug（用于 prompt 文件路径解析 / 数据目录查找）。"""
    row = _db_get_one("SELECT slug FROM companies WHERE id = ?", (company_id,))
    return row[0] if row else None


def get_by_slug(slug: str) -> dict | None:
    """根据 slug 返回公司字典，未找到时返回 None。

    用于通过 URL 中的 slug 标识查找公司。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, slug, logo_url, website, contact_name, "
            "contact_email, address, is_active, created_at, updated_at "
            "FROM companies WHERE slug = ?",
            (slug,),
        ).fetchone()
        return _row_to_company(row) if row else None
    finally:
        conn.close()


def create(
    name: str,
    slug: str | None = None,
    logo_url: str = "",
    website: str = "",
    contact_name: str = "",
    contact_email: str = "",
    address: str = "",
    *,
    work_dir_name: str = "",
    isolate_nonempty_data_dir: bool = True,
) -> dict:
    """创建新公司，同时创建 trade_companies 记录 + 桌面工作目录 + 文档库。

    事务保护：任何步骤失败都会回滚数据库并清理已创建的目录。

    Args:
        name: 公司名称（必填）
        slug: URL 标识（省略时从 name 自动生成）
        work_dir_name: 桌面工作目录的自定义名称（为空则用公司名）

    Returns:
        完整公司字典 + work_dir / work_dir_is_new / libraries 扩展字段
    """
    from trade.company.workdir import (
        _ensure_data_dir,
        _register_work_libraries,
        _setup_work_directory,
        _slugify,
        _validate_slug,
    )

    if not name or not name.strip():
        raise ValueError("Company name cannot be empty")

    if not slug:
        slug = _slugify(name)  # 从公司名自动生成 slug
    slug = _validate_slug(slug)  # 校验 slug 合法性（防路径穿越、非法字符）

    data_dir = None
    work_dir = None
    company_id = None  # 哨兵：失败补偿时据此判断「本次是否真的插入过公司」
    is_new = True  # 标记工作目录是否为新创建（回滚时据此决定是否清理）
    conn = get_connection()

    try:
        # slug 唯一性检查：冲突时自动追加 -N 后缀
        base_slug = slug
        counter = 1
        while True:
            existing = conn.execute(
                "SELECT id FROM companies WHERE slug = ?", (slug,)
            ).fetchone()
            if not existing:
                break
            counter += 1
            slug = f"{base_slug}-{counter}"

        # 1) 创建 ~/.trade/{slug}/ 数据目录（默认隔离 purge 残留的非空目录，防旧文件复活）
        data_dir = str(
            _ensure_data_dir(slug, TRADE_HOME, isolate_nonempty=isolate_nonempty_data_dir)
        )

        # 2) 创建桌面工作目录（含外贸分类子目录）
        work_dir, is_new = _setup_work_directory(
            name, slug, suggested_name=work_dir_name
        )

        # 3) 写入 companies 表
        cursor = conn.execute(
            "INSERT INTO companies (name, slug, logo_url, website, "
            "contact_name, contact_email, address) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, slug, logo_url, website, contact_name, contact_email, address),
        )
        company_id = cursor.lastrowid

        # 4) 写入 trade_companies 表（工作目录路径存入 extra1 JSON）
        _extra1 = _json.dumps({"work_dir": str(work_dir)})
        conn.execute(
            "INSERT INTO trade_companies (company_id, data_dir, extra1) "
            "VALUES (?, ?, ?)",
            (company_id, data_dir, _extra1),
        )
        conn.commit()

        # 5) 注册桌面工作目录下的文档库
        libs = _register_work_libraries(company_id, work_dir)

        result = get(company_id)
        if result:
            result["work_dir"] = str(work_dir)
            result["work_dir_is_new"] = is_new
            result["libraries"] = libs
        return result

    except Exception:
        conn.rollback()  # 回滚尚未提交的部分
        # 补偿删除：公司在「注册文档库」之前就已经 commit（不能把 commit 后移 ——
        # library.create 走独立连接，而 PRAGMA foreign_keys=ON，未提交的公司行对它
        # 不可见，会触发外键失败），所以 rollback 覆盖不到这一段，必须显式删掉，
        # 否则用户重试会立刻撞 `UNIQUE constraint failed: companies.slug`。
        if company_id is not None:
            try:
                conn.execute("DELETE FROM libraries WHERE company_id = ?", (company_id,))
                conn.execute("DELETE FROM trade_companies WHERE company_id = ?", (company_id,))
                conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))
                conn.commit()
            except Exception:
                pass  # 补偿失败不掩盖原始异常
        # 清理本事务中创建的文件系统资源（仅清理本次新建的目录）
        import shutil as _shutil

        if is_new and work_dir and work_dir.exists():
            try:
                _shutil.rmtree(str(work_dir))
            except OSError:
                pass  # 目录清理失败不影响原始异常抛出
        if data_dir:
            _data_path = Path(data_dir)
            if _data_path.exists():
                try:
                    _shutil.rmtree(str(_data_path))
                except OSError:
                    pass
        raise  # 重新抛出原始异常
    finally:
        conn.close()


def update(
    company_id: int,
    name: str | None = None,
    logo_url: str | None = None,
    website: str | None = None,
    contact_name: str | None = None,
    contact_email: str | None = None,
    address: str | None = None,
    is_active: bool | None = None,
) -> dict | None:
    """更新公司字段。仅更新传入的非 None 字段（部分更新）。

    返回更新后的公司字典，公司不存在时返回 None。
    """
    conn = get_connection()
    try:
        if not conn.execute(
            "SELECT 1 FROM companies WHERE id = ?", (company_id,)
        ).fetchone():
            return None  # 公司不存在

        # 动态构建 SET 子句，只更新传入的非 None 字段
        fields, vals = [], []
        for fname, fval in [
            ("name", name),
            ("logo_url", logo_url),
            ("website", website),
            ("contact_name", contact_name),
            ("contact_email", contact_email),
            ("address", address),
        ]:
            if fval is not None:
                fields.append(f"{fname} = ?")
                vals.append(fval)

        if is_active is not None:
            fields.append("is_active = ?")
            vals.append(1 if is_active else 0)

        if fields:
            # 仅当有字段需要更新时才执行 SQL
            fields.append("updated_at = datetime('now', 'localtime')")
            vals.append(company_id)
            conn.execute(
                f"UPDATE companies SET {', '.join(fields)} WHERE id = ?", vals
            )
            # 鉴权层（deps.require_company）查的是 trade_companies.is_active ——
            # 只改 companies 会让"停用"完全不生效（审计 P1-18）
            if is_active is not None:
                conn.execute(
                    "UPDATE trade_companies SET is_active = ? WHERE company_id = ?",
                    (1 if is_active else 0, company_id),
                )
            conn.commit()

        return get(company_id)
    finally:
        conn.close()


# 软删时即刻擦除的公司目录内凭据文件名/后缀特征（业务数据留 30 天，凭据不留）
# 严格采用精确文件名与证书后缀匹配，绝不做宽泛子串匹配，避免误删外贸业务文件
# （如 Company Credentials 2026.pptx、Secretary_List.xlsx、Keynote .key 等）
_CREDENTIAL_EXACT_SUFFIXES = frozenset({".pem", ".p12", ".pfx"})
_CREDENTIAL_EXACT_NAMES = frozenset({
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "api_key",
    "api_key.txt",
    "apikey",
    "apikey.txt",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "credentials.json",
    "credentials.yaml",
    "credentials.yml",
})
# 公司数据目录下存放用户业务文档的子目录，凭据扫描绝不进入
_BUSINESS_SUBDIRS = frozenset({"libraries", "clients"})


def _is_pem_key_file(path: Path) -> bool:
    """判断 .key 文件是否为 PEM 格式私钥（避免误删 macOS Keynote 演示文稿 .key）。"""
    try:
        with path.open("rb") as fh:
            head = fh.read(256)
        return b"-----BEGIN " in head
    except OSError:
        return False


def _is_credential_file(path: Path) -> bool:
    """判断公司数据目录内的文件是否属于应随删除即刻擦除的凭据文件。"""
    name_lower = path.name.lower()
    # 1) .env / .env.* 环境变量文件
    if name_lower == ".env" or name_lower.startswith(".env."):
        return True
    # 2) 精确已知凭据文件名
    if name_lower in _CREDENTIAL_EXACT_NAMES:
        return True
    # 3) 证书/私钥后缀：.pem / .p12 / .pfx 直接认定，.key 仅在文件头为 PEM 时认定
    suffix_lower = path.suffix.lower()
    if suffix_lower in _CREDENTIAL_EXACT_SUFFIXES:
        return True
    if suffix_lower == ".key":
        return _is_pem_key_file(path)
    return False


def _erase_company_credentials(
    company_id: int,
    *,
    slug: str | None = None,
    data_dir_str: str | None = None,
) -> dict[str, object]:
    """擦除归属指定公司的凭据文件并解绑活跃会话（删除即擦凭据，保留期不留 Key）。

    邮箱属于用户本人全局资产（全局只绑一次，不归属单家公司），本函数绝不触碰
    mailboxes 表及 mailbox_secrets.json。

    覆盖范围：
      1. 公司数据目录（严格限定在 TRADE_HOME 下的 data_dir / {slug}，跳过软链与
         libraries/clients 业务子目录）内的精确凭据文件（.env / .env.* / 已知凭据文件名 /
         *.pem / *.p12 / *.pfx / PEM 格式 *.key）；
      2. 解除进程内绑向该公司的活跃 session 映射。
    """
    erased_paths: list[str] = []

    # 1) 擦除公司数据目录内（严格限定在 TRADE_HOME 下）的凭据文件
    dirs_to_scan: list[Path] = []
    if data_dir_str:
        dirs_to_scan.append(Path(data_dir_str))
    if slug:
        dirs_to_scan.append(TRADE_HOME / slug)

    seen_files: set[str] = set()
    trade_root = TRADE_HOME.resolve()
    for d in dirs_to_scan:
        if not d.exists() or not d.is_dir():
            continue
        try:
            d_resolved = d.resolve()
            d_resolved.relative_to(trade_root)
        except (ValueError, OSError):
            continue
        try:
            candidates = list(d.rglob("*"))
        except OSError:
            candidates = []
        for f in candidates:
            try:
                if f.is_symlink() or not f.is_file():
                    continue
                # 跳过 libraries/ 与 clients/ 业务文档目录，绝不触碰用户业务资料
                f_resolved = f.resolve()
                rel_to_dir = f_resolved.relative_to(d_resolved)
            except (ValueError, OSError):
                continue
            if rel_to_dir.parts and rel_to_dir.parts[0].lower() in _BUSINESS_SUBDIRS:
                continue
            key = str(f_resolved)
            if key in seen_files:
                continue
            seen_files.add(key)
            if _is_credential_file(f):
                try:
                    f.unlink(missing_ok=True)
                    rel_to_root = f_resolved.relative_to(trade_root).as_posix()
                    erased_paths.append(rel_to_root)
                except (OSError, ValueError):
                    pass

    # 2) 清理进程内仍绑定在该公司上的 session
    try:
        from trade.api import deps as _deps

        stale_tokens = [tok for tok, cid in list(_deps._ACTIVE_COMPANY.items()) if cid == company_id]
        for tok in stale_tokens:
            _deps._ACTIVE_COMPANY.pop(tok, None)
    except Exception:
        pass

    return {"credential_files": len(erased_paths), "erased_paths": erased_paths}


def delete(company_id: int) -> bool:
    """软删除公司：将 companies 与 trade_companies 的 is_active 置 0，并立即擦除公司凭据文件。

    软删除保留业务数据库与磁盘文件以防误删，但遵循「删除即擦凭据，保留期不留 Key」原则，
    立即清除该公司数据目录内的凭据文件并解绑活跃会话（全局邮箱凭据不归属单家公司，保持不变）；
    如需彻底物理清理，由管理员执行 `trade company purge <slug|id> --yes`（调用下方 purge()）。
    返回 True 表示软删除成功，False 表示公司不存在或已删除。
    """
    tc = get_trade_company(company_id)
    company = get(company_id)
    slug = company["slug"] if company else None
    data_dir_str = tc["data_dir"] if tc else None

    conn = get_connection()
    try:
        n = conn.execute(
            "UPDATE companies SET is_active = 0, "
            "updated_at = datetime('now','localtime') "
            "WHERE id = ? AND is_active = 1",
            (company_id,),
        ).rowcount
        # 同步 trade_companies.is_active —— 鉴权层只查这张表（审计 P1-18），
        # 不写这里的话"软删除"后仍能继续访问全部业务数据。
        conn.execute(
            "UPDATE trade_companies SET is_active = 0 WHERE company_id = ?",
            (company_id,),
        )
        conn.commit()
        if n > 0:
            # 删除即擦凭据：业务数据可保留 30 天，凭据文件不留
            erased = _erase_company_credentials(
                company_id,
                slug=slug,
                data_dir_str=data_dir_str,
            )
            # 写入审计日志留痕（记录被擦除的相对路径，物理清理需管理员显式执行 purge）
            erased_list = erased.get("erased_paths") or []
            paths_note = f"：{', '.join(erased_list)}" if erased_list else ""
            _write_audit_log(
                company_id,
                "soft_delete",
                f"公司已软删除（保留历史业务数据；已擦除凭据文件 {erased['credential_files']} 个{paths_note}）",
            )
        return n > 0
    finally:
        conn.close()


def purge(company_id: int) -> bool:
    """物理删除公司及其所有关联数据 + 清理文件系统数据目录。

    仅管理员调用。不可逆操作。执行前先写入审计日志。
    返回 True 表示删除成功。
    """
    tc = get_trade_company(company_id)
    company = get(company_id)
    slug = company["slug"] if company else None
    data_dir_str = tc["data_dir"] if tc else None

    # 提取桌面工作目录路径（存于 extra1 JSON）
    work_dir_str = ""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT extra1 FROM trade_companies WHERE company_id = ?",
            (company_id,),
        ).fetchone()
        if row and row["extra1"]:
            try:
                work_dir_str = _json.loads(row["extra1"]).get("work_dir", "") or ""
            except (ValueError, TypeError):
                work_dir_str = ""
    finally:
        conn.close()

    # 写入审计日志（不可逆操作前的最终记录）
    _write_audit_log(company_id, "purge", "物理删除公司及所有数据")

    conn = get_connection()
    try:
        # 兜底擦除公司自有凭据文件并解绑活跃会话（绝不触碰全局邮箱）
        _erase_company_credentials(
            company_id,
            slug=slug,
            data_dir_str=data_dir_str,
        )
        # 先清理 Hermes 侧归属该公司的定时任务，避免删映射后变成不可见的后台孤儿任务（审计 P2-5）
        try:
            from trade.api.cron import purge_company_cron_jobs

            purge_company_cron_jobs(company_id)
        except Exception:
            pass  # 定时任务清理失败不阻断公司物理删除（best-effort）
        n = conn.execute(
            "DELETE FROM companies WHERE id = ?", (company_id,)
        ).rowcount
        if n > 0:
            # 清理无外键级联的公司作用域表（缺表老库单表降级，不中断主流程）
            # 邮件改为按 company_id 物理删除，防止置 NULL 后被全局重匹配串挂到其他公司（审计 P2-6）
            for cleanup_sql in (
                "DELETE FROM visit_plans WHERE company_id = ?",
                "DELETE FROM cron_job_companies WHERE company_id = ?",
                "DELETE FROM usage_ledger WHERE company_id = ?",
                "DELETE FROM trial_events WHERE company_id = ?",
                "DELETE FROM emails WHERE company_id = ?",
            ):
                try:
                    conn.execute(cleanup_sql, (company_id,))
                except Exception:
                    pass
        conn.commit()
        if n > 0:
            # 提取缓存按公司清理：不整表清空，别的公司的行必须保留。
            try:
                from trade.doc_cache import purge_tenant

                purge_tenant(conn, company_id)
            except Exception:
                pass  # 缓存清理失败不阻断公司删除（best-effort）
            # 向量表没有外键，客户级联删除不会带走向量；
            # 这里显式清理，保证「物理删除公司及所有数据」的承诺成立。
            try:
                from trade.vec_search import purge_company_vectors

                purge_company_vectors(conn, company_id)
            except Exception:
                pass  # 向量清理失败不阻断公司删除（best-effort）
            # 清理文件系统：trade_companies.data_dir（仅当目录在 TRADE_HOME 下）
            if data_dir_str:
                data_path = Path(data_dir_str)
                if data_path.exists():
                    try:
                        # 安全校验：确保 data_dir 在 TRADE_HOME 下，防止误删系统目录
                        data_path.resolve().relative_to(TRADE_HOME.resolve())
                    except ValueError:
                        pass  # 不在 TRADE_HOME 下，跳过清理（不删除外部目录）
                    else:
                        try:
                            shutil.rmtree(data_path)
                        except OSError:
                            pass  # 目录清理失败不抛异常
            # 清理文件系统：~/.trade/{slug}/
            if slug:
                slug_dir = TRADE_HOME / slug
                if slug_dir.exists():
                    try:
                        shutil.rmtree(slug_dir)
                    except OSError:
                        pass
            # 清理桌面工作目录（仅当位于桌面目录下，防止误删用户数据）
            if work_dir_str:
                work_path = Path(work_dir_str)
                if work_path.exists():
                    try:
                        from trade.company.workdir import _get_desktop_path
                        desktop = _get_desktop_path().resolve()
                        work_path.resolve().relative_to(desktop)
                    except ValueError:
                        pass  # 不在桌面下，跳过清理
                    else:
                        try:
                            shutil.rmtree(work_path)
                        except OSError:
                            pass
        return n > 0
    finally:
        conn.close()


# ── trade_companies 表 CRUD ────────────────────────────────────────────────────

def get_trade_company(company_id: int) -> dict | None:
    """返回公司对应的 trade_companies 记录，未找到时返回 None。

    trade_companies 表存储 Trade 业务扩展数据：data_dir、agent_identity_md 等。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT company_id, data_dir, agent_identity_md, is_active, created_at "
            "FROM trade_companies WHERE company_id = ?",
            (company_id,),
        ).fetchone()
        return _row_to_tc(row) if row else None
    finally:
        conn.close()


def update_trade_company(
    company_id: int,
    data_dir: str | None = None,
    agent_identity_md: str | None = None,
    is_active: bool | None = None,
    extra1: str | None = None,
) -> dict | None:
    """更新 trade_companies 字段（部分更新）。

    仅更新传入的非 None 字段。extra1 字段存储 JSON（工作目录路径等元数据）。
    """
    conn = get_connection()
    try:
        if not conn.execute(
            "SELECT 1 FROM trade_companies WHERE company_id = ?", (company_id,)
        ).fetchone():
            return None  # trade_companies 记录不存在

        fields, vals = [], []
        if data_dir is not None:
            fields.append("data_dir = ?")
            vals.append(data_dir)
        if agent_identity_md is not None:
            fields.append("agent_identity_md = ?")
            vals.append(agent_identity_md)
        if is_active is not None:
            fields.append("is_active = ?")
            vals.append(1 if is_active else 0)
        if extra1 is not None:
            fields.append("extra1 = ?")
            vals.append(extra1)

        if fields:
            vals.append(company_id)
            conn.execute(
                f"UPDATE trade_companies SET {', '.join(fields)} "
                "WHERE company_id = ?",
                vals,
            )
            conn.commit()

        return get_trade_company(company_id)
    finally:
        conn.close()


def get_agent_identity(company_id: int) -> str:
    """返回公司的 Agent 身份标识文本。

    优先级链（高到低）：
      1. trade_companies.agent_identity_md 数据库字段（在线编辑 / 首次引导写入）
      2. ~/.trade/{slug}/companies/{slug}/agent-identity.md 磁盘文件（用户手动编辑）
      3. '' 空字符串 → 回退到通用 TRADE_SYSTEM_PROMPT

    注意：磁盘路径必须与工作目录/模板布局（_ensure_data_dir → {data_dir}/companies/{slug}/）
    及 trade.prompts._company_identity_path 保持一致，否则文件回退永远命中不了。

    Agent 身份文本会被注入到系统提示词中，让 AI 知道自己在为哪家公司服务。
    """
    tc = get_trade_company(company_id)
    if not tc:
        return ""

    # 数据库内联覆盖优先（前端编辑后保存到这里）
    if tc.get("agent_identity_md"):
        return tc["agent_identity_md"]

    # 其次检查磁盘文件（用户可能手动编辑了文件）
    data_dir = Path(tc["data_dir"]) if tc.get("data_dir") else None
    slug = slug_from_id(company_id)
    if data_dir and slug:
        identity_file = data_dir / "companies" / slug / "agent-identity.md"
        if identity_file.exists():
            return identity_file.read_text(encoding="utf-8")

    return ""


# ── 审计日志 ──────────────────────────────────────────────────────────────────

def _audit_dir() -> Path:
    """审计日志目录: ~/.trade/audit/。

    按天分文件: YYYY-MM-DD.jsonl，每行一条 JSON 记录。
    """
    d = TRADE_HOME / "audit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_audit_log(company_id: int, action: str, detail: str) -> None:
    """追加一行 JSON 审计日志到当天的审计文件中。

    审计日志记录所有敏感操作（创建、软删除、物理删除），用于追溯。

    Args:
        company_id: 操作的数据库公司 ID
        action: 操作类型（如 "soft_delete"、"purge"）
        detail: 操作详情的自然语言描述
    """
    log_file = _audit_dir() / f"{_dt.now().strftime('%Y-%m-%d')}.jsonl"
    entry = _json.dumps(
        {
            "ts": _dt.now().isoformat(),
            "company_id": company_id,
            "action": action,
            "detail": detail,
        },
        ensure_ascii=False,
    )
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(entry + "\n")
    except Exception:
        import logging
        logging.warning("审计日志写入失败: %s", log_file)
