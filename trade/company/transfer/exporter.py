"""单公司导出：DB 行 + 公司目录 + Hermes 公司记忆 -> ZIP。

桌面资料库（可能有几百 GB）只导出元数据，文件由用户按需手动拷贝。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from trade.company.transfer import (
    FORMAT_VERSION,
    MAX_PACKAGE_BYTES,
    MAX_UNCOMPRESSED_BYTES,
    PACKAGE_FORMAT,
    PackageTooLargeError,
)
from trade.company.transfer import merge as merge_mod
from trade.company.transfer.manifest import sha256_file, write_checksums


def _row_has_family_terms(row: dict) -> bool:
    """画像/结论行是否含家庭称谓或礼物/回扣红线（导出前的最后一道过滤，P1-5）。

    W15 O-15：过滤函数不可用时**按敏感处理**（fail-closed），
    不能因为导入失败把家庭或礼物敏感信息放进导出包。
    """
    try:
        from trade.profile import contains_sensitive_terms
    except Exception:
        return True
    # 覆盖 customer_facts（subject/content）与 memory_decisions（summary/source_quote）
    text = (
        f"{row.get('subject') or ''} {row.get('content') or ''} "
        f"{row.get('summary') or ''} {row.get('source_quote') or ''}"
    )
    return contains_sensitive_terms(text)


def _dir_size(root: Path) -> int:
    """目录内普通文件总字节数；不跟进符号链接，读不了的文件按 0 计。"""
    total = 0
    if not root.is_dir():
        return 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not (base / name).is_symlink()]
        for name in filenames:
            path = base / name
            if path.is_symlink():
                continue
            try:
                total += path.stat().st_size
            except OSError:
                pass
    return total


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    cursor = conn.execute(sql, params)
    columns = [item[0] for item in cursor.description or []]
    return [dict(zip(columns, row, strict=False)) for row in cursor.fetchall()]


def _safe_contacts_rows(conn: sqlite3.Connection, company_id: int) -> list[dict]:
    """导出附加联系人；contacts 表缺失时返回 []（不炸导出）。"""
    try:
        return _rows(
            conn,
            "SELECT ct.* FROM contacts ct "
            "JOIN customers c ON c.id = ct.customer_id WHERE c.company_id = ?",
            (company_id,),
        )
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "no such table" in msg and "contacts" in msg:
            return []
        raise


def _safe_table_rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    """任意表导出；缺表时返回 []。"""
    try:
        return _rows(conn, sql, params)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _schema_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0] or 0)
    except sqlite3.Error:
        return 0


def _app_version() -> str:
    try:
        from trade import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return "unknown"


def _sensitive_categories() -> tuple[str, ...]:
    """取敏感类分类清单（单一来源：trade.profile.SENSITIVE_CATEGORIES）。"""
    from trade.profile import SENSITIVE_CATEGORIES

    return tuple(sorted(SENSITIVE_CATEGORIES))


def _sensitive_placeholders() -> str:
    """生成与 _sensitive_categories() 等长的 SQL 占位符，如 "?, ?"。"""
    return ", ".join("?" for _ in _sensitive_categories())


# 前端自动写入客户画像提醒的块标记（旧版 suggest_draft 留下的）
_PROFILE_REMINDER_MARKER = "【客户档案提醒 · 内部】"


def _strip_profile_reminder(payload: dict) -> dict:
    """从 payload 里去掉自动写入的客户档案提醒块。

    这块是旧版 suggest_draft 自动填进去的，内容可能含「家庭」等敏感原文，
    会随打印件/长图/导出包流出去。导出包必须不含它
    （2026-11-20 审计 P0-1）。用户自己手写的风险原样保留。
    """
    # 不是字典就原样返回，避免把意外的标量/列表当 payload 解析
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    risks = out.get("risks")
    # 只有字符串里真带着标记时才切分，保留标记之前用户自写的内容
    if isinstance(risks, str) and _PROFILE_REMINDER_MARKER in risks:
        out["risks"] = risks.split(_PROFILE_REMINDER_MARKER)[0].rstrip()
    # profile_notes 整体由前端自动档案提醒生成，一律不进导出包
    out.pop("profile_notes", None)
    return out


def _clean_visit_plan_rows(rows) -> list[dict]:
    """导出前清洗验厂计划 payload：去掉自动写入的客户档案提醒块。"""
    out = []
    for row in rows or []:
        r = dict(row)
        raw = r.get("payload")
        try:
            payload = json.loads(raw) if isinstance(raw, str) and raw else raw
        except (TypeError, ValueError):
            # 脏数据/非 JSON 字符串时无法安全清洗，保持原值而不是编造内容
            payload = None
        # payload 是 TEXT 列，清洗后必须仍序列化为 JSON 字符串
        if isinstance(payload, dict):
            r["payload"] = json.dumps(_strip_profile_reminder(payload), ensure_ascii=False)
        out.append(r)
    return out


def _copy_tree(src: Path, dst: Path, warnings: list[str]) -> list[str]:
    """复制普通文件，拒绝符号链接；返回相对路径列表。

    用 `os.walk(followlinks=False)` 而不是 `rglob`：3.13 之前 `rglob` 会跟进
    符号链接目录，等于允许一个指向家目录的链接把公司包撑成整台机器。
    """
    copied: list[str] = []
    if not src.is_dir():
        warnings.append(f"directory missing: {src}")
        return copied
    for root, dirs, files in os.walk(src, followlinks=False):
        root_path = Path(root)
        # 符号链接目录整棵跳过（不进去，也不复制链接本身）
        dirs[:] = [name for name in dirs if not (root_path / name).is_symlink()]
        for name in files:
            path = root_path / name
            if path.is_symlink():
                warnings.append(f"skipped symlink: {path}")
                continue
            if name == ".DS_Store":
                continue
            rel = path.relative_to(src).as_posix()
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            copied.append(rel)
    return copied


def _collect_files(staging: Path, manifest: dict, company_dir: Path | None,
                   libraries: list[dict], warnings: list[str],
                   *, manual_paths: list[str] | None = None) -> None:
    """把公司数据目录装进包；桌面资料库只写元数据，文件一律不打包。

    桌面目录可能有几百 GB，打包既慢又容易把用户无关文件卷进来；迁移时由
    用户按需自己拷。DB/公司目录/记忆是 Trade 生成的内容，照常导出。
    """
    files: list[dict] = []

    def add(path: Path, kind: str) -> None:
        if not path.is_file():
            return
        rel = path.relative_to(staging).as_posix()
        files.append({
            "path": rel,
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "kind": kind,
        })

    if company_dir and company_dir.is_dir():
        _copy_tree(company_dir, staging / "company_data", warnings)
        for path in (staging / "company_data").rglob("*"):
            if path.is_file():
                add(path, "company")

    export_libraries = []
    for lib in libraries:
        root = Path(lib.get("root_path") or "")
        export_id = f"L{lib['id']}"
        entry = {
            "export_id": export_id,
            "source_id": lib["id"],
            "name": lib.get("name") or "",
            "root_path": str(root),
            # 导入端重建库记录时没有别的地方能取到它；description 是用户可见元数据
            "description": lib.get("description") or "",
            # 桌面资料库文件永远不进包：用户按需手动拷贝
            "files_included": False,
        }
        export_libraries.append(entry)
        if root.is_dir() and _dir_size(root) > 0:
            warnings.append(f"资料库文件未打包，请手动拷贝：{root}")
            if manual_paths is not None:
                manual_paths.append(str(root))
        elif not root.is_dir():
            warnings.append(f"library root missing: {root}")

    manifest["paths"]["libraries"] = export_libraries
    manifest["files"] = files


def export_company(company_id: int, dest_zip: Path | None = None,
                   max_bytes: int = MAX_PACKAGE_BYTES) -> dict:
    """导出一个公司，返回 {"path","bytes","company","warnings"}。"""
    from trade.database import _get_db_path
    from trade.post_install.backup import snapshot_db

    db_path = _get_db_path()
    if not db_path.is_file():
        raise FileNotFoundError(f"database not found: {db_path}")

    staging = Path(tempfile.mkdtemp(prefix="trade-company-export-"))
    # 调用方给了目标路径时先写同目录临时文件、成功后再原子替换：导出失败不能
    # 先把用户原有的旧包删掉（2026-11-11 审计 O-2）。
    final_zip: Path | None = None
    if dest_zip is None:
        fd, temp_name = tempfile.mkstemp(prefix="trade-company-", suffix=".zip")
        os.close(fd)
        zip_path = Path(temp_name)
    else:
        final_zip = dest_zip
        final_zip.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".trade-export-", suffix=".zip", dir=str(final_zip.parent)
        )
        os.close(fd)
        zip_path = Path(temp_name)
    warnings: list[str] = []

    # 快照必须放在 staging **之外**：staging 结整棵打进 zip，放里面会把整库
    # （所有公司、客户、对话、license）混进单公司包（2026-11-11 审计 P1-1）。
    snapshot_fd, snapshot_name = tempfile.mkstemp(
        prefix="trade-company-snapshot-", suffix=".db"
    )
    os.close(snapshot_fd)
    snapshot = Path(snapshot_name)

    try:
        snapshot_db(db_path, snapshot)
        conn = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
        try:
            company_rows = _rows(conn, "SELECT * FROM companies WHERE id = ?", (company_id,))
            if not company_rows:
                raise ValueError(f"company not found: {company_id}")
            company = company_rows[0]
            tc_rows = _rows(conn, "SELECT * FROM trade_companies WHERE company_id = ?", (company_id,))
            tc = tc_rows[0] if tc_rows else {}
            work_dir = ""
            try:
                work_dir = json.loads(tc.get("extra1") or "{}").get("work_dir", "")
            except (TypeError, ValueError):
                pass
            # 必须在下面 pop("data_dir") 之前取出来：tc 与 tables["trade_company"][0]
            # 是**同一个 dict**，pop 之后这里永远读到空串，company_data 就再也不会
            # 被打包（2026-11-11 审计 P1-2）。
            data_dir_raw = (tc.get("data_dir") or "").strip()

            tables: dict[str, list[dict]] = {
                "companies": company_rows,
                "trade_company": tc_rows,
                "libraries": _rows(conn, "SELECT * FROM libraries WHERE company_id = ?", (company_id,)),
                "customers": _rows(conn, "SELECT * FROM customers WHERE company_id = ?", (company_id,)),
                "customer_libraries": _rows(
                    conn,
                    "SELECT cl.* FROM customer_libraries cl "
                    "JOIN customers c ON c.id = cl.customer_id WHERE c.company_id = ?",
                    (company_id,),
                ),
                "conversations": _rows(conn, "SELECT * FROM conversations WHERE company_id = ?", (company_id,)),
                "orders": _rows(conn, "SELECT * FROM orders WHERE company_id = ?", (company_id,)),
                "order_items": _rows(
                    conn,
                    "SELECT oi.* FROM order_items oi JOIN orders o ON o.id = oi.order_id "
                    "WHERE o.company_id = ?",
                    (company_id,),
                ),
                "order_libraries": _rows(
                    conn,
                    "SELECT ol.* FROM order_libraries ol JOIN orders o ON o.id = ol.order_id "
                    "WHERE o.company_id = ?",
                    (company_id,),
                ),
                # order_events：缺表时空列表（升级未重启不炸）
                "order_events": _safe_table_rows(
                    conn,
                    "SELECT * FROM order_events WHERE company_id = ?",
                    (company_id,),
                ),
                # 验厂计划：payload 里可能有自动写入的客户档案提醒（含私密原文），导出前清掉
                "visit_plans": _clean_visit_plan_rows(
                    _safe_table_rows(
                        conn,
                        "SELECT * FROM visit_plans WHERE company_id = ?",
                        (company_id,),
                    ),
                ),
                "usage_ledger": _rows(conn, "SELECT * FROM usage_ledger WHERE company_id = ?", (company_id,)),
                # trial_events 是许可证试用统计，不属于公司业务数据；导入会虚增
                # 新公司的「试用价值小结」计数，因此不导出（2026-11-11 审计 P3）。
                "doc_extractions": _rows(
                    conn, "SELECT * FROM doc_extractions WHERE tenant_id = ?", (str(company_id),)
                ),
                # 附加联系人；缺表时导出空列表（升级未重启不炸）
                "contacts": _safe_contacts_rows(conn, company_id),
                # 客户画像：facts 排除敏感类；gifts 排除「客户索要」
                # 分类清单取自 profile.SENSITIVE_CATEGORIES，避免与隐私规则漂移
                "customer_facts": [
                    row for row in _safe_table_rows(
                        conn,
                        "SELECT * FROM customer_facts WHERE company_id = ? "
                        "AND category NOT IN (" + _sensitive_placeholders() + ")",
                        (company_id, *_sensitive_categories()),
                    )
                    # 分类不可靠：其他分类里写了家庭称谓（如「重要日期：太太生日」）
                    # 同样不得进导出包（审计 P1-F）
                    if not _row_has_family_terms(row)
                ],
                "customer_gifts": _safe_table_rows(
                    conn,
                    "SELECT * FROM customer_gifts WHERE company_id = ? "
                    "AND direction != '客户索要'",
                    (company_id,),
                ),
                # M8（L3）历史结论摘要：排除家庭称谓，缺表时导出空列表
                "memory_decisions": [
                    row for row in _safe_table_rows(
                        conn,
                        "SELECT * FROM memory_decisions WHERE company_id = ?",
                        (company_id,),
                    )
                    if not _row_has_family_terms(row)
                ],
                # 询盘实体（N4）；缺表时空列表
                "inquiries": _safe_table_rows(
                    conn,
                    "SELECT * FROM inquiries WHERE company_id = ?",
                    (company_id,),
                ),
                # 供应商管理一期（四张正式表；supplier_quote_drafts 未确认草稿不导出）
                "suppliers": _safe_table_rows(
                    conn,
                    "SELECT * FROM suppliers WHERE company_id = ?",
                    (company_id,),
                ),
                "supplier_contacts": _safe_table_rows(
                    conn,
                    "SELECT * FROM supplier_contacts WHERE company_id = ?",
                    (company_id,),
                ),
                "supplier_products": _safe_table_rows(
                    conn,
                    "SELECT * FROM supplier_products WHERE company_id = ?",
                    (company_id,),
                ),
                "supplier_quotes": _safe_table_rows(
                    conn,
                    "SELECT * FROM supplier_quotes WHERE company_id = ?",
                    (company_id,),
                ),
                # 供应商管理一期 · 第二批（采购询价两表）
                "rfqs": _safe_table_rows(
                    conn,
                    "SELECT * FROM rfqs WHERE company_id = ?",
                    (company_id,),
                ),
                "rfq_responses": _safe_table_rows(
                    conn,
                    "SELECT * FROM rfq_responses WHERE company_id = ?",
                    (company_id,),
                ),
                # 供应商管理一期 · 第三批（采购单与拼柜三表）
                "purchase_orders": _safe_table_rows(
                    conn,
                    "SELECT * FROM purchase_orders WHERE company_id = ?",
                    (company_id,),
                ),
                "consolidations": _safe_table_rows(
                    conn,
                    "SELECT * FROM consolidations WHERE company_id = ?",
                    (company_id,),
                ),
                "consolidation_items": _safe_table_rows(
                    conn,
                    "SELECT * FROM consolidation_items WHERE company_id = ?",
                    (company_id,),
                ),
            }
            schema_version = _schema_version(conn)
        finally:
            conn.close()

        # 不导出机器级字段
        for row in tables["trade_company"]:
            row.pop("data_dir", None)
            row.pop("license_data", None)

        db_dir = staging / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        table_meta: dict[str, dict] = {}
        for name, rows in tables.items():
            (db_dir / f"{name}.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            table_meta[name] = {
                "file": f"db/{name}.json",
                "rows": len(rows),
                "columns": list(rows[0].keys()) if rows else [],
            }

        manifest: dict = {
            "format": PACKAGE_FORMAT,
            "format_version": FORMAT_VERSION,
            "schema_version": schema_version,
            "app_version": _app_version(),
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "company": {
                key: company.get(key)
                for key in (
                    "id", "name", "slug", "logo_url", "website",
                    "contact_name", "contact_email", "address", "is_active",
                )
            },
            "paths": {
                "data_dir": data_dir_raw,
                "work_dir": work_dir,
                "libraries": [],
            },
            "tables": table_meta,
            "files": [],
            "warnings": warnings,
            "excluded": [
                "license_data", "vec_customers", "vec_meta", "cron_job_companies",
                "*.pid", "caches", "~/.hermes/config.yaml", "~/.hermes/skills",
                "customer_gifts(客户索要)",
                "supplier_quote_drafts(未确认草稿不迁移)",
                "todos(待办事项不迁移)",
                "osint_jobs(背调任务不迁移)",
                "osint_job_events(背调事件不迁移)",
                "osint_facts(背调事实不迁移)",
                "emails(原始邮件不迁移)",
                "memory_curation_state(本机识别水位不迁移)",
                "memory_ai_suppressions(本机屏蔽指纹不迁移)",
                "memory_curation_metrics(本机识别指标不迁移)",
            ],
        }

        # 只认绝对路径：历史脏数据里出现过 "."，Path(".").is_dir() 为真，
        # 会把当前工作目录整棵打进包（迁移时等于泄露无关文件）。
        company_dir: Path | None = None
        if data_dir_raw:
            candidate = Path(data_dir_raw)
            if candidate.is_absolute():
                # 还必须落在 Trade 数据根下：脏数据里出现 "/" 这类绝对路径时，
                # 光看 is_absolute 会把整块文件系统打进包。
                from trade.company import crud as company_crud

                home = Path(company_crud.TRADE_HOME).resolve()
                resolved = candidate.resolve()
                if resolved == home:
                    warnings.append(f"skipped company dir (is TRADE_HOME): {data_dir_raw}")
                else:
                    try:
                        resolved.relative_to(home)
                        company_dir = candidate
                    except ValueError:
                        warnings.append(
                            f"skipped company dir (outside TRADE_HOME): {data_dir_raw}"
                        )
            else:
                warnings.append(f"skipped company dir (not absolute): {data_dir_raw}")
        manual_paths: list[str] = []
        _collect_files(
            staging, manifest,
            company_dir if company_dir and company_dir.is_dir() else None,
            tables["libraries"], warnings,
            manual_paths=manual_paths,
        )

        collected_blocks: list[str] = []
        seen_hashes: set[str] = set()
        # 1) 优先读取当前公司物理隔离的专属 MEMORY.md（P2-新1 闭环）
        company_mem = merge_mod._company_memory_file(str(company.get("slug") or ""))
        if company_mem is not None and company_mem.is_file() and not company_mem.is_symlink():
            for blk in merge_mod.extract_isolated_memory_blocks(
                company_mem.read_text(encoding="utf-8-sig")
            ):
                digest = merge_mod.block_hash(blk)
                if digest not in seen_hashes:
                    seen_hashes.add(digest)
                    collected_blocks.append(blk)
        # 2) 兼容合并历史遗留在全局 ~/.hermes/memories/MEMORY.md 中带本公司标签的条目
        memory_path = merge_mod._memory_file()
        if memory_path.is_file():
            for blk in merge_mod.extract_memory_blocks(
                memory_path.read_text(encoding="utf-8-sig"), company.get("name") or ""
            ):
                digest = merge_mod.block_hash(blk)
                if digest not in seen_hashes:
                    seen_hashes.add(digest)
                    collected_blocks.append(blk)
        if collected_blocks or (company_mem and company_mem.is_file()) or memory_path.is_file():
            memory_dir = staging / "memory"
            memory_dir.mkdir(parents=True, exist_ok=True)
            (memory_dir / "hermes_memory.md").write_text(
                "\n\n".join(collected_blocks) + ("\n" if collected_blocks else ""),
                encoding="utf-8",
            )

        (staging / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 解压后总量也必须在本机导入上限内 —— 否则会导出一个「本机能生成、
        # 却永远导不回去」的包（文本类内容 1GiB 压缩包可膨胀到 2GiB 以上）。
        # 放在算 checksums 之前：超限时不必先把整棵目录哈希一遍。
        staging_files = [p for p in staging.rglob("*") if p.is_file()]
        unpacked_bytes = sum(p.stat().st_size for p in staging_files)
        if unpacked_bytes > MAX_UNCOMPRESSED_BYTES:
            raise PackageTooLargeError(
                unpacked_bytes, MAX_UNCOMPRESSED_BYTES,
                [p for p in (str(db_path), data_dir_raw, work_dir) if p],
            )
        write_checksums(staging)

        zip_path.parent.mkdir(parents=True, exist_ok=True)
        # 重新枚举一次：checksums.sha256 是刚写进去的
        zip_files = [p for p in staging.rglob("*") if p.is_file()]
        # 源文件 mtime 早于 1980 时 zipfile 默认抛 ValueError；夹紧即可，不必阻断导出
        with zipfile.ZipFile(
            zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6,
            strict_timestamps=False,
        ) as zf:
            for path in sorted(zip_files):
                zf.write(path, path.relative_to(staging).as_posix())

        size = zip_path.stat().st_size
        if size > max_bytes:
            zip_path.unlink(missing_ok=True)
            manual = [
                str(db_path),
                data_dir_raw,
                work_dir,
            ]
            raise PackageTooLargeError(size, max_bytes, [p for p in manual if p])

        if final_zip is not None:
            os.replace(zip_path, final_zip)
            zip_path = final_zip

        return {
            "path": str(zip_path),
            "bytes": size,
            "company": manifest["company"],
            "warnings": warnings,
            "manual_paths": manual_paths,
        }
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        # 快照在 staging 外，须单独清理；-wal/-shm 是 SQLite 可能留下的旁文件
        for suffix in ("", "-wal", "-shm"):
            Path(str(snapshot) + suffix).unlink(missing_ok=True)
