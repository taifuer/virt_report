"""Find dated first-party cloud announcements with DeepSeek's standalone web tools."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlsplit

import requests

from virt_report import industry


@dataclass(frozen=True)
class Desk:
    publisher: str
    host: str
    paths: tuple[str, ...]
    topic: str
    alternates: tuple[tuple[str, tuple[str, ...]], ...] = ()
    language: str = "zh"

    def accepts(self, url: object) -> bool:
        try:
            p = urlsplit(industry.source_url(url))
            if self.publisher == "AWS" and industry.aws_announcement(url):
                return True
            return p.port in (443, None) and any(p.hostname == host and p.path.lower().startswith(paths)
                                                for host, paths in ((self.host, self.paths), *self.alternates))
        except ValueError:
            return False


DESKS = (
    Desk("阿里云", "help.aliyun.com", ("/zh/",), "云服务器 裸金属 超节点 互联",
         (("www.aliyun.com", ("/notice/", "/product/news/")),)),
    Desk("腾讯云", "cloud.tencent.com", ("/document/", "/announce/"), "云服务器 沙箱 镜像预热 发布"),
    Desk("华为云", "support.huaweicloud.com", ("/",), "弹性云服务器 迁移 虚拟化 新功能",
         (("www.huaweicloud.com", ("/notice/", "/news/")),)),
    Desk("火山引擎", "docs.volcengine.com", ("/docs/ecs/",), "GPU 云服务器 宿主机 维护 重新部署",
         (("www.volcengine.com", ("/docs/6396/",)),)),
    Desk("AWS", "aws.amazon.com", ("/about-aws/whats-new/", "/blogs/aws/", "/blogs/compute/"),
         "EC2 Nitro virtualization", language="en"),
    Desk("Azure", "azure.microsoft.com", ("/en-us/blog/", "/en-us/updates/"), "Azure VM hypervisor",
         (("techcommunity.microsoft.com", ("/blog/azurecompute/", "/blog/azureconfidentialcomputingblog/",
           "/blog/azureinfrastructureblog/", "/t5/azure-compute-blog/", "/t5/azure-confidential-computing/")),), "en"),
    Desk("Google Cloud", "cloud.google.com", ("/blog/products/compute/", "/blog/products/containers-kubernetes/",
         "/compute/docs/release-notes"), "Compute Engine virtualization",
         (("docs.cloud.google.com", ("/compute/docs/release-notes",)),), "en"),
)
FETCH_LIMIT = 14  # Up to two missing originals per desk.
GCE_NOTES = "https://docs.cloud.google.com/compute/docs/release-notes"
GCE_REGIONAL_NOTES = "https://docs.cloud.google.cn/compute/docs/release-notes?hl=en"
RESULTS_PER_QUERY = 10
ENGLISH_QUERIES = {
    "AWS": ("Amazon EC2 Nitro", "EC2 EBS network acceleration", "Amazon EC2 instances"),
    "Azure": ("Azure Virtual Machines", "Azure compute confidential VM", "Azure Boost networking"),
    "Google Cloud": ("Compute Engine VM", "Compute Engine release notes", "Google Cloud VM GPU"),
}
STAMP = re.compile(r"(?<!\d)(20\d{2})\s*[-./年]\s*(\d{1,2})\s*[-./月]\s*(\d{1,2})(?!\d)\s*日?")
ACTION = re.compile(r"生效|正式商[用业]|商业化|首发|正式发布|发布了|上线|推出|新增|开放.{0,8}预览|开始.{0,12}(?:部署|提供|支持)|起.{0,12}(?:启用|执行)")
UPDATED = re.compile(r"最近更新|更新时间|更新日期|最后修改|最后编辑|上次更新|last updated", re.I)
PUBLISHED = re.compile(r"^\s*(?:发布日期|发布时间|公告发布日)[：:]\s*")
MONTHS = "January February March April May June July August September October November December".split()
MONTH_NUMBER = {m[:3].lower(): i for i, m in enumerate(MONTHS, 1)}
MONTH = "(?:" + "|".join(m + "|" + m[:3] for m in MONTHS) + r")\.?"
EN_STAMP = re.compile(rf"\b(?:({MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+|"
                      rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTH})[,]?\s+)(20\d{{2}})\b", re.I)
EN_PUBLISHED = re.compile(r"^(?:(?:posted|published)(?:\s+on)?\s*[:–-]?|by .{1,100}?\bon)$", re.I)
EN_EVENT = re.compile(r"\b(?:effective|generally available|public preview|released|launched|announced|"
                      r"introduc(?:ed|es)|now supports?|now available)\b", re.I)
RELEASE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*)?(第[ \t]*\d+[ \t]*次发布)[ \t]*$", re.M)


class ToolError(ValueError):
    def __init__(self, tool: str, status: int):
        self.status = status
        super().__init__(f"DeepSeek {tool}: HTTP {status}")


class WebTools:
    """Only send the tools credential to the official HTTPS endpoint, never to result URLs."""

    def __init__(self, key: str | None):
        self.key = key

    def _post(self, tool: str, payload: dict) -> dict:
        response = requests.post(f"https://api.deepseek.com/v1/tools/{tool}", json=payload,
                                 headers={"Authorization": f"Bearer {self.key}"}, timeout=(5, 20),
                                 allow_redirects=False)
        if response.status_code != 200:
            raise ToolError(tool, response.status_code)
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError(f"DeepSeek {tool}: 响应格式无效")
        return result

    def search(self, query: str) -> list:
        hits = self._post("search", dict(query=query, count=RESULTS_PER_QUERY, need_content=True)).get("results")
        if not isinstance(hits, list):
            raise ValueError("DeepSeek Search 缺少 results")
        return hits[:RESULTS_PER_QUERY]

    def fetch(self, url: str) -> str:
        content = self._post("fetch", {"url": url}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("DeepSeek Fetch 缺少正文")
        return content


def queries(desk: Desk, start: date, end: date) -> tuple[str, ...]:
    # Publication filters use open boundaries. A second query finds advance notices
    # by effective month, independently of when the search engine indexed them.
    if desk.language == "en":
        dates = f"after:{start - timedelta(days=1)} before:{end + timedelta(days=1)}"
        secondary = desk.alternates[0][0] if desk.alternates else desk.host
        primary, technical, rollout = ENGLISH_QUERIES[desk.publisher]
        month = f"{MONTHS[end.month - 1]} {end.year}"
        return (f"{primary} site:{desk.host} lang:en {dates}",
                f"{technical} site:{secondary} lang:en {dates}",
                f"{rollout} {month} site:{desk.host} lang:en")
    scope = " OR ".join(f"site:{host}" for host in (desk.host, *(h for h, _ in desk.alternates))) + " lang:zh"
    months = " ".join(dict.fromkeys(f"{d.year}年{d.month}月" for d in (start, end)))
    window = f"{scope} after:{start - timedelta(days=1)} before:{end + timedelta(days=1)}"
    return (f"{desk.publisher} 云服务器 虚拟化 迁移 存储 网络 {window}", f"{desk.topic} {window}",
            f"{desk.publisher} 云服务器 {months} 起 生效 运维 {scope}")


def stated_date(text: str) -> str | None:
    try:
        if match := STAMP.search(text):
            return date(*map(int, match.groups())).isoformat()
        if match := EN_STAMP.search(text):
            month, day, day_first, month_last, year = match.groups()
            return date(int(year), MONTH_NUMBER[(month or month_last)[:3].lower()], int(day or day_first)).isoformat()
    except ValueError:
        pass
    return None


def _clean(text: str) -> str:
    text = re.sub(r"\[([^\]\n]+)\]\(https?://[^)\n]+\)", r"\1", text)
    return text.replace("\u200b", "").replace("**", "").strip()


def _dated_lines(body: str) -> list[tuple[str, str, str]]:
    found = []
    for index, line in enumerate(re.split(r"[\n。；]+", body)):
        line = line.strip(" #\t")
        if (not line or len(line) > 400 or UPDATED.search(line) or line.startswith(("示例", "例如："))
                or len(STAMP.findall(line)) + len(EN_STAMP.findall(line)) != 1 or not (day := stated_date(line))):
            continue
        stamp = EN_STAMP.search(line) or STAMP.search(line)
        prefix = line[:stamp.start()].strip()
        if "|" not in line and (PUBLISHED.match(line) or EN_PUBLISHED.fullmatch(prefix)
                                or (index < 16 and EN_STAMP.fullmatch(line))):
            found.append((day, "发布日期", line))
        elif "|" not in line and (ACTION.search(line) or (EN_EVENT.search(line) and
                (prefix.lower() in {"", "on", "effective", "effective on", "starting", "as of"}
                 or re.search(r"\b(?:effective|launched|released|announced) (?:on |from )?$", line[:stamp.start()], re.I)))):
            found.append((day, "生效日" if "生效" in line or "effective" in line.lower() else "事件日", line))
    return found


def originals(title: str, body: str, url: str, start: date, end: date) -> list[dict]:
    """Date an event from its original text, never from a search snippet or a document edit."""
    body = _clean(body[:180000])
    sections = list(RELEASE.finditer(body))
    if sections and urlsplit(url).hostname == "cloud.tencent.com":
        blocks = [(f"{title} · {h[1]}", body[h.end():sections[i+1].start() if i+1 < len(sections) else None])
                  for i, h in enumerate(sections)]
    else:
        if re.match(r"^(?:user guide\b|用户指南|文档中心|产品动态|新功能发布记录|最新动态)(?:$|[-_|—\s])", title, re.I):
            return []  # A directory or search-engine alias is not the original announcement.
        blocks = [(title, body)]
    rows = []
    for heading, block in blocks:
        dates = _dated_lines(block)
        if len({d[0] for d in dates if d[1] == "发布日期"}) > 1:
            continue  # An index listing several articles is not a dated individual announcement.
        events = [d for d in dates if d[1] != "发布日期"]
        pub = next((d[0] for d in dates if d[1] == "发布日期"), None)
        if not sections and len({d[0] for d in events}) > 1:
            # A mixed timeline is not one announcement; only a separately stated
            # effective date can identify its new milestone unambiguously.
            events = [d for d in events if d[1] == "生效日"]
            if len({d[0] for d in events}) != 1:
                continue
        dated = [d for d in (events or dates) if start.isoformat() <= d[0] <= end.isoformat()]
        if not dated or len({d[0] for d in dated}) != 1 or len(block.strip()) < 60:
            continue
        day, basis, proof = dated[0]
        offset = block.find(proof)
        # AWS search extracts often prepend a large consent form before "Posted on".
        first = offset if basis == "发布日期" and industry.aws_announcement(url) else max(0, offset-850)
        excerpt = block[first:offset+2000].strip()
        rows.append(dict(title=heading, date=day, date_basis=basis, date_proof=proof,
                         source_date=pub, excerpt=excerpt, evidence="原文节选"))
        if sections and heading.startswith(title + " · "):
            rows[-1].update(event_locator=heading[len(title)+3:], page_title=title)
    return rows


COMPUTE_HEADER = re.compile(rf"^[ \t]*(?:#{{1,4}}\s*)?({MONTH}\s+\d{{1,2}},\s+20\d{{2}})[ \t]*$", re.I | re.M)


def compute_notes(body: str, start: date, end: date) -> list[dict]:
    """Split the official Compute Engine log at its date headings; keep each day's permalink."""
    body = _clean(body[:350000])
    headings = list(COMPUTE_HEADER.finditer(body))
    rows = []
    for i, h in enumerate(headings):
        label = h[1]
        day = stated_date(label)
        if not day or not start.isoformat() <= day <= end.isoformat():
            continue
        section = body[h.end():headings[i + 1].start() if i + 1 < len(headings) else None].strip()
        if len(section) < 60:
            continue
        url = GCE_NOTES + "#" + label.replace(",", "").replace(" ", "_")
        rows.append(dict(title=f"Compute Engine release notes · {day}", date=day, source_date=day,
                         date_basis="发布日期", date_proof=label, url=url, evidence="发布记录原文",
                         excerpt=label + "\n" + section[:3000]))
    return rows


def _candidate_id(url: str, row: dict) -> str:
    return "s-" + hashlib.sha256(f"{url}\n{row['title']}\n{row['date']}".encode()).hexdigest()[:14]


def _search_rows(desk: Desk, hit: dict, body: str, start: date, end: date) -> list[dict]:
    if desk.publisher == "Google Cloud" and urlsplit(hit["url"]).path.rstrip("/") == "/compute/docs/release-notes":
        return compute_notes(body, start, end)
    return originals(hit["title"], body, hit["url"], start, end)


def _needs_original(body: str) -> bool:
    """A long search extract may still omit the article's dateline."""
    if len(body.strip()) < 60:
        return True
    body = _clean(body[:30000])
    return not _dated_lines(body) and not UPDATED.search(body)


def _page_events(desk: Desk, copies: list[dict], start: date, end: date, fetch_page) -> list[dict]:
    """Keep independently dated sections from different extracts; never splice their contents."""
    sections = {}
    for hit in copies:
        body = hit.get("content")
        if not isinstance(body, str):
            continue
        for row in _search_rows(desk, hit, body, start, end):
            key = row.get("url") or row.get("event_locator") or "article"
            if key not in sections or len(row["excerpt"]) > len(sections[key]["excerpt"]):
                sections[key] = row
    if sections:
        return list(sections.values())
    if all(_needs_original(h["content"] if isinstance(h.get("content"), str) else "") for h in copies):
        hit = copies[0]
        original = fetch_page(hit["url"])
        if original:
            return _search_rows(desk, hit, original, start, end)
    return []


def discover(tools: WebTools, start: date, end: date, *, desks=DESKS, verify_dates=(), need_gce=False) -> tuple[list, list]:
    """Bound costs and isolate provider failures. Summaries and index dates are never evidence."""
    statuses, candidates = [], []
    remaining = FETCH_LIMIT
    disabled = ""
    for desk in desks:
        stat = dict(publisher=desk.publisher, url=f"https://{desk.host}", via="DeepSeek Search",
                    status="checked", matched=0, queries=[], fetch_calls=0)
        statuses.append(stat)
        if not tools.key or disabled:
            stat.update(status="failed", error=disabled or "未配置 DEEPSEEK_API_KEY")
            continue
        pages, ranks = {}, {}
        fetched = {}

        def fetch_page(url, log):
            nonlocal remaining, disabled
            identity = industry.source_identity(url)
            if identity in fetched:
                return fetched[identity]
            if disabled:
                return ""
            if not remaining or stat["fetch_calls"] >= 2:
                log["fetch_budget_exhausted"] = True
                return ""
            remaining -= 1
            stat["fetch_calls"] += 1
            fetched[identity] = ""
            try:
                fetched[identity] = tools.fetch(url)
            except (ValueError, requests.RequestException) as exc:
                log.setdefault("fetch_errors", []).append(dict(url=url, error=str(exc)[:200]))
                if isinstance(exc, ToolError) and exc.status in {401, 402, 429}:
                    disabled = str(exc)
            return fetched[identity]

        if desk.publisher == "Google Cloud" and need_gce:
            for row in compute_notes(fetch_page(GCE_NOTES, stat), start, end):
                candidates.append(dict(row, publisher=desk.publisher, related="", via="DeepSeek",
                                       id=_candidate_id(row["url"], row)))
                stat["matched"] += 1
        if desk.publisher == "Azure":
            # Tech Community sometimes republishes an older post with a new RSS pubDate.
            for url in dict.fromkeys(verify_dates):
                if stat["fetch_calls"] >= 2:
                    break
                if desk.accepts(url):
                    content = fetch_page(url, stat)
                    dates = {d for d, basis, _ in _dated_lines(_clean(content[:30000])) if basis == "发布日期"}
                    if len(dates) == 1:
                        stat.setdefault("article_dates", {})[url] = dates.pop()
        for query in queries(desk, start, end):
            if disabled:
                break
            log = dict(query=query)
            stat["queries"].append(log)
            try:
                hits = tools.search(query)
                log["results"] = len(hits)
            except (ValueError, requests.RequestException) as exc:
                log["error"] = str(exc)[:200]
                if isinstance(exc, ToolError) and exc.status in {401, 402, 429}:
                    disabled = log["error"]
                    break
                continue
            for rank, hit in enumerate(hits):
                if not isinstance(hit, dict) or not desk.accepts(hit.get("url")):
                    continue
                title = hit.get("title")
                if not isinstance(title, str) or not title.strip():
                    continue
                log["official"] = log.get("official", 0) + 1
                if canonical := industry.aws_announcement(hit["url"]):
                    hit = dict(hit, url=canonical)
                identity = industry.source_identity(hit["url"])
                pages.setdefault(identity, []).append(hit)
                ranks[identity] = min(rank, ranks.get(identity, rank))
        stat["official_pages"] = len(pages)
        # Group first: a later search can supply the dateline missing from an
        # earlier result. Do not spend the two Fetch slots on repeated URLs.
        for identity in sorted(pages, key=ranks.get):
            copies = pages[identity]
            before = stat["fetch_calls"]
            rows = _page_events(desk, copies, start, end, lambda url: fetch_page(url, stat))
            if rows and stat["fetch_calls"] > before:
                stat["fetch_recovered"] = stat.get("fetch_recovered", 0) + 1
            if not rows:
                stat["unverified_pages"] = stat.get("unverified_pages", 0) + 1
            for row in rows:
                permalink = row.get("url", copies[0]["url"])
                if row.get("url") and any(c["url"] == permalink for c in candidates):
                    continue  # Also collected through the direct Compute Engine fallback.
                candidates.append(dict(row, publisher=desk.publisher, url=permalink, related="",
                                       id=_candidate_id(permalink, row), via="DeepSeek"))
                stat["matched"] += 1
        if not stat["queries"] or all("error" in query for query in stat["queries"]):
            stat.update(status="failed", error=disabled or stat["queries"][0]["error"])
        elif stat.get("fetch_errors") or stat.get("fetch_budget_exhausted") or any(q.get("error") for q in stat["queries"]):
            stat["status"] = "partial"
    return statuses, candidates
