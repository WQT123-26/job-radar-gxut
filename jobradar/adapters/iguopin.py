# -*- coding: utf-8 -*-
"""jobradar.adapters.iguopin: 国聘免登录职位接口适配器（v8）

签名算法逆向自官方前端 main.js（模块 43260 拦截器 + 模块 27712）：
Sign = HMAC-SHA256(HMAC-SHA256(MB, "YYYYMMDD:ts//180"), "ts|nonce|METHOD|path|pc")
MB = "cu4&dYe*feF8t$E9m"
关键：拦截器仅对 baseURL === yi 生效，而 yi = https://gp-api.iguopin.com（v6 误用 api4）
请求体: {"search": {...}}（外层 search 包装，来自岗位页组件真实调用）

v8 修复（2026-12-15 实测字段）：
- 地域在 district_list[].area_cn / address，旧版取 city_name 全为空 → 已修
- 薪资在 min_wage/max_wage/wage_unit_cn，旧版取 salary 全为空 → 已修
- 截止在 end_time、学历在 education_cn、正文在 contents → 已补
- 按专业关键词分轮抓取（自动化/电气/仪器仪表…），从每天 60 条提升到数百条
"""
from __future__ import annotations

import datetime as _dt
import hashlib as _hashlib
import hmac as _hmac
import json as _json
import random as _rd
import string as _sg
import time as _time

import requests

from . import register

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

_IGP_MB = "cu4&dYe*feF8t$E9m"
_IGP_HOST = "https://gp-api.iguopin.com"

# 与 profile.sectors 对齐的专业关键词，保证抓回来的岗是"我们能投的"
DEFAULT_KEYWORDS = [
    "自动化", "电气", "仪器仪表", "测控", "嵌入式", "硬件工程师",
    "测试工程师", "设备工程师", "工艺工程师", "管培生",
    # 2026-12-15 追加：扩大覆盖面（仪表/技术员/储备干部是本科应届常投方向）
    "仪表", "技术员", "储备干部", "应届生",
]


def _igp_headers(method: str, path: str) -> dict:
    ts = int(_time.time())
    nonce = "".join(_rd.choices(_sg.ascii_lowercase + _sg.digits, k=8))
    joined = "|".join([str(ts), nonce, method.upper(), path, "pc"])
    day = _dt.datetime.fromtimestamp(ts).strftime("%Y%m%d")
    inner = _hmac.new(_IGP_MB.encode(), ("%s:%d" % (day, ts // 180)).encode(),
                      _hashlib.sha256).hexdigest()
    sign = _hmac.new(inner.encode(), joined.encode(), _hashlib.sha256).hexdigest()
    return {
        "User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json",
        "Origin": "https://www.iguopin.com", "Referer": "https://www.iguopin.com/job",
        "Device": "pc", "Version": "5.2.300", "Subsite": "iguopin",
        "Sign": sign, "T": str(ts), "Nonce": nonce,
    }


def _s(v) -> str:
    return str(v).strip() if v not in (None, "", [], {}) else ""


def _location_of(row: dict) -> str:
    """地域：优先 district_list[].area_cn（如「南通-海门区」），退回 address"""
    d = row.get("district_list") or []
    if isinstance(d, list):
        for item in d:
            if isinstance(item, dict):
                area = _s(item.get("area_cn"))
                if area:
                    return area
    if isinstance(d, str) and d:
        return d
    return _s(row.get("address"))


def _salary_of(row: dict) -> str:
    """薪资：min_wage/max_wage + wage_unit_cn；两端为 0 视为面议"""
    lo, hi = row.get("min_wage"), row.get("max_wage")
    unit = _s(row.get("wage_unit_cn")) or "元/月"

    def _num(x):
        try:
            return int(float(x))
        except (TypeError, ValueError):
            return 0

    lo, hi = _num(lo), _num(hi)
    if lo and hi and lo != hi:
        return f"{lo}-{hi}{unit}"
    if lo or hi:
        return f"{lo or hi}{unit}"
    return "面议"


def _tags_of(row: dict) -> str:
    """把学历/经验/行业拼成标签串，供评分与展示复用"""
    parts = [_s(row.get("education_cn")), _s(row.get("experience_cn"))]
    ind = row.get("industry_cn")
    if isinstance(ind, list):
        parts.extend(_s(x) for x in ind)
    elif ind:
        parts.append(_s(ind))
    maj = row.get("major_cn")
    if isinstance(maj, list):
        parts.extend(_s(x) for x in maj[:3])
    return " ".join(p for p in parts if p)


@register("iguopin")
class IguopinAdapter:
    """国聘免登录职位列表（POST /api/jobs/v3/list，按专业关键词多轮翻页）"""
    PATH = "/api/jobs/v3/list"

    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        kws = self.cfg.get("keywords") or DEFAULT_KEYWORDS
        self.keywords = [k for k in kws if k]
        self.pages = int(self.cfg.get("pages", 2))
        # 请求间隔（秒）：国聘对高频请求会返回空列表，加节流才稳定
        self.sleep = float(self.cfg.get("sleep", 1.0))
        self.page_size = int(self.cfg.get("page_size", 20))

    def _one_page(self, keyword: str, page: int) -> list:
        # is_graduates=True 是关键：不带这个参数，接口默认混排社招岗（实测 20 条里 0 条校招）
        payload = _json.dumps({"search": {"page": page, "page_size": self.page_size,
                                          "keyword": keyword, "with_offline": True,
                                          "is_graduates": True}})
        r = requests.post(_IGP_HOST + self.PATH, data=payload.encode("utf-8"),
                          headers=_igp_headers("POST", self.PATH), timeout=25)
        r.raise_for_status()
        data = (r.json() or {}).get("data")
        if isinstance(data, dict):
            return (data.get("list") or data.get("rows")
                    or data.get("records") or data.get("data") or [])
        return data if isinstance(data, list) else []

    @staticmethod
    def _is_campus(row: dict) -> bool:
        """只要校招/应届岗：社招岗（要求若干年经验、主管级）应届生投不了

        实测字段：is_graduates=True / recruitment_type_cn=校园招聘 / experience_cn=应届生
        三个信号任一成立即认为可投；全不成立才丢弃。
        """
        if row.get("is_graduates") is True:
            return True
        if "校园招聘" in _s(row.get("recruitment_type_cn")):
            return True
        return "应届" in _s(row.get("experience_cn"))

    def _to_job(self, row: dict) -> dict:
        title = _s(row.get("job_name")) or _s(row.get("name"))
        return {
            "company": _s(row.get("company_name")),
            "title": title,
            "location": _location_of(row),
            "salary": _salary_of(row),
            "deadline": _s(row.get("end_time"))[:10],
            "url": "https://www.iguopin.com/job-detail?id=%s" % _s(row.get("job_id") or row.get("id")),
            "source": "iguopin",
            "education": _s(row.get("education_cn")),
            "tags": _tags_of(row),
            "jd": _s(row.get("contents"))[:600],
        }

    def fetch(self) -> list:
        jobs, seen = [], set()
        for kw in self.keywords:
            for page in range(1, self.pages + 1):
                if jobs and self.sleep:
                    _time.sleep(self.sleep)      # 节流：太密集会被返回空
                try:
                    rows = self._one_page(kw, page)
                except Exception:
                    break                        # 这个关键词失败，换下一个
                if not rows:
                    break                        # 这个关键词翻到底，换下一个
                for row in rows:
                    if not self._is_campus(row):
                        continue
                    job = self._to_job(row)
                    if not job["title"] or job["url"] in seen:
                        continue
                    seen.add(job["url"])
                    jobs.append(job)
        return jobs
