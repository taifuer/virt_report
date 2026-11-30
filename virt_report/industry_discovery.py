"""Find official Chinese cloud announcements with DeepSeek's standalone web tools."""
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

    def accepts(self, url: object) -> bool:
        try:
            p = urlsplit(industry.source_url(url))
            return p.port in (443, None) and any(p.hostname == host and p.path.startswith(paths)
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
)
FETCH_LIMIT = 8
RESULTS_PER_QUERY = 5
STAMP = re.compile(r"(?<!\d)(20\d{2})\s*[-./年]\s*(\d{1,2})\s*[-./月]\s*(\d{1,2})(?!\d)\s*日?")
ACTION = re.compile(r"生效|正式商[用业]|商业化|首发|正式发布|发布了|上线|推出|新增|开放.{0,8}预览|开始.{0,12}(?:部署|提供|支持)|起.{0,12}(?:启用|执行)")
UPDATED = re.compile(r"最近更新|更新时间|更新日期|最后修改|最后编辑|上次更新|last updated", re.I)
PUBLISHED = re.compile(r"^\s*(?:发布日期|发布时间|公告发布日)[：:]\s*")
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
    scope = " OR ".join(f"site:{host}" for host in (desk.host, *(h for h, _ in desk.alternates))) + " lang:zh"
    months = " ".join(dict.fromkeys(f"{d.year}年{d.month}月" for d in (start, end)))
    window = f"{scope} after:{start - timedelta(days=1)} before:{end + timedelta(days=1)}"
    return (f"{desk.publisher} 云计算 虚拟化 技术发布 {window}", f"{desk.topic} {window}",
            f"{desk.publisher} 云服务器 {months} 起 生效 运维 {scope}")


def stated_date(text: str) -> str | None:
    match = STAMP.search(text)
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    return None


def _clean(text: str) -> str:
    text = re.sub(r"\[([^\]\n]+)\]\(https?://[^)\n]+\)", r"\1", text)
    return text.replace("\u200b", "").replace("**", "").strip()


def _dated_lines(body: str) -> list[tuple[str, str, str]]:
    found = []
    for line in re.split(r"[\n。；]+", body):
        line = line.strip(" #\t")
        if (not line or len(line) > 400 or "|" in line or UPDATED.search(line) or line.startswith(("示例", "例如："))
                or len(STAMP.findall(line)) != 1 or not (day := stated_date(line))):
            continue
        if PUBLISHED.match(line):
            found.append((day, "发布日期", line))
        elif ACTION.search(line):
            found.append((day, "生效日" if "生效" in line else "事件日", line))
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
        excerpt = block[max(0, offset-850):offset+2000].strip()
        rows.append(dict(title=heading, date=day, date_basis=basis, date_proof=proof,
                         source_date=pub, excerpt=excerpt, evidence="原文节选"))
    return rows


def _candidate_id(url: str, row: dict) -> str:
    return "s-" + hashlib.sha256(f"{url}\n{row['title']}\n{row['date']}".encode()).hexdigest()[:14]


def discover(tools: WebTools, start: date, end: date, *, desks=DESKS) -> tuple[list, list]:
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
        seen = set()
        for query in queries(desk, start, end):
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
            for hit in hits:
                if not isinstance(hit, dict) or not desk.accepts(hit.get("url")):
                    continue
                url, title = hit["url"], hit.get("title")
                if url in seen or not isinstance(title, str) or not title.strip():
                    continue
                content = hit.get("content")
                if not isinstance(content, str) or len(content.strip()) < 60:
                    if not remaining or stat["fetch_calls"] >= 2:
                        log["fetch_budget_exhausted"] = True
                        continue
                    remaining -= 1
                    stat["fetch_calls"] += 1
                    try:
                        content = tools.fetch(url)
                    except (ValueError, requests.RequestException) as exc:
                        log.setdefault("fetch_errors", []).append(dict(url=url, error=str(exc)[:200]))
                        continue
                seen.add(url)
                for row in originals(title, content, url, start, end):
                    candidates.append(dict(row, publisher=desk.publisher, url=url, related="",
                                           id=_candidate_id(url, row), via="DeepSeek"))
                    stat["matched"] += 1
        if all("error" in query for query in stat["queries"]):
            stat.update(status="failed", error=stat["queries"][0]["error"])
        elif any(q.get("error") or q.get("fetch_errors") for q in stat["queries"]):
            stat["status"] = "partial"
    return statuses, candidates
