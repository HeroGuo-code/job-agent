"""
岗位质量分类：识别「劣质/不可投岗位」。

用户是应届本科生，判定规则（阈值可调）：
1. 硬性要求研究生及以上学历（研究生 / 硕士 / 博士，排除「硕士优先」「本科及以上」类表述）
   → 不可投，直接归入该分类；JD 还过简（< 80 字）的保留原提示文案；
2. 其余正常岗位不归类。
"""
import re

JD_SHORT_LEN = 80
GRADUATE_ONLY_REASON = "明确要求研究生及以上学历（本科不可投）"


def requires_graduate(jd: str) -> bool:
    """JD 是否硬性要求研究生及以上学历（用户是本科生，硬性要求硕士/博士即不可投）。"""
    t = re.sub(r"\s+", "", str(jd or ""))
    # 去掉「...优先」类表述，如「硕士优先」「研究生优先」「博士优先考虑」
    t = re.sub(r"(研究生|硕士|博士)[^，。；、]{0,8}优先", "", t)
    # 去掉奖学金/补贴类福利句，避免「博士最高30万奖学金」这类误判
    t = re.sub(r"(博士|硕士|研究生)[^，。；]{0,10}(万|奖学金|补贴|津贴)", "", t)
    # 「研究生成模型 / 研究生成式」是“研究+生成”，不是学历要求
    t = re.sub(r"研究生(?=成)", "研究", t)
    if not re.search(r"研究生|硕士|博士", t):
        return False
    if "本科" in t:
        # 同时提到本科时，只有明确写「研究生学历 / 硕士及以上 / 博士学历」等才算硬性要求
        return bool(re.search(
            r"(研究生学历|研究生及以上|研究生以上|硕士研究生|硕士及以上|硕士以上|"
            r"仅限硕士|只招硕士|博士研究生|博士学历|博士学位|博士及以上|仅限博士|只招博士)", t))
    return True


def classify_low_quality(jd: str):
    """返回 (is_low_quality, reason)。"""
    text = str(jd or "").strip()
    if not text:
        return False, ""
    if requires_graduate(text):
        if len(text) < JD_SHORT_LEN:
            return True, f"JD 过简（{len(text)} 字）且要求研究生及以上学历"
        return True, GRADUATE_ONLY_REASON
    return False, ""
