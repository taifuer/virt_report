"""Publish a weekly issue from dated first-party evidence, independently of the manual desk."""
from __future__ import annotations

import logging

from virt_report import industry, industry_watch as watch
from virt_report.config import Config
from virt_report.locking import process_lock

log = logging.getLogger(__name__)
EVIDENCE = """
这是自动出版的中文资讯。只选确有服务器虚拟化技术或部署变化的公告，跳过普通实例或地域上新、
定价、通用 AI 服务，以及已经报道过的进展。只有原文明确说明本周发生了变化才可刊登；
date 使用官方原文明确写出的事件日（date_proof），否则使用原文发布日期（source_date）。
提前公告、本周开始实施的变更写明生效日。保留预览、正式发布的区别，省略无法确认的细节。
每段 paragraphs 除 text 外必须提供 evidence 数组，格式为 [{"ref":"资料 id","quote":"原文连续片段"}]。
从对应 excerpt 逐字摘取能支持该段具体变化、阶段或数字的原文，不翻译引文，不用省略号拼接。
每条标题 refs 都要有正文引文支撑。引文仅用于内部校验，不写入中文正文。无合适要点时返回空 points。
"""


class NoVerifiedItems(ValueError):
    """No publishable items; the scheduler can retry without producing an empty issue."""


def _verified_point(point: dict, usable: dict) -> tuple[dict, dict, list]:
    if not isinstance(point, dict):
        raise ValueError("要点格式无效")
    refs, paragraphs = point.get("refs"), point.get("paragraphs")
    if (not isinstance(refs, list) or not refs or any(not isinstance(k, str) or k not in usable for k in refs)
            or not isinstance(paragraphs, list) or not paragraphs):
        raise ValueError("要点缺少已核实的标题来源或正文")
    if not any(watch.verified_day(usable[k]) == point.get("date") for k in refs):
        raise ValueError("事件日与官方原文日期不符")
    body, evidence, cited = [], [], {}
    for part in paragraphs:
        quotes = part.get("evidence") if isinstance(part, dict) else None
        if not isinstance(quotes, list) or not quotes:
            raise ValueError("正文缺少原文依据")
        keys = []
        for entry in quotes:
            key = entry.get("ref") if isinstance(entry, dict) else None
            quote = entry.get("quote") if isinstance(entry, dict) else None
            if not isinstance(key, str) or key not in usable or not isinstance(quote, str):
                raise ValueError("引文来源无效")
            quoted = " ".join(quote.split())
            source = usable[key]
            if len(quoted) < 12 or quoted not in " ".join(source["excerpt"].split()):
                raise ValueError("引文未匹配采集的原文")
            evidence.append(dict(ref=key, quote=quoted))
            cited[key] = watch.citation(source)
            if key not in refs and key not in keys:
                keys.append(key)
        body.append(dict(text=part.get("text"), refs=keys))
    if not set(refs) <= cited.keys():
        raise ValueError("标题来源缺少匹配引文")
    return (dict(event=point.get("event"), title=point.get("title"), date=point.get("date"),
                 refs=refs, paragraphs=body), cited, evidence)


def publish_week(config: Config, week: str) -> bool:
    """Return True for a new edition; an existing publication never incurs another model call."""
    base = watch.desk_path(config, week)
    with process_lock(base / "collect.lock"):
        if industry.get(config, week):
            return False
        history = industry.issues(config)
        material, raw = watch.refresh_desk(base, week, history, use_search=config.schedule.industry_web_search)
        usable = watch.evidence_pool(c for c in material["candidates"]
                                     if c["evidence"] in {"原文节选", "发布记录原文"} and not c["previously_cited_url"]
                                     and (day := watch.verified_day(c)) and material["start"] <= day <= material["end"]
                                     and len(c["excerpt"].strip()) >= 60)
        if not usable:
            industry.write_json(base / "publication-checks.json", [])
            raise NoVerifiedItems("未取得本周有日期的官方原文，未发布")
        result = watch.write_proposal(config, material, usable, EVIDENCE)
        events = {p["event"] for edition in history for p in edition["points"]}
        urls: set[str] = set()
        checks = []
        for i, candidate in enumerate(result["points"], 1):
            if len(raw["points"]) >= industry.MAX_POINTS:
                break
            try:
                point, sources, quotes = _verified_point(candidate, usable)
                # Validate one item before admitting it. A bad item must not veto its neighbours.
                industry.prepare(dict(raw, lead=point["title"], points=[point], sources=sources))
                links = {watch.source_identity(s["url"]) for s in sources.values()}
                if point["event"] in events or links & urls:
                    raise ValueError("与已收录的事件或来源重复")
            except ValueError as exc:
                checks.append(dict(item=i, skipped=str(exc)))
                continue
            raw["points"].append(point)
            raw["sources"].update(sources)
            events.add(point["event"])
            urls.update(links)
            checks.append(dict(item=i, event=point["event"], evidence=quotes))
        # Do not leak a discarded claim through a model-written lead.
        industry.write_json(base / "publication-checks.json", checks)
        if not raw["points"]:
            raise NoVerifiedItems("本期没有通过选题与原文校验的要点，未发布")
        raw["lead"] = "。".join(p["title"].rstrip("。") for p in raw["points"][:3]) + "。"
        industry.publish(config, raw)
        log.info("业界周报 %s 已发布 %d 条，采集失败来源 %d 个", week, len(raw["points"]),
                 sum(s["status"] == "failed" for s in material["sources"]))
        return True
