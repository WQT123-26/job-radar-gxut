# -*- coding: utf-8 -*-
"""jobradar.notify: 邮件推送（仅 QQ SMTP）+ 截止提醒"""
from __future__ import annotations

import os
import re
import smtplib
from urllib.parse import quote
from datetime import datetime
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText


def _env(name: str, cfg: dict, key: str) -> str:
    env_key = cfg.get(key) or key.upper()
    return os.environ.get(env_key, "")


PLATFORMS = [
    ("BOSS直聘", "https://www.zhipin.com/web/geek/job?query={kw}"),
    ("前程无忧", "https://we.51job.com/pc/search?keyword={kw}"),
    ("智联招聘", "https://sou.zhaopin.com/?kw={kw}&jl={city}"),
    ("国聘", "https://www.iguopin.com/job?keyword={kw}"),
    ("应届生", "https://www.yingjiesheng.com/"),
]


JOB_WORDS = ("工程师", "主管", "经理", "专员", "技术员", "研究员", "设计师", "顾问",
             "分析师", "架构师", "操作工", "技工", "管培生", "储备干部",
             "技术岗", "研发岗", "设计岗", "管理岗", "算法岗", "测试岗", "运营岗", "工艺岗")


def search_keyword(title: str, company: str = "") -> str:
    """把「疏浚国家中心27届校招（控制系统研发岗）(J48919)」压成能搜到东西的岗位词。

    这类标题真正有用的信息在括号里（括号内就是岗位），公司名和届别放进搜索框只会搜不到。
    """
    t = title or ""
    if company:
        t = t.replace(company, " ")
    brackets = re.findall(r"[（(\[]([^）)\]]+)[）)\]]", t)
    cand = max(brackets, key=len) if brackets else ""
    if cand:
        cand = re.sub(r"20\d\d届|2\d届|校园招聘|校招|社招|社会招聘|急聘|急招|公告|简章|[A-Za-z]\d{3,}",
                      " ", cand)
        cand = re.sub(r"[\s\-—_/·|、,，]+", " ", cand).strip()
        if len(cand) >= 3:
            m = re.search(r"([\u4e00-\u9fa5A-Za-z]{1,10}?(?:%s))" % "|".join(JOB_WORDS), cand)
            return (m.group(1) if m else cand[:14]).strip()

    t = re.sub(r"[（(\[].*?[)）\]]", " ", t)
    t = re.sub(r"20\d\d届|2\d届|校园招聘|校招|社招|社会招聘|急聘|急招|公开招聘|招聘公告|公告|简章",
               " ", t)
    t = re.sub(r"[\s\-—_/·|、,，]+", " ", t).strip()
    m = re.search(r"([\u4e00-\u9fa5A-Za-z]{2,10}?(?:%s))" % "|".join(JOB_WORDS), t)
    if m:
        return m.group(1).strip()
    for w in JOB_WORDS:
        if w in t:
            i2 = t.index(w)
            return (t[max(0, i2 - 4):i2 + len(w)]).strip()
    return (t[:14] or "工程师").strip()


def platform_links(title: str, city: str = "", company: str = "") -> str:
    """每个岗位给出四个平台的直达搜索链接。

    BOSS/51job/智联已实测验过接口（都有反爬，见 README「信源可行性实测」），
    拿不到结构化数据，就把「一键跳到该平台搜这个岗位」交给用户点，
    这样四个平台的实际岗位依然覆盖得到。
    """
    kw = quote(search_keyword(title, company))
    ct = quote((city or "").strip())
    return " ".join(
        "<a href='%s' style='font-size:11px;color:#2563eb;text-decoration:none'>%s</a>"
        % (tpl.format(kw=kw, city=ct), name)
        for name, tpl in PLATFORMS
    )


def build_daily_html(items: list, pages_url: str = "") -> str:
    rows = []
    for it in items:
        score = it.get("score", "")
        rows.append(
            "<tr>"
            f"<td>{score}</td>"
            f"<td>{it.get('company', '')}</td>"
            f"<td>{it.get('title', '')}</td>"
            f"<td>{it.get('location', '')}</td>"
            f"<td>{it.get('salary', '')}</td>"
            f"<td>{it.get('deadline', '长期有效')}</td>"
            f"<td><a href='{it.get('url', '#')}'>投递</a>"
            + (f" <a href='{pages_url}#job={it.get('dedup_key', '')}' "
               f"style='font-size:11px;color:#57606a'>标记</a>"
               if pages_url and it.get("dedup_key") else "")
            + "<br>"
            f"{platform_links(it.get('title', ''), it.get('location', ''), it.get('company', ''))}</td>"
            "</tr>"
        )

    # 底部：按本批岗位的高频关键词，给出跨平台一站式搜索入口
    city = ""
    locs = [it.get("location", "") for it in items if it.get("location")]
    if locs:
        city = max(set(locs), key=locs.count).split("·")[0].strip()
    kw = ""
    kws = [search_keyword(it.get("title", ""), it.get("company", ""))
           for it in items if it.get("title")]
    if kws:
        kw = max(set(kws), key=kws.count)

    extra = ""
    if kw:
        btns = "　".join(
            f"<a href='{tpl.format(kw=quote(kw), city=quote(city))}' "
            f"style='display:inline-block;padding:6px 12px;margin:4px 6px 4px 0;"
            f"background:#2563eb;color:#fff;border-radius:6px;text-decoration:none;font-size:12px'>{name}</a>"
            for name, tpl in PLATFORMS[:4]
        )
        extra = (f"<h4 style='margin-top:18px'>🔎 到各平台再搜一遍「{kw}」"
                 f"{'（' + city + '）' if city else ''}</h4>{btns}"
                 f"<p style='font-size:12px;color:#666'>BOSS / 前程无忧 / 智联对机器访问有拦截，"
                 f"抓不到结构化列表；点上面按钮用你自己的登录态搜，能看到的岗位更全。</p>")

    link = (f"<p><a href='{pages_url}'>网页版工作台</a>"
            f"　<span style='font-size:12px;color:#666'>"
            f"投过的点「标记」标掉，工作台会置灰并计入已投清单（只存本机浏览器）</span></p>"
            if pages_url else "")
    return f"""
    <h3>今日推荐岗位（{datetime.now():%Y-%m-%d}）　共 {len(items)} 个</h3>
    <table border='1' cellpadding='6' style='border-collapse:collapse;font-size:13px'>
    <tr><th>评分</th><th>公司</th><th>岗位</th><th>地点</th><th>薪资</th><th>截止</th><th>投递 / 全平台</th></tr>
    {''.join(rows)}
    </table>{extra}{link}"""


def build_deadline_html(soon: list) -> str:
    rows = "".join(
        f"<li>{j.get('company', '')} - {j.get('title', '')} "
        f"（截止 {j.get('deadline', '')}）<a href='{j.get('url', '#')}'>去投递</a></li>"
        for j in soon
    )
    return f"<h3>⏰ 即将截止提醒（3 天内）</h3><ul>{rows}</ul>"


def send_email(subject: str, html: str) -> bool:
    cfg_all = None  # 延迟导入避免循环
    from jobradar.core import load_notify_config
    cfg = (load_notify_config() or {}).get("notify", {}).get("email", {})
    user = _env("QQ_MAIL_USER", cfg, "from_user_env")
    code = _env("QQ_MAIL_AUTH_CODE", cfg, "auth_code_env")
    to = _env("MAIL_TO", cfg, "to_env")
    cc = _env("MAIL_CC", cfg, "cc_env")
    if not (user and code and to):
        raise RuntimeError("缺少邮箱 Secrets：QQ_MAIL_USER / QQ_MAIL_AUTH_CODE / MAIL_TO")

    prefix = cfg.get("subject_prefix", "")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(f"{prefix}{subject}", "utf-8")
    msg["From"] = user
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg.attach(MIMEText(html, "html", "utf-8"))

    receivers = [to] + ([cc] if cc else [])
    host = cfg.get("smtp_host", "smtp.qq.com")
    port = int(cfg.get("smtp_port", 465))
    if cfg.get("use_ssl", True):
        server = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
        server.starttls()
    try:
        server.login(user, code)
        server.sendmail(user, receivers, msg.as_string())
    finally:
        server.quit()
    return True
