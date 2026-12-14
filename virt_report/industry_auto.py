"""Publish a weekly issue from dated first-party evidence, independently of the manual desk."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

from virt_report import industry, industry_watch as watch
from virt_report.config import Config
from virt_report.locking import process_lock

log = logging.getLogger(__name__)
DESK_POLICY_VERSION = 9
EVIDENCE = """
这是自动出版的中文资讯。优先交代 CPU、内存、磁盘、网络、GPU 直通和中断路径上的实际变化，
或启动、迁移、热升级、超分和故障恢复的部署进展。产品明示的能力、开放范围和阶段分别写清；
不按厂商数量或处理器品牌分配版面。只选确有服务器虚拟化技术或部署变化的公告，跳过普通实例或地域上新、
定价、通用 AI 服务，以及已经报道过的进展。实例上新若同时首发硬件隔离机制、新一代网络卸载或设备能力，
写清该技术和部署范围；同文提到的既有能力不当作首发。除机制本身，也报道具体的生产部署变化，例如
单虚机跨可用区故障切换、将租户的网关虚机部署到骨干网边缘、迁移时按已用块分配目标虚拟磁盘。
检查控制面和数据路径是否改变：例如通过虚机 API 管理多主机加速器切片，或沙箱支持跨节点恢复，
不要仅因标题包含机型或版本号而忽略。区分开源版本发布、托管服务上线和厂商公开的工程方案；
工程方案必须写清具体机制和适用条件，不能把示例当成新增能力或生产部署。
不同公告发布的不同产品，即便采用同一技术，也要分别判断是否值得刊登。不要把预览与正式可用合成一次发布。
“采用”不等于“首次采用”。首发断言只放在单一来源且有明确 first 原句的标题或段落，并保留原文的品类限定。
多来源标题只写共同确认的变化，各型号的独有能力分段引用，不能由当前支持推断过去没有。性能数字注明厂商归属。
只有原文明确说明本周发生了变化才可刊登；
date 使用官方原文明确写出的事件日（date_proof），否则使用原文发布日期（source_date）。
提前公告、本周开始实施的变更写明生效日。保留预览、正式发布的区别，省略无法确认的细节。
优先写绝对规格。引用性能提升时注明测试方、比较基线、负载与公开配置。证据不完整时整句省略，
不猜测厂商有没有公布基线，不用“原文未说明”来保留缺乏依据的提升数字。
每段 paragraphs 除 text 外必须提供 evidence 数组，格式为 [{"ref":"资料 id","passage":"该资料 passages 中的键"}]。
选择直接支持本段变化、范围、阶段与数字的最少原文片段。多处依据分列多项，不复制或改写英文引文。
每条至少一段引用与事件日期一致的标题来源。不能用标题、网页更新时间、搜索摘要或背景介绍证明新发布。
官方订阅摘要也是一手资料；摘要能核实一项技术或部署变化时，写一段简讯并引用它。无需凑满两段或补写未披露的机制。
每条标题 refs 都要有正文引文支撑。引文仅用于内部校验，不写入中文正文。无合适要点时返回空 points。
检查每一家来源。另用 omitted 数组简记未选资料及理由，格式为 [{"ref":"资料 id","reason":"例行地域扩展"}]；
同一事件的多个公告合并在一条新闻中。不能因来自同一厂商，就把彼此独立的变化合并或舍弃。
重编时，revision_topics 来自正在替换的同一期，不属于往期。保留其中经本次证据核实的实质进展，
再加入本周其他独立变化；只有 history 用于跨期去重。
"""


class NoVerifiedItems(ValueError):
    """No publishable items; the scheduler can retry without producing an empty issue."""


def desk_counts(material: dict, usable: dict, rejected: dict, audit: dict) -> dict:
    """Internal funnel; a failed route is never reported as a publisher with no news."""
    result = {}
    def desk(name):
        return result.setdefault(name, dict(routes={}, candidates=0, eligible=0, considered=0, cited=0))
    for source in material.get("sources", []):
        if source.get("publisher"):
            counts = desk(source["publisher"])
            routes = counts["routes"]
            key = source["status"]
            routes[key] = routes.get(key, 0) + 1
            if source.get("via") == "DeepSeek Search":
                counts["search"] = dict(
                    hits=sum(q.get("results", 0) for q in source["queries"]),
                    official_hits=sum(q.get("official", 0) for q in source["queries"]),
                    official_pages=source.get("official_pages", 0),
                    unverified_pages=source.get("unverified_pages", 0),
                    fetch_calls=source["fetch_calls"],
                    fetch_recovered=source.get("fetch_recovered", 0),
                    dated_events=source["matched"],
                    off_topic=len(source.get("off_topic", [])),
                )
    for key, entry in audit.items():
        counts = desk(entry["publisher"])
        counts["candidates"] += 1
        counts["eligible"] += key not in rejected
        counts["considered"] += key in usable
        counts["cited"] += entry["reason"] == "入选"
    return result


def budget_counts(rows: list, usable: dict, rejected: dict, audit: dict, *, writer_ran: bool = True) -> dict:
    """Card tokens are local estimates; selection counts distinct cited sources, not stories."""
    result = {k: dict(eligible=0, input=0, budget_dropped=0, selected=0, writer_selected=0, input_tokens=0)
              for k in ("engineering", "observation")}
    for c in rows:
        key = c["id"]
        if key in rejected:
            continue
        band = result["engineering" if c.get("score", 0) >= 8 else "observation"]
        band["eligible"] += 1
        if key in usable:
            band["input"] += 1
            band["input_tokens"] += watch._input_size(watch._json(watch._card(usable[key]))) + 1
            band["selected"] += audit.get(key, {}).get("reason") == "入选"
            band["writer_selected"] += bool(audit.get(key, {}).get("writer_selected"))
        else:
            band["budget_dropped"] += 1
    total = sum(b["input_tokens"] for b in result.values())
    for b in result.values():
        b["token_share"] = round(b["input_tokens"] / total, 4) if total else None
        b["selection_rate"] = round(b["selected"] / b["input"], 4) if b["input"] and writer_ran else None
        b["writer_pick_rate"] = round(b["writer_selected"] / b["input"], 4) if b["input"] and writer_ran else None
    return result


def budget_audit(config: Config, material: dict, usable: dict, rejected: dict, audit: dict, *, writer_ran: bool) -> dict:
    rows = material["candidates"]
    counts = budget_counts(rows, usable, rejected, audit, writer_ran=writer_ran)
    only_high, _ = watch.writer_candidates(config, dict(material, candidates=[
        c for c in rows if c["id"] not in rejected and c.get("score", 0) >= 8]), EVIDENCE)
    counts["engineering"]["displaced_by_observation"] = len(only_high.keys() - usable.keys())
    return counts


_FIRST = re.compile(r"首发|首次|首个|首批|首款|率先|第一次|第一个")


def _check_first_claim(text: object, refs: set[str], evidence: list[dict]) -> None:
    """A first for one product family cannot establish a first across announcements."""
    if not isinstance(text, str) or not _FIRST.search(text):
        return
    if len(refs) != 1 or not any(
        item["ref"] in refs and (_FIRST.search(item["quote"]) or re.search(r"\bfirst\b", item["quote"], re.I))
        for item in evidence
    ):
        raise ValueError("首发断言需要明确指向单一来源的首次声明")


_NO_BASELINE = re.compile(
    r"(?:未(?:给出|提供|披露|说明|明确|公布|列出)|缺少|没有|无法确认)[^。；]{0,20}(?:基线|对照组|比较对象|对比对象)"
    r"|(?:基线|对照组|比较对象|对比对象)(?:不明|未知|未披露|未说明|未提供|未公布)")
_RELATIVE_METRIC = re.compile(r"\d+(?:\.\d+)?\s*(?:[%％]|倍)")


def _supported_prose(text: object) -> str:
    """Drop a self-disclaimed comparison as a unit; never invent a missing baseline."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("缺少正文")
    if not (_NO_BASELINE.search(text) and _RELATIVE_METRIC.search(text)):
        return text
    sentences = re.split(r"(?<=[。！？])", text)
    omit = set()
    for i, sentence in enumerate(sentences):
        if not _NO_BASELINE.search(sentence):
            continue
        omit.add(i)
        if not _RELATIVE_METRIC.search(sentence):
            for j in (i - 1, i + 1):
                if 0 <= j < len(sentences) and _RELATIVE_METRIC.search(sentences[j]):
                    omit.add(j)
                    break
    kept = "".join(s for i, s in enumerate(sentences) if i not in omit)
    if not kept.strip():
        raise ValueError("正文只含基线不明的性能比较")
    return kept.strip()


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
        begin = len(evidence)
        for entry in quotes:
            key = entry.get("ref") if isinstance(entry, dict) else None
            quote = entry.get("quote") if isinstance(entry, dict) else None
            if not isinstance(key, str) or key not in usable:
                raise ValueError("引文来源无效")
            source = usable[key]
            if "passage" in entry:
                handle = entry["passage"]
                if not isinstance(handle, str) or "quote" in entry:
                    raise ValueError("引文片段格式无效")
                quote = watch.passages(source).get(handle)
            if not isinstance(quote, str):
                raise ValueError("引文未匹配资料片段")
            quoted = " ".join(quote.split())
            if len(quoted) < 12 or quoted not in " ".join(source["excerpt"].split()):
                raise ValueError("引文未匹配采集的原文")
            evidence.append(dict(ref=key, quote=quoted))
            cited[key] = watch.citation(source)
            if key not in keys:
                keys.append(key)
        paragraph = evidence[begin:]
        text = _supported_prose(part.get("text"))
        _check_first_claim(text, {q["ref"] for q in paragraph}, paragraph)
        body.append(dict(text=text, refs=keys))
    if not set(refs) <= cited.keys():
        raise ValueError("标题来源缺少匹配引文")
    _check_first_claim(point.get("title"), set(refs), evidence)
    return (dict(event=point.get("event"), title=point.get("title"), date=point.get("date"),
                 refs=refs, paragraphs=body), cited, evidence)


def _retry_material(base: Path, week: str, search: bool) -> dict | None:
    """A scheduler retry after a writer failure reuses only this desk's recent inputs."""
    try:
        saved = json.loads((base / "writer-input.json").read_text(encoding="utf-8"))
        age = datetime.now(industry.BEIJING) - datetime.fromisoformat(saved["saved_at"])
        if (saved["week"] == week and saved["web_search"] is search and saved.get("version") == DESK_POLICY_VERSION
                and timedelta(0) <= age < timedelta(hours=6)):
            return saved["material"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def publish_week(config: Config, week: str, *, stage_revision: bool = False) -> bool:
    """Publish once, or explicitly stage a replacement without altering a public edition."""
    base = watch.desk_path(config, week)
    with process_lock(base / "collect.lock"):
        if stage_revision:
            published_on, predecessor = industry.revision_target(config, week)
            base = base / "revision"
        elif industry.get(config, week):
            return False
        history = [ed for ed in industry.issues(config) if ed["week"] != week]
        search = config.schedule.industry_web_search
        material = _retry_material(base, week, search)
        reused = material is not None
        if not reused:
            prior = industry.get(config, week)["sources"] if stage_revision else None
            material, raw = watch.refresh_desk(base, week, history, use_search=search, prior=prior)
        else:
            watch.stamp_history(material["candidates"], history, week)
            raw = dict(week=week, published_on=datetime.now(industry.BEIJING).date().isoformat(),
                       lead="", points=[], sources={})
        if stage_revision:
            raw.update(published_on=published_on, supersedes_sha256=predecessor)
            material["revision_topics"] = [p["title"] for p in industry.get(config, week)["points"]]
        rows = material["candidates"]
        usable, rejected = watch.writer_candidates(config, material, EVIDENCE)
        audit = {c["id"]: dict(publisher=c["publisher"], title=c["title"],
                               reason=rejected.get(c["id"], "未进入输入预算" if c["id"] not in usable else "待选"))
                 for c in rows}
        industry.write_json(base / "selection.json", audit)
        industry.write_json(base / "input-budget.json", budget_audit(config, material, usable, rejected, audit, writer_ran=False))
        industry.write_json(base / "source-coverage.json", desk_counts(material, usable, rejected, audit))
        if not usable:
            industry.write_json(base / "publication-checks.json", [])
            raise NoVerifiedItems("未取得本周有日期的官方材料，未发布")
        checkpoint = base / "writer-input.json"
        if not reused:
            industry.write_json(checkpoint, dict(version=DESK_POLICY_VERSION, week=week, web_search=search,
                                saved_at=datetime.now(industry.BEIJING).isoformat(), material=material))
        result = watch.write_proposal(config, material, usable, EVIDENCE)
        for key in usable:
            audit[key]["reason"] = "模型未选，未给出理由"
        omitted = result.get("omitted")
        for entry in omitted if isinstance(omitted, list) else ():
            if (isinstance(entry, dict) and isinstance(entry.get("ref"), str) and entry["ref"] in usable
                    and isinstance(entry.get("reason"), str) and entry["reason"].strip()):
                audit[entry["ref"]]["reason"] = entry["reason"].strip()[:160]
        events = {p["event"] for edition in history for p in edition["points"]}
        source_events, _ = watch.historical_events(history)
        checks = []
        for i, candidate in enumerate(result["points"], 1):
            if isinstance(candidate, dict):
                parts = candidate.get("paragraphs")
                for field in [candidate, *(parts if isinstance(parts, list) else [])]:
                    refs = field.get("refs") if isinstance(field, dict) else None
                    evidence = field.get("evidence") if isinstance(field, dict) else None
                    ids = [v.get("ref") for v in evidence if isinstance(v, dict)] if isinstance(evidence, list) else []
                    for key in [*(refs if isinstance(refs, list) else []), *ids]:
                        if isinstance(key, str) and key in usable:
                            audit[key]["writer_selected"] = True
            if len(raw["points"]) >= industry.MAX_POINTS:
                continue
            try:
                point, sources, quotes = _verified_point(candidate, usable)
                # Validate one item before admitting it. A bad item must not veto its neighbours.
                industry.prepare(dict(raw, lead=point["title"], points=[point], sources=sources))
                identities = {watch.publication_identity(usable[key]) for key in point["refs"]}
                if point["event"] in events or identities & source_events:
                    raise ValueError("与已收录的事件重复")
                point["source_events"] = sorted(identities)
            except ValueError as exc:
                checks.append(dict(item=i, skipped=str(exc)))
                refs = candidate.get("refs") if isinstance(candidate, dict) else None
                for key in refs if isinstance(refs, list) else ():
                    if isinstance(key, str) and key in usable and audit[key]["reason"] != "入选":
                        audit[key]["reason"] = "校验未通过：" + str(exc)
                continue
            raw["points"].append(point)
            raw["sources"].update(sources)
            events.add(point["event"])
            source_events.update(identities)
            checks.append(dict(item=i, event=point["event"], evidence=quotes))
            for key in sources:
                audit[key]["reason"] = "入选"
        # Do not leak a discarded claim through a model-written lead.
        industry.write_json(base / "publication-checks.json", checks)
        industry.write_json(base / "selection.json", audit)
        industry.write_json(base / "input-budget.json", budget_audit(config, material, usable, rejected, audit, writer_ran=True))
        industry.write_json(base / "source-coverage.json", desk_counts(material, usable, rejected, audit))
        checkpoint.unlink(missing_ok=True)
        if not raw["points"]:
            raise NoVerifiedItems("本期没有通过选题与原文校验的要点，未发布")
        raw["lead"] = "。".join(p["title"].rstrip("。") for p in raw["points"][:3]) + "。"
        if stage_revision:
            industry.prepare(raw)
            industry.write_json(base / "edition.json", raw)
            return True
        industry.publish(config, raw)
        log.info("业界周报 %s 已发布 %d 条，采集失败来源 %d 个", week, len(raw["points"]),
                 sum(s["status"] == "failed" for s in material["sources"]))
        return True
