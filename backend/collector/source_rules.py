"""
数据源分类规则：按域名决定走哪条采集通道。
  T0   平台化招聘系统（同一模板，固定代码采集器）
  skip 放弃自动采集（需登录 / 强反爬 / 无链接）
  T1   其余 → 文本解析（Playwright + LLM 通用解析）
"""
from urllib.parse import urlparse, parse_qs, unquote

# 平台化招聘系统：域名关键字 -> 平台名
T0_PLATFORMS = {
    "mokahr.com": "moka",
    "zhiye.com": "beisen",
    "jobs.feishu.cn": "feishu",
    "nowcoder.com": "nowcoder",
    "51job.com": "51job",
    "zhaopin.com": "zhaopin",
    "hotjob.cn": "hotjob",
    "ourats.com": "ourats",
    "greenhouse.io": "greenhouse",
}

# 放弃自动采集：需登录 / 强反爬
SKIP_DOMAINS = ["zhipin.com", "liepin.com", "xiaohongshu.com"]


def get_host(url: str) -> str:
    """取域名（去掉 www. 前缀，统一小写）。"""
    try:
        h = urlparse((url or "").strip()).netloc.lower()
        return h[4:] if h.startswith("www.") else h
    except Exception:
        return ""


def unwrap_url(url: str) -> str:
    """解开牛客等站点的跳转链接（nowcoder.com/jump?...&url=真实地址），最多解 2 层。
    解开后能拿到真正的企业招聘页，便于按真实域名分流到 T0 / T1。"""
    u = (url or "").strip()
    for _ in range(2):
        try:
            p = urlparse(u)
            host = p.netloc.lower()
            if host.endswith("nowcoder.com") and "jump" in (p.path or ""):
                inner = (parse_qs(p.query).get("url") or [""])[0]
                if inner.startswith("http"):
                    u = unquote(inner)
                    continue
        except Exception:
            pass
        break
    return u


def classify_url(url: str):
    """
    返回 (tier, platform)：
      ("T0", "moka") / ("skip", "zhipin") / ("T1", None)
    """
    h = get_host(url)
    if not h:
        return "skip", "empty"
    for dom in SKIP_DOMAINS:
        if h == dom or h.endswith("." + dom):
            return "skip", dom
    for dom, name in T0_PLATFORMS.items():
        if h == dom or h.endswith("." + dom):
            return "T0", name
    return "T1", None
