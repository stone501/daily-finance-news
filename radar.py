"""好人帮商机初筛。python radar.py --demo / --test / --live / input.json
输入为 JSON 数组，必填 title,url，可选 snippet,company,date(YYYY-MM-DD),
verified(人工已核验主体、民营属性、日期与原文)。仅输出 JSON，不推送。
"""
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

QUERIES = ["配送有限公司 日结骑手 招聘", "品牌 达人招募 佣金结算",
           "营销有限公司 兼职 地推 招募", "演出 招募 兼职 劳务费"]
DEMO = [
    dict(title="铜川市重点企业用工信息（三十）", company="陕西德博伟思网络科技有限公司",
         snippet="招聘专职骑手20人、日结骑手50人", date="2026-04-01",
         url="https://rs.tongchuan.gov.cn/10/17618.jhtml"),
    dict(title="美团配送专送合作商招募", snippet="区域配送、骑手招募、站点运营",
         url="https://123.meituan.com/serve/biz-detail/business/162"),
]


def news(query):
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    from urllib.parse import urlencode
    from urllib.request import urlopen
    url = "https://news.google.com/rss/search?" + urlencode(
        dict(q=query+" when:30d", hl="zh-CN", gl="CN", ceid="CN:zh-Hans"))
    with urlopen(url, timeout=12) as stream:
        root = ET.fromstring(stream.read(3000000))
    rows = []
    for item in root.findall("./channel/item")[:20]:
        title = item.findtext("title") or ""
        link = item.findtext("link") or ""
        if not title or not link:
            continue
        day = parsedate_to_datetime(item.findtext("pubDate")).astimezone(
            timezone(timedelta(hours=8))).date()
        rows.append(dict(title=title, url=link, date=day.isoformat(),
                         publisher=item.findtext("source"), channel="news"))
    return rows


def triage(title):
    if re.search("经纪人佣金|足球|代办|哪家好|排行榜|平台推荐|海外卖家|泰国", title):
        return "noise"
    if re.search("云账户|众薪|好活科技|薪福社", title):
        return "competitor"
    if re.search("中标|成交|结果公告|终止|流标|更正|废标", title):
        return "market"
    if re.search("灵活用工|灵工结算|佣金结算|骑手配送", title) and re.search(
            "采购|招标|询价|征集|比选|招募|遴选", title):
        return "review"
    return "other"


def collect_live():
    import time
    from collections import Counter
    from urllib.error import HTTPError
    queries = ["灵活用工", "云账户", "灵活用工服务采购"]
    groups = Counter()
    seen = set()
    rows = []
    completed = 0
    for i, query in enumerate(queries):
        if i:
            time.sleep(5)
        try:
            batch = news(query)
        except Exception as exc:
            print("coverage_error", query, str(exc), file=sys.stderr)
            if isinstance(exc, HTTPError) and exc.code == 429:
                break
            continue
        completed += 1
        print("RSS", query, len(batch), file=sys.stderr)
        for row in batch:
            title = row["title"]
            key = re.sub(r"\W", "", title.rsplit(" - ", 1)[0])
            if key in seen:
                continue
            seen.add(key)
            group = triage(title)
            groups[group] += 1
            if group != "noise":
                print("REVIEW", group, row["date"], title[:110], file=sys.stderr)
            if group in ("review", "market", "competitor"):
                rows.append(dict(row, category=group))
            elif group == "other" and re.search("灵活用工|配送服务|佣金结算|骑手配送", title):
                rows.append(dict(row, category="context"))
    print("GROUPS", dict(groups), file=sys.stderr)
    if completed < len(queries):
        print("Incomplete coverage", completed, file=sys.stderr)
    if not seen:
        sys.exit("No source records; check coverage")
    if seen and not rows:
        print("No matching titles in available sources", file=sys.stderr)
    return rows


def canonical(url):
    p = urlsplit(url.strip())
    if p.scheme not in ("http", "https") or not p.hostname or p.username:
        return ""
    q = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
               if not k.lower().startswith("utm_"))
    return urlunsplit((p.scheme, p.netloc.lower(), p.path, urlencode(q), ""))


def rank(rows, today):
    unique = {}
    for row in rows:
        url = canonical(row.get("url", ""))
        title = row.get("title", "").strip()
        if not url or not title:
            continue
        company = row.get("company", "").strip()
        s = " ".join([company, title, row.get("snippet") or ""])
        try:
            age = (today - date.fromisoformat(row.get("date") or "")).days
        except ValueError:
            age = None
        rules = [
            ("支付", 25, r"佣金|日结|劳务费|按单结算|服务商更换"),
            ("变动", 25, r"招募|招聘|新增|扩张|清退|更换"),
            ("规模", 15, r"(?:[5-9]\d|\d{3,})\s*(?:人|名)"),
            ("行业", 10, r"配送|骑手|达人|直播|地推|演出|影视|推广"),
            ("对接", 10, r"采购部|招商部|运营负责人|财务负责人"),
        ]
        hits = {key: weight for key, weight, pat in rules if re.search(pat, s)}
        if age is not None and 0 <= age <= 30:
            hits["近期"] = 15
        reasons = []
        if re.search("短剧|国企|央企|国有企业|国有独资", s):
            reasons.append("排除主动开发")
        if re.search("处罚|诉讼|欠薪|补税|涉嫌|虚开|清退|劳动争议", s):
            reasons.append("风险复核")
        if re.search("已截止|已结束|停止招募|暂停招聘", s):
            reasons.append("已结束")
        if age is None or age < 0:
            reasons.append("日期待核")
        elif age > 30:
            reasons.append("历史资料")
        if not company or row.get("verified") is not True:
            reasons.append("主体及原文待核")
        if not {"行业", "支付", "变动"} <= hits.keys():
            reasons.append("需求证据不足")
        score = sum(hits.values())
        topic = sum(w for w, pat in [(30, "政策|处罚|清退|调整"), (25, rules[3][2]),
                     (20, "争议|欠薪|补税|佣金|日结")] if re.search(pat, s))
        topic += 15 * ("近期" in hits) + 10 * urlsplit(url).hostname.endswith(".gov.cn")
        item = dict(category=row.get("category"), title=title, company=company, date=row.get("date"), url=url,
                    score=score, topic=topic, evidence=hits, reasons=reasons,
                    candidate=not reasons, snippet=row.get("snippet", ""))
        key = url, company
        if key not in unique or (item["candidate"], score) > (unique[key]["candidate"], unique[key]["score"]):
            unique[key] = item
    return sorted(unique.values(), key=lambda x: (x["candidate"], x["score"]), reverse=True)


def test():
    assert triage("足球经纪人佣金") == "noise"
    assert triage("灵活用工采购结果公告") == "market"
    assert triage("灵活用工公开采购") == "review"
    assert triage("云账户招募变化") == "competitor"
    today = date(2026, 12, 30)
    base = dict(DEMO[0], date=today.isoformat(), verified=True)
    result = rank([base, dict(base, url=base["url"]+"?utm_source=x")], today)
    assert len(result) == 1 and result[0]["candidate"] and result[0]["score"] == 90
    for change in [dict(date=None), dict(date="2026-12-31"), dict(date="2026-11-29"),
                   dict(verified=False), dict(company=""), dict(snippet="招聘日结骑手 已截止"),
                   dict(title="短剧"), dict(title="国企"), dict(title="欠薪处罚"), dict(snippet="招聘骑手")]:
        assert not rank([dict(base, **change)], today)[0]["candidate"], change
    assert len(rank([base, dict(base, company="另一家公司")], today)) == 2
    assert not any(x["candidate"] for x in rank(DEMO, today))
    print("OK")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--demo"
    if mode == "--test":
        test()
        sys.exit()
    if mode == "--live":
        rows = collect_live()
    elif mode == "--demo":
        rows = DEMO
    else:
        rows = json.loads(Path(mode).read_text(encoding="utf-8-sig"))
    today = datetime.now(timezone(timedelta(hours=8))).date()
    print(json.dumps(rank(rows, today), ensure_ascii=False, indent=2))
