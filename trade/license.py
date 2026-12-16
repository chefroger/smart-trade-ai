"""
许可证管理 — 试用期 + 年度激活。

首次使用起 30 天免费试用，到期后需激活码继续使用。

激活码使用 Ed25519 非对称签名，公钥内置代码，私钥由作者持有。
用户端可用公钥验签但无法生成合法激活码。

CLI:
  python -m trade.license generate <申请码> <到期日期>    # 作者生成激活码
  python -m trade.license status                          # 查看许可证状态
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

_log = logging.getLogger(__name__)

# 首次试用写盘失败时，进程内暂记起点，避免「每次请求重置试用」；
# 同时仍放行聊天（可用性优先）。成功写盘后清空。
_PROCESS_FIRST_LAUNCH: str | None = None

# license.json 写盘失败时记录提示（供 status() 返回给界面/远程支持定位），
# 成功后清空。不改变「写盘失败仍放行聊天」的可用性取舍。
_LICENSE_WRITE_ERROR: str = ""

# ── 非对称签名密钥 ──────────────────────────────────────────────────────

# Ed25519 公钥 — 用于验证激活码签名。私钥由作者持有，用户端无法生成合法激活码。
_PUBLIC_KEY_BYTES = bytes.fromhex(
    "5af8d2a6356dd8c893b050ae111dfd76ed8f71c549f71b3bf645227e56126a9b"
)


def _resolve_hermes_home() -> Path:
    """解析 Hermes 根目录（跨平台）。"""
    val = os.environ.get("HERMES_HOME", "").strip()
    if val:
        return Path(val)
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
        return Path(local) / "hermes"
    return Path.home() / ".hermes"


def _load_private_key():
    """加载 Ed25519 私钥（仅作者生成激活码时需要）。"""
    from cryptography.hazmat.primitives import serialization

    priv_pem = os.environ.get("TRADE_LICENSE_PRIVATE_KEY", "")
    if not priv_pem:
        _hermes_root = _resolve_hermes_home()
        priv_file = _hermes_root / "license_private_key.pem"
        if priv_file.is_file():
            # 强制 600 权限防止私钥泄露
            if os.name != "nt":
                priv_file.chmod(0o600)
            priv_pem = priv_file.read_text(encoding="utf-8")
    if priv_pem:
        return serialization.load_pem_private_key(priv_pem.encode(), password=None)
    return None

def _configured_trial_days(in_pytest: bool | None = None) -> int:
    """试用期天数：默认 30。

    TRADE_TRIAL_DAYS 只在测试进程里生效（2026-11-23 审计 P1-10）：
    生产进程设 `TRADE_TRIAL_DAYS=100000` 不得延长试用。
    """
    raw = os.environ.get("TRADE_TRIAL_DAYS", "").strip()
    if not raw:
        return 30
    if in_pytest is None:
        import sys

        in_pytest = "pytest" in sys.modules
    if not in_pytest:
        _log.warning("忽略 TRADE_TRIAL_DAYS：只在测试进程（pytest）里生效")
        return 30
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 30
    return value if value > 0 else 30


# 试用期天数：默认 30 天；环境变量仅测试进程可覆盖
_TRIAL_DAYS = _configured_trial_days()


# 硬件机器码的**进程内**缓存：付费验签每个请求都会调用 license_state，
# 不能每次都起 ioreg 子进程。它只在进程生命周期内有效，不落盘，因此
# license.json 被拷到另一台电脑时，新进程读到的仍是新机器的硬件码。
_HARDWARE_ID_CACHE: str | None = None


def _read_hardware_machine_id() -> str | None:
    """只读硬件标识；读不到返回 None（不回退 hostname、不写任何系统位置）。

    与 license.json 缓存分开是为了让付费验签**每次都以本机硬件为准**：
    license.json 被整份拷到另一台电脑时，文件里的旧 `_machine_id` 不能再
    冒充本机（2026-11-11 工单 C1）。
    """
    global _HARDWARE_ID_CACHE
    if _HARDWARE_ID_CACHE:
        return _HARDWARE_ID_CACHE

    import platform as _plat
    import subprocess as _sp

    mid: str | None = None
    sys_name = _plat.system()
    if sys_name == "Darwin":
        try:
            result = _sp.run(
                ["ioreg", "-d2", "-c", "IOPlatformExpertDevice"],
                capture_output=True, text=True, timeout=5,
            )
            for line in result.stdout.splitlines():
                if "IOPlatformUUID" in line:
                    uuid = line.strip().split('"')[-2]
                    if uuid:
                        mid = f"mac:{uuid}"
                        break
        except Exception:
            pass

    elif sys_name == "Linux":
        for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                value = Path(path).read_text().strip()
                if value:
                    mid = f"linux:{value}"
                    break
            except Exception:
                continue

    elif sys_name == "Windows":
        try:
            import winreg

            # 只读打开，不写注册表
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
            )
            try:
                guid, _ = winreg.QueryValueEx(key, "MachineGuid")
            finally:
                winreg.CloseKey(key)
            if guid:
                mid = f"win:{guid}"
        except Exception:
            pass

    if mid:
        _HARDWARE_ID_CACHE = mid
    return mid


def _is_hostname_fallback(value: str) -> bool:
    """机器码是不是 hostname 兜底值。

    旧版 `_machine_id()` 在硬件读不到时会把 `host:<hostname>` **持久化**进
    license.json，付费签名就是签在它上面的。所以它是这台机器的历史合法绑定，
    不是脏数据（2026-11-11 审计：硬件恢复后覆盖它 → 签名再也验不过 →
    付费用户被误判成「许可证数据异常」）。
    """
    return bool(value) and value.startswith("host:")


def _binding_id(data: dict) -> str:
    """付费签名**绑定**的机器码：license.json 里持久化的那个值。

    它是「签名签在哪台机器上」的凭据，**不能被本机当前机器码覆盖** ——
    一旦覆盖，就再也分不清「文件是从别的机器拷来的 / 系统重装过」
    （应回落试用并给申请码）和「文件被篡改」（应报 tampered），
    付费用户会被误判（2026-11-11 审计）。
    """
    return str(data.get("_machine_id") or "").strip()


def _machine_id() -> str:
    """返回**本机当前**机器码：硬件优先，读不到才退回绑定值，最后 hostname 兜底。

    - 硬件可读 → 用硬件（申请码与新激活都基于它）；
    - 硬件读不到 → 退回绑定值，保证权限/命令异常时不阻断启动；
    - 两者都没有 → `host:{node}` 兜底并持久化。

    这里**不覆盖**已存在的绑定值（绑定值有付费签名时尤其不能动，见
    `_binding_id`）。没有签名的试用用户允许迁移到硬件，这样之后的新激活
    绑的是硬件而不是 hostname。
    """
    import platform as _plat

    hardware = _read_hardware_machine_id()
    try:
        data = _get_license_data()
    except Exception:
        # O-新24：非 UTF-8 的 license.json 会抛 UnicodeDecodeError（ValueError），
        # 不能把启动/激活链路打成 500；按空数据继续（硬件路径仍可用）。
        _log.exception("读取许可证数据失败")
        data = {}
    cached = _binding_id(data)

    if hardware:
        if cached != hardware and not data.get("signature") and not _license_file_is_corrupted():
            # 没有付费签名且原文件未损坏：缓存可以安全迁移到硬件
            try:
                data["_machine_id"] = hardware
                _save_license_data(data)
            except Exception as exc:
                _log.warning("机器码缓存回写失败（本次仍以硬件为准）: %s", exc)
        return hardware

    if cached:
        _log.warning("硬件机器码读取失败，退回 license.json 缓存值（不会拒绝启动）")
        return cached

    mid = f"host:{_plat.node()}"
    if not _license_file_is_corrupted():
        # 原文件未损坏时才持久化兜底机器码，避免洗掉损坏的付费文件
        try:
            data["_machine_id"] = mid
            _save_license_data(data)
        except Exception:
            pass  # 持久化失败不影响使用，只是下次仍需重新检测
    return mid

# 暴力破解限流：持久化到 SQLite license_data 中，进程重启不清零
_MAX_ACTIVATE_ATTEMPTS = 10  # 每 60 秒最多 10 次激活尝试


def _get_activate_attempts(company_id: int | None = None) -> list[float]:
    """从 license_data 读取激活尝试时间戳列表（读取异常按空列表）。"""
    try:
        data = _get_license_data(company_id)
    except Exception:
        # O-新24：损坏的 license.json 不能阻断激活流程
        _log.exception("读取许可证数据失败")
        return []
    return data.get("_activate_attempts", [])


def _save_activate_attempts(attempts: list[float], company_id: int | None = None) -> None:
    """将激活尝试时间戳持久化到 license_data（读取失败或文件损坏则跳过写入）。"""
    if _license_file_is_corrupted():
        # 损坏的 license.json 绝不用「只有 attempts」覆盖原文件
        return
    try:
        data = _get_license_data(company_id)
    except Exception:
        # O-新24：读不到现有数据时不要用「只有 attempts」覆盖整份文件
        _log.exception("读取许可证数据失败")
        return
    data["_activate_attempts"] = attempts
    _save_license_data(data, company_id)


# ── 数据读写 ──────────────────────────────────────────────────────────────────
# license 数据全局存储（一台电脑一份 license，非 per-company）

_LICENSE_FILE: Path | None = None


def _license_file_path() -> Path:
    """返回 license JSON 文件的路径：TRADE_HOME/data/license.json（支持旧数据就地认回）。"""
    global _LICENSE_FILE
    if _LICENSE_FILE is not None:
        return _LICENSE_FILE
    from pathlib import Path
    val = os.environ.get("TRADE_HOME", "").strip()
    if val:
        base = Path(val)
    else:
        try:
            from trade.post_install.win_setup import resolve_and_adopt_trade_home

            base = resolve_and_adopt_trade_home(apply_env=False)
        except Exception:
            # fail-open 回退平台默认路径
            if os.name == "nt":
                local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
                base = Path(local) / "trade"
            else:
                base = Path.home() / ".trade"
    _LICENSE_FILE = base / "data" / "license.json"
    return _LICENSE_FILE


def _trial_anchor_path() -> Path:
    """试用起点的第二个存储位置（审计 P1-10）。

    license.json 删掉就能重新拿 30 天；把起点同时写进 Hermes 目录下的隐藏
    文件，读取时取两者最早值，删一份不会重置。
    """
    return _resolve_hermes_home() / ".trade_trial_start"


def _read_trial_anchor() -> str | None:
    """读取试用锚点；损坏/非 UTF-8/缺失返回 None（可用性优先，复审任务 4）。"""
    try:
        value = _trial_anchor_path().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not value:
        return None
    try:
        datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return value


def _write_trial_anchor(stamp: str) -> None:
    """写入试用锚点（best-effort，失败只记日志，绝不挡聊天）。"""
    path = _trial_anchor_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stamp, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def _earliest_stamp(*values: str | None) -> str | None:
    """返回能解析的最早时间戳；全部无法解析时返回 None。"""
    best: str | None = None
    best_dt: datetime | None = None
    for value in values:
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            continue
        # W15 O-21：手写/旧版戳可能没有时区；与带时区的锚点比较会 TypeError。
        # 统一按 UTC 解释（正常流程写出的都是 UTC 感知格式）。
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        if best_dt is None or parsed < best_dt:
            best, best_dt = str(value), parsed
    return best


def _invalid_activation_fields(data: dict) -> bool:
    """识别损坏的激活字段，避免机器码缓存、试用初始化或旧签名恢复覆盖原件。"""
    if not isinstance(data.get("activated", False), bool):  # 不以容器或字符串的真值判断激活
        return True
    for field in ("signature", "_machine_id", "code"):
        if data.get(field) is not None and not isinstance(data[field], str):  # 签名和绑定只接受文本
            return True
    expires = data.get("expires_at")
    if not data.get("activated") and expires in (None, ""):  # 试用记录可无到期日
        return False
    try:
        datetime.fromisoformat(expires)
    except (TypeError, ValueError):
        return True
    return False


def _license_file_is_corrupted() -> bool:
    """判断许可证原件是否存在编码、结构或激活字段损坏。"""
    path = _license_file_path()
    if not path.is_file():
        # 文件尚未创建不算损坏
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        # 无法解码或解析失败，说明原文件已损坏，后续禁止覆盖写盘
        return True
    return not isinstance(raw, dict) or _invalid_activation_fields(raw)


def _clamp_future_stamp(stamp: str, now: datetime) -> str:
    """若试用起点晚于当前 UTC 时间，将其钳制为当前时间，防止改未来日期无限延长试用。"""
    try:
        parsed = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        # 非法日期字符串留给上层容错逻辑处理
        return str(stamp)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if parsed > now:
        # 未来时间戳一律钳制为当前 UTC 时间
        return now.isoformat()
    return str(stamp)


def _get_license_data(company_id: int | None = None) -> dict:
    """读取全局 license 数据（一台电脑一份，所有公司共享）。

    company_id 参数保留向后兼容，实际被忽略。
    试用起点取 license.json 与 Hermes 锚点的**最早值**（审计 P1-10），
    并对晚于当前时间的未来时间戳进行钳制（审计 P2-1）。
    """
    path = _license_file_path()
    data: dict = {}
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        # 损坏或非 UTF-8 文件不在此处直接抛错，由调用方按损坏态处理且禁止覆盖写盘
        data = {}
    if not isinstance(data, dict):
        data = {}
    now = datetime.now(UTC)
    if data.get("first_launch_at"):
        # 先钳制未来试用起点，防止把未来时间写入锚点「洗白」
        data["first_launch_at"] = _clamp_future_stamp(str(data["first_launch_at"]), now)
    anchor = _read_trial_anchor()
    if anchor:
        clamped_anchor = _clamp_future_stamp(anchor, now)
        if clamped_anchor != anchor:
            # 复审任务 4：锚点为未来时间时回写钳制后的当前 UTC 时间，避免每次重读都无限续命
            try:
                _write_trial_anchor(clamped_anchor)
            except OSError as exc:
                _log.warning("回写钳制试用锚点失败（不影响使用）: %s", exc)
        earliest = _earliest_stamp(data.get("first_launch_at"), clamped_anchor)
        if earliest:
            data["first_launch_at"] = _clamp_future_stamp(earliest, now)
    elif data.get("first_launch_at"):
        # 老安装没有锚点：读到合法起点时顺手补写（失败只影响下一次，不影响本次）。
        # 不做这步的话，升级用户删掉 license.json 仍能重置试用。
        try:
            _write_trial_anchor(str(data["first_launch_at"]))
        except OSError as exc:
            _log.warning("补写试用锚点失败（不影响使用）: %s", exc)
    return data


def _save_license_data(data: dict, company_id: int | None = None) -> None:
    """写入全局 license 数据。

    company_id 参数保留向后兼容，实际被忽略。
    """
    path = _license_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


# ── 许可证检查 ────────────────────────────────────────────────────────────────


_SOFT_EXPIRED_TRIAL = (
    "试用已到期。你的历史记录和产品资料都在，只是暂时不能起草；激活后立即恢复。"
)
_SOFT_EXPIRED_LICENSE = (
    "许可证已到期。历史记录和产品资料仍可查看，起草已暂停；续期后立即恢复。"
)
# 付费码绑定的是另一台机器：按「本机未激活」处理，不判篡改、不提盗版
_MACHINE_MISMATCH_MSG = "这台电脑还没激活，请把申请码发给作者激活。"
_MACHINE_MISMATCH_EXPIRED = (
    "这台电脑还没激活，试用已到期。历史记录和产品资料仍可查看，"
    "请把申请码发给作者激活后继续起草。"
)


def _trial_state(data: dict, now: datetime, *, machine_mismatch: bool = False) -> tuple[str, str]:
    """按试用起点判断状态；machine_mismatch 只影响到期文案。

    磁盘上的 `first_launch_at` 有三种情况，**判据必须和 `check_license()`
    一致**（那边是起草门禁，这边是展示状态，两边分裂会出现「界面说试用、
    一发消息就被拦」）：
      - 没有 → 用进程内暂记的起点（写盘失败场景），没有就当试用；
      - 损坏 → 同样退回进程内起点，读不出来就当试用（可用性优先，
        写路径会尝试重写）；
      - 正常 → 直接按它算。
    """
    def expired_message() -> str:
        return _MACHINE_MISMATCH_EXPIRED if machine_mismatch else _SOFT_EXPIRED_TRIAL

    def from_stamp(stamp: str) -> tuple[str, str]:
        try:
            first = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            return "trial", ""
        if (now - first).days < _TRIAL_DAYS:
            return "trial", ""
        return "expired", expired_message()

    first_raw = data.get("first_launch_at")
    if not first_raw:
        # 磁盘还没有记录时，沿用进程内暂记的试用起点（写盘失败场景）
        if _PROCESS_FIRST_LAUNCH:
            return from_stamp(_PROCESS_FIRST_LAUNCH)
        return "trial", ""
    try:
        first = datetime.fromisoformat(first_raw).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        # 损坏的时间戳不当成到期——可用性优先按试用处理（写路径会尝试重写）；
        # 但进程内暂记的起点如果已超期，那才是真实的试用起点，按到期处理
        if _PROCESS_FIRST_LAUNCH:
            return from_stamp(_PROCESS_FIRST_LAUNCH)
        return "trial", ""
    if (now - first).days < _TRIAL_DAYS:
        return "trial", ""
    return "expired", expired_message()


def _activation_owned_by_other_machine(data: dict) -> bool:
    """license.json 里的付费签名是否属于**另一台机器**。

    只有签名对文件里缓存的旧机器码仍然有效、而本机硬件码不同时才成立；
    签名本身损坏/篡改仍然走 tampered。

    `host:` 兜底绑定不参与比对：它本来就是本机的绑定（见 `_is_hostname_fallback`），
    与本机硬件码「不同」是正常的，拿它判换机会把付费用户误伤成未激活。
    """
    if not (data.get("activated") and data.get("expires_at")):
        return False
    cached = str(data.get("_machine_id") or "").strip()
    if not cached or _is_hostname_fallback(cached):
        return False
    hardware = _read_hardware_machine_id()
    if not hardware or hardware == cached:
        return False
    return _verify_license_for(data, cached)


def license_state(company_id: int | None = None) -> tuple[str, str]:
    """返回 (state, message)，state ∈ {"active","trial","expired","tampered"}。

    只读判断，不会写 first_launch_at —— 供中间件/副驾门控频繁调用。
    到期是**软着陆**：数据仍可查看，只停起草；message 是给用户看的口径。
    """
    if _license_file_is_corrupted():
        # 磁盘上的 license.json 已损坏：不能静默重置成全新试用，直接报 tampered
        return "tampered", "许可证数据读取异常，请使用激活码重新激活。"
    try:
        data = _get_license_data(company_id)
    except Exception:
        # W15 O-21：手改文件/读取异常不能把接口打成 500（fail-closed 到重新激活）
        _log.exception("读取许可证数据失败")
        return "tampered", "许可证数据读取异常，请使用激活码重新激活。"
    now = datetime.now(UTC)

    if data.get("activated") and data.get("expires_at"):
        # 换机：付费签名属于另一台电脑 → 按本机未激活继续算试用，不判 tampered
        if _activation_owned_by_other_machine(data):
            return _trial_state(data, now, machine_mismatch=True)
        if not _verify_license(data):
            return "tampered", (
                "许可证数据异常，请使用激活码重新激活。"
                "历史记录和产品资料仍可查看，起草已暂停。"
            )
        try:
            expires = datetime.fromisoformat(data["expires_at"]).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            return "tampered", "许可证到期日格式异常，请重新激活。"
        if now.date() <= expires.date():
            return "active", ""
        return "expired", _SOFT_EXPIRED_LICENSE

    return _trial_state(data, now)


def ensure_license_state(company_id: int | None = None) -> tuple[str, str]:
    """返回当前许可证状态；若签名异常则先尝试从激活码自恢复。

    `license_state` 保持只读、不写盘，供纯观察场景。
    本函数供中间件 / status / is_read_only / check_license 共用：升级后签名
    格式漂移时，不能出现「聊天能恢复、建客户却一直 402」的分裂。
    """
    # 无参调用时转调无参 license_state()，兼容仅 mock 无参 license_state 的调用方与测试
    state, message = license_state() if company_id is None else license_state(company_id)
    # 未激活或正常试用/到期：无需恢复
    if state != "tampered":
        return state, message
    try:
        data = _get_license_data(company_id)
    except Exception:
        # W15 O-新3：防御纵深，读取异常不升级成 500
        _log.exception("读取许可证数据失败")
        return state, message
    # 没有原始激活码就无法自恢复，只能要求用户重新激活
    if not data.get("code") or _invalid_activation_fields(data):
        return state, message
    try:
        if _recover_signature_from_code(data):
            return license_state() if company_id is None else license_state(company_id)
    except Exception:
        # 恢复过程异常 → 仍按篡改处理，不因恢复失败再抛错阻断浏览
        pass
    return state, message


def _stamp_expired(stamp: str, now: datetime) -> bool:
    """进程内暂记的试用起点是否已经超过试用期。"""
    try:
        first = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return False
    return (now - first).days >= _TRIAL_DAYS


def _record_write_error(exc: Exception) -> None:
    global _LICENSE_WRITE_ERROR
    _LICENSE_WRITE_ERROR = f"许可证文件写不进去：{_license_file_path()}（{exc}）"


def check_license(company_id: int | None = None) -> tuple[bool, str]:
    """检查是否允许**起草/新查询**（到期后返回 False + 软着陆文案）。

    只读浏览不受这里约束：历史/资料/已生成草稿的 GET 接口不经过此函数。
    """
    global _LICENSE_WRITE_ERROR, _PROCESS_FIRST_LAUNCH

    if _license_file_is_corrupted():
        # 磁盘文件损坏时禁止覆写原文件，直接拒绝起草并提示重新激活
        return False, "许可证数据读取异常，请重新激活后再起草。"
    try:
        data = _get_license_data(company_id)
    except Exception:
        # W15 O-21：读取异常按「不允许起草」处理，但不能 500
        _log.exception("读取许可证数据失败")
        return False, "许可证数据读取异常，请重新激活后再起草。"
    now = datetime.now(UTC)

    # 损坏的试用起点：尽量重写为有效时间；若进程内已知起点已超期，则拒绝
    raw_first = data.get("first_launch_at")
    if raw_first is not None:
        try:
            datetime.fromisoformat(raw_first)
        except (TypeError, ValueError):
            stamp = _PROCESS_FIRST_LAUNCH or now.isoformat()
            # 与 license_state 保持一致：写盘失败场景下的进程内起点也要判到期
            if _stamp_expired(stamp, now):
                return False, _SOFT_EXPIRED_TRIAL
            data["first_launch_at"] = stamp
            try:
                _write_trial_anchor(stamp)
            except Exception as exc:
                _log.warning("试用锚点写入失败（不影响试用）: %s", exc)
            try:
                _save_license_data(data, company_id)
                _PROCESS_FIRST_LAUNCH = None
                _LICENSE_WRITE_ERROR = ""
            except Exception as exc:
                _PROCESS_FIRST_LAUNCH = stamp
                _record_write_error(exc)
                _log.warning("license.json 重写损坏的 first_launch_at 失败（聊天仍放行）: %s", exc)
            return True, ""

    # 首次使用：记录时间
    if "first_launch_at" not in data:
        stamp = _PROCESS_FIRST_LAUNCH or now.isoformat()
        # 写盘失败后重启重算试用的已知取舍：同一进程内必须按真实起点判到期，
        # 不能每次请求都提前 return True（2026-11-11 工单 C2）。
        if _stamp_expired(stamp, now):
            return False, _SOFT_EXPIRED_TRIAL
        data["first_launch_at"] = stamp
        # 双写（审计 P1-10）：锚点先写，license.json 删掉也不会重置试用
        try:
            _write_trial_anchor(stamp)
        except Exception as exc:
            _log.warning("试用锚点写入失败（不影响试用）: %s", exc)
        try:
            _save_license_data(data, company_id)
            _PROCESS_FIRST_LAUNCH = None
            _LICENSE_WRITE_ERROR = ""
        except Exception as exc:
            # 写盘失败不得挡聊天；进程内记住起点，避免每次请求重置试用
            _PROCESS_FIRST_LAUNCH = stamp
            _record_write_error(exc)
            _log.warning("license.json 写入失败（聊天仍放行）: %s", exc)
            return True, ""
        return True, ""

    # 与中间件共用自恢复路径，避免写接口与聊天门控结论不一致
    state, message = ensure_license_state(company_id)
    if state in ("active", "trial"):
        return True, ""
    return False, message


def is_read_only(company_id: int | None = None) -> bool:
    """到期/篡改时进入只读模式（浏览可用，写入被中间件挡住）。"""
    # 与中间件一致：先尝试自恢复，再判定只读
    return ensure_license_state(company_id)[0] in ("expired", "tampered")


def days_remaining(company_id: int | None = None) -> int:
    """返回剩余可用天数（到期日当天仍有效，返回 0 而非 -1；损坏数据返回 0）。"""
    if _license_file_is_corrupted():
        # 原文件损坏时按 0 天处理，绝不误报 30 天全新试用
        return 0
    try:
        data = _get_license_data(company_id)
    except Exception:
        # O-新24：读取异常按「无剩余天数」处理（fail-closed），不 500
        _log.exception("读取许可证数据失败")
        return 0
    now = datetime.now(UTC)

    if (data.get("activated") and data.get("expires_at")
            and not _activation_owned_by_other_machine(data)):
        try:
            expires = datetime.fromisoformat(data["expires_at"]).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            # 到期日格式损坏时返回 0，与 license_state() 的 tampered 口径对齐
            return 0
        # 使用日期对比确保到期日当天返回 0 而非 -1
        remaining = (expires.date() - now.date()).days
        return max(0, remaining)

    if "first_launch_at" in data:
        try:
            first = datetime.fromisoformat(data["first_launch_at"]).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            # 试用起点格式损坏时返回 0，避免展示层抛 ValueError 500
            return 0
        used = (now - first).days
        return max(0, _TRIAL_DAYS - used)

    return _TRIAL_DAYS


def _make_request_code() -> str:
    """生成本机申请码: TRADE-REQ-{64 hex with separators}（基于完整 SHA256 / 256 bit）。"""
    mid = _machine_id()
    h = hashlib.sha256(mid.encode()).hexdigest().upper()
    groups = ["".join(g) for g in zip(h[0::4], h[1::4], h[2::4], h[3::4], strict=True)]
    return f"TRADE-REQ-{'-'.join(groups)}"


def status(company_id: int | None = None) -> dict:
    """返回许可证状态，供前端展示。到期时自动包含 request_code。"""
    try:
        data = _get_license_data(company_id)
    except Exception:
        # W15 O-新3：读取异常时给前端可展示的 tampered，而不是 500
        _log.exception("读取许可证数据失败")
        return {
            "days_remaining": 0,
            "activated": False,
            "expires_at": None,
            "trial_used": 0,
            "trial_total": _TRIAL_DAYS,
            "request_code": "",
            "read_only": True,
            "status": "tampered",
            "machine_mismatch": False,
            "message": "许可证数据读取异常，请使用激活码重新激活。",
        }
    now = datetime.now(UTC)
    # 与写门控一致：展示前先尝试自恢复，避免 UI 长期显示「异常」而聊天已恢复
    state, _message = ensure_license_state(company_id)
    if state == "tampered" and _invalid_activation_fields(data):  # 不把异常类型传给前端
        data = {}
    machine_mismatch = _activation_owned_by_other_machine(data)

    result: dict = {
        "days_remaining": days_remaining(company_id),
        # 换机的付费码不算本机已激活：回落试用，并给出申请码让用户重签
        "activated": data.get("activated", False) and not machine_mismatch,
        "expires_at": None if machine_mismatch else data.get("expires_at"),
        "trial_used": 0,
        "trial_total": _TRIAL_DAYS,
        "request_code": "",
        "read_only": state in ("expired", "tampered"),
        "status": state,
        "machine_mismatch": machine_mismatch,
    }
    if machine_mismatch:
        result["message"] = _MACHINE_MISMATCH_MSG
    if _LICENSE_WRITE_ERROR:
        result["license_file_error"] = _LICENSE_WRITE_ERROR

    if "first_launch_at" in data:
        try:
            first = datetime.fromisoformat(data["first_launch_at"]).replace(tzinfo=UTC)
            result["trial_used"] = min((now - first).days, _TRIAL_DAYS)
        except (TypeError, ValueError):
            pass

    # 未激活时始终返回申请码，方便用户在试用期内提前申请激活
    if not result["activated"]:
        result["request_code"] = _make_request_code()
    elif state in ("tampered", "expired"):
        # 已激活但到期/签名异常：同样给出申请码，方便续期
        result["request_code"] = _make_request_code()
    elif state == "active" and result["days_remaining"] <= 7:
        # 距离到期 7 天内提前提醒续期
        result["request_code"] = _make_request_code()

    # 试用第 20 天起展示价值小结（剩余约 10 天）：只报真实事件，不估算
    if state == "trial" and result["trial_used"] >= 20 and result["days_remaining"] <= 10:
        try:
            from trade.trial_usage import summary as _trial_summary

            summary = _trial_summary(company_id, data.get("first_launch_at"))
            if summary:
                result["trial_summary"] = summary
        except Exception:
            pass

    return result


# ── 许可证签名（运行时验签防篡改）────────────────────────────────────────────


def _sign_license(expires_at: str) -> str:
    """对 expires_at + machine_hash 做 Ed25519 签名，存入 license_data。

    仅在 activate() 时由作者私钥调用。用户端无私钥，无法生成合法签名。
    返回 base64url 编码的签名字符串。

    payload 格式与 _encode_activation_code / _verify_license 一致：
      YYYYMMDD + SHA256(machine_id).hexdigest().upper()[:16]
    """
    private_key = _load_private_key()
    if private_key is None:
        raise ValueError("私钥未找到，无法签发许可证签名。")
    mid_hash = hashlib.sha256(_machine_id().encode()).hexdigest().upper()[:16]
    date_str = expires_at[:10].replace("-", "")
    payload = (date_str + mid_hash).encode()
    sig = private_key.sign(payload)
    return base64.urlsafe_b64encode(sig).decode()


def _verify_license_for(data: dict, machine_id: str) -> bool:
    """验签：signature 是否匹配 expires_at + 指定机器码。

    返回 True 表示签名有效，False 表示数据被篡改或缺少签名。
    内部静默处理所有异常（cryptography 未安装、签名格式错误等），统一返回 False。
    """
    sig_b64 = data.get("signature")
    if not isinstance(sig_b64, str) or not sig_b64:
        # 无签名字段 → 旧数据或篡改，视为无效
        return False
    expires_at = data.get("expires_at", "")
    if not isinstance(expires_at, str) or not expires_at:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except (ImportError, OSError):
        # 扩展加载失败时 InvalidSignature 可能还未绑定，不能在此引用它。
        return False
    try:
        sig = base64.urlsafe_b64decode(sig_b64)
        # 验签 payload: YYYYMMDD + SHA256(machine_id).hexdigest()
        # 兼容新旧两种格式：优先用完整 256 bit (64 hex)，失败则回退 64 bit (16 hex)
        date_str = expires_at[:10].replace("-", "")
        full_hash = hashlib.sha256(machine_id.encode()).hexdigest().upper()
        public_key = ed25519.Ed25519PublicKey.from_public_bytes(_PUBLIC_KEY_BYTES)

        # 新格式 (256 bit): date(8) + hash(64)
        payload_256 = (date_str + full_hash).encode()
        try:
            public_key.verify(sig, payload_256)
            return True
        except (InvalidSignature, ValueError):
            pass

        # 旧格式 (64 bit): date(8) + hash(16)
        payload_64 = (date_str + full_hash[:16]).encode()
        public_key.verify(sig, payload_64)
        return True
    except (InvalidSignature, ValueError, TypeError, ImportError, OSError):
        # 签名不匹配 / base64 解码失败 / payload 构造失败 → 篡改证据或数据损坏
        return False


def _verify_license(data: dict) -> bool:
    """按 license.json 里的**绑定机器码**验签。

    绑定值才是签名针对的那台机器 —— 用本机当前机器码验会把「从别的机器
    拷来的 license.json」误判成篡改（真正的拷机判定由
    `_activation_owned_by_other_machine` 用「绑定值 vs 本机硬件」来做）。
    """
    binding = _binding_id(data)
    return _verify_license_for(data, binding or _machine_id())


def _recover_signature_from_code(data: dict) -> bool:
    """升级后签名格式不匹配时，从原始激活码重新提取签名。

    激活码在 activate() 时已验证过（_decode_activation_code 包含验签），
    因此只需重新解码并提取签名，无需重复验签。
    返回 True 表示已成功恢复并持久化。
    """
    code = data.get("code")
    if not code:
        return False
    try:
        decoded = _decode_activation_code(code)
    except Exception:
        return False
    # 重新持久化签名
    data["signature"] = base64.urlsafe_b64encode(decoded["signature"]).decode()
    try:
        _save_license_data(data)
    except Exception:
        return False
    return True


# ── 激活码验证 ────────────────────────────────────────────────────────────────


def _check_activate_rate_limit(company_id: int | None = None) -> bool:
    """检查激活尝试是否超过限流阈值。返回 True 表示允许继续。

    限流状态持久化到 license_data，进程重启不清零。
    """
    now = time.time()
    attempts = _get_activate_attempts(company_id)
    # 清理 60 秒之前的时间戳
    attempts = [t for t in attempts if now - t < 60]
    if len(attempts) >= _MAX_ACTIVATE_ATTEMPTS:
        _save_activate_attempts(attempts, company_id)
        return False
    attempts.append(now)
    _save_activate_attempts(attempts, company_id)
    return True


def activate(code: str, company_id: int | None = None) -> tuple[bool, str]:
    """验证激活码并激活。

    Args:
        code: 激活码字符串
        company_id: 要激活的公司 ID。None 时激活第一个激活的公司。

    Returns:
        (success, message): success=True 表示激活成功。
    """
    if not _check_activate_rate_limit():
        return False, "激活尝试过于频繁，请 60 秒后重试。"

    if not code or len(code.strip()) < 8:
        return False, "无效的激活码格式"

    code = code.strip()
    # 不调 .upper() —— 激活码含 base64url 编码的 Ed25519 签名，大小写敏感

    # 解码激活码
    try:
        decoded = _decode_activation_code(code)
    except Exception:
        return False, "激活码无效"

    # 验证机器码：支持 64 hex（256 bit 新格式）、16 hex（旧 64 bit）、8 hex（旧 32 bit）
    local_full = hashlib.sha256(_machine_id().encode()).hexdigest().upper()
    _mh = decoded["machine_hash"]
    if len(_mh) == 64:
        # 新格式 256 bit：比较完整哈希
        if not hmac.compare_digest(local_full, _mh):
            return False, "此激活码不适用于本机。请在本机上生成申请码后联系作者。"
    elif len(_mh) == 16:
        # 旧格式 64 bit：比较前 16 hex（兼容已发出的激活码）
        if not hmac.compare_digest(local_full[:16], _mh):
            return False, "此激活码不适用于本机。请在本机上生成申请码后联系作者。"
    else:
        # 旧格式 32 bit：向后兼容比较前 8 hex
        if not hmac.compare_digest(local_full[:8], _mh):
            return False, "此激活码不适用于本机。请在本机上生成申请码后联系作者。"

    expires_at = decoded["expires_at"]
    now = datetime.now(UTC)
    expires_dt = datetime.fromisoformat(expires_at).replace(tzinfo=UTC)

    # 激活码在到期日当天仍然可以激活（日期比较，含当天）
    if now.date() > expires_dt.date():
        return False, f"该激活码已到期（有效期至 {expires_at[:10]}）"

    # 写入激活信息（含 Ed25519 签名用于运行时防篡改验签）
    # 签名直接从激活码中提取，无需作者私钥（用户端无私钥）
    # 复审任务 4：原文件损坏时允许合法激活码恢复覆盖（失败时前面已提前返回，绝不动原文件）
    corrupted = _license_file_is_corrupted()
    if corrupted:
        data: dict = {}
    else:
        try:
            data = _get_license_data(company_id)
        except Exception:
            # O-新24：读取异常时不能把激活接口打成 500，也不能覆盖用户数据
            _log.exception("读取许可证数据失败")
            return False, "许可证数据读取异常，请检查 license.json 后重试。"

    # 降级保护（审计 P2-3）：若本机已有更长有效期的有效付费许可，拒绝被旧码覆盖缩短
    if (
        data.get("activated")
        and data.get("expires_at")
        and not _activation_owned_by_other_machine(data)
        and _verify_license(data)
    ):
        try:
            existing_expires_raw = str(data["expires_at"])
            existing_dt = datetime.fromisoformat(existing_expires_raw).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            existing_dt = None
        if existing_dt is not None and existing_dt.date() >= now.date() and expires_dt.date() < existing_dt.date():
            # 新激活码到期日早于现有有效许可，拒绝降级覆盖
            return (
                False,
                f"当前已有更长有效期的许可（有效期至 {existing_expires_raw[:10]}），"
                f"拒绝被更早到期（{expires_at[:10]}）的激活码覆盖。",
            )
    data["activated"] = True
    data["code"] = code
    data["expires_at"] = expires_at
    data["activated_at"] = now.isoformat()
    data["signature"] = base64.urlsafe_b64encode(decoded["signature"]).decode()
    # 绑定值必须记成本次激活用的机器码：新签名就是针对它签的，
    # 验签也按绑定值来（见 _binding_id / _verify_license）。
    data["_machine_id"] = _machine_id()
    _save_license_data(data, company_id)

    return True, f"激活成功，有效期至 {expires_at[:10]}"


# ── 激活码编解码 ──────────────────────────────────────────────────────────────


def _encode_activation_code(request_code: str, expires_at: str) -> str:
    """根据申请码和到期日期生成激活码。

    编码格式: TRADE-{base64url(日期 + 机器码哈希 + Ed25519签名)}
    新格式 (v0.6.3+): payload = 8 bytes 日期 + 16 bytes 机器码哈希 (64 bit) → 88 bytes total。
    激活码 ~120 字符。

    Args:
        request_code: 用户发送的申请码 (TRADE-REQ-XXXX-XXXX-XXXX-XXXX)
        expires_at: ISO 日期字符串，如 "2027-06-01"
    """
    import base64

    private_key = _load_private_key()
    if private_key is None:
        raise ValueError(
            "私钥未找到。请将私钥保存为 ~/.hermes/license_private_key.pem "
            "或设置 TRADE_LICENSE_PRIVATE_KEY 环境变量。"
        )

    req_hash = request_code.replace("TRADE-REQ-", "").replace("-", "").upper()
    date_str = expires_at[:10].replace("-", "")  # YYYYMMDD

    # payload: 日期(8) + 机器码哈希(64) = 72 bytes ASCII hex
    payload = (date_str + req_hash).encode()

    # Ed25519 签名
    sig = private_key.sign(payload)

    # 打包: 日期 + 机器码哈希 + 签名 → base64url
    combined = date_str.encode() + req_hash.encode() + sig
    b64 = base64.urlsafe_b64encode(combined).decode().rstrip("=")
    return f"TRADE-{b64}"


def _decode_activation_code(code: str) -> dict:
    """解码激活码，返回 {expires_at: str, machine_hash: str, signature: bytes}。

    激活码格式: TRADE-{base64url(日期+机器码哈希+Ed25519签名)}
    兼容新旧格式: 旧 8 hex (32 bit) 80 bytes / 新 16 hex (64 bit) 88 bytes。
    """
    import base64

    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric import ed25519

    # 只去掉前缀 "TRADE-"，保留 base64url 中的 "-" 字符
    b64 = code
    if b64.startswith("TRADE-"):
        b64 = b64[6:]
    # 补回 base64 padding
    b64 += "=" * (-len(b64) % 4)
    decoded = base64.urlsafe_b64decode(b64)

    # 根据总长度严格判断格式：136 bytes = 新 64 hex / 88 bytes = 旧 16 hex / 80 bytes = 旧 8 hex
    if len(decoded) == 136:
        # 新格式 (v0.6.9+): date(8) + hash(64) + sig(64) = 136
        date_part = decoded[:8].decode()
        req_hash = decoded[8:72].decode()
        sig = decoded[72:136]
    elif len(decoded) == 88:
        # 旧格式 (v0.6.3+): date(8) + hash(16) + sig(64) = 88
        date_part = decoded[:8].decode()
        req_hash = decoded[8:24].decode()
        sig = decoded[24:88]
    elif len(decoded) == 80:
        # 旧格式 (v0.6.2-): date(8) + hash(8) + sig(64) = 80
        date_part = decoded[:8].decode()
        req_hash = decoded[8:16].decode()
        sig = decoded[16:80]
    else:
        raise ValueError(
            f"Invalid code: expected 80, 88 or 136 bytes, got {len(decoded)}"
        )

    # 验证 Ed25519 签名
    payload = date_part.encode() + req_hash.encode()
    public_key = ed25519.Ed25519PublicKey.from_public_bytes(_PUBLIC_KEY_BYTES)
    try:
        public_key.verify(sig, payload)
    except InvalidSignature as e:
        # 保留原始异常链：排查「激活码为何无效」时要能看出是签名不匹配
        raise ValueError("Invalid activation code signature") from e

    # 解码日期
    expires_at = f"{date_part[:4]}-{date_part[4:6]}-{date_part[6:8]}"

    return {"expires_at": expires_at, "machine_hash": req_hash, "signature": sig}


# ── CLI ────────────────────────────────────────────────────────────────────────


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Trade License Manager")
    sub = parser.add_subparsers(dest="cmd")
    gen = sub.add_parser("generate", help="生成激活码")
    gen.add_argument("request_code", help="用户申请码 (TRADE-REQ-{SHA256[:64] 分组})")
    gen.add_argument("date", help="到期日期 (YYYY-MM-DD)")
    sub.add_parser("status", help="查看当前许可证状态")

    args = parser.parse_args()

    if args.cmd == "generate":
        code = _encode_activation_code(args.request_code, args.date)
        print(f"激活码: {code}")
        print(f"有效期至: {args.date}")
    elif args.cmd == "status":
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        s = status()
        print(f"状态: {s['status']}")
        print(f"已激活: {s['activated']}")
        print(f"剩余天数: {s['days_remaining']}")
        if s.get("expires_at"):
            print(f"到期日期: {s['expires_at'][:10]}")
        print(f"试用进度: {s['trial_used']}/{s['trial_total']} 天")
    else:
        parser.print_help()
