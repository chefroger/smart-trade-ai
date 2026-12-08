"""统一低误伤 PII 脱敏与主循环按需注入判定模块。

总原则：trade 返回的答案正确性绝对优先于保密规则。
所有文本清洗通道（主循环简报/记忆/历史、文档抽取、客户画像、中断总结）共用本模块，
禁止在各模块中自造裸数字正则，防止误杀 HS 码、SKU/料号、PO 号、提单号与金额。
"""

from __future__ import annotations

import re

# ==== 常量与脱敏占位符 ====

REDACTED_PLACEHOLDER = "[已脱敏]"

# 邮箱：@ 结构误伤率极低，可直接匹配
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9._%+-])"
)

# 带明确前缀标签的电话 / 手机 / WhatsApp（保留前缀标签，仅替换号码值）
_LABELED_PHONE_RE = re.compile(
    r"((?:(?<![A-Za-z])(?:tel|telephone|phone|mob|mobile|cell|whatsapp|wa)(?![A-Za-z])"
    r"|电话|手机|手机号|联系电话|座机|传真)\s*[:：]\s*)"
    r"(\+?\d[\d\s\-().]{5,22}\d)",
    re.IGNORECASE,
)

# 带明确前缀标签的微信号（保留前缀标签，仅替换账号值）
_LABELED_WECHAT_RE = re.compile(
    r"((?:(?<![A-Za-z])wechat(?![A-Za-z])|微信号|微信)\s*[:：]\s*)"
    r"([A-Za-z0-9_\-+]{4,30})",
    re.IGNORECASE,
)

# 明确国际区号格式的电话（必须以 + 开头且带分隔符，避免误伤普通数字）
_INTL_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"\+[1-9]\d{0,2}[-\s.]\(?\d{2,4}\)?(?:[-\s.]\d{2,5}){1,4}"
    r"(?!\d)"
)

# 带明确前缀标签的银行卡号 / 账号 / IBAN（收款信息例外场景下跳过）
_LABELED_BANK_RE = re.compile(
    r"((?:(?<![A-Za-z])(?:bank\s+account|account\s+no\.?|account|acct|iban)(?![A-Za-z])"
    r"|银行卡号|银行卡|银行账号|卡号|收款账号|账号)\s*[:：]\s*)"
    r"([A-Z]{2}\d{2}[A-Z0-9\s\-]{8,30}|\d[\d\s\-]{10,25}\d)",
    re.IGNORECASE,
)

# 带明确前缀标签的证件号（身份证 / 护照）
_LABELED_ID_RE = re.compile(
    r"((?:(?<![A-Za-z])(?:id\s+no\.?|passport(?:\s+no\.?)?)(?![A-Za-z])"
    r"|身份证号|身份证|证件号|护照号|护照)\s*[:：]\s*)"
    r"([A-Za-z0-9\-]{8,20})",
    re.IGNORECASE,
)

# ==== 外联/单据联系方式注入词表（宁宽勿严，确定性匹配） ====

# 中文词表：直接子串匹配（覆盖工单 6.3 全部词项及“邮件/回一下”等自然表达）
CONTACT_INJECTION_KEYWORDS_ZH: tuple[str, ...] = (
    "发邮件",
    "写邮件",
    "写信",
    "开发信",
    "催款",
    "催单",
    "联系",
    "联系方式",
    "邮箱",
    "邮件",
    "电话",
    "手机",
    "微信",
    "地址",
    "寄样",
    "收件人",
    "抬头",
    "回复",
    "回一下",
    "拟一封",
    "写给",
    "形式发票",
    "报价单",
    "合同",
    "发票",
)

# 英文长词表：大小写不敏感子串匹配
CONTACT_INJECTION_KEYWORDS_EN_SUBSTR: tuple[str, ...] = (
    "email",
    "mail",
    "phone",
    "contact",
    "whatsapp",
    "wechat",
    "address",
    "send to",
    "reply",
    "draft",
    "invoice",
    "quotation",
    "proforma",
)

# 短英文词表：使用非英文字母边界，兼容中英混排（如“写个PI抬头”）且避免误命中 account/hotel/shipping
_SHORT_EN_CONTACT_RE = re.compile(
    r"(?<![a-z])(?:pi|tel|cc)(?![a-z])",
    re.IGNORECASE,
)

# 完整词表导出（便于测试与审阅核对）
CONTACT_INJECTION_KEYWORDS: tuple[str, ...] = (
    *CONTACT_INJECTION_KEYWORDS_ZH,
    "PI",
    *CONTACT_INJECTION_KEYWORDS_EN_SUBSTR,
    "tel",
    "cc",
)


# ==== 核心脱敏与截断函数 ====


def redact_pii(text: str, *, preserve_bank_account: bool = False) -> str:
    """按统一低误伤铁律清洗文本中的强格式 PII。

    规则：
    - 邮箱直接替换为 [已脱敏]；
    - 电话/手机/微信号/证件号仅匹配带明确前缀标签或国际区号格式的，禁止匹配裸数字；
    - 银行账号仅匹配带明确前缀标签的，且 preserve_bank_account=True 时完全保留。

    Args:
        text: 待清洗文本。
        preserve_bank_account: 是否保留企业收款/银行账号（合同/PI 抽取场景传 True）。

    Returns:
        清洗后的文本。
    """
    if not text:
        # 空文本或 None 原样返回空串，避免多余处理
        return text or ""

    result = _EMAIL_RE.sub(REDACTED_PLACEHOLDER, text)
    result = _LABELED_PHONE_RE.sub(rf"\1{REDACTED_PLACEHOLDER}", result)
    result = _LABELED_WECHAT_RE.sub(rf"\1{REDACTED_PLACEHOLDER}", result)
    result = _INTL_PHONE_RE.sub(REDACTED_PLACEHOLDER, result)
    if not preserve_bank_account:
        # 非收款信息提取场景下，清洗带标签的银行卡/账号
        result = _LABELED_BANK_RE.sub(rf"\1{REDACTED_PLACEHOLDER}", result)
    result = _LABELED_ID_RE.sub(rf"\1{REDACTED_PLACEHOLDER}", result)
    return result


def trim_followup_note(
    text: str,
    *,
    max_chars: int = 800,
    head_chars: int = 300,
    tail_chars: int = 500,
) -> str:
    """清洗并头尾保留客户跟进备注。

    先过统一强 PII 正则；若总长超过 max_chars（默认 800 字），
    保留前 head_chars（300 字，保长期硬约束）与后 tail_chars（500 字，保最新进展），
    中间用省略提示替代；未超上限则完整保留。

    Args:
        text: 原始备注或跟进记录文本。
        max_chars: 不截断的最大长度上限。
        head_chars: 超长时保留的开头字数。
        tail_chars: 超长时保留的结尾字数。

    Returns:
        清洗并按需头尾截断后的备注文本。
    """
    if not text:
        # 无备注内容直接返回空串
        return ""

    cleaned = redact_pii(text.strip())
    if len(cleaned) <= max_chars:
        # 未超上限时不截断，保全完整业务背景
        return cleaned

    head = cleaned[:head_chars].rstrip()
    tail = cleaned[-tail_chars:].lstrip()
    return f"{head}\n…（中间记录已省略）…\n{tail}"


def should_inject_contact(query: str) -> bool:
    """判断用户本轮提问是否应注入客户联系方式（确定性词表匹配，宁宽勿严）。

    Args:
        query: 用户本轮原始提问。

    Returns:
        命中外联/单据词表返回 True，否则返回 False。
    """
    if not query:
        # 空提问不触发联系方式注入
        return False

    lowered = query.lower()
    for kw in CONTACT_INJECTION_KEYWORDS_ZH:
        if kw in query:
            # 命中中文外联/单据关键词，注入联系方式
            return True

    for kw in CONTACT_INJECTION_KEYWORDS_EN_SUBSTR:
        if kw in lowered:
            # 命中英文外联/单据关键词，注入联系方式
            return True

    if _SHORT_EN_CONTACT_RE.search(lowered):
        # 命中短英文词（PI / tel / cc），注入联系方式
        return True

    return False
