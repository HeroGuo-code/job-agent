"""
校招导航站采集器
数据源：http://101.132.173.68/campus/campus_recruit.html（27届校园招聘信息汇总）

原理：该站点把岗位数据按批次存在 data/p{n}.{date}.json 文件里，
      页面通过 JS 分批 fetch 这些 JSON。我们直接抓这些 JSON，省去渲染页面。
"""
import json
import re
import urllib.request

# 站点根地址
BASE = "http://101.132.173.68/campus"

# 兜底版本号：正常情况从页面内嵌的 META 动态读取（站点每周会换版本号）
META_VERSION = "20261223"
BATCH_COUNT = 16  # 兜底批次数量 p1 ~ p16


def _fetch_json(url):
    """抓取一个 JSON 文件，返回解析后的 Python 对象。"""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read().decode("utf-8")
    return json.loads(data)


def fetch_meta():
    """从导航站首页内嵌的 `const META = {...}` 里读取当前批次文件名列表。
    读取失败时退回硬编码的 p1~p16 + META_VERSION。"""
    try:
        req = urllib.request.Request(f"{BASE}/campus_recruit.html", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode("utf-8", "ignore")
        m = re.search(r"const\s+META\s*=\s*(\{.*?\})\s*;", html, re.S)
        if m:
            meta = json.loads(m.group(1))
            files = meta.get("files") or []
            if files:
                return meta.get("ver") or "", files
    except Exception as e:
        print(f"  读取导航站版本号失败，使用兜底版本 {META_VERSION}: {e}")
    return META_VERSION, [f"p{i}.{META_VERSION}" for i in range(1, BATCH_COUNT + 1)]


def fetch_all_jobs():
    """
    抓取全部批次的岗位数据，返回标准化的岗位列表（dict 列表）。
    每个 dict 字段已对齐 jobs 表结构。
    """
    ver, files = fetch_meta()
    print(f"  导航站当前数据版本: {ver}，共 {len(files)} 个批次文件")
    jobs = []
    for i, fname in enumerate(files, 1):
        url = f"{BASE}/data/{fname}.json"
        try:
            arr = _fetch_json(url)
        except Exception as e:
            print(f"  批次 {fname} 抓取失败: {e}")
            continue

        for item in arr:
            jobs.append({
                "company": item.get("company", ""),
                "title": item.get("positions", ""),
                "location": item.get("location", ""),
                "jd": item.get("evaluation", ""),          # 公司简介作为简化 JD
                "url": item.get("appLink", ""),              # 网申/原链接
                "source": f"校招导航站-{item.get('batch', '')}",
                "publish_date": item.get("fullDate", ""),
                "deadline": item.get("deadline", ""),
            })
        print(f"  批次 {fname} 抓取 {len(arr)} 条，累计 {len(jobs)} 条")

    return jobs


if __name__ == "__main__":
    # 直接运行本文件可快速测试抓取
    all_jobs = fetch_all_jobs()
    print(f"\n共抓取 {len(all_jobs)} 条岗位")
    print("示例第一条:", json.dumps(all_jobs[0], ensure_ascii=False, indent=2))
