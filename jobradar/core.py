# -*- coding: utf-8 -*-
"""jobradar.core: 岗位去重、评分与每日选品核心逻辑"""
from __future__ import annotations

import hashlib
import os
import re
import yaml
from datetime import datetime, timedelta

CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")


def load_yaml(name: str):
    path = os.path.join(CONFIG_DIR, name)
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def norm_text(s: str) -> str:
    """规范化文本，用于去重指纹"""
    if not s:
        return ""
    s = re.sub(r"\s+", "", str(s))
    return s.lower()


def dedup_key(job: dict) -> str:
    """同一公司+岗位名视为重复"""
    company = norm_text(job.get("company", ""))
    title = norm_text(job.get("title", ""))
    raw = f"{company}|{title}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def load_seen_keys(state_path: str) -> set:
    if os.path.exists(state_path):
        with open(state_path, "r", encoding="utf-8") as f:
            return set(line.strip() for line in f if line.strip())
    return set()


def append_seen_keys(state_path: str, keys) -> None:
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "a", encoding="utf-8") as f:
        for k in keys:
            f.write(k + "\n")


def parse_salary_min(text: str):
    """从薪资文本提取下限（元/月），失败返回 None"""
    if not text:
        return None
    t = str(text)
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~到]\s*(\d+(?:\.\d+)?)\s*(千|k|K|万|w|W)?", t)
    if not m:
        m2 = re.search(r"(\d+(?:\.\d+)?)\s*(千|k|K|万|w|W)", t)
        if not m2:
            return None
        lo = hi = float(m2.group(1))
        unit = m2.group(2)
    else:
        lo, hi = float(m.group(1)), float(m.group(2))
        unit = m.group(3)
    mult = {"千": 1000, "k": 1000, "K": 1000, "万": 10000, "w": 10000, "W": 10000}.get(unit, 1)
    return int(min(lo, hi) * mult)


def veto(job: dict, profile: dict) -> bool:
    """一票否决：标题/正文命中排斥词、薪资不达标、学历超纲、地域硬限

    注意：默认不按地域过滤（profile 未配置 location_priority 即全国放开），
    地域偏好只体现在评分里，不会把外地好岗位直接丢掉。
    """
    hr = profile.get("hard_reject") or {}
    title = str(job.get("title") or "")
    if not title or not str(job.get("company") or "").strip():
        return True

    # 销售/中介/劳务/客服/普工 这类岗位直接丢
    for kw in hr.get("title_keywords") or []:
        if kw and kw in title:
            return True

    # 两班倒/驻场/三年经验 这类JD硬伤
    jd = str(job.get("jd") or job.get("description") or "")
    for kw in hr.get("jd_keywords") or []:
        if kw and kw in jd:
            return True

    min_sal = int(hr.get("min_salary") or 0)
    sal = parse_salary_min(job.get("salary") or "")
    if min_sal and sal is not None and sal < min_sal:
        return True

    # 本科画像：明确要硕士/博士的岗位无法投递
    edu = str(job.get("education") or "")
    if edu in ("硕士", "博士", "研究生"):
        return True
    if re.search(r"[（(]\s*(硕士|博士|研究生)", title):
        return True

    # 只有显式配置了地域硬限才过滤（当前 profile 未配置 → 全国放开）
    lp = str(profile.get("location_priority") or "").strip()
    if lp:
        loc = str(job.get("location") or "")
        if loc and lp not in loc and not any(c in loc for c in ("广州", "深圳", "东莞", "佛山", "珠海", "惠州", "中山", "江门", "肇庆")):
            return True
    return False


def company_tier(company: str, registry: dict) -> str:
    for c in registry.get("companies", []):
        names = [c.get("name", "")] + list(c.get("alias", []))
        if any(n and n in company for n in names):
            return c.get("tier", "B")
    return registry.get("defaults", {}).get("unknown_company", {}).get("tier", "B")


TIER_SCORE = {"S": 16, "A": 11, "B": 5, "C": 0}

# region_weights 覆盖不到时，一线/强二线给个兜底分，避免好岗位被压到末尾
FALLBACK_CITIES = ("北京", "上海", "杭州", "南京", "苏州", "成都", "武汉",
                   "西安", "长沙", "合肥", "厦门", "重庆", "天津", "青岛")


def _job_text(job: dict) -> str:
    """标题 + 标签 + 正文前 400 字，用于行业关键词匹配"""
    tags = job.get("tags") or ""
    if isinstance(tags, (list, tuple)):
        tags = " ".join(str(t) for t in tags)
    jd = str(job.get("jd") or job.get("description") or "")[:400]
    return norm_text(" ".join([str(job.get("title") or ""), str(tags), jd]))


def match_sectors(text: str, sectors: dict):
    """按 profile.sectors 打分：命中越多、行业权重越高，分越高（上限约 60）"""
    hits, total = [], 0
    for name, cfg in (sectors or {}).items():
        kws = (cfg or {}).get("keywords") or []
        n = sum(1 for kw in kws if kw and norm_text(kw) in text)
        if n:
            hits.append(name)
            total += int(round(float((cfg or {}).get("weight", 1.0)) * min(n, 3) * 10))
    return total, hits


def match_region(loc: str, region_weights: dict):
    """地域得分：命中 region_weights 取最高权重 *2；没命中给兜底；未知给中性 4 分"""
    loc = str(loc or "").strip()
    if not loc:
        return 4, ""
    best, name = 0, ""
    for k, w in (region_weights or {}).items():
        try:
            w = int(w)
        except (TypeError, ValueError):
            continue
        if k and k in loc and w > best:
            best, name = w, k
    if best:
        return best * 2, name
    if any(c in loc for c in FALLBACK_CITIES):
        return 4, "其他重点城市"
    return 0, ""


def salary_score(sal) -> int:
    if sal is None:
        return 3          # 面议/未知：给中性分
    if sal >= 15000:
        return 15
    if sal >= 12000:
        return 13
    if sal >= 10000:
        return 11
    if sal >= 8000:
        return 8
    if sal >= 6000:
        return 4
    return 0


def score_job(job: dict, profile: dict, registry: dict) -> int:
    """综合评分（约 0~100）：

    行业匹配(0~60) + 地域(0~20) + 公司档位(0~16) + 薪资(0~15) + 临近截止(8)
    旧版只读 profile.keywords（该字段不存在），导致池内岗位全部同分 20，已废弃。
    """
    text = _job_text(job)
    sec, _hits = match_sectors(text, profile.get("sectors"))
    reg, _rname = match_region(job.get("location"), profile.get("region_weights"))
    tier = company_tier(job.get("company", ""), registry)
    score = sec + reg + TIER_SCORE.get(tier, 5) + salary_score(parse_salary_min(job.get("salary") or ""))

    ddl = job.get("deadline")
    if ddl:
        try:
            d = datetime.strptime(str(ddl)[:10], "%Y-%m-%d")
            days = (d - datetime.now()).days
            if 0 <= days <= 3:
                score += 8            # 快截止优先展示
            elif days < 0:
                return 0              # 已过期
        except ValueError:
            pass
    return score


def select_daily(jobs: list, quota: dict, profile: dict, registry: dict) -> list:
    """按评分排序并按 tier 配额选取每日推荐"""
    scored = []
    for j in jobs:
        if veto(j, profile):
            continue
        scored.append((score_job(j, profile, registry), j))
    scored.sort(key=lambda x: -x[0])
    counts = {"S": 0, "A": 0, "B": 0, "C": 0}
    picked = []
    for sc, j in scored:
        t = company_tier(j.get("company", ""), registry)
        cap = int(quota.get(t, 0))
        if cap and counts[t] < cap:
            counts[t] += 1
            picked.append({"score": sc, **j})
    return picked


def deadline_soon(jobs: list, days: int = 3) -> list:
    """即将截止的岗位"""
    soon = []
    limit = datetime.now() + timedelta(days=days)
    for j in jobs:
        ddl = j.get("deadline")
        if not ddl:
            continue
        try:
            d = datetime.strptime(str(ddl)[:10], "%Y-%m-%d")
            if datetime.now() <= d <= limit:
                soon.append(j)
        except ValueError:
            pass
    soon.sort(key=lambda x: x.get("deadline", ""))
    return soon


def load_profile():
    return load_yaml("profile.yaml")


def load_registry():
    return load_yaml("company_registry.yaml")


def load_sources():
    return load_yaml("sources.yaml")


def load_notify_config():
    return load_yaml("notify.yaml")
