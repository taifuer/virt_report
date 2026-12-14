"""Published industry briefs, separate from community reports and collection drafts."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from virt_report.config import Config
from virt_report.locking import process_lock

BUNDLED = Path(__file__).parent / "content" / "industry"
OVERVIEW = Path(__file__).parent / "content" / "industry_overview.json"
TITLE = "虚拟化业界周报"
BEIJING = ZoneInfo("Asia/Shanghai")
WEEK = re.compile(r"([0-9]{4})-W([0-9]{2})")
KEY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_POINTS = 10


def technology_milestones(providers: list[dict]) -> dict:
    """Keep the matrix columns tied to dated public milestones, not vendor adoption."""
    milestones = json.loads(OVERVIEW.read_text(encoding="utf-8"))["milestones"]
    for name, item in milestones.items():
        item["url"] = source_url(item["url"])
        if type(item["year"]) is not int or not item["event"].strip():
            raise ValueError(f"技术时间记录不完整: {name}")
    for provider in providers:
        missing = provider["technologies"].keys() - milestones.keys()
        if missing:
            raise ValueError(f"技术矩阵缺少列: {sorted(missing)}")
    return milestones


def overview_layers(*, source_offset: int = 0) -> list[dict]:
    """Read the directory with official product pages for each row."""
    directory = json.loads(OVERVIEW.read_text(encoding="utf-8"))
    for layer in directory["layers"]:
        groups = {}
        for row in layer["rows"]:
            groups.setdefault(row["category"], []).append(row)
            if row.get("url"):
                source_offset += 1
                row["reference"] = {
                    "number": source_offset,
                    "url": source_url(row["url"]),
                    "title": f'{row["item"]}：{row["term"]}',
                }
            for provider in row["providers"]:
                provider["pages"] = {item: source_url(url) for item, url in provider["pages"].items()}
        layer["groups"] = groups
    return directory["layers"]


def cloud_platforms() -> list[dict]:
    """Keep every claim and matrix cell tied to the relevant provider's sources."""
    providers = json.loads(OVERVIEW.with_name("cloud_platforms.json").read_text(encoding="utf-8"))
    number = 0
    for provider in providers:
        refs = provider["sources"]
        used = set()
        for facts in provider["cells"]:
            for ref, claim in facts.items():
                _text(claim, "产品技术说明")
                used.add(ref)
        architecture_refs = used.copy()
        if "sandbox" in provider:
            sandbox = provider["sandbox"]
            _text(sandbox["product"], "沙箱产品")
            if len(sandbox["cells"]) != 2 or not all(sandbox["cells"]):
                raise ValueError(f'{provider["name"]} 沙箱说明不完整')
            for facts in sandbox["cells"]:
                for ref, claim in facts.items():
                    _text(claim, "沙箱技术说明")
                    used.add(ref)
        if len(provider["cells"]) != 5 or not architecture_refs or used != refs.keys():
            raise ValueError(f'{provider["name"]} 技术说明与出处不匹配')
        documents = set()
        for source in refs.values():
            number += 1
            _text(source["title"], "出处标题")
            source.update(number=number, url=source_url(source["url"]))
            documents.add(source_identity(source["url"]))
        if len(documents) != len(refs):
            raise ValueError(f'{provider["name"]} 出处重复')
        for cell in provider["technologies"].values():
            _text(cell["scope"], "产品适用范围")
            cited = cell["refs"]
            if not cited or len(set(cited)) != len(cited) or not set(cited) <= architecture_refs:
                raise ValueError(f'{provider["name"]} 技术矩阵引用错误')
    return providers


def week_dates(week: str) -> tuple[date, date]:
    """Inclusive Beijing calendar dates, including ISO year boundaries."""
    match = WEEK.fullmatch(week)
    if not match:
        raise ValueError("期号应为 YYYY-Www")
    monday = date.fromisocalendar(int(match[1]), int(match[2]), 1)
    return monday, monday + timedelta(days=6)


def previous_week(now: datetime | None = None) -> str:
    today = (now or datetime.now(BEIJING)).astimezone(BEIJING).date()
    year, week, _ = (today - timedelta(days=7)).isocalendar()
    return f"{year:04d}-W{week:02d}"


def store_dir(config: Config) -> Path:
    return config.db_path.parent / "industry"


def write_text(path: Path, text: str) -> None:
    """Replace a single file atomically so readers never see half an issue."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    temp = Path(tmp.name)
    try:
        temp.chmod(0o644)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path: Path, content: dict) -> None:
    write_text(path, json.dumps(content, ensure_ascii=False, indent=2) + "\n")


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少 {field}")
    return value.strip()


def _date(value: object) -> date:
    text = _text(value, "日期")
    parsed = date.fromisoformat(text)
    if parsed.isoformat() != text:
        raise ValueError("日期应为 YYYY-MM-DD")
    return parsed


def source_url(value: object) -> str:
    url = _text(value, "原始来源链接")
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or any(c.isspace() or c == "\\" for c in url)):
        raise ValueError("原始来源必须是 HTTPS 网页")
    return url


def aws_announcement(url: str) -> str | None:
    """Only individual What's New pages have a locale-independent, dated slug."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() not in {"aws.amazon.com", "aws.amazon.com:443"}:
        return None
    match = re.fullmatch(
        r"/(?:(?:cn|jp|ko|fr|de|es|it|pt|ru|tw|tr|id|ar|th|vi)/)?"
        r"(about-aws/whats-new/20\d{2}/(?:0[1-9]|1[0-2])/[a-zA-Z0-9_-]+)/?", parts.path)
    return f"https://aws.amazon.com/{match[1]}/" if match else None


def source_identity(url: str) -> str:
    """A source document, independent of tracking parameters; dated anchors are locators."""
    parts = urlsplit(url)
    if announcement := aws_announcement(url):
        return announcement.rstrip("/")
    if parts.hostname == "techcommunity.microsoft.com" and (post := re.search(r"/(\d+)/?$", parts.path)):
        return "techcommunity-post:" + post[1]
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith("utm_")])
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), query, parts.fragment))


def prepare(issue: dict) -> dict:
    """Validate dates, per-claim citations and event identity; number in reading order."""
    if not isinstance(issue, dict):
        raise ValueError("业界周报须为对象")
    week = _text(issue.get("week"), "期号")
    start, end = week_dates(week)
    published = _date(issue.get("published_on"))
    if published <= end:
        raise ValueError("发布日须在本期结束之后")
    points, sources = issue.get("points"), issue.get("sources")
    if not isinstance(points, list) or len(points) > MAX_POINTS or not isinstance(sources, dict):
        raise ValueError("每期最多 10 条，并须提供来源表")
    lead = _text(issue.get("lead"), "本周概括")
    numbers, events, pages, event_sources = {}, set(), {}, set()
    references, items = [], []

    def citations(ids: list) -> list[dict]:
        if not isinstance(ids, list) or any(not isinstance(k, str) for k in ids) or len(set(ids)) != len(ids):
            raise ValueError("来源编号须为不重复的列表")
        refs = []
        for key in ids:
            if key not in sources or not isinstance(sources[key], dict):
                raise ValueError(f"来源不存在：{key}")
            if key not in numbers:
                s = sources[key]
                url = source_url(s.get("url"))
                page = source_identity(url)
                if _date(s.get("date")) > published:
                    raise ValueError("来源日期晚于出版日")
                if page in pages:
                    prior = pages[page]
                    if prior["publisher"] != s.get("publisher"):
                        raise ValueError("同一来源页面的发布方不一致")
                    if not (s.get("locator") and prior.get("locators")):
                        raise ValueError("来源页面重复且缺少独立发布定位")
                    location = (_date(s.get("event_date")).isoformat(), _text(s["locator"], "发布定位"))
                    if location in prior["locators"]:
                        raise ValueError("来源发布定位重复")
                    prior["locators"].append(location)
                    prior["title"] = _text(s.get("page_title"), "更新记录页标题")
                    numbers[key] = prior
                    if prior not in refs:
                        refs.append(prior)
                    continue
                ref = dict(number=len(references)+1, url=url, title=_text(s.get("title"), "来源标题"),
                           publisher=_text(s.get("publisher"), "发布方"), date=s["date"])
                if s.get("locator"):
                    ref["locators"] = [(_date(s.get("event_date")).isoformat(), _text(s["locator"], "发布定位"))]
                if "date_kind" in s:
                    if s["date_kind"] not in {"生效日", "事件日"}:
                        raise ValueError("不支持的来源日期类型")
                    ref["date_kind"] = s["date_kind"]
                numbers[key] = ref
                pages[page] = ref
                references.append(ref)
            if numbers[key] not in refs:
                refs.append(numbers[key])
        return refs

    for p in points:
        if not isinstance(p, dict):
            raise ValueError("要点须为对象")
        event = _text(p.get("event"), "事件标识")
        if not KEY.fullmatch(event) or event in events or not start <= _date(p.get("date")) <= end:
            raise ValueError(f"事件标识重复、格式错误或日期不在本期：{event}")
        events.add(event)
        refs = citations(p.get("refs"))
        paragraphs = p.get("paragraphs")
        if not refs or not isinstance(paragraphs, list) or not paragraphs:
            raise ValueError("每条至少需要一个标题来源和一段正文")
        body = []
        for part in paragraphs:
            if not isinstance(part, dict):
                raise ValueError("正文段落须为对象")
            body.append(dict(text=_text(part.get("text"), "正文"), refs=citations(part.get("refs", []))))
        # Older editions sometimes cite only the heading. Preserve explicit
        # paragraph citations, and put otherwise unplaced sources in the lead.
        placed = {r["number"] for part in body for r in part["refs"]}
        body[0]["refs"] = [r for r in refs if r["number"] not in placed] + body[0]["refs"]
        identities = p.get("source_events", [])
        if not isinstance(identities, list) or not all(isinstance(s, str) and s for s in identities):
            raise ValueError("来源事件标识无效")
        if set(identities) & event_sources:
            raise ValueError("来源事件标识重复")
        event_sources.update(identities)
        items.append(dict(event=event, title=_text(p.get("title"), "要点标题"),
                          date=p["date"], refs=refs, paragraphs=body, source_events=identities,
                          locators=[_text(sources[k]["locator"], "发布定位") for k in p["refs"] if sources[k].get("locator")]))
    if set(sources) != set(numbers):
        raise ValueError("来源表包含未引用资料")
    return dict(week=week, start=start.isoformat(), end=end.isoformat(), published_on=published.isoformat(),
                lead=lead, points=items, sources=references)


def _files(config: Config) -> dict[str, Path]:
    found = {}
    for directory in (BUNDLED, store_dir(config) / "published"):
        found.update((p.stem, p) for p in directory.glob("*.json") if WEEK.fullmatch(p.stem))
    return found


def fingerprint(raw: dict) -> str:
    canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _raw(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    bundled = BUNDLED / path.name
    if path != bundled and bundled.is_file():
        # A packaged correction may supersede exactly one known publication. An
        # independently edited runtime issue still wins; neither file is rewritten.
        correction = json.loads(bundled.read_text(encoding="utf-8"))
        if replaces := correction.get("supersedes_sha256"):
            if fingerprint(raw) == replaces:
                raw = correction
    return raw


def revision_target(config: Config, week: str) -> tuple[str, str]:
    """Keep the original publication day and pin a correction to its on-disk predecessor."""
    path = _files(config).get(week)
    if not path:
        raise ValueError("只有已出版的期次可以重编")
    current = _read(path)
    return current["published_on"], fingerprint(json.loads(path.read_text(encoding="utf-8")))


def _read(path: Path) -> dict:
    issue = prepare(_raw(path))
    if issue["week"] != path.stem:
        raise ValueError(f"文件名与期号不符：{path.name}")
    return issue


def edition_page(config: Config, week: str | None = None, *,
                 editions: list[dict] | None = None) -> tuple[dict | None, str | None, str | None]:
    """Return the issue and its published neighbours, reading at most one issue file."""
    index = _files(config) if editions is None else {ed["week"]: ed for ed in editions}
    key = week or max(index, default="")
    if key not in index:
        return None, None, None
    previous = max((w for w in index if w < key), default=None)
    following = min((w for w in index if w > key), default=None)
    issue = _read(index[key]) if editions is None else index[key]
    return issue, previous, following


def get(config: Config, week: str | None = None) -> dict | None:
    """Read one published issue, or the latest."""
    return edition_page(config, week)[0]


def issues(config: Config) -> list[dict]:
    """Read bundled editions and published runtime issues, newest first; exclude drafts."""
    files = _files(config)
    return [_read(files[key]) for key in sorted(files, reverse=True)]


def publish(config: Config, raw: dict) -> str:
    """Publish one validated edition once; never silently replace a published edition."""
    issue = prepare(raw)
    if issue["published_on"] > datetime.now(BEIJING).date().isoformat():
        raise ValueError("发布日尚未到")
    key = issue["week"]
    path = store_dir(config) / "published" / f"{key}.json"
    with process_lock(store_dir(config) / "publish.lock"):
        for other in issues(config):
            if other["week"] == key:
                if issue == other:
                    return key
                raise ValueError("本期已发布，不能覆盖已审正文")
            if {p["event"] for p in issue["points"]} & {p["event"] for p in other["points"]}:
                raise ValueError("往期已报道同一事件；后续进展应标明新的里程碑")
            if {s for p in issue["points"] for s in p["source_events"]} & {s for p in other["points"] for s in p["source_events"]}:
                raise ValueError("往期已报道同一来源事件")
        write_json(path, {k: raw[k] for k in ("week", "published_on", "lead", "points", "sources")})
    return key
