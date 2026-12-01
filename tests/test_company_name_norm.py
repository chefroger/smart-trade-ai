"""W2：企业名称归一化（normalize_company_key）单元测试。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trade.company_name import normalize_company_key


def test_trailing_parentheses_stripped():
    assert normalize_company_key("顺达陶瓷有限公司（宁波）") == "顺达陶瓷"
    assert normalize_company_key("顺达陶瓷有限公司(宁波)") == "顺达陶瓷"


def test_nfkc_fullwidth_halfwidth():
    assert normalize_company_key("Ｎｉｎｇｂｏ　Ｓｈｕｎｄａ　Ｃｏ．，　Ｌｔｄ．") == "ningbo shunda"


def test_leading_admin_char_stripped():
    assert normalize_company_key("宁波市顺达陶瓷有限公司") == "宁波顺达陶瓷"
    assert normalize_company_key("宁波顺达陶瓷有限公司") == "宁波顺达陶瓷"
    assert normalize_company_key("浙江省海宁皮革厂") == "浙江海宁皮革厂"


def test_english_legal_suffixes_and_keep_business_words():
    assert normalize_company_key("Alpha Tech Limited") == "alpha tech"
    assert normalize_company_key("Alpha Tech Inc.") == "alpha tech"
    # 不剥离「科技」「贸易」等业务词，避免误判不同主体
    assert normalize_company_key("宁波顺达科技有限公司") != normalize_company_key("宁波顺达贸易有限公司")


def test_corrupt_user_override_falls_back(tmp_path):
    bad_toml = tmp_path / "company_name_norm.toml"
    bad_toml.write_text("[[[ invalid toml", encoding="utf-8")
    assert normalize_company_key("宁波市顺达陶瓷有限公司", override_path=bad_toml) == "宁波顺达陶瓷"


def test_override_cache_invalidates_on_file_update(tmp_path):
    override = tmp_path / "company_name_norm.toml"
    override.write_text('[norm]\nzh_suffixes = ["有限公司"]\n', encoding="utf-8")
    assert normalize_company_key("顺达精密制造厂", override_path=override) == "顺达精密制造厂"

    # 更新覆盖规则后，缓存签名变化应立即生效
    override.write_text('[norm]\nzh_suffixes = ["有限公司", "制造厂"]\n', encoding="utf-8")
    assert normalize_company_key("顺达精密制造厂", override_path=override) == "顺达精密"
